import io
import os
import re
import uuid as uuid_lib
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.api.auth_routes import get_current_user
from app.api.notificacoes_routes import notificar, notificar_novo_lead
from app.database import get_db
from app.lead_utils import parse_vidas, parse_idades, extract_base, normalize_conversion_point, perfil_lead, vidas_bucket, idades_resumo
from app.lead_scope import own_leads_clause
from app.models import Lead, LeadAttachment, LeadEmissao, LeadNote, LeadStatusHistory, LeadSchedule, LeadParcela, User
from app.operadoras import get_operadoras
from app.motivos_perda import LISTA_MAX as MOTIVOS_LISTA_MAX, NOME_MAX as MOTIVO_NOME_MAX, get_motivos, salvar_motivos
from pydantic import BaseModel
from app.duplicidade import lead_parecido, marcar_duplicado
from app.security import can_see_financials, can_delete_attachments, needs_own_origin_filter, restrict_to_usuario_leads, can_view_all
from app.tz_utils import BR_OFFSET, br_date_to_utc_range, now_br
from app.br_calendar import em_expediente, is_business_day, minutos_uteis
from app import storage_r2
from app import renutricao_import
from app.schemas.lead import (
    LeadCreate, LeadReportItem, LeadResponse, LeadsReportResponse,
    BulkDeleteRequest, BulkDeleteResponse,
    StatusUpdateRequest, StatusUpdateResponse,
    LeadInfoUpdateRequest, LeadInfoUpdateResponse,
    LeadVendaRequest, LeadVendaResponse, LeadFaturarResponse,
    NoteCreateRequest, NoteCreateResponse,
    NoteResponse, NotesListResponse, NoteUpdateRequest, NoteUpdateResponse,
    StatusHistoryItem, StatusHistoryResponse,
    ScheduleCreateRequest, ScheduleItem, ScheduleHistoryResponse, RescheduleRequest,
    AgendaItem, AgendaResponse, AgendaAlertsResponse, AgendaAlertItem, AgendaAlertsListResponse,
    LeadReceitaUpdateRequest, LeadReceitaUpdateResponse,
    ParcelaRequest, ParcelaUpdateRequest, ParcelaResponse, ParcelasListResponse,
    AttachmentResponse, AttachmentsListResponse, AttachmentUploadResponse, AttachmentDownloadResponse,
    RenutricaoAssignRequest, RenutricaoAssignConflict, RenutricaoAssignResponse,
    RetrabalharRequest, RetrabalharResponse,
    RenutricaoPreviewResponse, RenutricaoConfirmRequest, RenutricaoConfirmResponse,
)
from app.schemas.user import OperatorInfo

MAX_ATTACHMENT_SIZE = 25 * 1024 * 1024  # 25 MB

# Data que "vale" pra captação: se o lead foi retrabalhado (cancelou e voltou
# noutra data), conta a partir da reativação — um lead retrabalhado é uma
# captação nova. Mesmo critério do Dashboard, Pipeline e KPIs.
EFFECTIVE_CAPTACAO = func.coalesce(Lead.retrabalhado_em, Lead.created_at)

# Status que saem da fila de renutrição do Relatório (perdido / fechado)
_FILA_FORA = (
    "sale_not_performed", "sale not performed",
    "waiting_billing", "sale_performed", "fechado", "closed", "won", "convertido",
)

router = APIRouter(prefix="/api/v1", tags=["leads"])

_MODALIDADE_SEM_VALOR = {"não informado", "nao informado", "sem modalidade"}


def _origem_clause(db, origem: str):
    """Filtro de "Operador": casa com Lead.origin e também com quem tem a posse
    via renutrição (renutricao_owner_id) — assim dá pra filtrar leads de quem
    só trabalha renutrição (ex: Pamela), que nunca aparece como origem."""
    parts = [s.strip() for s in origem.split(",") if s.strip()]
    if not parts:
        return None
    conds = [Lead.origin == parts[0]] if len(parts) == 1 else [Lead.origin.in_(parts)]
    owner_ids = [
        u.id for u in db.query(User.id).filter(
            or_(User.first_name.in_(parts), User.username.in_(parts))
        ).all()
    ]
    if owner_ids:
        conds.append(Lead.renutricao_owner_id.in_(owner_ids))
    return or_(*conds) if len(conds) > 1 else conds[0]


def _plano_categoria():
    """Classifica Lead.current_plan (texto livre) em 'com' (plano ativo),
    'sem' (respondeu que não tem: "Não possui plano", "não tem", "nenhum",
    "sem plano", "-"...) e 'nao_informado' (vazio). Filtro "Plano atual" do
    Relatório (11/2026)."""
    v = func.lower(func.trim(func.coalesce(Lead.current_plan, "")))
    negativo = or_(
        v.in_(("-", "--", "n/a", "na", "n", "0", "x", "nada", "sem", "nenhum", "nenhuma", "nao", "não")),
        v.like("não %"), v.like("nao %"), v.like("não,%"), v.like("nao,%"),
        v.like("nenhum%"), v.like("sem plano%"), v.like("sem convênio%"), v.like("sem convenio%"),
        v.like("não possui%"), v.like("nao possui%"), v.like("não tem%"), v.like("nao tem%"),
    )
    return case((v == "", "nao_informado"), (negativo, "sem"), else_="com")


def _plano_clause(plano: str):
    cats = [p.strip() for p in plano.split(",") if p.strip() in ("com", "sem", "nao_informado")]
    return _plano_categoria().in_(cats) if cats else None


def _modalidade_clause(modalidade: str):
    """Filtro de modalidade que casa com o breakdown de Gestão Comercial:
    "PME" também pega "Empresarial"; "Não informado" pega null/vazio."""
    conds = []
    for p in [s.strip() for s in modalidade.split(",") if s.strip()]:
        if p.lower() in _MODALIDADE_SEM_VALOR:
            conds.append(or_(Lead.modalidade.is_(None), func.trim(Lead.modalidade) == ""))
        elif p == "PME":
            conds.append(Lead.modalidade.in_(["PME", "Empresarial"]))
        else:
            conds.append(Lead.modalidade == p)
    return or_(*conds) if conds else None


def _is_admin(user: User) -> bool:
    return user.role == "admin"


def _assert_renutricao_unlocked(lead, user: User) -> None:
    """Lead atribuido a alguem pra renutricao so aceita edicao do proprio dono
    ou de um admin -- os outros veem a ficha, mas nao mexem.

    Toda escrita no lead passa por aqui, entao tambem e' onde o lead vira "do
    o2 Sig" (sig_locked): a partir da primeira acao do operador o sync do
    Followize para de sobrescrever status/temperatura/notas."""
    if lead.renutricao_owner_id and lead.renutricao_owner_id != user.id and not _is_admin(user):
        raise HTTPException(status_code=403, detail="Este lead está em renutrição com outra pessoa — você não pode editá-lo")
    lead.sig_locked = True


def _concluir_agendamento_vencido(db: Session, lead_id, user: User) -> None:
    """Tratativa feita: a partir do dia agendado (inclusive atrasado), uma ação
    da pessoa no lead -- nota, status, ficha ou reagendar -- conclui o
    agendamento e ele sai da agenda, com quem/quando. Antes do dia não mexe
    (o retorno ainda não chegou). Só rotas de usuário chamam isto: sync do
    Followize e rodízio nunca concluem."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    hoje_br = (now - BR_OFFSET).date()
    for s in db.query(LeadSchedule).filter(LeadSchedule.lead_id == lead_id, LeadSchedule.is_active.is_(True)).all():
        if (s.scheduled_at - BR_OFFSET).date() <= hoje_br:
            s.is_active = False
            s.concluido_em = now
            s.concluido_por = user.first_name or user.username


def _mais_dois_dias_uteis(base: datetime, dias: int = 2) -> datetime:
    """Mesmo horário, N dias ÚTEIS depois (padrão 2; pula fim de semana e feriado
    nacional, contando no calendário de Brasília)."""
    retorno, uteis = base, 0
    while uteis < dias:
        retorno += timedelta(days=1)
        if is_business_day((retorno - BR_OFFSET).date()):
            uteis += 1
    return retorno


def _fora_do_expediente_para_9h(dt: datetime) -> datetime:
    """Agendamento depois das 18h (Brasília) vai pras 9h do próximo dia útil
    (pula fim de semana e feriado nacional) -- 27/11/2026. UTC naive."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    br = dt - BR_OFFSET
    if (br.hour, br.minute, br.second) <= (18, 0, 0):
        return dt
    d = br.date() + timedelta(days=1)
    while not is_business_day(d):
        d += timedelta(days=1)
    return datetime(d.year, d.month, d.day, 9) + BR_OFFSET


# Status finais: a anotação NÃO agenda retorno automático (10/11/2026)
_STATUS_FINAIS_SEM_RETORNO = {
    "emissao", "emissão",
    "waiting_billing", "aguardando_faturamento",
    "sale_performed", "sale performed", "fechado", "closed", "won", "convertido",
    "sale_not_performed", "sale not performed", "perdido", "lost",
}


def _retorno_por_anotacao(db: Session, lead: Lead, user: User, now: datetime):
    """Anotação feita em lead que não está em status final agenda um retorno
    automático no mesmo horário da anotação, 1 dia útil depois -- inclusive em
    "proposta enviada": os 2 dias úteis ficam só na entrada em proposta
    (update_lead_status), 27/11/2026. Se já existe um
    agendamento ativo MAIS DISTANTE (ex.: cliente pediu retorno numa data
    específica), ele é mantido. Devolve a data do retorno criado, ou None."""
    st = (lead.status or "").strip().lower()
    if st in _STATUS_FINAIS_SEM_RETORNO:
        return None
    retorno = _fora_do_expediente_para_9h(_mais_dois_dias_uteis(now, 1))
    ativos = db.query(LeadSchedule).filter(LeadSchedule.lead_id == lead.id, LeadSchedule.is_active.is_(True)).all()
    if any(s.scheduled_at > retorno for s in ativos):
        return None
    for s in ativos:
        s.is_active = False
    db.add(LeadSchedule(lead_id=lead.id, scheduled_at=retorno, created_by=user.first_name or user.username))
    return retorno


# Status de "início de contato": a anotação (que já agenda o retorno) também
# avança o lead pra "Agendado" (valor "qualificado", o mesmo do agendamento
# manual). Proposta, pendência etc. mantêm o status — só ganham o retorno.
_STATUS_VIRAM_AGENDADO = {
    "novo", "new", "pending", "pendente",
    "sem_retorno", "sem retorno",
    "aguardando_dados", "aguardando dados",
}


def _status_por_anotacao(db: Session, lead: Lead, user: User, now: datetime):
    """Novo / Sem retorno / Aguardando dados -> Agendado. Devolve o novo status ou None."""
    if (lead.status or "").strip().lower() not in _STATUS_VIRAM_AGENDADO:
        return None
    db.add(LeadStatusHistory(
        lead_id=lead.id, from_status=lead.status, to_status="qualificado",
        changed_at=now, changed_by=user.first_name or user.username,
    ))
    lead.status = "qualificado"
    lead.updated_at = now
    return lead.status


