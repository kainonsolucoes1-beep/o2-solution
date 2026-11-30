import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy import func, cast, Date, or_
from sqlalchemy.orm import Session

from app.api.auth_routes import get_current_user
from app.database import get_db
from app.br_calendar import business_days_in_month
from app.lead_utils import extract_base, is_google, is_organico, normalize_conversion_point
from app.models.lead import Lead, LeadSchedule, LeadStatusHistory
from app.models.user import User
from app.tz_utils import BR_OFFSET, br_date_to_utc_range, today_utc_range
from app.schemas.dashboard import (
    TodayMetrics,
    TopOperatorsResponse,
    OperatorLeadsToday,
    Last7DaysResponse,
    DayLeads,
    OperatorsRankingResponse,
    OperatorRanking,
    DailyCaptureResponse,
    OperatorCapture,
)

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


def _drilldown_base_label(conversion_point, notes) -> str:
    """Rotulo de um lead dentro do grupo SDR do 'De onde vieram': prioriza a
    base extraida da nota (formato do Followize, ex: 'Salyd') -- e' o dado mais
    especifico quando existe. Followize esta' desativado, entao lead novo nunca
    tem esse formato -- cai pro Ponto de Conversao, que ainda carrega
    informacao real (ex: 'Campanha WhatsApp', 'Importação'). So' na falta dos
    dois o rotulo vira generico."""
    base = extract_base(notes)
    if base:
        return base
    cp = (conversion_point or "").strip()
    if cp:
        return normalize_conversion_point(cp)
    return "Sem origem detalhada"

META_DAILY = int(os.getenv("META_DAILY", 10))
META_MONTHLY = int(os.getenv("META_MONTHLY", 200))
QUALIFIED_STATUSES = ("qualificado", "qualified", "convertido")

_PENDENTE    = ("pending", "novo", "new")
_QUALIFICADO = ("scheduled", "qualificado", "qualified")
_PROPOSTA    = ("proposal_sent", "proposta")
_FECHADO     = ("waiting_billing", "sale_performed", "fechado", "closed", "won", "convertido")
_PERDIDO     = ("sale_not_performed",)


def _s_in(statuses):
    return or_(*[func.lower(Lead.status) == s.lower() for s in statuses])


# Quem trabalha só renutrição (ex: Pamela) nunca captura um lead com o
# proprio nome como origem -- sem isso, essas pessoas nao aparecem em
# nenhum ranking "por operador". Um lead com renutricao_owner_id conta
# pra quem esta' retrabalhando ele, nao pra origem antiga.
def _owner_names(db, owner_ids):
    if not owner_ids:
        return {}
    return {u.id: (u.first_name or u.username) for u in db.query(User).filter(User.id.in_(owner_ids)).all()}


# SDRs antigas que ainda aparecem como origem — o front funde em "o2 Solution".
_LEGACY_SDR = {"clara", "maria eduarda", "kauany", "gabrieli"}


def _person_name_set(db):
    return _LEGACY_SDR | {
        n.strip().lower()
        for (fn, un) in db.query(User.first_name, User.username).all()
        for n in (fn, un) if n and n.strip()
    }


_CAMPANHA_ATIVA_STATUSES = {"fila", "disparado_sem_resposta"}
# lead "intocado": nao avancou nada desde que foi atribuido/capturado
_STATUS_NAO_TRABALHADO = {"novo", "new", "pending", "sale_not_performed"}


def _canal_label(origin) -> str:
    """Nome do canal orgânico pra exibir: variações de "orgânico" (e origem
    vazia) viram "Orgânico"; o resto mantém a Origem da ficha (google -> Google)."""
    o = (origin or "").strip()
    if not o or "org" in o.lower():
        return "Orgânico"
    # só padroniza grafia toda minúscula (google -> Google); nome já escrito
    # com maiúsculas fica como veio ("Site - Porto Saúde Linha Bairro")
    return o[0].upper() + o[1:] if o == o.lower() else o


def _operador_do_lead(origin, owner_id, owner_names, person_names, conversion_point=None, campanha_status=None, retrabalhado_em=None, status=None, attendant=None):
    """Quem está com a posse do lead pro ranking do Dashboard, nesta ordem:
    dono de renutrição > SDR que prospectou (origem = pessoa) > atendente
    atribuído (rodízio de Meta Ads/site) > "Google" / "Orgânico" / "Outros canais".
    Atribuir um lead de renutrição não é trabalhá-lo -- só conta pro dono
    quando ele de fato reativou (`retrabalhado_em` preenchido) OU já avançou
    o status, senão um lote só atribuído e nunca tocado infla a captação da
    pessoa. Já o atendente do rodízio conta na hora, sem essa trava: a
    atribuição por rodízio ACONTECE na captação (Meta Ads/Gravity Forms),
    diferente da renutrição (redistribuição de leads antigos) -- e é o
    atendente quem de fato vai tratar o lead a partir daí."""
    if owner_id and owner_id in owner_names and campanha_status not in _CAMPANHA_ATIVA_STATUSES:
        trabalhado = retrabalhado_em is not None or (status or "").lower() not in _STATUS_NAO_TRABALHADO
        if trabalhado:
            return owner_names[owner_id]
    o = (origin or "").strip()
    if o and o.lower() in person_names:
        return o
    a = (attendant or "").strip()
    if a and a.lower() != "sem atendente":
        return a
    if is_google(origin):
        return "Google"
    if is_organico(origin, conversion_point):
        return "Orgânico"
    return "Outros canais"


# "Captacao efetiva": quando um lead cancelado/parado e' retrabalhado
# (Lead.retrabalhado_em preenchido), ele passa a contar na data do retrabalho
# pros relatorios de periodo — sem apagar Lead.created_at (historico real).
EFFECTIVE_CAPTACAO = func.coalesce(Lead.retrabalhado_em, Lead.created_at)


