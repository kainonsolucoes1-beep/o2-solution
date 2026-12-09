import logging
import uuid
from calendar import monthrange
from collections import defaultdict

from app.lead_utils import normalize_conversion_point
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.orm import Session

from app.api.auth_routes import get_current_user
from app.api.dashboard_routes import _owner_names, _person_name_set
from app.lead_scope import own_leads_clause
from app.br_calendar import business_days_in_month, is_business_day, minutos_uteis
from app.database import get_db
from app.models.lead import Lead, LeadEmissao, LeadStatusHistory, LeadNote, LeadSchedule, LeadParcela, LeadEstorno
from app.models.user import User
from app.models.sdr_meta import SdrMeta, meta_do_mes
from app.security import can_see_financials, needs_own_origin_filter, team_scope
from app.tz_utils import BR_OFFSET, br_date_to_utc_range, br_month_utc_range, now_br

router = APIRouter(prefix="/api/v1/gestao-comercial", tags=["gestao-comercial"])
logger = logging.getLogger(__name__)

# abreviacao de mes em pt-BR — nao depende de locale instalado no servidor
MESES_ABREV = ["", "Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]

VENDA_STATUSES      = ("waiting_billing", "sale_performed", "fechado", "closed", "won", "convertido")

# Lead na fila de disparo (Campanhas) nao conta pro Isaac na Vida do Agente
# dele -- ele e' o operador do disparo, nao o dono; a posse so' passa a valer
# quando o rodizio distribui (ou o lead e' solto de volta).
CAMPANHA_ATIVA_STATUSES = ("fila", "disparado_sem_resposta")
# lead "intocado": nao avancou nada desde que foi atribuido/capturado -- so'
# conta pro dono via posse quando sai desse conjunto (ou foi retrabalhado)
STATUS_NAO_TRABALHADO = ("novo", "new", "pending", "sale_not_performed")
HOT_WARM_PERCEPTIONS = ("Quente", "Morno")
CANCELADO_STATUS    = "sale_not_performed"
AGENDAMENTO_STATUSES = ("qualificado", "scheduled")
# pendência/emissão contam junto de proposta nos breakdowns por operador --
# ainda não são venda nem perda, só continuação do fechamento da proposta.
PROPOSTA_STATUSES   = ("proposta", "proposal_sent", "negociacao", "pendencia", "documentacao_pendente", "emissao")

# canoniza a grafia crua do status pra etapa do funil, usado no detalhamento
# "Ainda em andamento" da Vida do Agente (mesma ideia do STAGE_CANON do front)
_STAGE_CANON = {
    "novo": "novo", "new": "novo", "pending": "novo",
    "aguardando_dados": "aguardando_dados",
    "sem_retorno": "sem_retorno",
    "qualificado": "qualificado", "qualified": "qualificado", "scheduled": "qualificado",
    "proposta": "proposta", "proposal_sent": "proposta", "proposal sent": "proposta",
    "negociacao": "negociacao", "negociação": "negociacao",
    "pendencia": "pendencia", "documentacao_pendente": "documentacao_pendente",
    "emissao": "emissao", "emissão": "emissao",
}
_STAGE_LABELS = {
    "novo": "Novo", "aguardando_dados": "Aguardando dados", "sem_retorno": "Sem retorno", "qualificado": "Agendado", "proposta": "Proposta",
    "negociacao": "Negociação", "pendencia": "Pendência",
    "documentacao_pendente": "Aguardando documentação", "emissao": "Emissão",
}

# "Captacao efetiva": quando um lead cancelado/parado e' retrabalhado
# (Lead.retrabalhado_em preenchido), ele passa a contar na data do retrabalho
# pros relatorios de periodo — sem apagar Lead.created_at (historico real).
EFFECTIVE_CAPTACAO = func.coalesce(Lead.retrabalhado_em, Lead.created_at)


def agent_leads_clause(db: Session, parts: list[str], owner_ids: list):
    """Leads de um agente: origem = nome dele OU renutricao dele OU atendente
    do rodizio (usado pela Vida do Agente e pelas Metas Mensais do Financeiro,
    pra baterem)."""
    clause = Lead.origin.in_(parts)

    # Atendente: lead novo do rodizio (Google, site, Meta Ads...) -- chega
    # so' com o atendente preenchido, sem dono. Lead com dono (renutricao,
    # lote atribuido, transferencia na ficha) segue a regra do dono abaixo
    # (so' conta depois de trabalhado). E so' conta lead que entrou depois
    # da contratacao (ou da criacao da conta): atendente antigo vindo do
    # Followize nao e' trabalho dessa pessoa. Origem = SDR tem precedencia.
    users = db.query(User.hire_date, User.created_at).filter(User.id.in_(owner_ids)).all() if owner_ids else []
    inicios = [
        br_date_to_utc_range(h.isoformat())[0] if h else c
        for h, c in users if h or c
    ]
    if inicios:
        attendant_match = and_(
            func.lower(func.trim(Lead.attendant)).in_([p.lower() for p in parts]),
            Lead.renutricao_owner_id.is_(None),
            Lead.created_at >= min(inicios),
            or_(Lead.origin.is_(None), func.lower(func.trim(Lead.origin)).notin_(list(_person_name_set(db)))),
        )
        clause = or_(clause, attendant_match)

    if owner_ids:
        _nao_em_disparo = or_(Lead.campanha_status.is_(None), Lead.campanha_status.notin_(CAMPANHA_ATIVA_STATUSES))
        # Atribuir não é trabalhar: só conta pro dono quando ele de fato
        # reativou o lead (retrabalhado_em preenchido) OU já avançou o status
        # (prova de trabalho real, ex: lead de Meta Ads atribuído direto sem
        # nunca ter sido perdido) -- senão um lote atribuído e nunca tocado
        # infla a captação dele.
        owner_match = and_(
            Lead.renutricao_owner_id.in_(owner_ids), _nao_em_disparo,
            or_(Lead.retrabalhado_em.isnot(None), func.lower(Lead.status).notin_(STATUS_NAO_TRABALHADO)),
        )
        clause = or_(clause, owner_match)
    return clause

# mesma classificação SDR x Orgânico usada no front (GestaoComercial.tsx: groupOrigens)
O2_NAMES        = {"clara", "maria eduarda", "kauany", "gabrieli", "o2 solution", "o2solution"}
ORGANICO_EXTRA  = {"site", "chatgpt.com", "chatgpt", "google", "instagram", "facebook", "whatsapp", "meta ads"}


def _is_organico(origin: str) -> bool:
    lower = origin.lower()
    return "org" in lower or lower in ORGANICO_EXTRA or lower.strip().startswith("site")


def _ranking_bucket(origin: str) -> str | None:
    o = (origin or "").strip()
    if not o or _is_organico(o):
        return None
    return "o2 Solution" if o.lower() in O2_NAMES else o


def _parse_month(month: str | None):
    if month:
        try:
            return int(month[:4]), int(month[5:7])
        except (ValueError, IndexError):
            pass
    nb = now_br()
    return nb.year, nb.month


def _month_range(year: int, mon: int, until_day: int | None = None):
    dt_from, dt_to_excl = br_month_utc_range(year, mon)
    if until_day:
        # clampa pro ultimo dia real do mes -- until_day costuma vir do
        # "mesmo dia do mes corrente" (ex: comparar julho, 31 dias, contra
        # o mes anterior), e nem todo mes tem dia 31/30/29
        last_day = monthrange(year, mon)[1]
        until_start, _ = br_date_to_utc_range(f"{year:04d}-{mon:02d}-{min(until_day, last_day):02d}")
        dt_to_excl = min(dt_to_excl, until_start + timedelta(days=1))
    return dt_from, dt_to_excl - timedelta(microseconds=1)


def _resolve_range(month: str | None, until_day: int | None, start: str | None, end: str | None):
    if start and end:
        dt_from, _ = br_date_to_utc_range(start)
        _, dt_to_excl = br_date_to_utc_range(end)
        return dt_from, dt_to_excl - timedelta(microseconds=1)
    year, mon = _parse_month(month)
    return _month_range(year, mon, until_day)


def _team_clause(team: str | None):
    if not team:
        return []
    parts = [s.strip() for s in team.split(",") if s.strip()]
    if not parts:
        return []
    return [Lead.team.in_(parts)] if len(parts) > 1 else [Lead.team == parts[0]]


def _is_admin(user: User) -> bool:
    return user.role == "admin"


def _scope_clause(team: str | None, current_user: User):
    """Filtro de time (se informado) + visibilidade por usuario: mesmo padrao
    de leads_routes.py — usuario nao-admin so' enxerga os proprios leads
    (Lead.origin == nome dele), independente de qualquer filtro de
    time/periodo informado na tela."""
    clause = _team_clause(team)
    if needs_own_origin_filter(current_user):
        # origem = nome dele, renutrição dele e (perfil usuario) lead novo do
        # rodízio em que ele é o atendente -- ver lead_scope.own_leads_clause
        clause = [*clause, own_leads_clause(current_user)]
    return clause


@router.get("/visao-geral")
def visao_geral(
    month: str = Query(None),
    until_day: int = Query(None),
    start: str = Query(None),
    end: str = Query(None),
    team: str = Query(None),
    vendas_por_fechamento: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dt_from, dt_to = _resolve_range(month, until_day, start, end)
    team_clause = _scope_clause(team, current_user)

    leads = db.query(Lead.status, Lead.value_potential, Lead.perception).filter(
        EFFECTIVE_CAPTACAO >= dt_from, EFFECTIVE_CAPTACAO <= dt_to, *team_clause,
    ).all()

    venda_set = {s.lower() for s in VENDA_STATUSES}
    proposta_set = {s.lower() for s in PROPOSTA_STATUSES}
    captacoes = len(leads)
    qualificados = sum(1 for _, _, p in leads if p in HOT_WARM_PERCEPTIONS)
    em_negociacao = sum(1 for s, _, _ in leads if (s or "").lower() in proposta_set)

    if vendas_por_fechamento:
        # conta vendas pela data em que o status virou venda, nao pela data de captacao
        # (ciclo de fechamento longo faz vendas de leads captados fora do periodo)
        rows = (
            db.query(LeadStatusHistory.lead_id)
            .join(Lead, Lead.id == LeadStatusHistory.lead_id)
            .filter(
                LeadStatusHistory.changed_at >= dt_from,
                LeadStatusHistory.changed_at <= dt_to,
                func.lower(LeadStatusHistory.to_status).in_(venda_set),
                *team_clause,
            )
            .all()
        )
        vendas = len({lead_id for (lead_id,) in rows})
    else:
        vendas = sum(1 for s, _, _ in leads if (s or "").lower() in venda_set)

    leads_com_valor = [float(v) for s, v, _ in leads if (s or "").lower() != CANCELADO_STATUS and v]
    receita_potencial = sum(leads_com_valor)
    perda_financeira = sum(float(v or 0) for s, v, _ in leads if (s or "").lower() == CANCELADO_STATUS)
    # Ticket medio = receita potencial de tudo que esta em esteira (nao cancelado) / total de captacoes
    ticket_medio = (receita_potencial / captacoes) if captacoes > 0 else 0.0
    conversao = round(vendas / captacoes * 100, 1) if captacoes > 0 else 0.0

    return {
        "captacoes": captacoes,
        "vendas": vendas,
        "conversao": conversao,
        "qualificados": qualificados,
        "em_negociacao": em_negociacao,
        "receita_potencial": receita_potencial,
        "perda_financeira": perda_financeira,
        "ticket_medio": ticket_medio,
    }


@router.get("/evolucao-diaria")
def evolucao_diaria(
    month: str = Query(None),
    until_day: int = Query(None),
    start: str = Query(None),
    end: str = Query(None),
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dt_from, dt_to = _resolve_range(month, until_day, start, end)

    rows = db.query(
        func.date(EFFECTIVE_CAPTACAO - BR_OFFSET).label("day"),
        Lead.status,
    ).filter(EFFECTIVE_CAPTACAO >= dt_from, EFFECTIVE_CAPTACAO <= dt_to, *_scope_clause(team, current_user)).all()

    venda_set = {s.lower() for s in VENDA_STATUSES}
    daily: dict = defaultdict(lambda: {"captacoes": 0, "vendas": 0})
    for day, status in rows:
        key = str(day)
        daily[key]["captacoes"] += 1
        if (status or "").lower() in venda_set:
            daily[key]["vendas"] += 1

    result = []
    cur = dt_from.date()
    last = (dt_to - BR_OFFSET).date()
    while cur <= last:
        key = cur.isoformat()
        result.append({
            "dia": cur.day,
            "data": cur.strftime("%d/%m"),
            "captacoes": daily[key]["captacoes"],
            "vendas": daily[key]["vendas"],
        })
        cur += timedelta(days=1)
    return result


@router.get("/origens-captacao")
def origens_captacao(
    month: str = Query(None),
    until_day: int = Query(None),
    start: str = Query(None),
    end: str = Query(None),
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dt_from, dt_to = _resolve_range(month, until_day, start, end)

    rows = (
        db.query(Lead.origin, func.count(Lead.id).label("captacoes"))
        .filter(
            EFFECTIVE_CAPTACAO >= dt_from, EFFECTIVE_CAPTACAO <= dt_to,
            Lead.origin.isnot(None), Lead.origin != "",
            *_scope_clause(team, current_user),
        )
        .group_by(Lead.origin)
        .order_by(func.count(Lead.id).desc())
        .all()
    )

    total = sum(r.captacoes for r in rows)
    return [
        {
            "origem": r.origin,
            "captacoes": r.captacoes,
            "pct": round(r.captacoes / total * 100, 1) if total > 0 else 0.0,
        }
        for r in rows
    ]


@router.get("/modalidades-captacao")
def modalidades_captacao(
    month: str = Query(None),
    start: str = Query(None),
    end: str = Query(None),
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dt_from, dt_to = _resolve_range(month, None, start, end)

    leads = (
        db.query(Lead.modalidade, Lead.status)
        .filter(
            EFFECTIVE_CAPTACAO >= dt_from, EFFECTIVE_CAPTACAO <= dt_to,
            *_scope_clause(team, current_user),
        )
        .all()
    )

    venda_set = {s.lower() for s in VENDA_STATUSES}
    data: dict = defaultdict(lambda: {"captacoes": 0, "vendas": 0})
    for modalidade, status in leads:
        modalidade = (modalidade or "").strip() or "Não informado"
        if modalidade == "Empresarial":
            modalidade = "PME"
        data[modalidade]["captacoes"] += 1
        if (status or "").lower() in venda_set:
            data[modalidade]["vendas"] += 1

    total = sum(c["captacoes"] for c in data.values())
    result = [
        {
            "modalidade": modalidade,
            "captacoes": counts["captacoes"],
            "vendas": counts["vendas"],
            "conversao": round(counts["vendas"] / counts["captacoes"] * 100, 1) if counts["captacoes"] > 0 else 0.0,
            "pct": round(counts["captacoes"] / total * 100, 1) if total > 0 else 0.0,
        }
        for modalidade, counts in data.items()
    ]
    result.sort(key=lambda x: x["captacoes"], reverse=True)
    return result


@router.get("/comparativo-mensal")
def comparativo_mensal(
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    now = now_br()
    result = []
    team_clause = _scope_clause(team, current_user)

    for i in range(5, -1, -1):
        mon = now.month - i
        year = now.year
        while mon <= 0:
            mon += 12
            year -= 1

        dt_from, dt_to = _month_range(year, mon)
        leads = db.query(Lead.status, Lead.value_potential).filter(
            EFFECTIVE_CAPTACAO >= dt_from, EFFECTIVE_CAPTACAO <= dt_to, *team_clause,
        ).all()

        venda_set = {s.lower() for s in VENDA_STATUSES}
        captacoes = len(leads)
        vendas = sum(1 for s, _ in leads if (s or "").lower() in venda_set)
        receita = sum(float(v or 0) for s, v in leads if (s or "").lower() in venda_set)

        result.append({
            "mes": f"{year}-{mon:02d}",
            "mes_label": f"{MESES_ABREV[mon]}/{str(year)[2:]}",
            "captacoes": captacoes,
            "vendas": vendas,
            "receita": receita,
        })

    return result


@router.get("/receita-potencial-drill")
def receita_potencial_drill(
    month: str = Query(None),
    tipo: str = Query("receita"),   # receita | vendas | perda
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    year, mon = _parse_month(month)
    dt_from, dt_to = _month_range(year, mon)

    base = [
        EFFECTIVE_CAPTACAO >= dt_from,
        EFFECTIVE_CAPTACAO <= dt_to,
        Lead.value_potential.isnot(None),
        Lead.value_potential > 0,
        *_scope_clause(team, current_user),
    ]

    if tipo == "vendas":
        base.append(Lead.status.in_(VENDA_STATUSES))
        label_col = Lead.status
    elif tipo == "perda":
        base.append(Lead.status == CANCELADO_STATUS)
        label_col = func.coalesce(Lead.lost_reason, "Não informado")
    else:
        base.append(Lead.status != CANCELADO_STATUS)
        label_col = Lead.status

    rows = (
        db.query(
            Lead.origin,
            label_col.label("status"),
            func.coalesce(func.sum(Lead.value_potential), 0).label("total_value"),
            func.count(Lead.id).label("count"),
        )
        .filter(*base)
        .group_by(Lead.origin, label_col)
        .all()
    )

    return [
        {
            "origem": r.origin or "Sem origem",
            "status": r.status or "desconhecido",
            "total_value": float(r.total_value),
            "count": r.count,
        }
        for r in rows
    ]


@router.get("/receita-contratos")
def receita_contratos(
    month: str = Query(None),
    status: str = Query(None),
    origens: str = Query(None),
    tipo: str = Query("receita"),   # receita | vendas | perda
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    year, mon = _parse_month(month)
    dt_from, dt_to = _month_range(year, mon)

    filters = [
        EFFECTIVE_CAPTACAO >= dt_from,
        EFFECTIVE_CAPTACAO <= dt_to,
        Lead.value_potential.isnot(None),
        Lead.value_potential > 0,
        *_scope_clause(team, current_user),
    ]

    def _status_eq(s: str):
        parts = [p.strip() for p in s.split(",") if p.strip()]
        return Lead.status == parts[0] if len(parts) == 1 else Lead.status.in_(parts)

    if tipo == "vendas":
        filters.append(Lead.status.in_(VENDA_STATUSES))
        if status:
            filters.append(_status_eq(status))
    elif tipo == "perda":
        filters.append(Lead.status == CANCELADO_STATUS)
        if status:
            if status == "Não informado":
                filters.append(Lead.lost_reason.is_(None))
            else:
                filters.append(Lead.lost_reason == status)
    else:
        filters.append(Lead.status != CANCELADO_STATUS)
        if status:
            filters.append(_status_eq(status))

    if origens:
        parts = [s.strip() for s in origens.split(',') if s.strip()]
        if len(parts) == 1:
            filters.append(Lead.origin == parts[0])
        elif parts:
            filters.append(Lead.origin.in_(parts))

    leads = (
        db.query(Lead.name, Lead.origin, Lead.status, Lead.value_potential, Lead.lost_reason)
        .filter(*filters)
        .order_by(Lead.value_potential.desc())
        .limit(100)
        .all()
    )
    return [
        {
            "nome": l.name or "Sem nome",
            "origem": l.origin or "Sem origem",
            "status": l.status,
            "valor": float(l.value_potential),
            "motivo": l.lost_reason,
        }
        for l in leads
    ]


@router.get("/performance-operadores")
def performance_operadores(
    month: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    year, mon = _parse_month(month)
    dt_from, dt_to = _month_range(year, mon)

    filters = [
        EFFECTIVE_CAPTACAO >= dt_from,
        EFFECTIVE_CAPTACAO <= dt_to,
        Lead.origin.isnot(None),
        Lead.origin != "",
    ]
    if needs_own_origin_filter(current_user):
        my_name = current_user.first_name or current_user.username
        filters.append(or_(Lead.origin == my_name, Lead.renutricao_owner_id == current_user.id))

    leads = (
        db.query(Lead.origin, Lead.status, Lead.value_potential)
        .filter(*filters)
        .all()
    )

    venda_set    = {s.lower() for s in VENDA_STATUSES}
    agenda_set   = {s.lower() for s in AGENDAMENTO_STATUSES}
    proposta_set = {s.lower() for s in PROPOSTA_STATUSES}

    data: dict = defaultdict(lambda: {"captacoes": 0, "agendamentos": 0, "propostas": 0, "vendas": 0, "cancelados": 0, "receita": 0.0})
    for origin, status, value in leads:
        op = (origin or "").strip()
        if not op:
            continue
        s = (status or "").lower()
        data[op]["captacoes"] += 1
        if s in venda_set:
            data[op]["vendas"] += 1
            data[op]["receita"] += float(value or 0)
        elif s == CANCELADO_STATUS:
            data[op]["cancelados"] += 1
        elif s in proposta_set:
            data[op]["propostas"] += 1
        elif s in agenda_set:
            data[op]["agendamentos"] += 1

    result = []
    for op, counts in data.items():
        cap = counts["captacoes"]
        ven = counts["vendas"]
        result.append({
            "operador": op,
            "captacoes": cap,
            "agendamentos": counts["agendamentos"],
            "propostas": counts["propostas"],
            "vendas": ven,
            "cancelados": counts["cancelados"],
            "receita": counts["receita"],
            "conversao": round(ven / cap * 100, 1) if cap > 0 else 0.0,
        })

    result.sort(key=lambda x: (x["vendas"], x["captacoes"]), reverse=True)
    for i, r in enumerate(result):
        r["ranking"] = i + 1

    return result


@router.get("/performance-historico")
def performance_historico(
    origens: str = Query(None),
    date_from: str = Query(None),
    date_to: str = Query(None),
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Historico por operador (vitalicio ou recortado por date_from/date_to) + tendencia mensal."""
    filters = [Lead.origin.isnot(None), Lead.origin != "", *_scope_clause(team, current_user)]
    if origens:
        parts = [s.strip() for s in origens.split(",") if s.strip()]
        if len(parts) == 1:
            filters.append(Lead.origin == parts[0])
        elif parts:
            filters.append(Lead.origin.in_(parts))
    if date_from:
        dt_from, _ = br_date_to_utc_range(date_from)
        filters.append(EFFECTIVE_CAPTACAO >= dt_from)
    if date_to:
        _, dt_to_excl = br_date_to_utc_range(date_to)
        filters.append(EFFECTIVE_CAPTACAO <= dt_to_excl - timedelta(microseconds=1))

    leads = (
        db.query(
            Lead.origin, Lead.status, Lead.value_potential, EFFECTIVE_CAPTACAO,
            Lead.renutricao_owner_id, Lead.campanha_status, Lead.retrabalhado_em,
        )
        .filter(*filters)
        .all()
    )

    venda_set = {s.lower() for s in VENDA_STATUSES}
    owner_names = _owner_names(db, {r.renutricao_owner_id for r in leads if r.renutricao_owner_id})

    # Quem só faz renutrição (ex: Pamela) nunca captura lead com o próprio nome
    # como origem -- sem isso, os leads que ela reativou ficam perdidos dentro
    # do canal original (Orgânico, Discadora...) e ela nunca aparece como
    # operadora no comparativo. Mesma regra do Ranking do Dashboard / KPIs
    # Agentes (_operador_do_lead), mas preserva o nome do canal pros demais
    # leads em vez de colapsar tudo em "Orgânico"/"Outros canais".
    def _op_efetivo(origin, owner_id, campanha_status, retrabalhado_em, status):
        if owner_id and owner_id in owner_names and campanha_status not in CAMPANHA_ATIVA_STATUSES:
            trabalhado = retrabalhado_em is not None or (status or "").lower() not in STATUS_NAO_TRABALHADO
            if trabalhado:
                return owner_names[owner_id]
        return (origin or "").strip()

    data: dict = defaultdict(lambda: {"captacoes": 0, "cancelados": 0, "vendas": 0, "receita": 0.0})
    for origin, status, value, _, owner_id, campanha_status, retrabalhado_em in leads:
        op = _op_efetivo(origin, owner_id, campanha_status, retrabalhado_em, status)
        if not op:
            continue
        s = (status or "").lower()
        data[op]["captacoes"] += 1
        if s in venda_set:
            data[op]["vendas"] += 1
            data[op]["receita"] += float(value or 0)
        elif s == CANCELADO_STATUS:
            data[op]["cancelados"] += 1

    operadores = []
    for op, counts in data.items():
        cap = counts["captacoes"]
        ven = counts["vendas"]
        operadores.append({
            "operador": op,
            "tipo": "canal" if _is_organico(op) else "operador",
            "captacoes": cap,
            "cancelados": counts["cancelados"],
            "vendas": ven,
            "receita": counts["receita"],
            "conversao": round(ven / cap * 100, 1) if cap > 0 else 0.0,
            "cancel_rate": round(counts["cancelados"] / cap * 100, 1) if cap > 0 else 0.0,
            "ticket_medio": round(counts["receita"] / ven, 2) if ven > 0 else 0.0,
        })
    operadores.sort(key=lambda x: x["receita"], reverse=True)

    if not leads:
        return {"operadores": operadores, "trend": [], "trend_por_operador": {}}

    monthly: dict = defaultdict(lambda: {"captacoes": 0, "vendas": 0, "receita": 0.0})
    monthly_por_operador: dict = defaultdict(lambda: defaultdict(lambda: {"captacoes": 0, "vendas": 0, "receita": 0.0}))
    for origin, status, value, created_at, owner_id, campanha_status, retrabalhado_em in leads:
        op = _op_efetivo(origin, owner_id, campanha_status, retrabalhado_em, status)
        if not op:
            continue
        key = f"{created_at.year}-{created_at.month:02d}"
        s = (status or "").lower()
        monthly[key]["captacoes"] += 1
        m_op = monthly_por_operador[op][key]
        m_op["captacoes"] += 1
        if s in venda_set:
            monthly[key]["vendas"] += 1
            monthly[key]["receita"] += float(value or 0)
            m_op["vendas"] += 1
            m_op["receita"] += float(value or 0)

    earliest = min(l.created_at for l in leads)
    latest = max(l.created_at for l in leads)
    meses_ordenados = []
    year, mon = earliest.year, earliest.month
    while (year, mon) <= (latest.year, latest.month):
        meses_ordenados.append((year, mon))
        mon += 1
        if mon > 12:
            mon = 1
            year += 1

    trend = []
    for year, mon in meses_ordenados:
        key = f"{year}-{mon:02d}"
        m = monthly.get(key, {"captacoes": 0, "vendas": 0, "receita": 0.0})
        trend.append({
            "mes": key,
            "mes_label": f"{MESES_ABREV[mon]}/{str(year)[2:]}",
            "captacoes": m["captacoes"],
            "vendas": m["vendas"],
            "receita": m["receita"],
        })

    # tendencia mensal so para quem e "operador" (canais ficam de fora do grafico comparativo)
    trend_por_operador = {}
    for op, counts in data.items():
        if _is_organico(op):
            continue
        por_mes = monthly_por_operador.get(op, {})
        trend_por_operador[op] = [
            {
                "mes": f"{year}-{mon:02d}",
                "mes_label": f"{MESES_ABREV[mon]}/{str(year)[2:]}",
                "captacoes": por_mes.get(f"{year}-{mon:02d}", {}).get("captacoes", 0),
                "vendas": por_mes.get(f"{year}-{mon:02d}", {}).get("vendas", 0),
                "receita": por_mes.get(f"{year}-{mon:02d}", {}).get("receita", 0.0),
            }
            for year, mon in meses_ordenados
        ]

    return {"operadores": operadores, "trend": trend, "trend_por_operador": trend_por_operador}


@router.get("/conversion-points")
def conversion_points_by_group(
    month: str = Query(None),
    origens: str = Query(None),
    team: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    year, mon = _parse_month(month)
    dt_from, dt_to = _month_range(year, mon)

    filters = [
        EFFECTIVE_CAPTACAO >= dt_from,
        EFFECTIVE_CAPTACAO <= dt_to,
        Lead.conversion_point.isnot(None),
        Lead.conversion_point != "",
        *_scope_clause(team, current_user),
    ]
    if origens:
        parts = [s.strip() for s in origens.split(',') if s.strip()]
        if parts:
            filters.append(Lead.origin.in_(parts))

    # Agrupa em Python (nao no SQL) pra aplicar normalize_conversion_point --
    # sem isso, grafias diferentes do mesmo rotulo (ex: "Campanha Whatsapp" e
    # "Campanha WhatsApp") viravam linhas separadas. Alem disso, agrupa por
    # minusculo pra tambem unir grafias sem apelido cadastrado (ex: "manual"
    # x "Manual"), mantendo a primeira grafia vista como rotulo exibido.
    raw_rows = db.query(Lead.conversion_point).filter(*filters).all()
    counts: dict = defaultdict(int)
    labels: dict = {}
    for (cp,) in raw_rows:
        display = normalize_conversion_point(cp)
        key = display.lower()
        labels.setdefault(key, display)
        counts[key] += 1
    total = sum(counts.values())
    return [
        {
            "conversion_point": labels[key],
            "count": cnt,
            "pct": round(cnt / total * 100, 1) if total else 0.0,
        }
        for key, cnt in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    ]


def _compute_meta_mes(db: Session, parts: list[str], agent_clause=None, ref_date: str | None = None):
    """Meta do mes pro agente. Sem `ref_date`, o mes calendario atual; com ele
    (YYYY-MM-DD, o fim do filtro de periodo da tela), o mes dessa data -- limitado
    ao mes atual. Mes ja' encerrado sai como resultado final (sem ritmo/projecao).
    Casa o nome do agente (qualquer um dos `parts`) contra sdr_metas.nome, sem
    diferenciar maiusculas/minusculas. `agent_clause` = mesmo recorte de leads da
    Vida do Agente (origem OU renutricao do agente); sem ele, so' a origem.
    Tipo e valor da meta sao os vigentes naquele mes (sdr_metas_mensais)."""
    meta_row = None
    for p in parts:
        meta_row = db.query(SdrMeta).filter(func.lower(SdrMeta.nome) == p.strip().lower()).first()
        if meta_row:
            break
    if not meta_row:
        return None

    nb = now_br()
    year, month = nb.year, nb.month
    if ref_date:
        try:
            ref = datetime.strptime(ref_date[:10], "%Y-%m-%d")
            if (ref.year, ref.month) < (year, month):
                year, month = ref.year, ref.month
        except ValueError:
            pass
    encerrado = (year, month) != (nb.year, nb.month)
    mes_inicio, mes_fim = br_month_utc_range(year, month)
    tipo, meta_valor = meta_do_mes(db, meta_row, year, month)

    mes_leads = (
        db.query(Lead.status, Lead.value_potential)
        .filter(agent_clause if agent_clause is not None else Lead.origin.in_(parts), EFFECTIVE_CAPTACAO >= mes_inicio, EFFECTIVE_CAPTACAO < mes_fim)
        .all()
    )

    venda_set = {s.lower() for s in VENDA_STATUSES}
    if tipo == "clt":
        progresso = sum(float(v or 0) for s, v in mes_leads if (s or "").lower() in venda_set)
    else:
        progresso = float(len(mes_leads))

    dias_uteis_mes = business_days_in_month(year, month)
    dias_uteis_ate_hoje = dias_uteis_mes if encerrado else business_days_in_month(year, month, nb.day)
    dias_uteis_restantes = max(0, dias_uteis_mes - dias_uteis_ate_hoje)
    faltam = max(0.0, meta_valor - progresso)
    ritmo_necessario = faltam / dias_uteis_restantes if dias_uteis_restantes > 0 else 0.0
    ritmo_atual = progresso / dias_uteis_ate_hoje if dias_uteis_ate_hoje > 0 else 0.0
    projecao = ritmo_atual * dias_uteis_mes

    # quanto do "falta pouco/muito" já está represado em Emissão -- contratos
    # que só faltam a operadora confirmar pra virar venda de verdade. Dá pra
    # bater a meta sem precisar captar leads novos, só fechando isso que já
    # está andando. Conta tudo que está em Emissão agora, independente do
    # mes de captacao (lead captado em mes anterior tambem vira venda agora).
    em_emissao_valor = (
        float(
            db.query(func.coalesce(func.sum(Lead.value_potential), 0))
            .filter(
                agent_clause if agent_clause is not None else Lead.origin.in_(parts),
                func.lower(Lead.status).in_(("emissao", "emissão")),
            )
            .scalar()
        )
        if tipo == "clt" and not encerrado else 0.0
    )

    return {
        "tipo": tipo,
        "meta_valor": meta_valor,
        "progresso": progresso,
        "mes_label": f"{MESES_ABREV[month]}/{str(year)[2:]}",
        "encerrado": encerrado,
        "faltam": faltam,
        "dias_uteis_restantes": dias_uteis_restantes,
        "ritmo_necessario": round(ritmo_necessario, 1),
        "ritmo_atual": round(ritmo_atual, 1),
        "projecao": round(projecao),
        "em_emissao_valor": round(em_emissao_valor, 2),
    }


def _agentes_do_supervisor(db, user) -> list[str]:
    """Nomes das contas role='usuario' que um supervisor pode estudar — a
    propria equipe quando ele tem `team`, senao toda a base de usuarios."""
    q = db.query(User).filter(User.is_active.is_(True), User.role == "usuario")
    ts = team_scope(user)
    if ts:
        q = q.filter(User.team == ts)
    return sorted({(u.first_name or u.username) for u in q.all() if (u.first_name or u.username)})


@router.get("/vida-sdr/agentes")
def vida_sdr_agentes(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lista de agentes pro seletor do topo da Vida do Agente — so' admin e
    supervisor (o supervisor ve a propria equipe). Coordenador ve todos (Fluxo de vendas)."""
    if current_user.role not in ("admin", "diretor", "supervisor", "coordenador"):
        raise HTTPException(status_code=403, detail="Sem permissão.")
    if current_user.role == "supervisor":
        nomes = _agentes_do_supervisor(db, current_user)
    else:
        nomes = sorted({
            (u.first_name or u.username)
            for u in db.query(User).filter(User.is_active.is_(True), User.role == "usuario").all()
            if (u.first_name or u.username)
        })
    return [{"nome": n} for n in nomes]


@router.get("/vida-sdr")
def vida_sdr(
    origens: str = Query(...),
    date_from: str = Query(None),
    date_to: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Historico de um SDR/origem: funil, conversao e receita real, vitalicio por padrao
    ou recortado por date_from/date_to (filtro Geral / Mes atual / Entre datas no frontend)."""
    if needs_own_origin_filter(current_user):
        # usuario comum so' ve o proprio historico. Supervisor pode estudar
        # qualquer agente da propria equipe (ou toda a base, se nao tem team).
        if current_user.role == "supervisor":
            permitido = set(_agentes_do_supervisor(db, current_user))
            permitido.add(current_user.first_name or current_user.username)
            alvo = origens.split(",")[0].strip()
            if alvo not in permitido:
                origens = current_user.first_name or current_user.username
        else:
            origens = current_user.first_name or current_user.username
    parts = [s.strip() for s in origens.split(",") if s.strip()]

    date_filters = []
    if date_from:
        _dt_from, _ = br_date_to_utc_range(date_from)
        date_filters.append(EFFECTIVE_CAPTACAO >= _dt_from)
    if date_to:
        _, _dt_to_excl = br_date_to_utc_range(date_to)
        date_filters.append(EFFECTIVE_CAPTACAO <= _dt_to_excl - timedelta(microseconds=1))

    # Quem trabalha só renutrição (ex: Pamela) nunca captura um lead com o
    # proprio nome como origem -- inclui tambem os leads que essa pessoa
    # possui via renutricao_owner_id, senao a "Vida do Agente" dela vem vazia.
    matched_users = (
        db.query(User).filter(or_(User.first_name.in_(parts), User.username.in_(parts))).all()
        if parts else []
    )
    origin_or_owner = agent_leads_clause(db, parts, [u.id for u in matched_users]) if parts else None
    filters = [origin_or_owner, *date_filters] if parts else []

    # tenure do agente ("Desde X - N meses ativo") independe do filtro de
    # periodo selecionado na tela, por isso e' calculado sem os date_filters.
    # Prioriza a data de contratacao (hire_date) e, na falta dela, a data de
    # criacao da conta -- em vez do lead mais antigo com essa origem: um lead
    # antigo reatribuido a esse agente preserva o created_at original
    # (historico real) e faria parecer que ele esta' no sistema desde muito
    # antes do que realmente esta'.
    user_match = matched_users[0] if matched_users else None
    lead_min_created = db.query(func.min(Lead.created_at)).filter(Lead.origin.in_(parts)).scalar() if parts else None
    if user_match and user_match.hire_date:
        ativo_desde = datetime.combine(user_match.hire_date, datetime.min.time())
    elif user_match and user_match.created_at:
        ativo_desde = user_match.created_at
    else:
        ativo_desde = lead_min_created
    meta = _compute_meta_mes(db, parts, origin_or_owner, date_to) if parts else None

    leads = (
        db.query(
            Lead.id, Lead.name, Lead.status, Lead.receita_real_recebida, Lead.receita_real_a_receber,
            EFFECTIVE_CAPTACAO.label("created_at"), Lead.value_potential, Lead.last_interaction_at, Lead.updated_at,
            Lead.perception,
        )
        .filter(*filters)
        .all()
    ) if parts else []

    if not leads:
        return {
            "captacoes": 0, "em_andamento": 0, "cancelados": 0, "vendas": 0,
            "conversao": 0.0, "receita_recebida": 0.0, "receita_a_receber": 0.0, "receita_potencial": 0.0,
            "primeiro_lead_em": None, "ativo_desde": ativo_desde.isoformat() if ativo_desde else None, "meta": meta, "trend": [],
            "ranking": None, "ranking_geral": None, "atividades": [], "estagios": [], "equipe_medias": None,
        }

    venda_set = {s.lower() for s in VENDA_STATUSES}
    captacoes = len(leads)
    vendas = 0
    cancelados = 0
    receita_recebida = 0.0
    receita_a_receber = 0.0
    receita_potencial = 0.0
    monthly: dict = defaultdict(lambda: {"captacoes": 0, "vendas": 0, "receita": 0.0})
    stage_data: dict = defaultdict(lambda: {"count": 0, "leads": []})
    # "Qualificado" aqui e' temperatura (Quente/Morno), nao status -- cruza com
    # qualquer etapa do funil (ex: um lead em "Proposta" tambem pode estar
    # Quente), por isso e' contado à parte, sem tirar o lead da sua etapa.
    qualificado_temp_data = {"count": 0, "leads": []}

    for lead_id, name, status, recebido, a_receber, captacao_em, value_potential, last_interaction_at, updated_at, perception in leads:
        s = (status or "").lower()
        if s in venda_set:
            vendas += 1
        elif s == CANCELADO_STATUS:
            cancelados += 1
        else:
            # em aberto no funil (inclui "novo") — soma o valor estimado de cada lead,
            # o mesmo que aparece na Ficha do Lead como Valor Cotação/Proposta
            receita_potencial += float(value_potential or 0)
            stage_key = _STAGE_CANON.get(s, "novo")
            # referência de "parado há quanto tempo": a mais recente entre última
            # interação, última atualização e a captação efetiva (retrabalhado_em,
            # quando é lead de renutrição) -- senão um lead reativado mas nunca
            # mais tocado mostra o histórico antigo do Followize (anos), não o
            # tempo real desde que voltou a ser trabalhado.
            atualizado_em = max(
                (d for d in (last_interaction_at, updated_at, captacao_em) if d is not None),
                default=None,
            )
            stage_data[stage_key]["count"] += 1
            stage_data[stage_key]["leads"].append({
                "id": str(lead_id), "nome": name, "valor": float(value_potential or 0),
                "atualizado_em": atualizado_em.isoformat() if atualizado_em else None,
            })
            if perception in HOT_WARM_PERCEPTIONS:
                qualificado_temp_data["count"] += 1
                qualificado_temp_data["leads"].append({
                    "id": str(lead_id), "nome": name, "valor": float(value_potential or 0),
                    "atualizado_em": atualizado_em.isoformat() if atualizado_em else None,
                })
        receita_recebida += float(recebido or 0)
        receita_a_receber += float(a_receber or 0)

        key = f"{captacao_em.year}-{captacao_em.month:02d}"
        monthly[key]["captacoes"] += 1
        if s in venda_set:
            monthly[key]["vendas"] += 1
        monthly[key]["receita"] += float(recebido or 0)

    em_andamento = captacoes - vendas - cancelados

    # detalhamento do "Ainda em andamento" por etapa, cada lead ordenado do
    # mais parado pro mais recente (mesma referência de "última interação,
    # senão última atualização" usada nos alertas de Leads Vencidos)
    _all_stage_data = dict(stage_data)
    if qualificado_temp_data["count"]:
        _all_stage_data["qualificado_temp"] = qualificado_temp_data
    _stage_labels = {**_STAGE_LABELS, "qualificado_temp": "Qualificado"}
    estagios = [
        {"key": key, "label": _stage_labels[key], "count": v["count"],
         "leads": sorted(v["leads"], key=lambda l: (l["atualizado_em"] is None, l["atualizado_em"] or ""))}
        for key, v in sorted(_all_stage_data.items(), key=lambda kv: kv[1]["count"], reverse=True)
    ]
    conversao = round(vendas / captacoes * 100, 1) if captacoes else 0.0

    earliest = min(l.created_at for l in leads)
    latest = max(l.created_at for l in leads)
    # nao mostra meses antes de quando o agente realmente comecou (ver ativo_desde
    # acima) -- um lead antigo reatribuido a ele nao deve "abrir" o grafico la atras
    if ativo_desde and ativo_desde > earliest:
        earliest = ativo_desde
    trend = []
    year, mon = earliest.year, earliest.month
    while (year, mon) <= (latest.year, latest.month):
        key = f"{year}-{mon:02d}"
        m = monthly.get(key, {"captacoes": 0, "vendas": 0, "receita": 0.0})
        trend.append({
            "mes": key,
            "mes_label": f"{MESES_ABREV[mon]}/{str(year)[2:]}",
            "captacoes": m["captacoes"],
            "vendas": m["vendas"],
            "receita": m["receita"],
        })
        mon += 1
        if mon > 12:
            mon = 1
            year += 1

    show_fin = can_see_financials(current_user)

    # bucket do proprio agente no ranking, usado tanto no de receita (admin/diretor)
    # quanto no geral por captacoes/vendas (todo mundo)
    current_key = "o2 Solution" if any(p.strip().lower() in O2_NAMES for p in parts) else next(
        (p.strip() for p in parts if not _is_organico(p)), parts[0].strip()
    )

    ranking = None
    if show_fin:
        origin_rows = db.query(Lead.origin, Lead.receita_real_recebida).filter(
            Lead.origin.isnot(None), Lead.origin != "", *date_filters,
        ).all()
        buckets: dict = defaultdict(float)
        for origin, recebido in origin_rows:
            key = _ranking_bucket(origin)
            if key is None:
                continue
            buckets[key] += float(recebido or 0)
        buckets[current_key] = receita_recebida

        ordered = sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)
        posicao = next(i + 1 for i, (k, _) in enumerate(ordered) if k == current_key)
        ranking = {
            "posicao": posicao,
            "total": len(ordered),
            "leaderboard": [{"nome": k, "receita": v, "voce": k == current_key} for k, v in ordered[:5]],
        }

    # ranking geral por captacoes/vendas -- sem valor financeiro, visivel pra
    # qualquer agente ver a propria posicao no time inteiro
    count_rows = db.query(Lead.origin, Lead.status).filter(
        Lead.origin.isnot(None), Lead.origin != "", *date_filters,
    ).all()
    count_buckets: dict = defaultdict(lambda: {"captacoes": 0, "vendas": 0})
    for origin, status in count_rows:
        key = _ranking_bucket(origin)
        if key is None:
            continue
        count_buckets[key]["captacoes"] += 1
        if (status or "").lower() in venda_set:
            count_buckets[key]["vendas"] += 1
    count_buckets[current_key] = {"captacoes": captacoes, "vendas": vendas}

    def _rank_by(metric: str):
        ordered = sorted(count_buckets.items(), key=lambda kv: kv[1][metric], reverse=True)
        posicao = next(i + 1 for i, (k, _) in enumerate(ordered) if k == current_key)
        return {
            "posicao": posicao,
            "total": len(ordered),
            "leaderboard": [{"nome": k, "valor": v[metric], "voce": k == current_key} for k, v in ordered],
        }

    ranking_geral = {"captacoes": _rank_by("captacoes"), "vendas": _rank_by("vendas")}

    # medias do time -- pra visao "Producao" comparar o agente com o resto da
    # equipe, sem depender de financeiro. Todo o bloco e' best-effort: qualquer
    # falha aqui (ex: dataset grande, erro de query) nao pode derrubar o resto
    # da resposta -- so' perde o comparativo, a tela continua funcionando.
    equipe_medias = None
    try:
        _outros = {k: v for k, v in count_buckets.items() if k != "o2 Solution" and k != current_key}
        _n_outros = len(_outros) or 1
        _total_capt_outros = sum(v["captacoes"] for v in _outros.values())
        _total_vendas_outros = sum(v["vendas"] for v in _outros.values())
        equipe_medias = {
            "captacoes": round(_total_capt_outros / _n_outros, 1),
            "vendas": round(_total_vendas_outros / _n_outros, 1),
            "conversao": round(_total_vendas_outros / _total_capt_outros * 100, 1) if _total_capt_outros else 0.0,
            "estagios": {},
        }
        # tempo parado medio por estagio, mesma referencia usada pro agente (ultima
        # interacao > ultima atualizacao > captacao efetiva). O filtro de status
        # "em aberto" vai pro WHERE (nao filtrado em Python depois) pra nao trazer
        # pra memoria anos de leads fechados/cancelados do historico do Followize.
        _status_aberto = or_(
            func.lower(Lead.status).notin_(list(venda_set) + [CANCELADO_STATUS]),
            Lead.status.is_(None),
        )
        _team_open_rows = (
            db.query(
                Lead.origin, Lead.status, EFFECTIVE_CAPTACAO.label("created_at"),
                Lead.last_interaction_at, Lead.updated_at,
            )
            .filter(Lead.origin.isnot(None), Lead.origin != "", _status_aberto, *date_filters)
            .all()
        )
        _now_ref = datetime.now(timezone.utc).replace(tzinfo=None)
        _stage_days: dict = defaultdict(list)
        for _origin, _status, _created_at, _last_int, _upd in _team_open_rows:
            if _is_organico(_origin) or _origin in parts:
                continue
            _ref = max((d for d in (_last_int, _upd, _created_at) if d is not None), default=None)
            if _ref is None:
                continue
            _stage_key = _STAGE_CANON.get((_status or "").lower(), "novo")
            _stage_days[_stage_key].append((_now_ref - _ref).total_seconds() / 86400)
        equipe_medias["estagios"] = {
            k: round(sum(v) / len(v), 1) for k, v in _stage_days.items() if v
        }
    except Exception:
        logger.exception("Falha ao calcular medias do time em /vida-sdr (origens=%s)", origens)
        equipe_medias = None

    status_rows = (
        db.query(LeadStatusHistory.changed_at, LeadStatusHistory.to_status, Lead.name, Lead.id)
        .join(Lead, Lead.id == LeadStatusHistory.lead_id)
        .filter(Lead.origin.in_(parts))
        .order_by(LeadStatusHistory.changed_at.desc())
        .limit(60)
        .all()
    )
    note_rows = (
        db.query(LeadNote.created_at, LeadNote.content, Lead.name, Lead.id)
        .join(Lead, Lead.id == LeadNote.lead_id)
        .filter(Lead.origin.in_(parts))
        .order_by(LeadNote.created_at.desc())
        .limit(60)
        .all()
    )
    schedule_rows = (
        db.query(LeadSchedule.created_at, Lead.name, Lead.id)
        .join(Lead, Lead.id == LeadSchedule.lead_id)
        .filter(Lead.origin.in_(parts), LeadSchedule.is_active.is_(True))
        .order_by(LeadSchedule.created_at.desc())
        .limit(60)
        .all()
    )

    atividades = []
    for changed_at, to_status, nome, lead_id in status_rows:
        atividades.append({"tipo": "status", "lead_nome": nome, "lead_id": str(lead_id), "detalhe": to_status, "em": changed_at.isoformat()})
    for created_at, content, nome, lead_id in note_rows:
        resumo = (content or "").strip().replace("\n", " ")
        if len(resumo) > 90:
            resumo = resumo[:87] + "…"
        atividades.append({"tipo": "nota", "lead_nome": nome, "lead_id": str(lead_id), "detalhe": resumo, "em": created_at.isoformat()})
    for created_at, nome, lead_id in schedule_rows:
        atividades.append({"tipo": "agendamento", "lead_nome": nome, "lead_id": str(lead_id), "detalhe": None, "em": created_at.isoformat()})
    atividades.sort(key=lambda a: a["em"], reverse=True)

    return {
        "captacoes": captacoes,
        "em_andamento": em_andamento,
        "cancelados": cancelados,
        "vendas": vendas,
        "conversao": conversao,
        "receita_recebida": receita_recebida if show_fin else None,
        "receita_a_receber": receita_a_receber if show_fin else None,
        "receita_potencial": receita_potencial if show_fin else None,
        "primeiro_lead_em": earliest.isoformat(),
        "ativo_desde": ativo_desde.isoformat() if ativo_desde else earliest.isoformat(),
        "meta": meta,
        "trend": [{**t, "receita": t["receita"] if show_fin else None} for t in trend],
        "ranking": ranking,
        "ranking_geral": ranking_geral,
        "atividades": atividades[:100],
        "estagios": estagios,
        "equipe_medias": equipe_medias,
    }


@router.get("/vida-sdr/receita-composicao")
def vida_sdr_receita_composicao(
    origens: str = Query(...),
    date_from: str = Query(None),
    date_to: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Contratos que compõem a receita do agente — cada linha com o que já foi
    recebido e o que ainda está a receber (Financeiro + planilha de vendas,
    ambos já refletidos em Lead.receita_real_*). Mesmo recorte de origem/período
    do card "Receita gerada" na Vida do Agente."""
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Sem permissão para ver valores financeiros.")
    if needs_own_origin_filter(current_user):
        origens = current_user.first_name or current_user.username
    parts = [s.strip() for s in origens.split(",") if s.strip()]
    if not parts:
        return {"recebida": 0.0, "a_receber": 0.0, "total_contratos": 0, "rows": []}

    date_filters = []
    if date_from:
        _f, _ = br_date_to_utc_range(date_from)
        date_filters.append(EFFECTIVE_CAPTACAO >= _f)
    if date_to:
        _, _t = br_date_to_utc_range(date_to)
        date_filters.append(EFFECTIVE_CAPTACAO <= _t - timedelta(microseconds=1))

    matched_users = db.query(User).filter(or_(User.first_name.in_(parts), User.username.in_(parts))).all()
    owner_ids = [u.id for u in matched_users]
    origin_or_owner = agent_leads_clause(db, parts, owner_ids)
    tem_receita = or_(Lead.receita_real_recebida > 0, Lead.receita_real_a_receber > 0)
    total_expr = func.coalesce(Lead.receita_real_recebida, 0) + func.coalesce(Lead.receita_real_a_receber, 0)

    rows = (
        db.query(
            Lead.id, Lead.name, Lead.modalidade, Lead.current_plan, Lead.status,
            Lead.receita_real_recebida, Lead.receita_real_a_receber,
            Lead.receita_data_venda, EFFECTIVE_CAPTACAO.label("cap"),
        )
        .filter(origin_or_owner, tem_receita, *date_filters)
        .order_by(total_expr.desc())
        .all()
    )
    recebida = round(sum(float(r.receita_real_recebida or 0) for r in rows), 2)
    a_receber = round(sum(float(r.receita_real_a_receber or 0) for r in rows), 2)
    return {
        "recebida": recebida,
        "a_receber": a_receber,
        "total_contratos": len(rows),
        "rows": [
            {
                "id": str(r.id),
                "name": r.name,
                "subtitle": " · ".join(x for x in (r.modalidade, r.current_plan) if x) or "Sem modalidade definida",
                "recebida": float(r.receita_real_recebida or 0),
                "a_receber": float(r.receita_real_a_receber or 0),
                "status": r.status,
                "data": (r.receita_data_venda.isoformat() if r.receita_data_venda else (r.cap.isoformat() if r.cap else None)),
            }
            for r in rows[:12]
        ],
    }


# ---- Fluxo de vendas (tela de reuniao por operador) -------------------------
# Mes = captacao efetiva do lead (EFFECTIVE_CAPTACAO). Cada lead cai em um grupo:
#   cancelado -> status "Perdido" (sale_not_performed)
#   pago      -> "Data da venda" preenchida OU status de venda (inclui Aguardando faturamento)
#   esteira   -> status "Emissao"
#   aberto    -> o resto (antes da emissao); so' aqui a temperatura conta (Funil)
EMISSAO_STATUSES = ("emissao", "emissão")
FUNIL_PERCEPTIONS = ("Quente", "Morno", "Frio plus", "Frio")

# Data da venda (19/11/2026): a venda conta no mes em que foi pra "Em emissao" (a
# ultima emissao, que e' a que valeu). Desde 23/11/2026 o REALIZADO da meta so' soma
# os "pagos" (Aguardando faturamento / Venda realizada); a esteira (emissao) ainda pode
# dar errado e entra so' na projecao -- mas no mes da emissao. Sem emissao registrada
# (antes de 15/09/2026) vale a "Data da venda" da planilha (data pura -> meia-noite BR
# em UTC) e, sem ela, a captacao. Usado na meta (Fluxo de vendas e Financeiro > Metas).
ULTIMA_EMISSAO = (
    select(func.max(LeadEmissao.enviado_em))
    .where(LeadEmissao.lead_id == Lead.id)
    .correlate(Lead)
    .scalar_subquery()
)
DATA_VENDA_EFETIVA = func.coalesce(ULTIMA_EMISSAO, Lead.receita_data_venda + BR_OFFSET, EFFECTIVE_CAPTACAO)
# mesmo criterio do grupo "pago"/"esteira" de _fluxo_grupo
_status_lower = func.coalesce(func.lower(Lead.status), "")
VENDIDO_CLAUSE = and_(
    _status_lower != CANCELADO_STATUS,
    or_(_status_lower.in_(VENDA_STATUSES + EMISSAO_STATUSES), Lead.receita_data_venda.isnot(None)),
)


def _fluxo_grupo(status: str | None, data_venda) -> str:
    s = (status or "").lower()
    if s == CANCELADO_STATUS:
        return "cancelado"
    if data_venda is not None or s in VENDA_STATUSES:
        return "pago"
    if s in EMISSAO_STATUSES:
        return "esteira"
    return "aberto"


def _grupo_mes(r) -> str:
    """Grupo do lead na tela do mes: venda (pago/esteira) so' conta no mes da
    DATA_VENDA_EFETIVA; captado no mes mas vendido em outro = "outro_mes"."""
    g = _fluxo_grupo(r.status, r.receita_data_venda)
    if g in ("pago", "esteira") and not r.vendido_mes:
        return "outro_mes"
    return g


def _fluxo_resumo(rows) -> dict:
    def vazio():
        return {"valor": 0.0, "qtd": 0}
    fluxo = {"esteira": vazio(), "pago": vazio(), "cancelado": vazio()}
    funil = {p: vazio() for p in FUNIL_PERCEPTIONS}
    sem_temp = 0
    captacoes = 0
    motivos: dict = defaultdict(int)  # motivo de perda dos cancelados ("Por que perdemos")
    for r in rows:
        captacoes += 1 if r.captado else 0
        g = _grupo_mes(r)
        if g == "outro_mes":
            continue
        v = float(r.value_potential or 0)
        if g == "cancelado":
            motivos[(r.lost_reason or "").strip() or "Não informado"] += 1
        if g in fluxo:
            fluxo[g]["valor"] += v
            fluxo[g]["qtd"] += 1
        elif r.perception in FUNIL_PERCEPTIONS:
            funil[r.perception]["valor"] += v
            funil[r.perception]["qtd"] += 1
        else:
            sem_temp += 1
    return {"fluxo": fluxo, "funil": funil, "sem_temperatura": sem_temp, "captacoes": captacoes, "motivos": dict(motivos)}


@router.get("/fluxo-vendas")
def fluxo_vendas(
    origens: str = Query(...),
    month: str = Query(None),
    canal: str = Query(None),     # meta | google | organico (mesma regra de Canais de aquisição)
    campanha: str = Query(None),  # campanha (Meta/Google) ou ponto de conversão (Orgânico) do canal
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Fluxo de vendas (Em esteira / Pagos / Cancelados) + Funil por temperatura
    + meta do mes de um operador, com o mes anterior pra comparacao e os leads do
    mes no mesmo formato do Relatorio de Leads. Mesmo acesso da Vida do Agente."""
    if needs_own_origin_filter(current_user):
        proprio = current_user.first_name or current_user.username
        if current_user.role == "supervisor":
            permitido = set(_agentes_do_supervisor(db, current_user))
            permitido.add(proprio)
            if origens.split(",")[0].strip() not in permitido:
                origens = proprio
        else:
            origens = proprio
    parts = [s.strip() for s in origens.split(",") if s.strip()]
    if not parts:
        raise HTTPException(status_code=400, detail="Informe o operador.")

    nb = now_br()
    # "todos" = todo o periodo: todos os leads do operador, sem meta e sem comparacao
    todo = month == "todos"
    year, mon = _parse_month(month) if month and not todo else (nb.year, nb.month)
    if (year, mon) > (nb.year, nb.month):
        year, mon = nb.year, nb.month
    prev_year, prev_mon = (year, mon - 1) if mon > 1 else (year - 1, 12)
    encerrado = (year, mon) != (nb.year, nb.month)

    matched_users = db.query(User).filter(or_(User.first_name.in_(parts), User.username.in_(parts))).all()
    clause = agent_leads_clause(db, parts, [u.id for u in matched_users])
    # recorte por canal/campanha: a tela inteira (fluxo, funil, conversão, lista) acompanha
    nome_campanha = None
    if canal:
        from app.api.trafego_routes import PLATAFORMAS_ANALISE, _plataforma_filter, _ponto_organico
        if canal not in PLATAFORMAS_ANALISE:
            raise HTTPException(status_code=422, detail="Canal inválido.")
        clause = and_(clause, _plataforma_filter(canal))
        nome_campanha = _ponto_organico if canal == "organico" else normalize_conversion_point

    def _do_mes(y: int, m: int, cols):
        if todo:
            return db.query(*cols, literal(True).label("captado"), literal(True).label("vendido_mes")).filter(clause).all()
        # leads captados no mes + vendas (emissao) do mes, mesmo que captadas antes
        ini, fim = br_month_utc_range(y, m)
        captado = and_(EFFECTIVE_CAPTACAO >= ini, EFFECTIVE_CAPTACAO < fim)
        vendido = and_(VENDIDO_CLAUSE, DATA_VENDA_EFETIVA >= ini, DATA_VENDA_EFETIVA < fim)
        return db.query(*cols, captado.label("captado"), vendido.label("vendido_mes")) \
            .filter(clause, or_(captado, vendido)).all()

    def _da_campanha(rs):
        return [r for r in rs if nome_campanha(r.conversion_point) == campanha] if nome_campanha and campanha else rs

    resumo_cols = (Lead.status, Lead.perception, Lead.value_potential, Lead.receita_data_venda, Lead.lost_reason, Lead.conversion_point)
    anterior = _fluxo_resumo([] if todo else _da_campanha(_do_mes(prev_year, prev_mon, resumo_cols)))
    rows = _do_mes(year, mon, (
        Lead.id, Lead.name, Lead.email, Lead.phone, Lead.attendant, Lead.origin, Lead.conversion_point,
        Lead.status, Lead.perception, Lead.value_potential, Lead.operadoras_enviadas, Lead.modalidade,
        Lead.created_at, Lead.updated_at, Lead.retrabalhado_em, Lead.is_renutrucao, Lead.receita_data_venda,
        Lead.duplicado_de_id, Lead.campanha_canal, Lead.vidas, Lead.lost_reason, Lead.last_interaction_at,
    ))
    campanhas = sorted({nome_campanha(r.conversion_point) for r in rows} - {None, ""}) if nome_campanha else []
    rows = _da_campanha(rows)
    atual = _fluxo_resumo(rows)

    # "Pauta da reunião": mesmas regras do painel do lead (LeadPeekDrawer / GET /leads/{id}/peek)
    ids = [r.id for r in rows]
    com_retorno = {
        lid for (lid,) in db.query(LeadSchedule.lead_id)
        .filter(LeadSchedule.lead_id.in_(ids), LeadSchedule.is_active.is_(True)).distinct().all()
    } if ids else set()
    mudou_status = dict(
        db.query(LeadStatusHistory.lead_id, func.max(LeadStatusHistory.changed_at))
        .filter(LeadStatusHistory.lead_id.in_(ids)).group_by(LeadStatusHistory.lead_id).all()
    ) if ids else {}
    hoje_br = nb.date()

    def _dias(ts):  # dias de calendario (Brasilia) ate' hoje
        return (hoje_br - (ts - BR_OFFSET).date()).days if ts else None

    # meta do mes (a mesma do Financeiro / Vida do Agente). Em R$ (clt) o
    # progresso e' o valor dos Pagos; senao, a quantidade de captacoes.
    meta = None
    meta_row = None
    for p in parts:
        meta_row = db.query(SdrMeta).filter(func.lower(SdrMeta.nome) == p.lower()).first()
        if meta_row:
            break
    if meta_row and not todo and not canal:  # a meta é do operador inteiro, não de um canal
        tipo, meta_valor = meta_do_mes(db, meta_row, year, mon)
        def _prog(res):
            return res["fluxo"]["pago"]["valor"] if tipo == "clt" else float(res["captacoes"])
        progresso, progresso_ant = _prog(atual), _prog(anterior)
        du_mes = business_days_in_month(year, mon)
        du_ate_hoje = du_mes if encerrado else business_days_in_month(year, mon, nb.day)
        du_rest = max(0, du_mes - du_ate_hoje)
        faltam = max(0.0, meta_valor - progresso)
        if encerrado:
            projecao = progresso
        elif tipo == "clt":
            # meta em R$: projecao = realizado (pagos) + o que esta' em emissao (esteira)
            projecao = progresso + atual["fluxo"]["esteira"]["valor"]
        else:
            projecao = progresso / du_ate_hoje * du_mes if du_ate_hoje > 0 else 0.0
        meta = {
            "tipo": tipo, "meta_valor": meta_valor, "progresso": progresso, "progresso_anterior": progresso_ant,
            "projecao": round(projecao, 2) if tipo == "clt" else round(projecao), "faltam": faltam, "dias_uteis_restantes": du_rest,
            "ritmo_necessario": round(faltam / du_rest, 2 if tipo == "clt" else 1) if du_rest > 0 else 0.0,
        }

    _dup_ids = {r.duplicado_de_id for r in rows if r.duplicado_de_id}
    _dup_nomes = dict(db.query(Lead.id, Lead.name).filter(Lead.id.in_(_dup_ids)).all()) if _dup_ids else {}
    leads = [
        {
            "id": str(r.id), "name": r.name, "email": r.email, "phone": r.phone, "attendant": r.attendant,
            "origem": r.origin, "conversion_point": r.conversion_point, "status": r.status, "perception": r.perception,
            "value_potential": float(r.value_potential) if r.value_potential is not None else None,
            "operadoras_enviadas": r.operadoras_enviadas, "modalidade": r.modalidade,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            "retrabalhado_em": r.retrabalhado_em.isoformat() if r.retrabalhado_em else None,
            "is_renutrucao": bool(r.is_renutrucao), "vidas": r.vidas,
            "duplicado_de_id": str(r.duplicado_de_id) if r.duplicado_de_id else None,
            "duplicado_de_nome": _dup_nomes.get(r.duplicado_de_id),
            "campanha_canal": r.campanha_canal,
            "grupo": _grupo_mes(r),
            "lost_reason": r.lost_reason,
            "dias_sem_contato": _dias(r.last_interaction_at or r.updated_at or r.created_at),
            "dias_no_status": _dias(mudou_status.get(r.id)),
            "tem_retorno": r.id in com_retorno,
        }
        for r in rows
    ]

    return {
        "operador": parts[0],
        "mes": "todos" if todo else f"{year}-{mon:02d}",
        "mes_anterior": f"{prev_year}-{prev_mon:02d}",
        "encerrado": encerrado,
        "dia": nb.day if not encerrado else monthrange(year, mon)[1],
        "dias_mes": monthrange(year, mon)[1],
        "atual": atual,
        "anterior": anterior,
        "meta": meta,
        "leads": leads,
        "campanhas": campanhas,
    }


# ---- Atualização dos leads (o operador está agindo nos leads dele? em quanto tempo?) ----
# Ação = anotação (user_id), mudança de status (changed_by) ou agendamento (created_by)
# feitos pela própria pessoa; a sincronização do Followize não conta. Tempos só em
# horário comercial (seg-qui 9h-18h, sex 9h-17h, sem fim de semana e feriado nacional).
_DIA_UTIL_MIN = 9 * 60      # 1 "dia útil" nos rótulos = 9h de expediente
_MESMO_TOQUE = timedelta(minutes=15)  # ações coladas (status + nota + retorno) = 1 toque
_min_uteis = minutos_uteis


def _dias_uteis_desde(ts, hoje) -> int:
    """Dias úteis completos depois da data de ts (Brasília) até hoje."""
    d, n = (ts - BR_OFFSET).date() + timedelta(days=1), 0
    while d <= hoje:
        n += 1 if (d.weekday() < 5 and is_business_day(d)) else 0
        d += timedelta(days=1)
    return n


def _mediana(xs: list[int]):
    if not xs:
        return None
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


@router.get("/atualizacao-leads")
def atualizacao_leads(
    origens: str = Query(...),
    month: str = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Tempo até a 1ª ação, tempo entre ações, leads parados e retornos vencidos de um
    operador. Mesmo acesso do Fluxo de vendas."""
    if needs_own_origin_filter(current_user):
        proprio = current_user.first_name or current_user.username
        if current_user.role == "supervisor":
            permitido = set(_agentes_do_supervisor(db, current_user))
            permitido.add(proprio)
            if origens.split(",")[0].strip() not in permitido:
                origens = proprio
        else:
            origens = proprio
    parts = [s.strip() for s in origens.split(",") if s.strip()]
    if not parts:
        raise HTTPException(status_code=400, detail="Informe o operador.")

    nb = now_br()
    agora = datetime.now(timezone.utc).replace(tzinfo=None)
    year, mon = _parse_month(month) if month else (nb.year, nb.month)
    if (year, mon) > (nb.year, nb.month):
        year, mon = nb.year, nb.month
    prev_year, prev_mon = (year, mon - 1) if mon > 1 else (year - 1, 12)

    users = db.query(User).filter(or_(User.first_name.in_(parts), User.username.in_(parts))).all()
    uids = [u.id for u in users]
    nomes = list({p.lower() for p in parts} | {(n or "").lower() for u in users for n in (u.first_name, u.username) if n})

    rows = db.query(
        Lead.id, Lead.name, Lead.email, Lead.phone, Lead.attendant, Lead.origin, Lead.conversion_point,
        Lead.status, Lead.perception, Lead.value_potential, Lead.operadoras_enviadas, Lead.modalidade,
        Lead.created_at, Lead.updated_at, Lead.retrabalhado_em, Lead.is_renutrucao, Lead.receita_data_venda,
        Lead.duplicado_de_id, Lead.campanha_canal, Lead.vidas, Lead.renutricao_owner_id,
    ).filter(agent_leads_clause(db, parts, uids)).all()
    ids = [r.id for r in rows]

    acoes: dict = defaultdict(list)       # lead -> instantes das ações dela
    retornos: dict = defaultdict(list)    # lead -> (criado_em, marcado_para) dos agendamentos dela
    ativo: dict = {}                      # lead -> maior data de retorno ativo
    if ids:
        for lid, ts in db.query(LeadNote.lead_id, LeadNote.created_at).filter(
                LeadNote.lead_id.in_(ids), LeadNote.user_id.in_(uids or [uuid.uuid4()])):
            if ts:
                acoes[lid].append(ts)
        for lid, ts in db.query(LeadStatusHistory.lead_id, LeadStatusHistory.changed_at).filter(
                LeadStatusHistory.lead_id.in_(ids), func.lower(LeadStatusHistory.changed_by).in_(nomes)):
            if ts:
                acoes[lid].append(ts)
        for lid, criado, marcado in db.query(LeadSchedule.lead_id, LeadSchedule.created_at, LeadSchedule.scheduled_at).filter(
                LeadSchedule.lead_id.in_(ids), func.lower(LeadSchedule.created_by).in_(nomes)):
            if criado:
                acoes[lid].append(criado)
                retornos[lid].append((criado, marcado))
        ativo = dict(db.query(LeadSchedule.lead_id, func.max(LeadSchedule.scheduled_at)).filter(
            LeadSchedule.lead_id.in_(ids), LeadSchedule.is_active.is_(True)).group_by(LeadSchedule.lead_id).all())
    for v in acoes.values():
        v.sort()

    def _inicio(r):
        # relógio da 1ª ação: lead novo = chegada; lead do rodízio das Campanhas = distribuição.
        # Renutrição/lote atribuído: o relógio começa quando ela age, então não entra.
        if r.renutricao_owner_id is None:
            return r.created_at
        if r.campanha_canal and r.retrabalhado_em:
            return r.retrabalhado_em
        return None

    def _primeira(r):
        ini = _inicio(r)
        if not ini:
            return None, None
        prox = next((t for t in acoes.get(r.id, []) if t >= ini), None)
        return ini, prox

    def _toques(lid):
        out = []
        for t in acoes.get(lid, []):
            if out and t - out[-1][-1] <= _MESMO_TOQUE:
                out[-1].append(t)
            else:
                out.append([t])
        return out

    def _intervalos(lid, ini_m, fim_m):
        """Intervalos entre toques (o 2º toque cai no mês). Retorno combinado não é demora:
        o relógio só corre depois da data que ela marcou no toque anterior."""
        tq, out = _toques(lid), []
        for a, b in zip(tq, tq[1:]):
            t1 = b[0]
            if not (ini_m <= t1 < fim_m):
                continue
            t0 = a[-1]
            marcados = [m for c, m in retornos.get(lid, []) if m and a[0] <= c <= a[-1] + timedelta(seconds=1)]
            if marcados:
                t0 = max(t0, max(marcados))
            if t1 > t0:
                out.append(_min_uteis(t0, t1))
        return out

    def _kpis(y, m):
        ini_m, fim_m = br_month_utc_range(y, m)
        prim, pend, gaps = [], 0, []
        for r in rows:
            ini, prox = _primeira(r)
            if ini and ini_m <= ini < fim_m:
                if prox:
                    prim.append(_min_uteis(ini, prox))
                else:
                    pend += 1
            gaps += _intervalos(r.id, ini_m, fim_m)
        return {
            "primeira_media": round(sum(prim) / len(prim)) if prim else None,
            "primeira_mediana": _mediana(prim), "primeira_qtd": len(prim), "primeira_pendentes": pend,
            "primeira_lista": prim,
            "entre_media": round(sum(gaps) / len(gaps)) if gaps else None, "entre_qtd": len(gaps),
        }

    atual, anterior = _kpis(year, mon), _kpis(prev_year, prev_mon)
    faixas = [30, 120, 240, _DIA_UTIL_MIN, 2 * _DIA_UTIL_MIN]
    distribuicao = [0] * (len(faixas) + 1)
    for v in atual.pop("primeira_lista"):
        distribuicao[next((i for i, f in enumerate(faixas) if v <= f), len(faixas))] += 1
    anterior.pop("primeira_lista")

    # semana a semana (8 semanas, segunda a domingo, até a semana atual)
    seg = nb.date() - timedelta(days=nb.weekday())
    semanas = []
    for k in range(7, -1, -1):
        d0 = seg - timedelta(weeks=k)
        w0 = datetime(d0.year, d0.month, d0.day) + BR_OFFSET
        w1 = w0 + timedelta(weeks=1)
        vs = []
        for r in rows:
            ini, prox = _primeira(r)
            if ini and prox and w0 <= ini < w1:
                vs.append(_min_uteis(ini, prox))
        semanas.append({"inicio": d0.isoformat(), "media": round(sum(vs) / len(vs)) if vs else None, "qtd": len(vs)})

    # foto de agora: carteira em aberto
    hoje = nb.date()
    ini_m, fim_m = br_month_utc_range(year, mon)
    _dup_ids = {r.duplicado_de_id for r in rows if r.duplicado_de_id}
    _dup_nomes = dict(db.query(Lead.id, Lead.name).filter(Lead.id.in_(_dup_ids)).all()) if _dup_ids else {}
    leads, parados, vencidos = [], {"total": 0, "sem_acao": 0, "mais_5": 0, "ate_5": 0}, 0
    em_aberto = 0
    for r in rows:
        ac = acoes.get(r.id, [])
        ultima = ac[-1] if ac else None
        aberto = _fluxo_grupo(r.status, r.receita_data_venda) == "aberto"
        retorno = ativo.get(r.id)
        vencido = bool(aberto and retorno and retorno <= agora and not (ultima and ultima > retorno))
        parado = bool(aberto and not vencido and not (retorno and retorno > agora))
        dias_parado = _dias_uteis_desde(ultima, hoje) if (parado and ultima) else None
        if aberto:
            em_aberto += 1
        if vencido:
            vencidos += 1
        if parado:
            parados["total"] += 1
            key = "sem_acao" if not ultima else ("mais_5" if dias_parado > 5 else "ate_5")
            parados[key] += 1
        ini, prox = _primeira(r)
        primeira = ini is not None and ini_m <= ini < fim_m
        gaps = _intervalos(r.id, ini_m, fim_m)
        if not (primeira or gaps or parado or vencido):
            continue
        leads.append({
            "id": str(r.id), "name": r.name, "email": r.email, "phone": r.phone, "attendant": r.attendant,
            "origem": r.origin, "conversion_point": r.conversion_point, "status": r.status, "perception": r.perception,
            "value_potential": float(r.value_potential) if r.value_potential is not None else None,
            "operadoras_enviadas": r.operadoras_enviadas, "modalidade": r.modalidade,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            "retrabalhado_em": r.retrabalhado_em.isoformat() if r.retrabalhado_em else None,
            "is_renutrucao": bool(r.is_renutrucao), "vidas": r.vidas,
            "duplicado_de_id": str(r.duplicado_de_id) if r.duplicado_de_id else None,
            "duplicado_de_nome": _dup_nomes.get(r.duplicado_de_id),
            "campanha_canal": r.campanha_canal,
            "ultima_acao": ultima.isoformat() if ultima else None,
            # tempo até a 1ª ação (minutos úteis); sem ação ainda = quanto já esperou
            "primeira": primeira,
            "primeira_min": _min_uteis(ini, prox or agora) if primeira else None,
            "primeira_pendente": primeira and prox is None,
            "entre_min": round(sum(gaps) / len(gaps)) if gaps else None,
            "parado": parado, "parado_dias": dias_parado,
            "vencido": vencido, "retorno_em": retorno.isoformat() if vencido else None,
            "vencido_min": _min_uteis(retorno, agora) if vencido else None,
        })

    return {
        "operador": parts[0],
        "mes": f"{year}-{mon:02d}",
        "mes_anterior": f"{prev_year}-{prev_mon:02d}",
        "atual": atual,
        "anterior": anterior,
        "distribuicao": distribuicao,
        "semanas": semanas,
        "em_aberto": em_aberto,
        "parados": parados,
        "vencidos": vencidos,
        "leads": leads,
    }


# ---- Analitico (aba do Fluxo de vendas; so' perfis financeiros) --------------
# Devolve os CONTRATOS do escopo (lead com "Data da venda" ou com parcela) com as parcelas e a
# marcacao de estorno, mais a serie mensal pra Velocidade de vendas. Os cortes
# por mes (receita gerada = data da venda; recebida/a receber = data da parcela)
# sao feitos na tela -- trocar o mes nao recarrega.
# origens="*" = toda a equipe (todos os leads com venda).

def _data_pura(ts):
    # receita_data_venda / previsao_recebimento sao datas puras (sem fuso)
    return ts.date().isoformat() if ts else None


@router.get("/fluxo-vendas/analitico")
def fluxo_vendas_analitico(
    origens: str = Query(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Sem permissão")
    equipe = origens.strip() == "*"
    if equipe:
        clause = Lead.id.isnot(None)
        operador = "Toda a equipe"
    else:
        parts = [s.strip() for s in origens.split(",") if s.strip()]
        if not parts:
            raise HTTPException(status_code=400, detail="Informe o operador.")
        matched_users = db.query(User).filter(or_(User.first_name.in_(parts), User.username.in_(parts))).all()
        clause = agent_leads_clause(db, parts, [u.id for u in matched_users])
        operador = parts[0]

    vendidos = db.query(
        Lead.id, Lead.name, Lead.attendant, Lead.receita_data_venda, Lead.receita_operadora,
        Lead.receita_promotora, Lead.receita_modalidade, Lead.modalidade,
        Lead.status, Lead.perception, Lead.phone, Lead.email, Lead.origin, Lead.value_potential, Lead.vidas,
    ).filter(clause, or_(
        Lead.receita_data_venda.isnot(None),
        # parcela lançada sem "Data da venda" também é caixa (bate com a aba Financeiro)
        Lead.id.in_(db.query(LeadParcela.lead_id).distinct()),
    )).all()
    ids = [r.id for r in vendidos]

    parcelas: dict = defaultdict(list)
    estornos: dict = {}
    if ids:
        for p in db.query(LeadParcela).filter(LeadParcela.lead_id.in_(ids)).order_by(LeadParcela.numero).all():
            parcelas[p.lead_id].append(p)
        estornos = {e.lead_id: e for e in db.query(LeadEstorno).filter(LeadEstorno.lead_id.in_(ids)).all()}

    contratos = []
    for r in vendidos:
        e = estornos.get(r.id)
        contratos.append({
            "id": str(r.id), "nome": r.name, "atendente": r.attendant,
            "venda": _data_pura(r.receita_data_venda),
            "operadora": r.receita_operadora, "promotora": r.receita_promotora,
            "modalidade": r.receita_modalidade or r.modalidade,
            # campos do painel lateral do lead (LeadPeekDrawer)
            "status": r.status, "perception": r.perception, "phone": r.phone, "email": r.email,
            "origem": r.origin, "vidas": r.vidas,
            "value_potential": float(r.value_potential) if r.value_potential is not None else None,
            # data = previsao de recebimento; sem previsao a parcela nao cai em mes nenhum (igual a aba Financeiro)
            "parcelas": [
                {"numero": p.numero, "valor": float(p.valor or 0), "recebida": p.status == "recebido",
                 "data": _data_pura(p.previsao_recebimento), "descricao": p.descricao}
                for p in parcelas.get(r.id, [])
            ],
            "estorno": {
                "valor": float(e.valor), "observacao": e.observacao, "por": e.marcado_por_nome,
                "em": e.marcado_em.isoformat() if e.marcado_em else None,
            } if e else None,
        })

    # Velocidade de vendas (ultimos 24 meses):
    # leads = recebidos e perdidos = cancelados em qualquer etapa, no mes de captacao;
    # vendas = pagos + em emissao, no mes da data da venda (DATA_VENDA_EFETIVA);
    # ticket = valor da negociacao das vendas; ciclo = captacao -> data da venda (so' com data real)
    nb = now_br()
    ini, _ = br_month_utc_range(nb.year - 2, nb.month)
    serie: dict = defaultdict(lambda: {"leads": 0, "vendas": 0, "perdidos": 0, "soma_ticket": 0.0, "ciclo_soma": 0, "ciclo_n": 0})
    for cap, status, dv, ult_em, vp in db.query(
            EFFECTIVE_CAPTACAO, Lead.status, Lead.receita_data_venda, ULTIMA_EMISSAO, Lead.value_potential) \
            .filter(clause, or_(EFFECTIVE_CAPTACAO >= ini, DATA_VENDA_EFETIVA >= ini)).all():
        if cap is None:
            continue
        dia = (cap - BR_OFFSET).date()
        if cap >= ini:
            serie[f"{dia.year}-{dia.month:02d}"]["leads"] += 1
        g = _fluxo_grupo(status, dv)
        if g in ("pago", "esteira"):
            dia_venda = (ult_em - BR_OFFSET).date() if ult_em else (dv.date() if dv else None)
            ref = dia_venda or dia
            if ref < ini.date():
                continue
            s = serie[f"{ref.year}-{ref.month:02d}"]
            s["vendas"] += 1
            s["soma_ticket"] += float(vp or 0)
            if dia_venda is not None and (dia_venda - dia).days >= 0:
                s["ciclo_soma"] += (dia_venda - dia).days
                s["ciclo_n"] += 1
        elif g == "cancelado" and cap >= ini:
            serie[f"{dia.year}-{dia.month:02d}"]["perdidos"] += 1

    return {
        "operador": operador,
        "hoje": nb.date().isoformat(),
        "contratos": contratos,
        "velocidade": [{"mes": k, **v} for k, v in sorted(serie.items())],
    }


class EstornoIn(BaseModel):
    lead_id: str
    valor: float
    observacao: str | None = None


@router.post("/fluxo-vendas/estornos")
def marcar_estorno(body: EstornoIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Marca (ou atualiza) o possivel estorno de um contrato. So' perfis financeiros."""
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Sem permissão")
    try:
        lid = uuid.UUID(body.lead_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Lead inválido")
    if body.valor <= 0:
        raise HTTPException(status_code=400, detail="Informe o valor em risco.")
    if not db.query(Lead.id).filter(Lead.id == lid).first():
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    nome = " ".join(x for x in (current_user.first_name, current_user.last_name) if x) or current_user.username
    e = db.query(LeadEstorno).filter(LeadEstorno.lead_id == lid).first() or LeadEstorno(lead_id=lid)
    e.valor = body.valor
    e.observacao = (body.observacao or "").strip() or None
    e.marcado_por_id = current_user.id
    e.marcado_por_nome = nome
    e.marcado_em = datetime.utcnow()
    db.add(e)
    db.commit()
    return {"ok": True}


@router.delete("/fluxo-vendas/estornos/{lead_id}")
def desmarcar_estorno(lead_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Sem permissão")
    try:
        lid = uuid.UUID(lead_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Lead inválido")
    db.query(LeadEstorno).filter(LeadEstorno.lead_id == lid).delete()
    db.commit()
    return {"ok": True}