@router.get("/leads", response_model=List[LeadResponse])
def list_leads(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(Lead)
    if not can_view_all(current_user):
        q = q.filter(Lead.user_id == current_user.id)
    return q.all()


@router.post("/leads", response_model=LeadResponse, status_code=201)
def create_lead(
    lead_data: LeadCreate,
    confirmar_duplicado: bool = Query(False, description="cadastrar mesmo se já existe lead com o mesmo e-mail/telefone"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # cadastro manual exige telefone (DDD + numero) -- lead sem telefone nao
    # tem como ser contatado. Formularios/webhooks criam por outras rotas.
    lead_data.phone = (lead_data.phone or "").strip() or None
    if not lead_data.phone:
        raise HTTPException(status_code=422, detail="Telefone é obrigatório")
    if sum(c.isdigit() for c in lead_data.phone) < 10:
        raise HTTPException(status_code=422, detail="Telefone incompleto — informe o DDD e o número")
    # repetido não é mais barrado: a tela avisa qual lead já tem o dado e a
    # pessoa escolhe abrir esse lead ou cadastrar mesmo assim (app/duplicidade.py)
    original = lead_parecido(lead_data.email, lead_data.phone)
    if original and not confirmar_duplicado:
        raise HTTPException(status_code=409, detail={
            "code": "possivel_duplicado", "lead_id": str(original.id),
            "nome": original.name, "campo": original.campo,
        })

    lead = Lead(**lead_data.model_dump(), user_id=current_user.id)
    db.add(lead)
    db.flush()
    if original:
        marcar_duplicado(db, lead, original, current_user.id)
    notificar_novo_lead(db, lead, current_user)
    db.commit()
    db.refresh(lead)
    return lead


@router.delete("/leads/bulk", response_model=BulkDeleteResponse)
def delete_leads_bulk(
    payload: BulkDeleteRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _is_admin(current_user):
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    if not payload.ids:
        raise HTTPException(status_code=422, detail="Nenhum lead informado")

    deleted = (
        db.query(Lead)
        .filter(Lead.id.in_(payload.ids))
        .delete(synchronize_session=False)
    )
    db.commit()
    return BulkDeleteResponse(deleted=deleted)


def _perfil_ids(db: Session, base_query, vidas: Optional[str], faixa_etaria: Optional[str]):
    """Ids dos leads (dentro do filtro base) que batem com Vidas / Faixa
    etária. None = nenhum dos dois filtros ativo."""
    vsel = {s.strip() for s in (vidas or "").split(",") if s.strip()}
    fsel = {s.strip() for s in (faixa_etaria or "").split(",") if s.strip()}
    if not vsel and not fsel:
        return None
    ids = []
    for lid, v, ages_raw, notes in base_query(db.query(Lead.id, Lead.vidas, Lead.ages_raw, Lead.notes)).all():
        vv, _idades, faixas = perfil_lead(v, ages_raw, notes)
        if vsel and vidas_bucket(vv) not in vsel:
            continue
        if fsel and not (fsel & set(faixas) or ("sem" in fsel and not faixas)):
            continue
        ids.append(lid)
    return ids


def _csv(v: Optional[str]) -> list:
    return [s.strip() for s in (v or "").split(",") if s.strip()]


def _csv_ou_inteiro(v: Optional[str]) -> list:
    """Valores de um filtro multi-seleção (separados por vírgula) + o texto
    inteiro -- um ponto de conversão / campanha que tenha vírgula no nome
    continua casando quando é o único escolhido."""
    vals = _csv(v)
    inteiro = (v or "").strip()
    if inteiro and inteiro not in vals:
        vals.append(inteiro)
    return vals


def _report_base_query(
    db: Session, current_user: User, *,
    date_from: str, date_to: str,
    origem: Optional[str] = None, canal: Optional[str] = None, campanha_midia: Optional[str] = None,
    status: Optional[str] = None, perception: Optional[str] = None, modalidade: Optional[str] = None,
    conversion_point: Optional[str] = None, lost_reason: Optional[str] = None, team: Optional[str] = None,
    search: Optional[str] = None, vencidos: bool = False, renutricao: bool = False,
    sem_renutricao: bool = False, stale_days: int = 0, estrito: bool = False,
    vidas: Optional[str] = None, faixa_etaria: Optional[str] = None,
    plano: Optional[str] = None,
):
    """Filtro do Relatório de Leads, compartilhado por /leads/by-period,
    /leads/report-stats e /leads/report-facets. Devolve (base_query, start, end):
    base_query(q) aplica todos os filtros numa consulta de Lead."""
    try:
        start, _ = br_date_to_utc_range(date_from)
        _, end = br_date_to_utc_range(date_to)
    except ValueError:
        raise HTTPException(status_code=422, detail="Formato de data inválido. Use YYYY-MM-DD.")

    cutoff_24h = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)
    admin = can_view_all(current_user)
    my_name = current_user.first_name or current_user.username

    _active_statuses = ("pending", "novo", "new", "qualificado", "qualified", "proposal_sent")
    _active_filter = or_(
        func.lower(Lead.status).in_([s.lower() for s in _active_statuses]),
        Lead.perception.in_(["Quente", "Morno"]),
    )

    searching = bool(search and search.strip())

    def _base_query(q):
        if vencidos:
            q = q.filter(Lead.updated_at <= cutoff_24h, _active_filter)
        if stale_days > 0:
            stale_cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=stale_days)
            q = q.filter(Lead.updated_at <= stale_cutoff, _active_filter)
        if renutricao:
            q = q.filter(Lead.is_renutrucao.is_(True))
            # comercial (ex: Julia) enxerga a renutrição de toda a equipe
            # 'usuario' (visibilidade ampla, ver database.py) -- mas sem um
            # Operador explícito a tag no filtro precisa significar "minha
            # renutrição", senão mistura com a carteira de outra pessoa (ex:
            # Pamela) e confunde quem filtra. Com Operador escolhido, quem
            # filtra já sabe que está olhando a carteira de outra pessoa.
            if not admin and not origem:
                q = q.filter(Lead.renutricao_owner_id == current_user.id)
        elif sem_renutricao:
            q = q.filter(or_(Lead.is_renutrucao.is_(False), Lead.is_renutrucao.is_(None)))
        if not searching:
            # data efetiva = reativação (retrabalhado_em) ou criação. Assim um
            # lead retrabalhado hoje aparece sob "hoje", igual ao Dashboard.
            date_clause = and_(EFFECTIVE_CAPTACAO >= start, EFFECTIVE_CAPTACAO < end)
            # lead de renutrição ainda não retrabalhado (só atribuído) tem data
            # efetiva antiga -- pra quem trabalha a carteira (fila) ou no modo
            # renutrição, mostra mesmo assim.
            # Aberto por um clique na Gestão Comercial (estrito), usa o mesmo
            # recorte dela -- só o período -- pra lista bater com o número clicado.
            # Renutrição marcada ou Status escolhido: carteira inteira, perdidos
            # inclusive (é como a pessoa localiza quem retrabalhar).
            if not estrito and (renutricao or (status and (needs_own_origin_filter(current_user) or restrict_to_usuario_leads(current_user)))):
                q = q.filter(or_(date_clause, Lead.is_renutrucao.is_(True)))
            elif not estrito and (needs_own_origin_filter(current_user) or restrict_to_usuario_leads(current_user)):
                # fila do dia a dia: só a carteira em aberto. Perdido/fechado
                # ainda não retrabalhado fica oculto (continua com o dono);
                # volta na data do retrabalho, na busca ou no filtro Renutrição.
                _fila_aberta = and_(
                    Lead.is_renutrucao.is_(True),
                    func.lower(func.coalesce(Lead.status, "")).notin_(_FILA_FORA),
                )
                q = q.filter(or_(date_clause, _fila_aberta))
            else:
                q = q.filter(date_clause)
        if needs_own_origin_filter(current_user) and estrito:
            q = q.filter(own_leads_clause(current_user))
        elif needs_own_origin_filter(current_user):
            _own_clause = or_(Lead.origin == my_name, Lead.renutricao_owner_id == current_user.id)
            # perfil usuario tambem enxerga o que estiver atribuido a ele como
            # atendente (Lead.attendant) -- cobre leads de origem "Meta Ads" /
            # "Organico" que o rodizio atribuiu a ele, mas cuja origin nao e' o
            # nome dele (ex: leads do plugin Gravity Forms / Meta Ads).
            if current_user.role == "usuario":
                _own_clause = or_(_own_clause, Lead.attendant == my_name)
            q = q.filter(_own_clause)
        elif origem:
            _oc = _origem_clause(db, origem)
            if _oc is not None:
                q = q.filter(_oc)
        if canal:
            q = q.filter(Lead.origin.in_(_csv(canal)))
        if campanha_midia:
            vals = _csv_ou_inteiro(campanha_midia)
            conds = []
            if any(v.lower() == "sem campanha" for v in vals):
                conds.append(or_(Lead.campanha_midia.is_(None), Lead.campanha_midia == ""))
            nomes = [v.lower() for v in vals if v.lower() != "sem campanha"]
            if nomes:
                conds.append(func.lower(Lead.campanha_midia).in_(nomes))
            q = q.filter(or_(*conds))
        if status:
            statuses = [s.strip().lower() for s in status.split(',')]
            q = q.filter(func.lower(Lead.status).in_(statuses))
        if perception:
            percs = [p.strip() for p in perception.split(',')]
            q = q.filter(Lead.perception.in_(percs))
        if modalidade:
            _mc = _modalidade_clause(modalidade)
            if _mc is not None:
                q = q.filter(_mc)
        if plano:
            _pc = _plano_clause(plano)
            if _pc is not None:
                q = q.filter(_pc)
        if conversion_point:
            q = q.filter(or_(*[Lead.conversion_point.ilike(p) for p in _csv_ou_inteiro(conversion_point)]))
        if lost_reason:
            parts = _csv(lost_reason)
            if len(parts) == 1:
                q = q.filter(Lead.lost_reason == parts[0])
            else:
                q = q.filter(Lead.lost_reason.in_(parts))
        if team:
            parts = _csv(team)
            if len(parts) == 1:
                q = q.filter(Lead.team == parts[0])
            else:
                q = q.filter(Lead.team.in_(parts))
        if searching:
            term = search.strip()
            digits = re.sub(r"\D", "", term)
            conditions = [func.unaccent(Lead.name).ilike(func.unaccent(f"%{term}%")), Lead.email.ilike(f"%{term}%")]
            if digits:
                conditions.append(func.regexp_replace(Lead.phone, r'\D', '', 'g').ilike(f"%{digits}%"))
                conditions.append(Lead.document.ilike(f"%{digits}%"))
            # palavras-chave nas observações (11/2026): ex. "cliente não atende".
            # Todas as palavras precisam estar na MESMA anotação (ou na observação
            # original do Followize / mensagem de perda), sem diferenciar acento
            # nem maiúscula. Só quando a busca tem letras -- telefone/CPF puro não.
            palavras = [w for w in re.split(r"\s+", term) if len(w) >= 2]
            if palavras and re.search(r"[^\d\s().+\-/]", term):
                def _todas(col):
                    return and_(*[func.unaccent(col).ilike(func.unaccent(f"%{w}%")) for w in palavras])
                conditions.append(
                    db.query(LeadNote.id).filter(LeadNote.lead_id == Lead.id, _todas(LeadNote.content)).exists()
                )
                conditions.append(_todas(Lead.notes))
                conditions.append(_todas(Lead.lost_message))
            q = q.filter(or_(*conditions))
        return q

    # vidas / faixa etária vêm de 3 fontes (campo, idades e observações), então
    # o filtro roda em Python e vira uma lista de ids pras consultas
    _ids_perfil = _perfil_ids(db, _base_query, vidas, faixa_etaria)
    if _ids_perfil is None:
        return _base_query, start, end

    def _base_query_com_perfil(q):
        return _base_query(q).filter(Lead.id.in_(_ids_perfil))

    return _base_query_com_perfil, start, end


@router.get("/leads/by-period", response_model=LeadsReportResponse)
def leads_by_period(
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    origem: Optional[str] = Query(None),
    canal: Optional[str] = Query(None, description="filtro de Origem (canal: Instagram, Meta Ads...), separado do Operador"),
    campanha_midia: Optional[str] = Query(None, description="campanha marcada na ficha (Google, Meta...); 'Sem campanha' = vazio"),
    status: Optional[str] = Query(None),
    perception: Optional[str] = Query(None),
    modalidade: Optional[str] = Query(None),
    conversion_point: Optional[str] = Query(None),
    lost_reason: Optional[str] = Query(None),
    team: Optional[str] = Query(None),
    search: Optional[str] = Query(None, description="Busca por nome, CPF/CNPJ, telefone ou email"),
    vencidos: bool = Query(False),
    renutricao: bool = Query(False),
    sem_renutricao: bool = Query(False, description="só leads FORA da renutrição (candidatos a atribuir)"),
    stale_days: int = Query(0, ge=0, le=365, description="só leads ainda ativos e sem movimento há N+ dias"),
    estrito: bool = Query(False, description="aberto por um clique na Gestão Comercial: mesmo recorte dela"),
    vidas: Optional[str] = Query(None, description="faixas de vidas separadas por vírgula: 1,2,3-4,5-9,10+,sem"),
    faixa_etaria: Optional[str] = Query(None, description="faixas ANS separadas por vírgula (0-18 ... 59+) ou 'sem'; basta uma pessoa na faixa"),
    plano: Optional[str] = Query(None, description="plano atual: com,sem,nao_informado"),
    page: int = Query(1, ge=1),
    limit: int = Query(10, ge=1, le=10000),
    ids_only: bool = Query(False, description="Retorna só {ids, total} de TODOS os leads do filtro (sem paginar) — pra 'selecionar tudo'"),
    com_observacoes: bool = Query(False, description="inclui as anotações de cada lead (usado na exportação do Excel)"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _base_query, start, end = _report_base_query(
        db, current_user, date_from=date_from, date_to=date_to,
        origem=origem, canal=canal, campanha_midia=campanha_midia, status=status,
        perception=perception, modalidade=modalidade, conversion_point=conversion_point,
        lost_reason=lost_reason, team=team, search=search, vencidos=vencidos,
        renutricao=renutricao, sem_renutricao=sem_renutricao, stale_days=stale_days,
        estrito=estrito, vidas=vidas, faixa_etaria=faixa_etaria, plano=plano,
    )

    total = _base_query(db.query(func.count(Lead.id))).scalar() or 0

    if ids_only:
        id_rows = _base_query(db.query(Lead.id)).all()
        return JSONResponse({"ids": [str(i) for (i,) in id_rows], "total": total})

    rows = (
        _base_query(
            db.query(
                Lead.id, Lead.name, Lead.email, Lead.phone,
                Lead.company, Lead.attendant,
                Lead.status, Lead.perception, Lead.value_potential, Lead.operadoras_enviadas,
                Lead.created_at, Lead.updated_at, Lead.origin, Lead.is_renutrucao,
                Lead.retrabalhado_em,
                Lead.lost_reason, Lead.lost_message, Lead.modalidade,
                Lead.conversion_point, Lead.current_plan, Lead.document,
                Lead.tracking_campaign, Lead.tracking_medium, Lead.tracking_term, Lead.tracking_format,
                Lead.fbclid, Lead.gclid, Lead.lgpd_processing_opt_in, Lead.lgpd_communication_opt_in,
                Lead.first_interaction_at, Lead.last_interaction_at, Lead.team,
                Lead.campanha_canal, Lead.campanha_status, Lead.duplicado_de_id,
                Lead.vidas, Lead.ages_raw, Lead.notes, Lead.campanha_midia,
            )
        )
        .order_by(Lead.created_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    # nome do lead original de cada "possível duplicado" (só os que a pessoa enxerga)
    _dup_ids = {r.duplicado_de_id for r in rows if r.duplicado_de_id}
    _dup_nomes = dict(db.query(Lead.id, Lead.name).filter(Lead.id.in_(_dup_ids)).all()) if _dup_ids else {}

    def _perfil(r):
        v, idades, faixas = perfil_lead(r.vidas, r.ages_raw, r.notes)
        return v, idades_resumo(idades, faixas)

    _perfis = {r.id: _perfil(r) for r in rows}

    # exportação do Excel: observação original do Followize + anotações da
    # ficha (mais antiga primeiro), com data e autor
    _obs: dict = {}
    if com_observacoes and rows:
        for r in rows:
            if r.notes and r.notes.strip():
                _obs.setdefault(r.id, []).append({"at": None, "autor": "Followize", "texto": r.notes.strip()})
        notas = (
            db.query(LeadNote.lead_id, LeadNote.created_at, LeadNote.content, User.first_name)
            .outerjoin(User, User.id == LeadNote.user_id)
            .filter(LeadNote.lead_id.in_([r.id for r in rows]))
            .order_by(LeadNote.created_at.asc())
            .all()
        )
        for n in notas:
            _obs.setdefault(n.lead_id, []).append({"at": n.created_at.isoformat() if n.created_at else None, "autor": n.first_name or "", "texto": n.content})
    leads = [
        LeadReportItem(
            vidas=_perfis[r.id][0], idades_resumo=_perfis[r.id][1],
            id=r.id, name=r.name, email=r.email, phone=r.phone,
            company=r.company, attendant=r.attendant,
            status=r.status, perception=r.perception,
            value_potential=float(r.value_potential) if r.value_potential is not None else None,
            created_at=r.created_at,
            updated_at=r.updated_at,
            origem=r.origin,
            conversion_point=r.conversion_point,
            is_renutrucao=bool(r.is_renutrucao),
            retrabalhado_em=r.retrabalhado_em,
            lost_reason=r.lost_reason,
            lost_message=r.lost_message,
            modalidade=r.modalidade,
            current_plan=r.current_plan,
            document=r.document,
            tracking_campaign=r.tracking_campaign,
            tracking_medium=r.tracking_medium,
            tracking_term=r.tracking_term,
            tracking_format=r.tracking_format,
            fbclid=r.fbclid,
            gclid=r.gclid,
            lgpd_processing_opt_in=r.lgpd_processing_opt_in,
            lgpd_communication_opt_in=r.lgpd_communication_opt_in,
            first_interaction_at=r.first_interaction_at,
            last_interaction_at=r.last_interaction_at,
            campanha_canal=r.campanha_canal,
            campanha_status=r.campanha_status,
            team=r.team,
            duplicado_de_id=r.duplicado_de_id,
            duplicado_de_nome=_dup_nomes.get(r.duplicado_de_id),
            campanha_midia=r.campanha_midia,
            observacoes=_obs.get(r.id) if com_observacoes else None,
            operadoras_enviadas=r.operadoras_enviadas,
        )
        for r in rows
    ]

    valor_total, valor_qtd = _base_query(
        db.query(func.coalesce(func.sum(Lead.value_potential), 0), func.count(Lead.value_potential))
        .filter(Lead.value_potential > 0)
    ).one()
    return LeadsReportResponse(
        total=total, page=page, limit=limit, leads=leads,
        valor_total=float(valor_total or 0), valor_qtd=int(valor_qtd or 0),
    )


@router.get("/leads/report-stats")
def leads_report_stats(
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    origem: Optional[str] = Query(None),
    canal: Optional[str] = Query(None, description="filtro de Origem (canal: Instagram, Meta Ads...), separado do Operador"),
    campanha_midia: Optional[str] = Query(None, description="campanha marcada na ficha (Google, Meta...); 'Sem campanha' = vazio"),
    status: Optional[str] = Query(None),
    perception: Optional[str] = Query(None),
    modalidade: Optional[str] = Query(None),
    conversion_point: Optional[str] = Query(None),
    lost_reason: Optional[str] = Query(None),
    team: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    vencidos: bool = Query(False),
    renutricao: bool = Query(False),
    sem_renutricao: bool = Query(False, description="só leads FORA da renutrição (candidatos a atribuir)"),
    stale_days: int = Query(0, ge=0, le=365, description="só leads ainda ativos e sem movimento há N+ dias"),
    estrito: bool = Query(False, description="aberto por um clique na Gestão Comercial: mesmo recorte dela"),
    vidas: Optional[str] = Query(None, description="faixas de vidas separadas por vírgula: 1,2,3-4,5-9,10+,sem"),
    faixa_etaria: Optional[str] = Query(None, description="faixas ANS separadas por vírgula (0-18 ... 59+) ou 'sem'; basta uma pessoa na faixa"),
    plano: Optional[str] = Query(None, description="plano atual: com,sem,nao_informado"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Contagens (total/fechados/perdidos/quentes) para os cards de resumo do
    Relatorio de Leads, respeitando os mesmos filtros de /leads/by-period."""
    _base_query, start, end = _report_base_query(
        db, current_user, date_from=date_from, date_to=date_to,
        origem=origem, canal=canal, campanha_midia=campanha_midia, status=status,
        perception=perception, modalidade=modalidade, conversion_point=conversion_point,
        lost_reason=lost_reason, team=team, search=search, vencidos=vencidos,
        renutricao=renutricao, sem_renutricao=sem_renutricao, stale_days=stale_days,
        estrito=estrito, vidas=vidas, faixa_etaria=faixa_etaria, plano=plano,
    )

    fechados_set = [s.lower() for s in ("waiting_billing", "sale_performed", "fechado", "closed", "won", "convertido")]
    _fechado_cond = func.lower(Lead.status).in_(fechados_set)
    _perdido_cond = func.lower(Lead.status) == "sale_not_performed"
    _quente_cond = Lead.perception == "Quente"

    total = _base_query(db.query(func.count(Lead.id))).scalar() or 0
    fechados = _base_query(db.query(func.count(Lead.id))).filter(_fechado_cond).scalar() or 0
    perdidos = _base_query(db.query(func.count(Lead.id))).filter(_perdido_cond).scalar() or 0
    quentes = _base_query(db.query(func.count(Lead.id))).filter(_quente_cond).scalar() or 0

    # Mini-série pros cards do topo: 7 baldes ao longo do período, contando os
    # leads de cada balde pela data efetiva de captação. Delta = 2ª metade do
    # período vs 1ª metade.
    _BUCKETS = 7
    _span = (end - start).total_seconds()

    def _serie(cond):
        q = _base_query(db.query(EFFECTIVE_CAPTACAO)).filter(EFFECTIVE_CAPTACAO >= start, EFFECTIVE_CAPTACAO < end)
        if cond is not None:
            q = q.filter(cond)
        baldes = [0] * _BUCKETS
        if _span > 0:
            for (dt,) in q.all():
                idx = int((dt - start).total_seconds() / _span * _BUCKETS)
                baldes[min(max(idx, 0), _BUCKETS - 1)] += 1
        meio = _BUCKETS // 2
        p1, p2 = sum(baldes[:meio]), sum(baldes[meio:])
        delta = round((p2 - p1) / p1 * 100) if p1 else (100 if p2 else 0)
        return baldes, delta

    s_total, d_total = _serie(None)
    s_fech, d_fech = _serie(_fechado_cond)
    s_perd, d_perd = _serie(_perdido_cond)
    s_quen, d_quen = _serie(_quente_cond)

    return {
        "total": total, "fechados": fechados, "perdidos": perdidos, "quentes": quentes,
        "series": {"total": s_total, "fechados": s_fech, "perdidos": s_perd, "quentes": s_quen},
        "deltas": {"total": d_total, "fechados": d_fech, "perdidos": d_perd, "quentes": d_quen},
    }


@router.get("/leads/report-facets")
def leads_report_facets(
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    origem: Optional[str] = Query(None),
    canal: Optional[str] = Query(None),
    campanha_midia: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    perception: Optional[str] = Query(None),
    modalidade: Optional[str] = Query(None),
    conversion_point: Optional[str] = Query(None),
    lost_reason: Optional[str] = Query(None),
    team: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    vencidos: bool = Query(False),
    renutricao: bool = Query(False),
    sem_renutricao: bool = Query(False),
    stale_days: int = Query(0, ge=0, le=365),
    estrito: bool = Query(False),
    vidas: Optional[str] = Query(None),
    faixa_etaria: Optional[str] = Query(None),
    plano: Optional[str] = Query(None, description="plano atual: com,sem,nao_informado"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Contagem de leads por opção de cada filtro do painel do Relatório.
    Cada grupo conta com TODOS os outros filtros aplicados, menos o próprio
    (ex.: as contagens de Status ignoram o Status escolhido), pra mostrar
    quantos leads cada opção traria antes de clicar."""
    filtros = dict(
        date_from=date_from, date_to=date_to, origem=origem, canal=canal,
        campanha_midia=campanha_midia, status=status, perception=perception,
        modalidade=modalidade, conversion_point=conversion_point, lost_reason=lost_reason,
        team=team, search=search, vencidos=vencidos, renutricao=renutricao,
        sem_renutricao=sem_renutricao, stale_days=stale_days, estrito=estrito,
        vidas=vidas, faixa_etaria=faixa_etaria, plano=plano,
    )

    def base(**sem):
        bq, _, _ = _report_base_query(db, current_user, **{**filtros, **sem})
        return bq

    def agrupar(coluna, **sem):
        rows = base(**sem)(db.query(coluna, func.count(Lead.id))).group_by(coluna).all()
        return [(k, n) for k, n in rows]

    out: dict = {}

    st: dict = {}
    for k, n in agrupar(func.lower(Lead.status), status=None):
        st[k or ""] = st.get(k or "", 0) + n
    out["status"] = st

    out["perception"] = {k or "": n for k, n in agrupar(Lead.perception, perception=None)}
    out["canal"] = {k: n for k, n in agrupar(Lead.origin, canal=None) if k}
    out["team"] = {k: n for k, n in agrupar(Lead.team, team=None) if k}
    out["lost_reason"] = {k: n for k, n in agrupar(Lead.lost_reason, lost_reason=None) if k}

    mod: dict = {}
    for k, n in agrupar(Lead.modalidade, modalidade=None):
        chave = "Não informado" if not (k or "").strip() else ("PME" if k in ("PME", "Empresarial") else k)
        mod[chave] = mod.get(chave, 0) + n
    out["modalidade"] = mod

    out["conversion_point"] = {}
    for k, n in agrupar(func.lower(Lead.conversion_point), conversion_point=None):
        if k:
            out["conversion_point"][k] = out["conversion_point"].get(k, 0) + n

    camp: dict = {}
    for k, n in agrupar(func.lower(func.coalesce(Lead.campanha_midia, "")), campanha_midia=None):
        chave = (k or "").strip() or "sem campanha"
        camp[chave] = camp.get(chave, 0) + n
    out["campanha"] = camp

    out["plano"] = {k: n for k, n in agrupar(_plano_categoria(), plano=None) if k}

    # Operador: casa com a origem do lead OU com o dono da renutrição (ver
    # _origem_clause) -- um lead conta pros dois nomes quando são diferentes
    ops: dict = {}
    if not needs_own_origin_filter(current_user):
        q = (
            db.query(Lead.origin, User.first_name, User.username, func.count(Lead.id))
            .select_from(Lead)
            .outerjoin(User, User.id == Lead.renutricao_owner_id)
        )
        for orig, fn, un, n in base(origem=None)(q).group_by(Lead.origin, User.first_name, User.username).all():
            for nome in {x for x in (orig, fn or un) if x}:
                ops[nome] = ops.get(nome, 0) + n
    out["operador"] = ops

    # Vidas / Faixa etária: calculadas em Python (3 fontes de dado)
    def perfis(**sem):
        rows = base(**sem)(db.query(Lead.vidas, Lead.ages_raw, Lead.notes)).all()
        return [perfil_lead(v, a, nt) for v, a, nt in rows]

    def conta_vidas(ps):
        c: dict = {}
        for vv, _i, _f in ps:
            b = vidas_bucket(vv)
            c[b] = c.get(b, 0) + 1
        return c

    def conta_faixas(ps):
        c: dict = {}
        for _v, _i, faixas in ps:
            for f in (set(faixas) or {"sem"}):
                c[f] = c.get(f, 0) + 1
        return c

    if not vidas and not faixa_etaria:
        ps = perfis()
        out["vidas"], out["faixa_etaria"] = conta_vidas(ps), conta_faixas(ps)
    else:
        out["vidas"] = conta_vidas(perfis(vidas=None))
        out["faixa_etaria"] = conta_faixas(perfis(faixa_etaria=None))

    out["renutricao"] = {
        "em": base(renutricao=True, sem_renutricao=False)(db.query(func.count(Lead.id))).scalar() or 0,
        "fora": base(renutricao=False, sem_renutricao=True)(db.query(func.count(Lead.id))).scalar() or 0,
    }
    return out


@router.get("/users", response_model=List[OperatorInfo])
def list_operators(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_view_all(current_user):
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    rows = db.query(User).filter(User.is_active.is_(True)).order_by(User.first_name).all()
    return [OperatorInfo(id=r.id, name=r.first_name or r.username) for r in rows]


@router.get("/leads/origins", response_model=List[str])
def list_origins(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(Lead.origin)
        .filter(Lead.origin.isnot(None), Lead.origin != "")
        .distinct()
        .order_by(Lead.origin)
        .all()
    )
    origins = {r.origin for r in rows}
    # origens fixas, disponíveis mesmo sem nenhum lead ainda usar (sem duplicar
    # grafia diferente já existente, ex: "Whatsapp" x "WhatsApp")
    existentes = {o.strip().lower() for o in origins}
    for fixa in ("ADM", "WhatsApp", "Carteira"):
        if fixa.lower() not in existentes:
            origins.add(fixa)
    # donos de renutrição (ex: Pamela) — nunca aparecem como origem, mas dá pra
    # filtrar os leads deles pelo mesmo campo (ver _origem_clause)
    owner_rows = (
        db.query(User.first_name, User.username)
        .join(Lead, Lead.renutricao_owner_id == User.id)
        .distinct()
        .all()
    )
    for fn, un in owner_rows:
        origins.add(fn or un)
    return sorted(origins)


@router.get("/leads/origins/split")
def list_origins_split(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mesma lista de /leads/origins, separada pro Relatório: "operadores" é
    quem é usuário do sistema (nome/usuário, ativo ou não); o resto
    (Instagram, Meta Ads, Orgânico...) vai pra "origens"."""
    origins = list_origins(current_user, db)
    # ex-operadores que seguem como origem nos leads antigos, sem usuário que bata o nome
    # (e "ADM", lead lançado pela administração)
    people = {"adm", "anny", "clara", "emily", "gabrieli", "guilherme", "kauany", "leticia", "livia", "maria eduarda", "pedro", "rodolfo"}
    for fn, ln, un in db.query(User.first_name, User.last_name, User.username).all():
        for v in (fn, un, f"{fn or ''} {ln or ''}"):
            if v and v.strip():
                people.add(v.strip().lower())
    operadores = [o for o in origins if o.strip().lower() in people]
    return {"operadores": operadores, "origens": [o for o in origins if o not in operadores]}


@router.get("/leads/campanhas-midia", response_model=List[str])
def list_campanhas_midia(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # Google e Meta sempre aparecem; outras entram quando alguem digita na ficha
    rows = db.query(Lead.campanha_midia).filter(Lead.campanha_midia.isnot(None), Lead.campanha_midia != "").distinct().all()
    opts = {"Google", "Meta"}
    for (c,) in rows:
        if c.strip().lower() not in {o.lower() for o in opts}:
            opts.add(c.strip())
    return sorted(opts)


@router.get("/leads/conversion-points", response_model=List[str])
def list_conversion_points(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(Lead.conversion_point)
        .filter(Lead.conversion_point.isnot(None), Lead.conversion_point != "")
        .all()
    )
    # normaliza aqui (na fonte da lista), nao so' na exibicao dos relatorios --
    # senao grafias diferentes do mesmo rotulo (ex: "Campanha Whatsapp" e
    # "Campanha WhatsApp") continuam aparecendo como duas opcoes no seletor da
    # ficha, e a pessoa cadastrando escolhe uma delas ao acaso.
    points = sorted({normalize_conversion_point(r.conversion_point) for r in rows})
    # opcoes fixas, disponiveis mesmo sem nenhum lead ainda usar esse valor
    for fixed in ("Adm", "SMS", "Meta SulAmerica - Campinas", "Meta Amil - BH", "Meta Porto - SP",
                  "Meta SulAmerica - SP"):
        if fixed not in points:
            points.append(fixed)
    points.sort()
    return points


@router.get("/leads/lost-reasons", response_model=List[str])
def list_lost_reasons(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_view_all(current_user):
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    rows = (
        db.query(Lead.lost_reason)
        .filter(Lead.lost_reason.isnot(None), Lead.lost_reason != "")
        .distinct()
        .order_by(Lead.lost_reason)
        .all()
    )
    return [r.lost_reason for r in rows]


MODALIDADES_FIXAS = ("PME", "PF", "PJ", "Adesão", "Odonto", "Odonto PF", "Odonto PME", "Premiação")


@router.get("/leads/modalidades", response_model=List[str])
def list_modalidades(
    current_user: User = Depends(get_current_user),
):
    return list(MODALIDADES_FIXAS)


@router.get("/leads/operadoras-emissao", response_model=List[str])
def list_operadoras_emissao(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return get_operadoras(db)


@router.get("/leads/motivos-perda")
def list_motivos_perda(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Motivos de perda cadastrados, com `ativo` (a ficha mostra so' os ativos)."""
    return get_motivos(db)


class MotivoPerdaItem(BaseModel):
    nome: str
    ativo: bool = True


class MotivosPerdaRequest(BaseModel):
    motivos: List[MotivoPerdaItem]


@router.put("/leads/motivos-perda")
def salvar_lista_motivos_perda(
    body: MotivosPerdaRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lista de motivos de perda (so' admin). Nao altera leads ja' marcados."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    vistos: set[str] = set()
    motivos: list[dict] = []
    for m in body.motivos:
        nome = (m.nome or "").strip()
        if not nome:
            continue
        if len(nome) > MOTIVO_NOME_MAX:
            raise HTTPException(status_code=422, detail=f"Nome muito longo (máx. {MOTIVO_NOME_MAX} caracteres): {nome[:20]}…")
        if nome.lower() in vistos:
            raise HTTPException(status_code=422, detail=f'"{nome}" está repetido na lista')
        vistos.add(nome.lower())
        motivos.append({"nome": nome, "ativo": bool(m.ativo)})
    if not any(m["ativo"] for m in motivos):
        raise HTTPException(status_code=422, detail="Deixe ao menos um motivo ativo")
    if len(motivos) > MOTIVOS_LISTA_MAX:
        raise HTTPException(status_code=422, detail=f"No máximo {MOTIVOS_LISTA_MAX} motivos")
    salvar_motivos(db, motivos)
    return motivos


@router.get("/leads/categorias", response_model=List[str])
def list_categorias(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Sugestoes pro campo Categoria da janela de emissao: as ja' usadas na ficha."""
    rows = db.query(Lead.categoria).filter(Lead.categoria.isnot(None), Lead.categoria != "").distinct().all()
    return sorted({r[0].strip() for r in rows if r[0] and r[0].strip()}, key=str.lower)


@router.get("/leads/{lead_id}", response_model=LeadReportItem)
def get_lead(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    show_fin = can_see_financials(current_user)
    ren_nome = None
    if lead.renutricao_owner_id:
        _o = db.query(User).filter(User.id == lead.renutricao_owner_id).first()
        if _o:
            ren_nome = _o.first_name or _o.username
    dup_nome = None
    if lead.duplicado_de_id:
        dup_nome = db.query(Lead.name).filter(Lead.id == lead.duplicado_de_id).scalar()
    data_emissao = data_ativacao = None
    if show_fin:
        data_emissao = db.query(func.max(LeadEmissao.enviado_em)).filter(LeadEmissao.lead_id == lead.id).scalar()
        data_ativacao = db.query(func.min(LeadStatusHistory.changed_at)).filter(
            LeadStatusHistory.lead_id == lead.id,
            LeadStatusHistory.to_status.in_(("waiting_billing", "sale_performed")),
        ).scalar()
    return LeadReportItem(
        data_emissao=data_emissao, data_ativacao=data_ativacao,
        duplicado_de_id=lead.duplicado_de_id, duplicado_de_nome=dup_nome,
        vidas=lead.vidas, ages_raw=lead.ages_raw,
        id=lead.id, name=lead.name, email=lead.email, phone=lead.phone,
        company=lead.company, titular_menor=lead.titular_menor, attendant=lead.attendant,
        origem=lead.origin, conversion_point=lead.conversion_point,
        base=extract_base(lead.notes),
        status=lead.status, perception=lead.perception,
        value_potential=float(lead.value_potential) if lead.value_potential is not None else None,
        receita_real_recebida=float(lead.receita_real_recebida) if show_fin and lead.receita_real_recebida is not None else None,
        receita_real_a_receber=float(lead.receita_real_a_receber) if show_fin and lead.receita_real_a_receber is not None else None,
        receita_titular=lead.receita_titular if show_fin else None,
        receita_promotora=lead.receita_promotora if show_fin else None,
        receita_modalidade=lead.receita_modalidade if show_fin else None,
        receita_operadora=lead.receita_operadora if show_fin else None,
        receita_categoria=lead.receita_categoria if show_fin else None,
        receita_data_venda=lead.receita_data_venda if show_fin else None,
        data_venda=lead.receita_data_venda,
        categoria=lead.categoria,
        receita_origem=lead.receita_origem if show_fin else None,
        aviso_previo=bool(lead.aviso_previo) if show_fin else False,
        data_faturamento_previsto=lead.data_faturamento_previsto if show_fin else None,
        visibility_tag=lead.visibility_tag,
        is_renutrucao=bool(lead.is_renutrucao),
        renutricao_owner_id=lead.renutricao_owner_id,
        renutricao_owner_nome=ren_nome,
        campanha_canal=lead.campanha_canal,
        campanha_status=lead.campanha_status,
        retrabalhado_em=lead.retrabalhado_em,
        lost_reason=lead.lost_reason, lost_message=lead.lost_message,
        modalidade=lead.modalidade, current_plan=lead.current_plan,
        operadoras_enviadas=lead.operadoras_enviadas, celular_cor=lead.celular_cor, campanha_midia=lead.campanha_midia, document=lead.document,
        tracking_campaign=lead.tracking_campaign, tracking_medium=lead.tracking_medium,
        tracking_term=lead.tracking_term, tracking_format=lead.tracking_format,
        fbclid=lead.fbclid, gclid=lead.gclid,
        lgpd_processing_opt_in=lead.lgpd_processing_opt_in,
        lgpd_communication_opt_in=lead.lgpd_communication_opt_in,
        first_interaction_at=lead.first_interaction_at, last_interaction_at=lead.last_interaction_at,
        team=lead.team,
        created_at=lead.created_at, updated_at=lead.updated_at,
    )


@router.post("/leads/{lead_id}/status", response_model=StatusUpdateResponse)
def update_lead_status(
    lead_id: str,
    body: StatusUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    _concluir_agendamento_vencido(db, lead.id, current_user)
    prev_status = lead.status
    actor = current_user.first_name or current_user.username
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    if body.status == "emissao":
        operadora = (body.operadora or "").strip()
        if operadora not in get_operadoras(db):
            raise HTTPException(status_code=422, detail="Selecione a operadora da emissão")
        valor = body.valor_contrato if body.valor_contrato is not None else lead.value_potential
        obs = (body.observacao or "").strip() or None
        promotora = (body.promotora or "").strip()[:120] or None
        if not promotora:  # obrigatoria desde 10/12/2026: o comissionamento casa por promotora
            raise HTTPException(status_code=422, detail="Selecione a promotora da emissão")
        # dados do contrato: vao pro envio e, os que a ficha tambem tem, pro lead
        _lim = {"modalidade": 60, "razao_social": 255, "categoria": 255, "acomodacao": 20, "coparticipacao": 20, "reducao_carencia": 5}
        contrato = {k: (getattr(body, k) or "").strip()[:n] or None for k, n in _lim.items()}
        contrato["documento"] = "".join(ch for ch in (body.documento or "") if ch.isdigit())[:20] or None
        contrato = {k: v for k, v in contrato.items() if v is not None}
        for campo_lead, k in (("modalidade", "modalidade"), ("document", "documento"), ("company", "razao_social"), ("categoria", "categoria")):
            if k in contrato:
                setattr(lead, campo_lead, contrato[k])
        # o valor do contrato passa a ser o valor da Negociacao (cotacao) na ficha;
        # a cotacao de antes fica guardada no envio (valor_cotacao)
        cotacao_antes = lead.value_potential
        if body.valor_contrato is not None:
            lead.value_potential = body.valor_contrato
        ja_em_emissao = (prev_status or "").lower() == "emissao"
        if ja_em_emissao:
            # so' corrige operadora/valor do envio atual -- nao conta um envio novo.
            # Lead que ja' estava em Emissao antes deste campo existir (sem linha):
            # cria a linha com a data/autor da entrada real no status, pra nao virar
            # "enviado hoje" so' porque alguem preencheu a operadora agora.
            row = (
                db.query(LeadEmissao).filter(LeadEmissao.lead_id == lead.id)
                .order_by(LeadEmissao.enviado_em.desc()).first()
            )
            if row is None:
                entrada = (
                    db.query(LeadStatusHistory)
                    .filter(LeadStatusHistory.lead_id == lead.id, LeadStatusHistory.to_status == "emissao")
                    .order_by(LeadStatusHistory.changed_at.desc()).first()
                )
                row = LeadEmissao(
                    lead_id=lead.id, valor_cotacao=cotacao_antes,
                    enviado_por=(entrada.changed_by if entrada else None) or actor,
                    enviado_em=(entrada.changed_at if entrada and entrada.changed_at else now),
                )
                db.add(row)
            row.operadora = operadora
            row.valor = valor
            # observacao da emissao vira anotacao na ficha (so' se mudou, pra nao repetir ao reabrir a janela)
            if obs and obs != row.observacao:
                db.add(LeadNote(lead_id=lead.id, user_id=current_user.id, content=obs))
            row.observacao = obs
            if promotora:  # campo vazio ao reabrir a janela nao apaga a promotora ja' definida
                row.promotora = promotora
            for k, v in contrato.items():
                setattr(row, k, v)
            lead.updated_at = now
            db.commit()
            return StatusUpdateResponse(success=True, lead_id=lead.id, status=lead.status)
        db.add(LeadEmissao(
            lead_id=lead.id, operadora=operadora, valor=valor, valor_cotacao=cotacao_antes,
            observacao=obs, promotora=promotora, enviado_por=actor, user_id=current_user.id, enviado_em=now,
            **contrato,
        ))
        if obs:  # observacao da emissao vira anotacao na ficha
            db.add(LeadNote(lead_id=lead.id, user_id=current_user.id, content=obs))

    lead.status = body.status
    if body.lost_reason is not None:
        lead.lost_reason = body.lost_reason.strip() or None
    lead.updated_at = now
    history = LeadStatusHistory(
        lead_id=lead.id,
        from_status=prev_status,
        to_status=body.status,
        changed_at=lead.updated_at,
        changed_by=actor,
    )
    db.add(history)

    # "proposta enviada" agenda automaticamente um retorno 2 dias UTEIS depois
    # (pula fim de semana e feriado nacional, contando no calendario de
    # Brasilia), no mesmo horario -- nao chama create_schedule() porque ela
    # tambem bumpa o status pra "qualificado", o que desfaria o status que
    # acabamos de setar.
    if (body.status or "").strip().lower() in ("proposta", "proposal_sent", "proposal sent"):
        db.query(LeadSchedule).filter(
            LeadSchedule.lead_id == lead.id, LeadSchedule.is_active.is_(True)
        ).update({"is_active": False})
        db.add(LeadSchedule(
            lead_id=lead.id,
            scheduled_at=_fora_do_expediente_para_9h(_mais_dois_dias_uteis(now)),
            created_by=actor,
        ))

    db.commit()
    return StatusUpdateResponse(success=True, lead_id=lead.id, status=lead.status)


@router.post("/leads/{lead_id}/retrabalhar", response_model=RetrabalharResponse)
def retrabalhar_lead(
    lead_id: str,
    body: RetrabalharRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reativa um lead parado/cancelado: mantem created_at intacto (historico real),
    mas marca retrabalhado_em com a data informada (ou a data/hora atual, se omitida)
    — os relatorios de captacao por periodo passam a contar esse lead na data do
    retrabalho, nao na original."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if body.data_retrabalho:
        try:
            retrabalhado_em, _ = br_date_to_utc_range(body.data_retrabalho)
        except ValueError:
            raise HTTPException(status_code=400, detail="Data inválida, use o formato AAAA-MM-DD")
    else:
        retrabalhado_em = now

    prev_status = lead.status
    lead.retrabalhado_em = retrabalhado_em
    lead.status = "novo"
    lead.is_renutrucao = True
    lead.updated_at = now

    db.add(LeadStatusHistory(
        lead_id=lead.id,
        from_status=prev_status,
        to_status="novo",
        changed_at=now,
        changed_by=current_user.first_name or current_user.username,
    ))
    db.add(LeadNote(
        lead_id=lead.id,
        user_id=current_user.id,
        content=f"Lead retrabalhado — reativado por {current_user.first_name or current_user.username}",
    ))
    db.commit()
    db.refresh(lead)
    return RetrabalharResponse(success=True, lead_id=lead.id, status=lead.status, retrabalhado_em=lead.retrabalhado_em)


@router.post("/leads/renutricao-import/preview", response_model=RenutricaoPreviewResponse)
def preview_renutricao_import(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Le a planilha (Nome, Telefone, Modalidade, Data de reativacao), casa
    cada linha com um lead pelo telefone e devolve o resultado -- nao grava
    nada no banco ainda (conferencia antes de aplicar)."""
    content = file.file.read()
    try:
        rows = renutricao_import.parse_and_match(db, file.filename or "", content)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    matched = sum(1 for r in rows if r["match_status"] == "ok")
    return RenutricaoPreviewResponse(
        rows=rows, total=len(rows), matched=matched, unmatched=len(rows) - matched,
    )


@router.post("/leads/renutricao-import/confirm", response_model=RenutricaoConfirmResponse)
def confirm_renutricao_import(
    body: RenutricaoConfirmRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Aplica a reativacao em lote nos leads ja conferidos na etapa de
    preview -- so grava retrabalhado_em/is_renutrucao, o status atual de
    cada lead e' preservado (diferente do retrabalhar de um lead so, que
    tambem reabre o status pra 'novo')."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    updated = 0
    for item in body.items:
        lead = db.query(Lead).filter(Lead.id == item.lead_id).first()
        if not lead:
            continue
        try:
            retrabalhado_em, _ = br_date_to_utc_range(item.data_reativacao)
        except ValueError:
            continue
        lead.retrabalhado_em = retrabalhado_em
        lead.is_renutrucao = True
        lead.updated_at = now
        db.add(LeadNote(
            lead_id=lead.id,
            user_id=current_user.id,
            content=f"Renutrição importada em lote por {current_user.first_name or current_user.username}",
        ))
        updated += 1
    db.commit()
    return RenutricaoConfirmResponse(success=True, updated=updated)


@router.post("/leads/renutricao/assign", response_model=RenutricaoAssignResponse)
def assign_renutricao(
    body: RenutricaoAssignRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Atribui um lote de leads a um usuario (dono). Com is_renutrucao=True
    marca a tag de renutricao e so leads em "venda nao realizada" sao
    candidatos -- qualquer outro status (`conflicts`) significa negociacao em
    andamento; aviso suave se teve interacao nos ultimos 30 dias; force_ids
    passa por cima. Com is_renutrucao=False atribui direto (sem checagem) e
    limpa a tag se o lead ja tinha. Admin ou coordenador."""
    if current_user.role not in ("admin", "coordenador"):
        raise HTTPException(status_code=403, detail="Apenas administradores podem atribuir renutrição")
    owner = db.query(User).filter(User.id == body.owner_id).first()
    if not owner:
        raise HTTPException(status_code=404, detail="Usuário de destino não encontrado")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    _SALE_NOT_PERFORMED = {"sale_not_performed", "sale not performed"}
    _STATUS_PT = {
        "novo": "novo", "new": "novo", "pending": "pendente", "aguardando_dados": "aguardando dados", "sem_retorno": "sem retorno",
        "qualificado": "agendado", "qualified": "agendado", "scheduled": "agendado",
        "proposal_sent": "proposta enviada", "proposta": "proposta enviada",
        "pendencia": "pendência", "documentacao_pendente": "documentação pendente", "emissao": "emissão",
        "waiting_billing": "aguardando faturamento", "sale_performed": "venda realizada",
        "fechado": "fechado", "closed": "fechado", "won": "ganho", "convertido": "convertido",
    }

    def _conflict(lead: Lead):
        st = (lead.status or "").strip().lower()
        if st not in _SALE_NOT_PERFORMED:
            label = _STATUS_PT.get(st, lead.status or "sem status")
            return f"está em negociação ({label})"
        ref = lead.last_interaction_at or lead.updated_at
        if ref is not None:
            dias = (now - ref).days
            if dias < 30:
                return f"venda não realizada, mas com atividade há {dias} dia{'s' if dias != 1 else ''}"
        return None

    force = set(body.force_ids)
    assigned = 0
    _recebidos: list = []
    conflicts: list = []
    _owner_label = owner.first_name or owner.username
    _admin_label = current_user.first_name or current_user.username
    for lead in db.query(Lead).filter(Lead.id.in_(body.lead_ids)).all():
        # checagem de conflito só na 1ª entrada em renutrição — trocar o dono de
        # um lead que já está em renutrição é livre (não é "roubar" lead ativo).
        if body.is_renutrucao and not lead.is_renutrucao:
            reason = _conflict(lead)
            if reason and lead.id not in force:
                conflicts.append(RenutricaoAssignConflict(lead_id=lead.id, name=lead.name, reason=reason))
                continue
        # Só marca a posse. NÃO mexe em retrabalhado_em nem updated_at: atribuir
        # não é reativar -- o lead só volta a contar como captação do período
        # quando a pessoa clica em "retrabalhar lead" (endpoint retrabalhar_lead).
        lead.renutricao_owner_id = owner.id
        # quem recebe o lead passa a ser a atendente dele (ela é dona E atende os
        # próprios leads -- diferente do modelo SDR, onde Julia atende tudo)
        lead.attendant = _owner_label
        if body.is_renutrucao:
            lead.is_renutrucao = True
            note = f"Renutrição atribuída a {_owner_label} por {_admin_label}"
        else:
            was_renu = bool(lead.is_renutrucao)
            lead.is_renutrucao = False
            note = (
                f"Tag de renutrição removida; lead segue atribuído a {_owner_label} (por {_admin_label})"
                if was_renu else
                f"Lead atribuído a {_owner_label} por {_admin_label}"
            )
        db.add(LeadNote(lead_id=lead.id, user_id=current_user.id, content=note))
        assigned += 1
        _recebidos.append(lead)

    # sino de quem recebeu: 1 aviso por lote (não 1 por lead), senão um lote de
    # 50 leads vira 50 linhas no sino
    _tipo = "de renutrição " if body.is_renutrucao else ""
    if len(_recebidos) == 1:
        notificar(db, owner.id, current_user, f"{_recebidos[0].name} — lead {_tipo}atribuído a você por {_admin_label}", _recebidos[0].id)
    elif _recebidos:
        notificar(db, owner.id, current_user, f"{len(_recebidos)} leads {_tipo}atribuídos a você por {_admin_label}")
    db.commit()
    return RenutricaoAssignResponse(assigned=assigned, conflicts=conflicts)


@router.post("/leads/{lead_id}/remover-atribuicao")
def remover_atribuicao(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Limpa a atribuição de renutrição: zera `renutricao_owner_id` e a tag
    `is_renutrucao`. O lead volta a ser "solto" — o sync do Followize deixa de
    pular ele e ele deixa de contar pra posse de ninguém. Só admin."""
    if not _is_admin(current_user):
        raise HTTPException(status_code=403, detail="Apenas administradores podem remover atribuição")
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    if lead.renutricao_owner_id or lead.is_renutrucao:
        lead.renutricao_owner_id = None
        lead.is_renutrucao = False
        db.add(LeadNote(
            lead_id=lead.id, user_id=current_user.id,
            content=f"Atribuição de renutrição removida por {current_user.first_name or current_user.username}.",
        ))
        db.commit()
    return {"success": True, "lead_id": lead_id}


@router.post("/leads/{lead_id}/info", response_model=LeadInfoUpdateResponse)
def update_lead_info(
    lead_id: str,
    body: LeadInfoUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    _concluir_agendamento_vencido(db, lead.id, current_user)

    # Rastro da edicao, como nota: nome, empresa, CPF/CNPJ e telefone sempre, de qualquer
    # usuario (dados de identificacao do cliente). Coordenador enxerga e edita
    # a base inteira (fora da propria carteira) -- dele registra todos os campos.
    _is_coord = current_user.role == "coordenador"
    _labels = {
        "name": "Nome", "company": "Empresa", "titular_menor": "Titular Menor", "email": "E-mail", "phone": "Telefone",
        "attendant": "Atendente", "document": "Documento", "origin": "Origem",
        "modalidade": "Modalidade", "conversion_point": "Ponto de conversão",
        "perception": "Temperatura", "visibility_tag": "Tag de visibilidade",
        "operadoras_enviadas": "Operadoras enviadas", "celular_cor": "Celular", "campanha_midia": "Campanha", "current_plan": "Plano atual",
        "value_potential": "Valor potencial", "vidas": "Vidas", "ages_raw": "Idades",
    } if _is_coord else {"name": "Nome", "company": "Empresa", "document": "CPF/CNPJ", "phone": "Telefone"}
    _before = {f: getattr(lead, f) for f in _labels}

    if body.name is not None and body.name.strip():
        lead.name = body.name.strip()
    if body.company is not None:
        lead.company = body.company.strip() or None
    if body.titular_menor is not None:
        lead.titular_menor = body.titular_menor.strip() or None
    if body.email is not None:
        lead.email = body.email.strip() or None
    if body.phone is not None:
        lead.phone = body.phone.strip() or None
    if body.attendant is not None:
        _prev_attendant = lead.attendant
        lead.attendant = body.attendant.strip() or None
        # trocar o atendente (admin/coordenador) passa a posse do lead pra
        # essa pessoa -- só o texto não bastava: Pipeline, Fluxo e KPIs olham
        # origin/renutricao_owner_id, entao o lead sumia pra nova atendente.
        # Só transfere se o nome bater com exatamente UMA conta ativa.
        if (
            lead.attendant
            and (lead.attendant or "").lower() != (_prev_attendant or "").strip().lower()
            and (_is_admin(current_user) or current_user.role == "coordenador")
        ):
            _alvo = lead.attendant.lower()
            _contas = (
                db.query(User)
                .filter(User.is_active.is_(True), or_(func.lower(User.first_name) == _alvo, func.lower(User.username) == _alvo))
                .all()
            )
            if len(_contas) == 1:
                lead.attendant = _contas[0].first_name or lead.attendant  # grafia do cadastro
            if len(_contas) == 1 and lead.renutricao_owner_id != _contas[0].id:
                lead.renutricao_owner_id = _contas[0].id
                db.add(LeadNote(
                    lead_id=lead.id, user_id=current_user.id,
                    content=f"Lead transferido para {lead.attendant} (atendente alterado por {current_user.first_name or current_user.username}).",
                ))
                notificar(
                    db, _contas[0].id, current_user,
                    f"{lead.name} — lead transferido para você por {current_user.first_name or current_user.username}", lead.id,
                )
    if body.document is not None:
        lead.document = body.document.strip() or None
    if body.origin is not None:
        lead.origin = body.origin.strip() or None
    if body.modalidade is not None:
        lead.modalidade = body.modalidade.strip() or None
    if body.conversion_point is not None:
        lead.conversion_point = body.conversion_point.strip() or None
    if body.perception is not None:
        lead.perception = body.perception.strip() or None
    if body.created_at is not None:
        if not _is_admin(current_user):
            raise HTTPException(status_code=403, detail="Apenas administradores podem alterar a data de criação do lead")
        try:
            new_created_at, _ = br_date_to_utc_range(body.created_at)
        except ValueError:
            raise HTTPException(status_code=400, detail="Data inválida, use o formato AAAA-MM-DD")
        # lead do passado: desloca o historico de status junto (mesmo delta), pra nao
        # ficar com "criado ha X meses" seguido de "virou Novo/Fechado hoje"
        delta = new_created_at - lead.created_at
        lead.created_at = new_created_at
        for h in db.query(LeadStatusHistory).filter(LeadStatusHistory.lead_id == lead.id).all():
            h.changed_at = h.changed_at + delta
    if body.visibility_tag is not None:
        lead.visibility_tag = body.visibility_tag.strip() or None
    if body.operadoras_enviadas is not None:
        lead.operadoras_enviadas = body.operadoras_enviadas.strip() or None
    if body.celular_cor is not None:
        lead.celular_cor = body.celular_cor.strip() or None
    if body.campanha_midia is not None:
        lead.campanha_midia = body.campanha_midia.strip() or None
    if body.current_plan is not None:
        lead.current_plan = body.current_plan.strip() or None
    if body.value_potential is not None:
        lead.value_potential = body.value_potential
    if body.vidas is not None:
        lead.vidas = parse_vidas(body.vidas)
    if body.ages_raw is not None:
        lead.ages_raw = parse_idades(body.ages_raw)

    changes = [
        f"{label}: '{_before[field] or '—'}' → '{getattr(lead, field) or '—'}'"
        for field, label in _labels.items()
        if _before[field] != getattr(lead, field)
    ]
    if changes:
        db.add(LeadNote(
            lead_id=lead.id, user_id=current_user.id,
            content=f"Ficha editada por {current_user.first_name or current_user.username}{' (coordenador)' if _is_coord else ''}: " + "; ".join(changes),
        ))

    db.commit()
    return LeadInfoUpdateResponse(
        success=True, lead_id=lead.id, name=lead.name,
        company=lead.company, titular_menor=lead.titular_menor, email=lead.email, phone=lead.phone, attendant=lead.attendant,
        document=lead.document, origin=lead.origin, modalidade=lead.modalidade,
        conversion_point=lead.conversion_point, perception=lead.perception,
        created_at=lead.created_at, visibility_tag=lead.visibility_tag,
        operadoras_enviadas=lead.operadoras_enviadas,
        celular_cor=lead.celular_cor,
        campanha_midia=lead.campanha_midia,
        current_plan=lead.current_plan,
        value_potential=float(lead.value_potential) if lead.value_potential is not None else None,
        vidas=lead.vidas, ages_raw=lead.ages_raw,
    )


def _recalc_receita_from_parcelas(db: Session, lead: Lead) -> None:
    parcelas = db.query(LeadParcela).filter(LeadParcela.lead_id == lead.id).all()
    lead.receita_real_recebida = sum((p.valor for p in parcelas if p.status == "recebido"), 0)
    lead.receita_real_a_receber = sum((p.valor for p in parcelas if p.status == "a_receber"), 0)


def _parse_date_or_none(s: str | None) -> datetime | None:
    if not s or not s.strip():
        return None
    try:
        return br_date_to_utc_range(s.strip())[0]
    except ValueError:
        raise HTTPException(status_code=400, detail="Data inválida, use o formato AAAA-MM-DD")


@router.post("/leads/{lead_id}/receita", response_model=LeadReceitaUpdateResponse)
def update_lead_receita(
    lead_id: str,
    body: LeadReceitaUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lanca dados gerais de receita direto na Ficha do Lead (fora da planilha).
    Marca receita_origem='manual', o que blinda o lead do sync automatico —
    se ele depois aparecer na planilha com status valido, ela reassume o controle."""
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Acesso negado")
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    if body.titular is not None:
        lead.receita_titular = body.titular.strip() or None
    if body.promotora is not None:
        lead.receita_promotora = body.promotora.strip() or None
    if body.modalidade is not None:
        lead.receita_modalidade = body.modalidade.strip() or None
    if body.operadora is not None:
        lead.receita_operadora = body.operadora.strip() or None
    if body.categoria is not None:
        lead.receita_categoria = body.categoria.strip() or None
    if body.data_venda is not None:
        lead.receita_data_venda = _parse_date_or_none(body.data_venda)
    lead.receita_origem = "manual"
    db.commit()
    return LeadReceitaUpdateResponse(
        success=True, lead_id=lead.id, receita_origem=lead.receita_origem,
        receita_titular=lead.receita_titular, receita_promotora=lead.receita_promotora,
        receita_modalidade=lead.receita_modalidade, receita_operadora=lead.receita_operadora,
        receita_categoria=lead.receita_categoria, receita_data_venda=lead.receita_data_venda,
        receita_real_recebida=float(lead.receita_real_recebida) if lead.receita_real_recebida is not None else None,
        receita_real_a_receber=float(lead.receita_real_a_receber) if lead.receita_real_a_receber is not None else None,
    )


@router.get("/leads/{lead_id}/parcelas", response_model=ParcelasListResponse)
def list_lead_parcelas(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Acesso negado")
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    parcelas = (
        db.query(LeadParcela)
        .filter(LeadParcela.lead_id == lead.id)
        .order_by(LeadParcela.numero.asc().nullsfirst())
        .all()
    )
    return ParcelasListResponse(
        receita_origem=lead.receita_origem,
        receita_real_recebida=float(lead.receita_real_recebida) if lead.receita_real_recebida is not None else None,
        receita_real_a_receber=float(lead.receita_real_a_receber) if lead.receita_real_a_receber is not None else None,
        parcelas=[
            ParcelaResponse(id=p.id, numero=p.numero, valor=float(p.valor), status=p.status, previsao_recebimento=p.previsao_recebimento, descricao=p.descricao)
            for p in parcelas
        ],
    )


@router.post("/leads/{lead_id}/parcelas", response_model=ParcelasListResponse)
def create_lead_parcela(
    lead_id: str,
    body: ParcelaRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Acesso negado")
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    if body.status not in ("recebido", "a_receber"):
        raise HTTPException(status_code=400, detail="Status deve ser 'recebido' ou 'a_receber'")
    previsao = _parse_date_or_none(body.previsao_recebimento)
    descricao = (body.descricao or "").strip() or None
    db.add(LeadParcela(lead_id=lead.id, numero=body.numero, valor=body.valor, status=body.status, previsao_recebimento=previsao, descricao=descricao, manual=True))
    if not descricao:  # sub-linha nao tira o lead do controle da planilha
        lead.receita_origem = "manual"
    db.flush()
    _recalc_receita_from_parcelas(db, lead)
    db.commit()
    return list_lead_parcelas(lead_id, current_user, db)


@router.patch("/leads/{lead_id}/parcelas/{parcela_id}", response_model=ParcelasListResponse)
def update_lead_parcela(
    lead_id: str,
    parcela_id: str,
    body: ParcelaUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Acesso negado")
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    parcela = db.query(LeadParcela).filter(LeadParcela.id == parcela_id, LeadParcela.lead_id == lead.id).first()
    if not parcela:
        raise HTTPException(status_code=404, detail="Parcela não encontrada")
    if body.numero is not None:
        parcela.numero = body.numero
    if body.valor is not None:
        parcela.valor = body.valor
    if body.status is not None:
        if body.status not in ("recebido", "a_receber"):
            raise HTTPException(status_code=400, detail="Status deve ser 'recebido' ou 'a_receber'")
        parcela.status = body.status
    if body.previsao_recebimento is not None:
        parcela.previsao_recebimento = _parse_date_or_none(body.previsao_recebimento)
    if not parcela.descricao:
        lead.receita_origem = "manual"
    _recalc_receita_from_parcelas(db, lead)
    db.commit()
    return list_lead_parcelas(lead_id, current_user, db)


@router.delete("/leads/{lead_id}/parcelas/{parcela_id}", response_model=ParcelasListResponse)
def delete_lead_parcela(
    lead_id: str,
    parcela_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_see_financials(current_user):
        raise HTTPException(status_code=403, detail="Acesso negado")
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    parcela = db.query(LeadParcela).filter(LeadParcela.id == parcela_id, LeadParcela.lead_id == lead.id).first()
    if not parcela:
        raise HTTPException(status_code=404, detail="Parcela não encontrada")
    db.delete(parcela)
    if not parcela.descricao:
        lead.receita_origem = "manual"
    db.flush()
    _recalc_receita_from_parcelas(db, lead)
    db.commit()
    return list_lead_parcelas(lead_id, current_user, db)


@router.post("/leads/{lead_id}/venda", response_model=LeadVendaResponse)
def registrar_venda(
    lead_id: str,
    body: LeadVendaRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Registra o valor final e a data da venda fechada; o valor entra como
    'a receber' ate o faturamento (ver /faturar). Se for "aviso previo"
    (cliente so' paga numa data futura combinada), guarda essa previsao —
    e' so' informativo, nao trava o /faturar, que continua liberado a
    qualquer momento."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    _concluir_agendamento_vencido(db, lead.id, current_user)
    try:
        data_venda, _ = br_date_to_utc_range(body.data_venda)
    except ValueError:
        raise HTTPException(status_code=400, detail="Data inválida, use o formato AAAA-MM-DD")
    data_faturamento_previsto = None
    if body.aviso_previo and body.data_faturamento_previsto:
        try:
            data_faturamento_previsto, _ = br_date_to_utc_range(body.data_faturamento_previsto)
        except ValueError:
            raise HTTPException(status_code=400, detail="Data de faturamento inválida, use o formato AAAA-MM-DD")
    lead.receita_real_a_receber = body.valor
    lead.receita_data_venda = data_venda
    lead.aviso_previo = body.aviso_previo
    lead.data_faturamento_previsto = data_faturamento_previsto
    db.commit()
    return LeadVendaResponse(
        success=True, lead_id=lead.id,
        aviso_previo=lead.aviso_previo, data_faturamento_previsto=lead.data_faturamento_previsto,
    )


@router.post("/leads/{lead_id}/faturar", response_model=LeadFaturarResponse)
def faturar_venda(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Move o valor pendente (a receber) para recebido, concluindo o faturamento."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    _concluir_agendamento_vencido(db, lead.id, current_user)
    pendente = lead.receita_real_a_receber or 0
    lead.receita_real_recebida = (lead.receita_real_recebida or 0) + pendente
    lead.receita_real_a_receber = 0
    db.commit()
    return LeadFaturarResponse(success=True, lead_id=lead.id)


@router.get("/leads/{lead_id}/status-history", response_model=StatusHistoryResponse)
def get_status_history(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(LeadStatusHistory)
        .filter(LeadStatusHistory.lead_id == lead_id)
        .order_by(LeadStatusHistory.changed_at.asc())
        .all()
    )
    return StatusHistoryResponse(history=rows)


@router.delete("/leads/{lead_id}/status-history/{history_id}", response_model=StatusHistoryResponse)
def delete_status_history(
    lead_id: str,
    history_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Remove uma mudanca de status lancada por engano (ou duplicada). Se era a
    mais recente, o lead volta pro status anterior. So' mexe no status --
    dados de venda/emissao lancados junto ficam como estao."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    rows = (
        db.query(LeadStatusHistory)
        .filter(LeadStatusHistory.lead_id == lead.id)
        .order_by(LeadStatusHistory.changed_at.asc())
        .all()
    )
    idx = next((i for i, r in enumerate(rows) if str(r.id) == history_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail="Registro de status não encontrado")
    target = rows[idx]
    if idx == len(rows) - 1:
        prev = rows[idx - 1].to_status if idx > 0 else target.from_status
        if prev:
            lead.status = prev
    else:
        # mantem a cadeia de/para coerente pro evento seguinte
        rows[idx + 1].from_status = target.from_status
    db.delete(target)
    lead.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    return get_status_history(lead_id, current_user, db)


@router.post("/leads/{lead_id}/realign-history", response_model=StatusHistoryResponse)
def realign_lead_history(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Corrige leads do passado cujo historico de status ficou "preso" na data
    de hoje depois que a Data de Criacao foi corrigida antes desse deslocamento
    automatico existir. Desloca todo o historico pelo mesmo delta entre a
    primeira entrada e a Data de Criacao atual, preservando o intervalo entre
    as etapas."""
    if not _is_admin(current_user):
        raise HTTPException(status_code=403, detail="Apenas administradores podem corrigir o histórico")
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    rows = (
        db.query(LeadStatusHistory)
        .filter(LeadStatusHistory.lead_id == lead_id)
        .order_by(LeadStatusHistory.changed_at.asc())
        .all()
    )
    if not rows:
        raise HTTPException(status_code=400, detail="Este lead não tem histórico de status para corrigir")
    delta = lead.created_at - rows[0].changed_at
    for h in rows:
        h.changed_at = h.changed_at + delta
    db.commit()
    return StatusHistoryResponse(history=rows)


@router.get("/leads/{lead_id}/notes", response_model=NotesListResponse)
def get_lead_notes(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(LeadNote, User)
        .outerjoin(User, LeadNote.user_id == User.id)
        .filter(LeadNote.lead_id == lead_id)
        .order_by(LeadNote.created_at.desc())
        .all()
    )
    notes = [
        NoteResponse(
            id=note.id,
            content=note.content,
            user_id=note.user_id,
            created_by=(user.first_name or user.username) if user else "Sistema",
            created_at=note.created_at,
            edited_at=note.edited_at,
            edited_by=note.edited_by,
        )
        for note, user in rows
    ]
    return NotesListResponse(notes=notes)


@router.post("/leads/{lead_id}/schedule", response_model=ScheduleItem)
def create_schedule(
    lead_id: str,
    body: ScheduleCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    _concluir_agendamento_vencido(db, lead.id, current_user)
    db.query(LeadSchedule).filter(
        LeadSchedule.lead_id == lead_id, LeadSchedule.is_active.is_(True)
    ).update({"is_active": False})
    schedule = LeadSchedule(
        lead_id=lead.id,
        scheduled_at=_fora_do_expediente_para_9h(body.scheduled_at),
        created_by=current_user.first_name or current_user.username,
        tipo="virtual" if body.tipo == "virtual" else None,
    )
    db.add(schedule)

    # agendar já avança o status pra "Agendado" -- não existe mais o toggle
    # manual separado, o próprio agendamento é o que qualifica o lead.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if lead.status != "qualificado":
        db.add(LeadStatusHistory(
            lead_id=lead.id, from_status=lead.status, to_status="qualificado",
            changed_at=now, changed_by=current_user.first_name or current_user.username,
        ))
        lead.status = "qualificado"
        lead.updated_at = now

    db.commit()
    db.refresh(schedule)
    return schedule


@router.post("/leads/{lead_id}/reschedule", response_model=ScheduleItem)
def reschedule_lead(
    lead_id: str,
    body: RescheduleRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reagendar arrastando na Agenda (04/12/2026): o agendamento antigo fica
    substituído (inativo, sem conclusão), entra o novo no mesmo tipo e uma
    anotação obrigatória "Reagendado de X para Y". Status do lead não muda.
    Só para o futuro, nunca para trás."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    texto = (body.note or "").strip()
    if not texto:
        raise HTTPException(status_code=422, detail="A anotação é obrigatória para reagendar.")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    novo = _fora_do_expediente_para_9h(body.scheduled_at)
    if novo <= now:
        raise HTTPException(status_code=422, detail="Não é possível reagendar para trás.")
    anterior = db.query(LeadSchedule).filter(
        LeadSchedule.id == body.schedule_id, LeadSchedule.lead_id == lead.id, LeadSchedule.is_active.is_(True)
    ).first()
    if not anterior:
        raise HTTPException(status_code=409, detail="Este agendamento já foi alterado. Atualize a agenda.")

    db.query(LeadSchedule).filter(
        LeadSchedule.lead_id == lead.id, LeadSchedule.is_active.is_(True)
    ).update({"is_active": False})
    quem = current_user.first_name or current_user.username
    schedule = LeadSchedule(lead_id=lead.id, scheduled_at=novo, created_by=quem, tipo=anterior.tipo)
    db.add(schedule)
    de, para = anterior.scheduled_at - BR_OFFSET, novo - BR_OFFSET
    db.add(LeadNote(
        lead_id=lead.id, user_id=current_user.id,
        content=f"Reagendado de {de:%d/%m/%Y %H:%M} para {para:%d/%m/%Y %H:%M}\n{texto}",
    ))
    lead.updated_at = now  # anotar é atuar: a coluna "Atualização" acompanha
    db.commit()
    db.refresh(schedule)
    return schedule


@router.delete("/leads/{lead_id}/schedule", status_code=204)
def cancel_schedule(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    db.query(LeadSchedule).filter(
        LeadSchedule.lead_id == lead_id, LeadSchedule.is_active.is_(True)
    ).update({"is_active": False})
    db.commit()


@router.get("/leads/{lead_id}/schedule-history", response_model=ScheduleHistoryResponse)
def get_schedule_history(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(LeadSchedule)
        .filter(LeadSchedule.lead_id == lead_id)
        .order_by(LeadSchedule.created_at.desc())
        .all()
    )
    return ScheduleHistoryResponse(schedules=rows)


@router.get("/leads/{lead_id}/peek")
def lead_peek(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Resumo compacto pro painel lateral do Relatório de Leads — o que a linha
    NÃO mostra: próximo agendamento, mini-timeline (status + notas + retornos),
    última nota, tempo sem interação / no status atual, posse e negociação."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    prox = (
        db.query(LeadSchedule)
        .filter(LeadSchedule.lead_id == lead_id, LeadSchedule.is_active.is_(True))
        .order_by(LeadSchedule.scheduled_at.asc())
        .first()
    )

    hist = (
        db.query(LeadStatusHistory)
        .filter(LeadStatusHistory.lead_id == lead_id)
        .order_by(LeadStatusHistory.changed_at.desc())
        .limit(6)
        .all()
    )
    notes = (
        db.query(LeadNote, User)
        .outerjoin(User, LeadNote.user_id == User.id)
        .filter(LeadNote.lead_id == lead_id)
        .order_by(LeadNote.created_at.desc())
        .limit(4)
        .all()
    )
    scheds = (
        db.query(LeadSchedule)
        .filter(LeadSchedule.lead_id == lead_id)
        .order_by(LeadSchedule.created_at.desc())
        .limit(3)
        .all()
    )

    timeline = []
    for h in hist:
        if h.changed_at:
            timeline.append({"kind": "status", "at": h.changed_at.isoformat(), "status": h.to_status})
    for n, u in notes:
        if n.created_at:
            txt = (n.content or "").strip()
            timeline.append({
                "kind": "nota", "at": n.created_at.isoformat(),
                "text": txt[:120] + ("…" if len(txt) > 120 else ""),
                "by": (u.first_name or u.username) if u else None,
            })
    for s in scheds:
        if s.created_at:
            timeline.append({"kind": "agendamento", "at": s.created_at.isoformat(), "scheduled_at": s.scheduled_at.isoformat() if s.scheduled_at else None})
    timeline.sort(key=lambda e: e["at"], reverse=True)

    last_touch = lead.last_interaction_at or lead.updated_at or lead.created_at
    # dias de calendário no fuso de Brasília (UTC-3), não blocos de 24h -- senão "ontem" vira "hoje"
    _br = timedelta(hours=3)
    _cal = lambda t: ((now - _br).date() - (t - _br).date()).days
    dias_sem_interacao = _cal(last_touch) if last_touch else None
    dias_no_status = _cal(hist[0].changed_at) if hist and hist[0].changed_at else None

    owner = db.query(User).filter(User.id == lead.renutricao_owner_id).first() if lead.renutricao_owner_id else None
    ultima_nota = None
    if notes:
        n, u = notes[0]
        ultima_nota = {
            "id": str(n.id),
            "text": n.content,
            "by": (u.first_name or u.username) if u else None,
            "at": n.created_at.isoformat() if n.created_at else None,
            "edited_by": n.edited_by,
            # mesma regra de update_lead_note: autor, ou admin/coordenador
            "pode_editar": n.user_id == current_user.id or current_user.role in ("admin", "coordenador"),
        }

    return {
        "agendamento": prox.scheduled_at.isoformat() if prox and prox.scheduled_at else None,
        "ultima_nota": ultima_nota,
        # mesma trava de _assert_renutricao_unlocked: renutrição de outra
        # pessoa só o dono ou admin mexem (o painel esconde "Anotar"/"Editar")
        "pode_anotar": current_user.role != "trafego" and not (lead.renutricao_owner_id and lead.renutricao_owner_id != current_user.id and not _is_admin(current_user)),
        "timeline": timeline[:6],
        "dias_sem_interacao": dias_sem_interacao,
        "dias_no_status": dias_no_status,
        "dono_renutricao": (owner.first_name or owner.username) if owner else None,
        "atendente": lead.attendant,
        "ponto_conversao": lead.conversion_point,
        "plano_atual": lead.current_plan,
        "operadoras": [x.strip() for x in (lead.operadoras_enviadas or "").split(",") if x.strip()],
        "retrabalhado_em": lead.retrabalhado_em.isoformat() if lead.retrabalhado_em else None,
        "lost_reason": lead.lost_reason,
    }


def _scope_own_agenda(q, current_user: User):
    """Restringe uma query LeadSchedule+Lead a agendamentos do proprio usuario --
    so' o perfil 'usuario' e' restrito (leads dele, renutricao dele, agendamento
    que ele criou ou onde e' o attendant). Os demais perfis veem tudo (supervisor/
    comercial ainda passam pelos filtros globais de sessao de equipe/visibilidade)."""
    if current_user.role == "usuario":
        my_name = current_user.first_name or current_user.username
        q = q.filter(or_(
            Lead.origin == my_name,
            Lead.renutricao_owner_id == current_user.id,
            LeadSchedule.created_by == my_name,
            Lead.attendant == my_name,
        ))
    return q


@router.get("/agenda", response_model=AgendaResponse)
def get_agenda(
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        start, _ = br_date_to_utc_range(date_from)
        _, end = br_date_to_utc_range(date_to)
    except ValueError:
        raise HTTPException(status_code=422, detail="Formato de data inválido. Use YYYY-MM-DD.")

    q = (
        db.query(LeadSchedule, Lead)
        .join(Lead, LeadSchedule.lead_id == Lead.id)
        .filter(
            LeadSchedule.is_active.is_(True),
            LeadSchedule.scheduled_at >= start,
            LeadSchedule.scheduled_at < end,
        )
    )
    q = _scope_own_agenda(q, current_user)
    rows = q.order_by(LeadSchedule.scheduled_at.asc()).all()
    items = [
        AgendaItem(
            id=lead.id, name=lead.name, email=lead.email, phone=lead.phone,
            company=lead.company, attendant=lead.attendant, origem=lead.origin,
            conversion_point=lead.conversion_point, status=lead.status,
            perception=lead.perception,
            value_potential=float(lead.value_potential) if lead.value_potential is not None else None,
            current_plan=lead.current_plan,
            created_at=lead.created_at, followize_id=lead.followize_id,
            scheduled_at=sched.scheduled_at, schedule_id=sched.id,
        )
        for sched, lead in rows
    ]
    return AgendaResponse(items=items)


@router.get("/agenda/alerts/count", response_model=AgendaAlertsResponse)
def get_agenda_alerts_count(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_view_all(current_user):
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    _, end_of_today = br_date_to_utc_range(now_br().date())

    overdue = (
        db.query(func.count(LeadSchedule.id))
        .filter(LeadSchedule.is_active.is_(True), LeadSchedule.scheduled_at < now)
        .scalar()
    )
    today = (
        db.query(func.count(LeadSchedule.id))
        .filter(
            LeadSchedule.is_active.is_(True),
            LeadSchedule.scheduled_at >= now,
            LeadSchedule.scheduled_at < end_of_today,
        )
        .scalar()
    )
    return AgendaAlertsResponse(overdue=overdue, today=today)


@router.get("/agenda/alerts", response_model=AgendaAlertsListResponse)
def get_agenda_alerts(
    window_minutes: int = Query(10, ge=1, le=180, description="Janela pra considerar um agendamento 'vencendo' (minutos)"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Agendamentos atrasados ou vencendo nos proximos `window_minutes` -- caixa
    de notificacoes do Dashboard. Mesma visibilidade da /agenda (usuario comum
    so' os proprios; demais perfis, todos)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    due_soon_until = now + timedelta(minutes=window_minutes)
    # retorno vencido so' sai do sino quando alguem mexe na ficha (o operador
    # ve os dele sem limite). Gestao ve a equipe toda: corte de 24h pra nao
    # virar lista de backlog antigo -- o resto segue na Agenda.
    q = (
        db.query(LeadSchedule, Lead)
        .join(Lead, LeadSchedule.lead_id == Lead.id)
        .filter(
            LeadSchedule.is_active.is_(True),
            LeadSchedule.scheduled_at < due_soon_until,
        )
    )
    if current_user.role != "usuario":
        q = q.filter(LeadSchedule.scheduled_at >= now - timedelta(hours=24))
    q = _scope_own_agenda(q, current_user)
    rows = q.order_by(LeadSchedule.scheduled_at.asc()).limit(200).all()

    items = [
        AgendaAlertItem(
            id=lead.id, name=lead.name, email=lead.email, phone=lead.phone,
            company=lead.company, attendant=lead.attendant, origem=lead.origin,
            conversion_point=lead.conversion_point, status=lead.status,
            perception=lead.perception,
            value_potential=float(lead.value_potential) if lead.value_potential is not None else None,
            current_plan=lead.current_plan,
            created_at=lead.created_at, followize_id=lead.followize_id,
            scheduled_at=sched.scheduled_at, schedule_id=sched.id,
            bucket="overdue" if sched.scheduled_at < now else "due_soon",
            vencido_min_uteis=minutos_uteis(sched.scheduled_at, now),
            responsavel=sched.created_by or lead.attendant,
        )
        for sched, lead in rows
    ]
    return AgendaAlertsListResponse(items=items, em_expediente=em_expediente(now))


@router.post("/leads/{lead_id}/notes", response_model=NoteCreateResponse)
def create_lead_note(
    lead_id: str,
    body: NoteCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    _concluir_agendamento_vencido(db, lead.id, current_user)
    note = LeadNote(lead_id=lead.id, user_id=current_user.id, content=body.content)
    db.add(note)
    if 'renutrição' in body.content.lower():
        lead.is_renutrucao = True
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lead.updated_at = now  # anotar é atuar: a coluna "Atualização" acompanha
    retorno = _retorno_por_anotacao(db, lead, current_user, now)
    novo_status = _status_por_anotacao(db, lead, current_user, now)
    db.commit()
    db.refresh(note)
    return NoteCreateResponse(
        success=True, note_id=note.id, created_at=note.created_at,
        retorno_agendado=retorno, status_atualizado=novo_status,
    )


@router.patch("/leads/{lead_id}/notes/{note_id}", response_model=NoteUpdateResponse)
def update_lead_note(
    lead_id: str,
    note_id: str,
    body: NoteUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Edita o texto de uma nota ja' salva. So' o autor, ou admin/coordenador,
    pode editar -- e a edicao fica sinalizada (edited_at/edited_by), nunca
    silenciosa: quem le' a nota sempre ve que ela foi alterada, e por quem."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    _assert_renutricao_unlocked(lead, current_user)
    note = db.query(LeadNote).filter(LeadNote.id == note_id, LeadNote.lead_id == lead.id).first()
    if not note:
        raise HTTPException(status_code=404, detail="Nota não encontrada")
    if note.user_id != current_user.id and current_user.role not in ("admin", "coordenador"):
        raise HTTPException(status_code=403, detail="Você só pode editar suas próprias notas")
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="A nota não pode ficar vazia")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    note.content = content
    note.edited_at = now
    note.edited_by = current_user.first_name or current_user.username
    if 'renutrição' in content.lower():
        lead.is_renutrucao = True
    db.commit()
    return NoteUpdateResponse(success=True, note_id=note.id, edited_at=now)


def _attachment_response(att: LeadAttachment, user: Optional[User]) -> AttachmentResponse:
    return AttachmentResponse(
        id=att.id,
        file_name=att.file_name,
        file_size=att.file_size,
        content_type=att.content_type,
        uploaded_by=(user.first_name or user.username) if user else "Usuário",
        created_at=att.created_at,
    )


@router.get("/leads/{lead_id}/attachments", response_model=AttachmentsListResponse)
def get_lead_attachments(
    lead_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not db.query(Lead.id).filter(Lead.id == lead_id).first():
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    rows = (
        db.query(LeadAttachment, User)
        .outerjoin(User, LeadAttachment.user_id == User.id)
        .filter(LeadAttachment.lead_id == lead_id)
        .order_by(LeadAttachment.created_at.desc())
        .all()
    )
    return AttachmentsListResponse(attachments=[_attachment_response(a, u) for a, u in rows])


@router.post("/leads/{lead_id}/attachments", response_model=AttachmentUploadResponse)
def upload_lead_attachment(
    lead_id: str,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")

    content = file.file.read()
    if len(content) > MAX_ATTACHMENT_SIZE:
        raise HTTPException(status_code=413, detail="Arquivo maior que 25 MB")

    safe_name = os.path.basename(file.filename or "arquivo")
    storage_key = f"leads/{lead_id}/{uuid_lib.uuid4()}-{safe_name}"
    storage_r2.upload_file(storage_key, io.BytesIO(content), file.content_type)

    attachment = LeadAttachment(
        lead_id=lead.id,
        user_id=current_user.id,
        file_name=safe_name,
        file_size=len(content),
        content_type=file.content_type,
        storage_key=storage_key,
    )
    db.add(attachment)
    db.commit()
    db.refresh(attachment)
    return AttachmentUploadResponse(success=True, attachment=_attachment_response(attachment, current_user))


@router.get("/leads/{lead_id}/attachments/{attachment_id}/download", response_model=AttachmentDownloadResponse)
def download_lead_attachment(
    lead_id: str,
    attachment_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not db.query(Lead.id).filter(Lead.id == lead_id).first():
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    attachment = db.query(LeadAttachment).filter(
        LeadAttachment.id == attachment_id, LeadAttachment.lead_id == lead_id
    ).first()
    if not attachment:
        raise HTTPException(status_code=404, detail="Anexo não encontrado")
    url = storage_r2.presigned_download_url(attachment.storage_key, attachment.file_name)
    return AttachmentDownloadResponse(url=url)


@router.delete("/leads/{lead_id}/attachments/{attachment_id}", status_code=204)
def delete_lead_attachment(
    lead_id: str,
    attachment_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not can_delete_attachments(current_user):
        raise HTTPException(status_code=403, detail="Seu perfil pode anexar arquivos, mas não excluir")
    if not db.query(Lead.id).filter(Lead.id == lead_id).first():
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    attachment = db.query(LeadAttachment).filter(
        LeadAttachment.id == attachment_id, LeadAttachment.lead_id == lead_id
    ).first()
    if not attachment:
        raise HTTPException(status_code=404, detail="Anexo não encontrado")
    storage_r2.delete_file(attachment.storage_key)
    db.delete(attachment)
    db.commit()