def _today_range() -> tuple[datetime, datetime]:
    """Retorna (today_start, today_end) em UTC para filtros de intervalo."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = today_start + timedelta(days=1)
    return today_start, today_end


@router.get("/today-metrics", response_model=TodayMetrics)
def today_metrics(db: Session = Depends(get_db)):
    today_start, today_end = _today_range()
    month_start = today_start.replace(day=1)

    leads_today = (
        db.query(func.count(Lead.id))
        .filter(Lead.created_at >= today_start)
        .filter(Lead.created_at < today_end)
        .scalar() or 0
    )

    leads_monthly = (
        db.query(func.count(Lead.id))
        .filter(Lead.created_at >= month_start)
        .scalar() or 0
    )

    value_pipeline = (
        db.query(func.coalesce(func.sum(Lead.value_potential), 0))
        .filter(Lead.created_at >= month_start)
        .scalar() or 0.0
    )

    average_ticket = (
        db.query(func.coalesce(func.avg(Lead.value_potential), 0))
        .filter(Lead.created_at >= month_start)
        .filter(Lead.value_potential.isnot(None))
        .scalar() or 0.0
    )

    qualified_leads = (
        db.query(func.count(Lead.id))
        .filter(Lead.created_at >= today_start)
        .filter(Lead.created_at < today_end)
        .filter(Lead.status.in_(QUALIFIED_STATUSES))
        .scalar() or 0
    )

    conversion_rate = round((qualified_leads / leads_today * 100), 1) if leads_today else 0.0

    return TodayMetrics(
        leads_today=leads_today,
        meta_daily=META_DAILY,
        meta_monthly=META_MONTHLY,
        leads_monthly=leads_monthly,
        value_pipeline=float(value_pipeline),
        average_ticket=float(average_ticket),
        qualified_leads=qualified_leads,
        conversion_rate=conversion_rate,
    )


@router.get("/top-operators", response_model=TopOperatorsResponse)
def top_operators(db: Session = Depends(get_db)):
    today_start, today_end = _today_range()

    rows = (
        db.query(
            func.coalesce(Lead.origin, "Sem origem").label("name"),
            func.count(Lead.id).label("leads_today"),
        )
        .filter(Lead.created_at >= today_start)
        .filter(Lead.created_at < today_end)
        .group_by(Lead.origin)
        .order_by(func.count(Lead.id).desc())
        .limit(3)
        .all()
    )

    return TopOperatorsResponse(
        operators=[OperatorLeadsToday(name=r.name, leads_today=r.leads_today) for r in rows]
    )


@router.get("/last-7-days", response_model=Last7DaysResponse)
def last_7_days(db: Session = Depends(get_db)):
    today_start, _ = _today_range()
    week_start = today_start - timedelta(days=6)

    rows = (
        db.query(
            cast(Lead.created_at, Date).label("day"),
            func.count(Lead.id).label("leads"),
        )
        .filter(Lead.created_at >= week_start)
        .group_by(cast(Lead.created_at, Date))
        .order_by(cast(Lead.created_at, Date))
        .all()
    )

    counts = {str(r.day): r.leads for r in rows}
    days: List[DayLeads] = []
    for i in range(7):
        d = str((week_start + timedelta(days=i)).date())
        days.append(DayLeads(date=d, leads=counts.get(d, 0)))

    return Last7DaysResponse(days=days)


@router.get("/daily-capture", response_model=DailyCaptureResponse)
def daily_capture(db: Session = Depends(get_db)):
    today_start, today_end = _today_range()

    rows = (
        db.query(
            func.coalesce(Lead.origin, "Sem origem").label("name"),
            func.count(Lead.id).label("leads_today"),
        )
        .filter(Lead.created_at >= today_start)
        .filter(Lead.created_at < today_end)
        .group_by(Lead.origin)
        .order_by(func.count(Lead.id).desc())
        .all()
    )

    return DailyCaptureResponse(
        operators=[OperatorCapture(name=r.name, leads_today=r.leads_today) for r in rows]
    )


@router.get("/operators-ranking", response_model=OperatorsRankingResponse)
def operators_ranking(db: Session = Depends(get_db)):
    rows = (
        db.query(
            func.coalesce(Lead.origin, "Sem origem").label("name"),
            func.count(Lead.id).label("leads"),
            func.count(Lead.id)
            .filter(Lead.status.in_(QUALIFIED_STATUSES))
            .label("qualified"),
        )
        .group_by(Lead.origin)
        .order_by(func.count(Lead.id).desc())
        .limit(5)
        .all()
    )

    return OperatorsRankingResponse(
        ranking=[
            OperatorRanking(name=r.name, leads=r.leads, qualified=r.qualified)
            for r in rows
        ]
    )


@router.get("/kpis-overview")
def dashboard_kpis_overview(db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prev_month_end = month_start
    prev_month_start = (month_start - timedelta(days=1)).replace(day=1)

    def _count(statuses, start, end):
        return db.query(func.count(Lead.id)).filter(
            _s_in(statuses), Lead.created_at >= start, Lead.created_at < end
        ).scalar() or 0

    def _count_neg(start, end):
        return db.query(func.count(Lead.id)).filter(
            Lead.perception.in_(["Quente", "Morno"]),
            ~_s_in(_FECHADO), ~_s_in(_PERDIDO),
            Lead.created_at >= start, Lead.created_at < end,
        ).scalar() or 0

    def _pct(curr, prev):
        if prev == 0:
            return 100 if curr > 0 else 0
        return round((curr - prev) / prev * 100)

    end = now + timedelta(days=1)
    result = {}
    for name, statuses in [
        ("pendente", _PENDENTE), ("qualificado", _QUALIFICADO),
        ("proposta", _PROPOSTA), ("fechado", _FECHADO), ("perdido", _PERDIDO),
    ]:
        curr = _count(statuses, month_start, end)
        prev = _count(statuses, prev_month_start, prev_month_end)
        result[name] = {"count": curr, "vs_previous_month": _pct(curr, prev)}

    curr_neg = _count_neg(month_start, end)
    prev_neg = _count_neg(prev_month_start, prev_month_end)
    result["negociacao"] = {"count": curr_neg, "vs_previous_month": _pct(curr_neg, prev_neg)}
    return result


@router.get("/funnel-distribution")
def dashboard_funnel_distribution(db: Session = Depends(get_db)):
    def _n(statuses):
        return db.query(func.count(Lead.id)).filter(_s_in(statuses)).scalar() or 0

    pendente    = _n(_PENDENTE)
    qualificado = _n(_QUALIFICADO)
    proposta    = _n(_PROPOSTA)
    negociacao  = db.query(func.count(Lead.id)).filter(
        Lead.perception.in_(["Quente", "Morno"]), ~_s_in(_FECHADO), ~_s_in(_PERDIDO)
    ).scalar() or 0
    fechado = _n(_FECHADO)
    perdido = _n(_PERDIDO)
    total   = pendente + qualificado + proposta + negociacao + fechado + perdido

    def pct(n):
        return round(n / total * 100, 1) if total else 0.0

    return {"stages": [
        {"stage": "Pendente",    "count": pendente,    "percentage": pct(pendente),    "color": "#3B82F6"},
        {"stage": "Qualificado", "count": qualificado, "percentage": pct(qualificado), "color": "#10B981"},
        {"stage": "Proposta",    "count": proposta,    "percentage": pct(proposta),    "color": "#F59E0B"},
        {"stage": "Negociação",  "count": negociacao,  "percentage": pct(negociacao),  "color": "#8B5CF6"},
        {"stage": "Fechado",     "count": fechado,     "percentage": pct(fechado),     "color": "#059669"},
        {"stage": "Perdido",     "count": perdido,     "percentage": pct(perdido),     "color": "#EF4444"},
    ]}


@router.get("/funnel-conversions")
def dashboard_funnel_conversions(db: Session = Depends(get_db)):
    def _n(statuses):
        return db.query(func.count(Lead.id)).filter(_s_in(statuses)).scalar() or 0

    pendente    = _n(_PENDENTE)
    qualificado = _n(_QUALIFICADO)
    proposta    = _n(_PROPOSTA)
    negociacao  = db.query(func.count(Lead.id)).filter(
        Lead.perception.in_(["Quente", "Morno"]), ~_s_in(_FECHADO), ~_s_in(_PERDIDO)
    ).scalar() or 0
    fechado = _n(_FECHADO)

    total         = pendente + qualificado + proposta + negociacao + fechado + _n(_PERDIDO)
    qual_or_later = qualificado + proposta + negociacao + fechado
    prop_or_later = proposta + negociacao + fechado
    neg_or_later  = negociacao + fechado

    def rate(a, b):
        return round(a / b * 100, 1) if b else 0.0

    return {"conversions": [
        {"from": "Pendente",    "to": "Qualificado", "rate": rate(qual_or_later, total)},
        {"from": "Qualificado", "to": "Proposta",    "rate": rate(prop_or_later, qual_or_later)},
        {"from": "Proposta",    "to": "Negociação",  "rate": rate(neg_or_later, prop_or_later)},
        {"from": "Negociação",  "to": "Fechado",     "rate": rate(fechado, neg_or_later)},
    ]}


@router.get("/health-metrics")
def dashboard_health_metrics(db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    vencidos = db.query(func.count(Lead.id)).filter(
        Lead.updated_at <= now - timedelta(days=7)
    ).scalar() or 0

    uncontacted = db.query(func.count(Lead.id)).filter(
        _s_in(_PENDENTE), Lead.updated_at <= now - timedelta(hours=24)
    ).scalar() or 0

    rows = db.query(Lead.created_at, Lead.updated_at).filter(
        Lead.updated_at.isnot(None), Lead.created_at.isnot(None)
    ).all()
    times = [
        (r.updated_at - r.created_at).total_seconds() / 86400
        for r in rows if r.updated_at and r.created_at and r.updated_at > r.created_at
    ]
    avg_time = round(sum(times) / len(times), 1) if times else 0.0

    leads_monthly = db.query(func.count(Lead.id)).filter(
        Lead.created_at >= month_start
    ).scalar() or 0

    return {
        "vencidos": vencidos,
        "uncontacted": uncontacted,
        "avg_time_in_funnel": avg_time,
        "leads_monthly": leads_monthly,
        "meta_monthly": META_MONTHLY,
    }


META_LEADS = 200


@router.get("/performance")
def dashboard_performance(
    date: str = None,
    date_to: str = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # `date` sozinho = um dia; `date` + `date_to` = intervalo (o front garante
    # mesmo mês). A faixa do mês (meta, projeção, ranking, evolução) sempre se
    # apoia na data final do intervalo.
    if date and date_to:
        today_start, _ = br_date_to_utc_range(date)
        _, today_end = br_date_to_utc_range(date_to)
        if today_end <= today_start:
            today_start, today_end = br_date_to_utc_range(date_to)
        month_ref, _ = br_date_to_utc_range(date_to)
    elif date:
        today_start, today_end = br_date_to_utc_range(date)
        month_ref = today_start
    else:
        today_start, today_end = today_utc_range()
        month_ref = today_start

    yesterday_start = today_start - timedelta(days=1)
    month_start = month_ref.replace(day=1)
    prev_month_end = month_start
    prev_month_start = (month_start - timedelta(days=1)).replace(day=1)
    day_of_month = month_ref.day
    now = month_ref  # base do mês (ano/mês/dia) para ranking, evolução e projeção

    def _pct(curr, prev):
        if prev == 0:
            return 100 if curr > 0 else 0
        return round((curr - prev) / prev * 100)

    def _sum(filters):
        return float(
            db.query(func.coalesce(func.sum(Lead.value_potential), 0))
            .filter(Lead.value_potential.isnot(None), *filters)
            .scalar() or 0.0
        )

    def _avg(filters):
        return float(
            db.query(func.coalesce(func.avg(Lead.value_potential), 0))
            .filter(Lead.value_potential.isnot(None), Lead.value_potential > 0, *filters)
            .scalar() or 0.0
        )

    def _cnt(filters):
        return db.query(func.count(Lead.id)).filter(*filters).scalar() or 0

    # Captação (data efetiva: retrabalhado_em quando o lead foi reativado, senao created_at)
    captacao_hoje = _cnt([EFFECTIVE_CAPTACAO >= today_start, EFFECTIVE_CAPTACAO < today_end])
    captacao_ontem = _cnt([EFFECTIVE_CAPTACAO >= yesterday_start, EFFECTIVE_CAPTACAO < today_start])
    captacao_mes = _cnt([EFFECTIVE_CAPTACAO >= month_start, EFFECTIVE_CAPTACAO < today_end])
    captacao_mes_ant = _cnt([EFFECTIVE_CAPTACAO >= prev_month_start, EFFECTIVE_CAPTACAO < prev_month_end])

    # Valor em Carteira — mês atual até a data de referência, excluindo perdidos
    not_perdido = ~_s_in(_PERDIDO)
    valor_carteira = _sum([not_perdido, EFFECTIVE_CAPTACAO >= month_start, EFFECTIVE_CAPTACAO < today_end])
    valor_carteira_mes_ant = _sum([not_perdido, EFFECTIVE_CAPTACAO >= prev_month_start, EFFECTIVE_CAPTACAO < prev_month_end])

    # Ticket médio — mês atual até a data de referência, excluindo perdidos
    ticket_medio = _avg([not_perdido, EFFECTIVE_CAPTACAO >= month_start, EFFECTIVE_CAPTACAO < today_end])
    ticket_medio_ant = _avg([not_perdido, EFFECTIVE_CAPTACAO >= prev_month_start, EFFECTIVE_CAPTACAO < prev_month_end])

    # Meta de leads — captação do mês vs meta de 200
    meta_pct = round(min(captacao_mes / META_LEADS * 100, 100), 1)

    # Projeção: ritmo por dia útil × dias úteis do mês (fim de semana e
    # feriado nacional não contam — a meta é um alvo de esforço do time).
    dias_uteis_decorridos = business_days_in_month(month_ref.year, month_ref.month, day_of_month)
    dias_uteis_mes = business_days_in_month(month_ref.year, month_ref.month)
    daily_rate = captacao_mes / dias_uteis_decorridos if dias_uteis_decorridos > 0 else 0
    projecao_mes = round(daily_rate * dias_uteis_mes)

    # Ranking de captação — mês atual até a data de referência. O lead conta
    # pra quem está com a posse dele, nesta ordem: dono de renutrição >
    # quem prospectou (SDR na origem) > atendente do rodízio > "Orgânico" /
    # "Outros canais". Clicar num operador mostra a origem real dele (mesma
    # ideia do card "De onde vieram", recortada por quem tem a posse).
    ranking_leads = (
        db.query(
            Lead.origin, Lead.renutricao_owner_id, Lead.conversion_point, Lead.campanha_status,
            Lead.retrabalhado_em, Lead.status, Lead.attendant, Lead.notes,
        )
        .filter(EFFECTIVE_CAPTACAO >= month_start, EFFECTIVE_CAPTACAO < today_end)
        .all()
    )
    _owner_names_month = _owner_names(db, {r.renutricao_owner_id for r in ranking_leads if r.renutricao_owner_id})
    _persons = _person_name_set(db)
    ranking_counts: dict = defaultdict(int)
    ranking_bases_por_operador: dict = defaultdict(lambda: defaultdict(int))
    ranking_conv_por_operador: dict = defaultdict(lambda: defaultdict(int))
    for origin, owner_id, conversion_point, campanha_status, retrabalhado_em, status, attendant, notes in ranking_leads:
        name = _operador_do_lead(origin, owner_id, _owner_names_month, _persons, conversion_point, campanha_status, retrabalhado_em, status, attendant)
        ranking_counts[name] += 1
        if is_organico(origin, conversion_point):
            cp = normalize_conversion_point(conversion_point)
            ranking_conv_por_operador[name][cp] += 1
        else:
            ranking_bases_por_operador[name][_drilldown_base_label(conversion_point, notes)] += 1
    total_ranking = sum(ranking_counts.values())
    max_count = max(ranking_counts.values()) if ranking_counts else 1
    ranking = [
        {
            "name": name,
            "count": count,
            "pct": round(count / total_ranking * 100, 1) if total_ranking else 0.0,
            "bar_pct": round(count / max_count * 100, 1) if max_count else 0.0,
        }
        for name, count in sorted(ranking_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]
    ranking_origem_por_operador = {
        name: {
            "bases": [{"label": k, "count": v} for k, v in sorted(ranking_bases_por_operador[name].items(), key=lambda kv: kv[1], reverse=True)],
            "conversion_points": [{"label": k, "count": v} for k, v in sorted(ranking_conv_por_operador[name].items(), key=lambda kv: kv[1], reverse=True)],
        }
        for name in ranking_counts
    }

    # Evolução diária — leads por dia no mês até a data de referência
    daily_rows = (
        db.query(cast(EFFECTIVE_CAPTACAO - BR_OFFSET, Date).label("day"), func.count(Lead.id).label("count"))
        .filter(EFFECTIVE_CAPTACAO >= month_start, EFFECTIVE_CAPTACAO < today_end)
        .group_by(cast(EFFECTIVE_CAPTACAO - BR_OFFSET, Date))
        .order_by(cast(EFFECTIVE_CAPTACAO - BR_OFFSET, Date))
        .all()
    )
    daily_map = {str(r.day): r.count for r in daily_rows}
    evolucao_diaria = [
        {"day": d, "date": f"{now.year}-{now.month:02d}-{d:02d}", "count": daily_map.get(f"{now.year}-{now.month:02d}-{d:02d}", 0)}
        for d in range(1, day_of_month + 1)
    ]

    # Captação do dia por operador (mesma regra de posse do ranking do mês)
    hoje_leads = (
        db.query(
            Lead.origin, Lead.renutricao_owner_id, Lead.status, Lead.value_potential, Lead.conversion_point,
            Lead.campanha_status, Lead.retrabalhado_em, Lead.notes, Lead.attendant,
        )
        .filter(EFFECTIVE_CAPTACAO >= today_start, EFFECTIVE_CAPTACAO < today_end)
        .all()
    )
    _owner_names_hoje = _owner_names(db, {r.renutricao_owner_id for r in hoje_leads if r.renutricao_owner_id})
    _proposta_set = {s.lower() for s in _PROPOSTA}
    hoje_counts: dict = defaultdict(int)
    hoje_proposta_valor: dict = defaultdict(float)
    cotacao_periodo_qtd = 0
    # "de onde vieram" por operador -- mesma ideia do card "De onde vieram" do
    # dia, mas recortado por quem está com a posse do lead, pra abrir junto do
    # número de captação no Ranking (clicar num operador mostra a origem dele).
    hoje_bases_por_operador: dict = defaultdict(lambda: defaultdict(int))
    hoje_conv_por_operador: dict = defaultdict(lambda: defaultdict(int))
    for origin, owner_id, status, value_potential, conversion_point, campanha_status, retrabalhado_em, notes, attendant in hoje_leads:
        fonte = _operador_do_lead(origin, owner_id, _owner_names_hoje, _persons, conversion_point, campanha_status, retrabalhado_em, status, attendant)
        hoje_counts[fonte] += 1
        if is_organico(origin, conversion_point):
            cp = normalize_conversion_point(conversion_point)
            hoje_conv_por_operador[fonte][cp] += 1
        else:
            hoje_bases_por_operador[fonte][_drilldown_base_label(conversion_point, notes)] += 1
    # Cotação enviada: conta no dia em que o lead foi movido pra proposta
    # (histórico de status), não no dia em que foi captado -- proposta enviada
    # hoje pra um lead de ontem entra hoje. Lead movido mais de uma vez no
    # período conta uma vez só; o valor é o da ficha.
    def _cotacoes(start, end):
        ids = [
            r[0] for r in
            db.query(LeadStatusHistory.lead_id)
            .filter(
                func.lower(LeadStatusHistory.to_status).in_(_proposta_set),
                LeadStatusHistory.changed_at >= start, LeadStatusHistory.changed_at < end,
            )
            .distinct()
            .all()
        ]
        if not ids:
            return []
        return (
            db.query(
                Lead.origin, Lead.renutricao_owner_id, Lead.status, Lead.value_potential, Lead.conversion_point,
                Lead.campanha_status, Lead.retrabalhado_em, Lead.attendant,
            )
            .filter(Lead.id.in_(ids))
            .all()
        )

    cot_hoje = _cotacoes(today_start, today_end)
    _owner_names_cot = _owner_names(db, {r.renutricao_owner_id for r in cot_hoje if r.renutricao_owner_id})
    for origin, owner_id, status, value_potential, conversion_point, campanha_status, retrabalhado_em, attendant in cot_hoje:
        fonte = _operador_do_lead(origin, owner_id, _owner_names_cot, _persons, conversion_point, campanha_status, retrabalhado_em, status, attendant)
        hoje_proposta_valor[fonte] += float(value_potential or 0)
        cotacao_periodo_qtd += 1
    captacao_hoje_por_fonte = [
        {"name": name, "count": hoje_counts.get(name, 0), "propostas_valor": round(hoje_proposta_valor.get(name, 0.0), 2)}
        for name in sorted(
            set(hoje_counts) | set(hoje_proposta_valor),
            key=lambda n: (hoje_counts.get(n, 0), hoje_proposta_valor.get(n, 0.0)), reverse=True,
        )
    ]
    captacao_hoje_origem_por_operador = {
        name: {
            "bases": [{"label": k, "count": v} for k, v in sorted(hoje_bases_por_operador[name].items(), key=lambda kv: kv[1], reverse=True)],
            "conversion_points": [{"label": k, "count": v} for k, v in sorted(hoje_conv_por_operador[name].items(), key=lambda kv: kv[1], reverse=True)],
        }
        for name in hoje_counts
    }

    # Captação do dia por base (origin/SDR) e ponto de conversão (orgânico)
    hoje_origem_rows = (
        db.query(Lead.origin, Lead.notes, Lead.conversion_point)
        .filter(EFFECTIVE_CAPTACAO >= today_start, EFFECTIVE_CAPTACAO < today_end)
        .all()
    )
    bases_count: dict = defaultdict(int)
    conv_points_count: dict = defaultdict(int)
    # orgânico separado pela Origem da ficha (Google, Site, Orgânico...), cada
    # canal com os próprios pontos de conversão -- um quadro por canal no card
    canais_count: dict = defaultdict(lambda: defaultdict(int))
    # Discadora tem quadro proprio (mesma regra do Placar do Dia): a Origem da
    # ficha diz "Discadora", entao nao faz sentido aparecer como "SDR"
    discadora_count: dict = defaultdict(int)
    for origin, notes, conversion_point in hoje_origem_rows:
        if is_organico(origin, conversion_point):
            cp = normalize_conversion_point(conversion_point)
            conv_points_count[cp] += 1
            canais_count[_canal_label(origin)][cp] += 1
        elif "discadora" in (origin or "").strip().lower():
            discadora_count[_drilldown_base_label(conversion_point, notes)] += 1
        else:
            bases_count[_drilldown_base_label(conversion_point, notes)] += 1
    captacao_hoje_origem = {
        "bases": [
            {"label": k, "count": v}
            for k, v in sorted(bases_count.items(), key=lambda kv: kv[1], reverse=True)
        ],
        "discadora": [
            {"label": k, "count": v}
            for k, v in sorted(discadora_count.items(), key=lambda kv: kv[1], reverse=True)
        ],
        "conversion_points": [
            {"label": k, "count": v}
            for k, v in sorted(conv_points_count.items(), key=lambda kv: kv[1], reverse=True)
        ],
        "canais": sorted(
            [
                {
                    "label": canal,
                    "count": sum(cps.values()),
                    "conversion_points": [{"label": k, "count": v} for k, v in sorted(cps.items(), key=lambda kv: kv[1], reverse=True)],
                }
                for canal, cps in canais_count.items()
            ],
            key=lambda c: c["count"], reverse=True,
        ),
    }

    # Cotação enviada no mês: mesma regra do card do dia (movidos pra proposta
    # no período), recortada pelo mês.
    cot_mes = _cotacoes(month_start, today_end)
    cotacao_mes_valor = sum(float(r.value_potential or 0) for r in cot_mes)
    cotacao_mes_qtd = len(cot_mes)

    # Reuniões virtuais agendadas (pela data em que foram marcadas); um lead
    # reagendado conta uma vez só.
    def _virtuais(start, end):
        return (
            db.query(func.count(func.distinct(LeadSchedule.lead_id)))
            .filter(LeadSchedule.tipo == "virtual", LeadSchedule.created_at >= start, LeadSchedule.created_at < end)
            .scalar() or 0
        )
    virtuais_periodo = _virtuais(today_start, today_end)
    virtuais_periodo_ant = _virtuais(today_start - (today_end - today_start), today_start)
    virtuais_mes = _virtuais(month_start, today_end)
    virtuais_mes_ant = _virtuais(prev_month_start, prev_month_end)

    return {
        "cotacao_periodo_qtd": cotacao_periodo_qtd,
        "cotacao_mes_valor": round(cotacao_mes_valor, 2),
        "cotacao_mes_qtd": cotacao_mes_qtd,
        "virtuais_periodo": virtuais_periodo,
        "vs_virtuais_periodo": _pct(virtuais_periodo, virtuais_periodo_ant),
        "virtuais_mes": virtuais_mes,
        "vs_virtuais_mes": _pct(virtuais_mes, virtuais_mes_ant),
        "captacao_hoje": captacao_hoje,
        "vs_ontem": _pct(captacao_hoje, captacao_ontem),
        "captacao_mes": captacao_mes,
        "vs_mes_anterior_captacao": _pct(captacao_mes, captacao_mes_ant),
        "valor_carteira": valor_carteira,
        "vs_carteira": _pct(valor_carteira, valor_carteira_mes_ant),
        "ticket_medio": ticket_medio,
        "vs_ticket": _pct(ticket_medio, ticket_medio_ant),
        "meta_leads": META_LEADS,
        "meta_pct": meta_pct,
        "projecao_mes": projecao_mes,
        "dias_uteis_mes": dias_uteis_mes,
        "ranking": ranking,
        "ranking_origem_por_operador": ranking_origem_por_operador,
        "evolucao_diaria": evolucao_diaria,
        "captacao_hoje_por_fonte": captacao_hoje_por_fonte,
        "captacao_hoje_origem": captacao_hoje_origem,
        "captacao_hoje_origem_por_operador": captacao_hoje_origem_por_operador,
    }


@router.get("/activity-feed")
def activity_feed(
    limit: int = 30,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(LeadStatusHistory, Lead.name)
        .join(Lead, Lead.id == LeadStatusHistory.lead_id)
        .order_by(LeadStatusHistory.changed_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": str(h.id),
            "lead_id": str(h.lead_id),
            "lead_name": name,
            "from_status": h.from_status,
            "to_status": h.to_status,
            "changed_by": h.changed_by,
            "changed_at": h.changed_at.isoformat(),
        }
        for h, name in rows
    ]


# ── Placar do dia (Dashboard › Placar do dia) ────────────────────────────────
# Tudo do dia escolhido numa chamada só: cada lead captado (hora, grupo de
# origem, status, atendente, 1º contato), a média por hora dos 7 dias
# anteriores, o dia anterior (pra comparar "até o mesmo horário") e a meta
# do dia (meta mensal ÷ dias úteis do mês). O front monta os cartões e
# gráficos em cima disso.

_PLACAR_META_ORIGENS = {"meta ads", "meta", "facebook", "facebook ads", "instagram", "instagram ads"}
_PLACAR_SDR_EXTRA = {"o2 solution", "o2solution"}
# lead registrado como "Adm" tem grupo próprio (não é prospecção de SDR)
_PLACAR_ADM = {"adm", "administrativo"}
_PLACAR_INDICACAO = {"indicação", "indicacao"}
_PLACAR_RETRABALHO = {"retrabalho"}
_PLACAR_NAO_CONTATADO = {"novo", "new", "pending"}
_PLACAR_STATUS = {
    "novo": "pend", "new": "pend", "pending": "pend",
    "aguardando_dados": "aguard",
    "sem_retorno": "semret",
    "scheduled": "agend", "qualificado": "agend", "qualified": "agend",
    "proposal_sent": "prop", "proposta": "prop", "proposal sent": "prop",
    "pendencia": "pendc", "documentacao_pendente": "pendc",
    "emissao": "emis",
    "waiting_billing": "fech", "sale_performed": "fech", "fechado": "fech", "closed": "fech",
    "won": "fech", "convertido": "fech", "converted": "fech",
    "sale_not_performed": "perd",
}


# Expediente da atendente: os tempos do placar (até o 1º contato e de espera)
# só contam minutos dentro dele -- lead que chega às 22h e é atendido às 9h10
# do dia útil seguinte conta 10 min, não 11h.
_EXPEDIENTE_INICIO = 9
_EXPEDIENTE_FIM = 18


def _minutos_expediente(inicio_utc: datetime, fim_utc: datetime) -> int:
    """Minutos entre dois instantes (UTC naive) contando só 9h–18h de Brasília
    em dias úteis (sem fim de semana e feriado)."""
    from app.br_calendar import is_business_day

    ini, fim = inicio_utc - BR_OFFSET, fim_utc - BR_OFFSET
    if fim <= ini:
        return 0
    total = 0.0
    dia = ini.date()
    while dia <= fim.date():
        if is_business_day(dia):
            a = max(ini, datetime(dia.year, dia.month, dia.day, _EXPEDIENTE_INICIO))
            b = min(fim, datetime(dia.year, dia.month, dia.day, _EXPEDIENTE_FIM))
            if b > a:
                total += (b - a).total_seconds()
        dia += timedelta(days=1)
    return int(total // 60)


def _placar_grupo(origin, conversion_point, campanha_midia, person_names) -> str:
    o = (origin or "").strip().lower()
    camp = (campanha_midia or "").strip().lower()
    if camp == "google" or is_google(origin):
        return "google"
    if camp == "meta" or o in _PLACAR_META_ORIGENS:
        return "meta"
    if "discadora" in o:
        return "discadora"
    if o in _PLACAR_ADM:
        return "adm"
    if o in _PLACAR_INDICACAO:
        return "indicacao"
    if o in _PLACAR_RETRABALHO:
        return "retrabalho"
    if o and (o in person_names or o in _PLACAR_SDR_EXTRA):
        return "sdr"
    if not o or is_organico(origin, conversion_point):
        return "org"
    return "outros"


def _placar_leads_do_dia(db: Session, start: datetime, end: datetime):
    eff = func.coalesce(Lead.retrabalhado_em, Lead.created_at)
    return (
        db.query(
            Lead.id, Lead.name, Lead.phone, Lead.origin, Lead.conversion_point, Lead.campanha_midia,
            Lead.status, Lead.attendant, Lead.renutricao_owner_id, Lead.retrabalhado_em, eff.label("eff"),
        )
        .filter(eff >= start, eff < end)
        .all()
    )


# trocas de status automáticas (sync/rodízio) não são ação de uma pessoa
_PLACAR_AUTORES_AUTOMATICOS = {"sistema", "followize"}


def _por_pessoa(changed_by) -> bool:
    return bool(changed_by) and changed_by.strip().lower() not in _PLACAR_AUTORES_AUTOMATICOS


def _placar_historico(db: Session, ids):
    """lead_id -> lista (changed_at, to_status) das trocas de status feitas por pessoas."""
    hist: dict = defaultdict(list)
    if ids:
        for lid, at, to, by in (
            db.query(LeadStatusHistory.lead_id, LeadStatusHistory.changed_at, LeadStatusHistory.to_status, LeadStatusHistory.changed_by)
            .filter(LeadStatusHistory.lead_id.in_(ids)).all()
        ):
            if at is not None and _por_pessoa(by):
                hist[lid].append((at, (to or "").strip().lower()))
        for v in hist.values():
            v.sort()
    return hist


def _placar_entrada(r, hist) -> datetime:
    """Momento de entrada do lead no dia. Lead de renutrição reativado tem
    `retrabalhado_em` gravado só com a data (meia-noite de Brasília); aí a
    entrada real é a troca pra "Novo" feita pela pessoa ao reativar."""
    if r.retrabalhado_em is not None and r.eff == r.retrabalhado_em:
        local = r.retrabalhado_em - BR_OFFSET
        if (local.hour, local.minute, local.second) == (0, 0, 0):
            fim_do_dia = r.retrabalhado_em + timedelta(days=1)
            for at, to in hist.get(r.id, []):
                if r.retrabalhado_em <= at < fim_do_dia and to in _PLACAR_NAO_CONTATADO:
                    return at
    return r.eff


_PLACAR_MAX_DIAS = 93  # periodo De/Ate: no maximo ~3 meses


@router.get("/placar")
def placar_do_dia(
    data: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Placar de um dia (`data`) ou de um periodo (`date_from`..`date_to`).
    No periodo (mais de um dia) a comparacao e' com o periodo anterior de mesmo
    tamanho e a meta e' a meta do dia somada nos dias uteis do intervalo."""
    from fastapi import HTTPException
    from app.br_calendar import is_business_day
    from app.models.lead import LeadNote
    from app.tz_utils import now_br

    agora_br = now_br()
    try:
        ini_txt = date_from or data
        fim_txt = date_to or date_from or data
        dia = datetime.strptime(ini_txt, "%Y-%m-%d").date() if ini_txt else agora_br.date()
        dia_fim = datetime.strptime(fim_txt, "%Y-%m-%d").date() if fim_txt else dia
    except ValueError:
        raise HTTPException(status_code=422, detail="Data inválida. Use YYYY-MM-DD.")
    if dia_fim < dia:
        raise HTTPException(status_code=422, detail="A data inicial é depois da final.")
    n_dias = (dia_fim - dia).days + 1
    if n_dias > _PLACAR_MAX_DIAS:
        raise HTTPException(status_code=422, detail=f"Período máximo de {_PLACAR_MAX_DIAS} dias.")
    periodo = n_dias > 1
    hoje = dia <= agora_br.date() <= dia_fim  # o intervalo inclui hoje
    start, _ = br_date_to_utc_range(dia)
    _, end = br_date_to_utc_range(dia_fim)
    # "agora" em UTC naive: no dia de hoje, nada depois disso existe ainda
    agora_utc = agora_br + BR_OFFSET
    corte = min(end, agora_utc) if hoje else end

    person_names = _person_name_set(db)
    rows = _placar_leads_do_dia(db, start, end)
    owner_names = _owner_names(db, {r.renutricao_owner_id for r in rows if r.renutricao_owner_id})
    ids = [r.id for r in rows]
    hist = _placar_historico(db, ids)

    # anotações feitas por pessoas (horário de cada uma)
    notas: dict = defaultdict(list)
    if ids:
        for lid, at in (
            db.query(LeadNote.lead_id, LeadNote.created_at)
            .filter(LeadNote.lead_id.in_(ids), LeadNote.user_id.isnot(None)).all()
        ):
            if at is not None:
                notas[lid].append(at)

    leads = []
    for r in rows:
        entrada = _placar_entrada(r, hist)
        local = entrada - BR_OFFSET
        st = (r.status or "novo").strip().lower()
        # 1º contato: 1ª anotação ou 1ª troca de status (fora "Novo") feita por
        # uma pessoa DEPOIS da entrada -- o histórico de antes de uma reativação
        # não conta
        candidatos = [t for t in notas.get(r.id, []) if t >= entrada]
        candidatos += [at for at, to in hist.get(r.id, []) if at >= entrada and to not in _PLACAR_NAO_CONTATADO]
        contato_at = min(candidatos) if candidatos else None
        contatado = contato_at is not None or st not in _PLACAR_NAO_CONTATADO
        espera = None
        if not contatado and hoje:
            espera = _minutos_expediente(entrada, agora_utc)
        atendente = owner_names.get(r.renutricao_owner_id) or (r.attendant or "").strip() or None
        if atendente and atendente.lower() == "sem atendente":
            atendente = None
        leads.append({
            "id": str(r.id),
            "nome": r.name,
            "telefone": r.phone,
            "d": local.date().isoformat(),
            "h": local.hour,
            "min": local.minute,
            "grupo": _placar_grupo(r.origin, r.conversion_point, r.campanha_midia, person_names),
            "origem": (r.origin or "").strip() or None,
            "ponto": (r.conversion_point or "").strip() or None,
            "status": _PLACAR_STATUS.get(st, "outro"),
            "status_raw": r.status,
            "atendente": atendente,
            "contatado": contatado,
            "contato_min": _minutos_expediente(entrada, contato_at) if contato_at else None,
            "espera_min": espera,
        })
    leads.sort(key=lambda x: (x["d"], x["h"], x["min"]), reverse=True)

    # dia anterior: hora/minuto + grupo de cada lead (comparação "até o mesmo horário");
    # no periodo, o periodo anterior de mesmo tamanho inteiro (m=0 -> sempre conta)
    p_start, _ = br_date_to_utc_range(dia - timedelta(days=n_dias))
    p_rows = _placar_leads_do_dia(db, p_start, start)
    p_hist = _placar_historico(db, [r.id for r in p_rows if r.retrabalhado_em is not None])
    anterior = []
    for r in p_rows:
        e = _placar_entrada(r, p_hist) - BR_OFFSET
        anterior.append({"m": 0 if periodo else e.hour * 60 + e.minute, "grupo": _placar_grupo(r.origin, r.conversion_point, r.campanha_midia, person_names)})

    # média por hora dos 7 dias anteriores (reativados no horário real da reativação)
    m_start, _ = br_date_to_utc_range(dia - timedelta(days=7))
    m_rows = _placar_leads_do_dia(db, m_start, start)
    m_hist = _placar_historico(db, [r.id for r in m_rows if r.retrabalhado_em is not None])
    por_hora = [0] * 24
    for r in m_rows:
        por_hora[(_placar_entrada(r, m_hist) - BR_OFFSET).hour] += 1
    media_hora = [round(n / 7, 1) for n in por_hora]

    def _meta_do_dia(d):
        return max(1, round(META_LEADS / (business_days_in_month(d.year, d.month) or 1)))

    meta_dia = _meta_do_dia(dia)
    dias = [dia + timedelta(days=i) for i in range(n_dias)]
    meta = sum(_meta_do_dia(d) for d in dias if is_business_day(d)) if periodo else meta_dia

    return {
        "data": dia.isoformat(),
        "data_fim": dia_fim.isoformat(),
        "periodo": periodo,
        "dias": [d.isoformat() for d in dias] if periodo else [dia.isoformat()],
        "hoje": hoje,
        "agora": agora_br.strftime("%H:%M") if hoje else None,
        "corte_min": ((corte - BR_OFFSET).hour * 60 + (corte - BR_OFFSET).minute) if hoje and not periodo else 24 * 60,
        "meta_dia": meta_dia,
        "meta": meta,
        "media_hora": media_hora,
        "media_dia": round(sum(por_hora) / 7, 1),
        "leads": leads,
        "anterior": anterior,
    }
