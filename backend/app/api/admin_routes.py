import asyncio
import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.auth_routes import get_current_user
from app.database import get_db
from app.models import User
from app.models.app_settings import AppSettings
from app.models.login_event import LoginEvent
from app.teams import TEAMS, TEAM_BY_SLUG, team_key_setting
from app.sync_followize import update_tokens_in_memory, _fetch_all_leads, _upsert_lead, _date_from_lookback, _load_tokens_from_db, _save_sync_status
from app.models import Lead
from app.schemas.user import UserAdminCreate, UserAdminUpdate, UserAdminResponse, UserAdminCreateResponse
from app.security import hash_password, generate_temp_password

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
logger = logging.getLogger(__name__)


def _require_admin(user: User):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")


class TokenUpdateRequest(BaseModel):
    access_token: str
    refresh_token: str
    client_id: str = ""
    client_secret: str = ""


class TransferLeadsRequest(BaseModel):
    from_origin: str
    to_origin: str
    dry_run: bool = True


@router.get("/followize-tokens")
def get_followize_tokens(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    rows = {
        r.key: r.value
        for r in db.query(AppSettings)
        .filter(AppSettings.key.in_(["followize_access_token", "followize_refresh_token"]))
        .all()
    }
    return {
        "access_token":  rows.get("followize_access_token", ""),
        "refresh_token": rows.get("followize_refresh_token", ""),
    }


@router.post("/followize-tokens")
def update_followize_tokens(
    body: TokenUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)

    pairs = [
        ("followize_access_token", body.access_token),
        ("followize_refresh_token", body.refresh_token),
    ]
    if body.client_id:
        pairs.append(("followize_client_id", body.client_id))
    if body.client_secret:
        pairs.append(("followize_client_secret", body.client_secret))

    for key, value in pairs:
        row = db.query(AppSettings).filter(AppSettings.key == key).first()
        if row:
            row.value = value
        else:
            db.add(AppSettings(key=key, value=value))

    db.commit()
    update_tokens_in_memory(body.access_token, body.refresh_token)

    return {"success": True}


@router.get("/form-credentials-key")
def get_form_credentials_key(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    row = db.query(AppSettings).filter(AppSettings.key == "forms_credentials_key").first()
    return {"value": row.value if row else ""}


@router.get("/public-leads-api-key")
def get_public_leads_api_key(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    row = db.query(AppSettings).filter(AppSettings.key == "public_leads_api_key").first()
    return {"value": row.value if row else ""}


@router.post("/public-leads-api-key/rotate")
def rotate_public_leads_api_key(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    new_key = secrets.token_urlsafe(32)
    row = db.query(AppSettings).filter(AppSettings.key == "public_leads_api_key").first()
    if row:
        row.value = new_key
    else:
        db.add(AppSettings(key="public_leads_api_key", value=new_key))
    db.commit()
    logger.warning("Chave de API de leads públicos rotacionada por %s", current_user.email)
    return {"value": new_key}


@router.get("/public-leads-team-keys")
def get_public_leads_team_keys(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    rows = {r.key: r.value for r in db.query(AppSettings).filter(AppSettings.key.in_([team_key_setting(t["slug"]) for t in TEAMS])).all()}
    return {t["slug"]: {"name": t["name"], "value": rows.get(team_key_setting(t["slug"]), "")} for t in TEAMS}


@router.post("/public-leads-team-keys/{slug}/rotate")
def rotate_public_leads_team_key(
    slug: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    team = TEAM_BY_SLUG.get(slug)
    if not team:
        raise HTTPException(status_code=404, detail="Equipe não encontrada")
    new_key = secrets.token_urlsafe(32)
    setting_key = team_key_setting(slug)
    row = db.query(AppSettings).filter(AppSettings.key == setting_key).first()
    if row:
        row.value = new_key
    else:
        db.add(AppSettings(key=setting_key, value=new_key))
    db.commit()
    logger.warning("Chave de API da equipe %s rotacionada por %s", team["name"], current_user.email)
    return {"value": new_key}


@router.get("/sync-status")
def sync_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from app.models.app_settings import AppSettings
    keys = ["last_sync_at", "last_sync_ok", "last_sync_counts", "last_sync_error",
            "followize_access_token", "followize_refresh_token", "followize_sync_paused"]
    rows = {r.key: r.value for r in db.query(AppSettings).filter(AppSettings.key.in_(keys)).all()}
    return {
        "last_sync_at": rows.get("last_sync_at"),
        "last_sync_ok": rows.get("last_sync_ok") == "1",
        "last_sync_counts": rows.get("last_sync_counts", ""),
        "last_sync_error": rows.get("last_sync_error", ""),
        "tokens_configured": bool(rows.get("followize_access_token") and rows.get("followize_refresh_token")),
        "paused": rows.get("followize_sync_paused") == "1",
    }


class SyncPauseRequest(BaseModel):
    paused: bool


@router.post("/sync-pause")
def set_sync_pause(
    body: SyncPauseRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Pausa/retoma o sync automatico do Followize (nao afeta o 'Reprocessar' manual)."""
    _require_admin(current_user)
    value = "1" if body.paused else "0"
    row = db.query(AppSettings).filter(AppSettings.key == "followize_sync_paused").first()
    if row:
        row.value = value
    else:
        db.add(AppSettings(key="followize_sync_paused", value=value))
    db.commit()
    logger.warning("Sync Followize %s por %s", "PAUSADO" if body.paused else "RETOMADO", current_user.username)
    return {"paused": body.paused}


@router.post("/deduplicate-leads")
def deduplicate_leads(
    dry_run: bool = Query(True, description="True = apenas conta, False = remove os duplicados"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Remove leads duplicados mantendo o mais recente de cada grupo."""
    _require_admin(current_user)
    from sqlalchemy import text

    # IDs a deletar: para cada email duplicado, manter o com followize_id mais alto
    # (ou o updated_at mais recente se não tiver followize_id)
    # Duplicados por email — manter o com followize_id mais alto (ou mais recente)
    find_email_dupes = text("""
        SELECT id FROM leads
        WHERE email IS NOT NULL AND email != ''
          AND id NOT IN (
            SELECT DISTINCT ON (email) id FROM leads
            WHERE email IS NOT NULL AND email != ''
            ORDER BY email, followize_id DESC NULLS LAST, updated_at DESC NULLS LAST
          )
    """)

    # Duplicados por phone+name (sem email) — manter o mais recente
    find_phone_dupes = text("""
        SELECT id FROM leads
        WHERE (email IS NULL OR email = '')
          AND phone IS NOT NULL AND phone != ''
          AND id NOT IN (
            SELECT DISTINCT ON (phone, name) id FROM leads
            WHERE (email IS NULL OR email = '') AND phone IS NOT NULL AND phone != ''
            ORDER BY phone, name, followize_id DESC NULLS LAST, updated_at DESC NULLS LAST
          )
    """)

    # Duplicados por name apenas (sem email e sem phone) — manter o com followize_id mais alto
    find_name_dupes = text("""
        SELECT id FROM leads
        WHERE (email IS NULL OR email = '')
          AND (phone IS NULL OR phone = '')
          AND name != 'Sem nome'
          AND id NOT IN (
            SELECT DISTINCT ON (name) id FROM leads
            WHERE (email IS NULL OR email = '') AND (phone IS NULL OR phone = '') AND name != 'Sem nome'
            ORDER BY name, followize_id DESC NULLS LAST, updated_at DESC NULLS LAST
          )
    """)

    email_dupe_ids = [str(r[0]) for r in db.execute(find_email_dupes).fetchall()]
    phone_dupe_ids = [str(r[0]) for r in db.execute(find_phone_dupes).fetchall()]
    name_dupe_ids  = [str(r[0]) for r in db.execute(find_name_dupes).fetchall()]
    all_dupe_ids = list(set(email_dupe_ids + phone_dupe_ids + name_dupe_ids))

    if dry_run:
        return {
            "dry_run": True,
            "duplicates_by_email": len(email_dupe_ids),
            "duplicates_by_phone_name": len(phone_dupe_ids),
            "duplicates_by_name_only": len(name_dupe_ids),
            "total_to_remove": len(all_dupe_ids),
        }

    if not all_dupe_ids:
        return {"dry_run": False, "removed": 0}

    import uuid as _uuid
    uuid_ids = [_uuid.UUID(i) for i in all_dupe_ids]
    db.query(Lead).filter(Lead.id.in_(uuid_ids)).delete(synchronize_session=False)
    db.commit()

    return {
        "dry_run": False,
        "removed": len(all_dupe_ids),
        "removed_by_email": len(email_dupe_ids),
        "removed_by_phone_name": len(phone_dupe_ids),
        "removed_by_name_only": len(name_dupe_ids),
    }


@router.get("/distinct-statuses")
def distinct_statuses(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from sqlalchemy import func as sqlfunc
    rows = (
        db.query(Lead.status, sqlfunc.count(Lead.id).label("count"))
        .group_by(Lead.status)
        .order_by(sqlfunc.count(Lead.id).desc())
        .all()
    )
    return [{"status": r.status, "count": r.count} for r in rows]


@router.post("/sync-historico")
async def sync_historico(
    days: int = Query(default=90, ge=1, le=365),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reprocessa leads criados OU alterados nos últimos N dias — puxa também
    os leads antigos que o sync automático (janela de 1-2 dias) nunca pega."""
    _require_admin(current_user)
    _load_tokens_from_db()
    date_from = _date_from_lookback(days=days)

    try:
        created, changed = await asyncio.gather(
            asyncio.to_thread(_fetch_all_leads, date_from, "creation"),
            asyncio.to_thread(_fetch_all_leads, date_from, "change"),
        )
    except Exception as exc:
        _save_sync_status(False, error=f"Reprocessamento falhou: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))

    seen: dict = {}
    for raw in created:
        seen[str(raw.get("id"))] = raw
    for raw in changed:
        seen[str(raw.get("id"))] = raw
    raw_leads = list(seen.values())

    if not raw_leads:
        _save_sync_status(True, counts="0 inseridos, 0 atualizados")
        return {"success": True, "date_from": date_from, "processed": 0}

    from app.models import User as UserModel
    default_user = db.query(UserModel).first()
    if not default_user:
        raise HTTPException(status_code=500, detail="Nenhum usuário no banco")

    BATCH = 200
    inserted = updated = failed = 0
    failed_ids: list[str] = []
    for start in range(0, len(raw_leads), BATCH):
        for raw in raw_leads[start:start + BATCH]:
            try:
                with db.begin_nested():
                    result = _upsert_lead(db, raw, default_user.id)
            except Exception as exc:
                failed += 1
                failed_ids.append(str(raw.get("id")))
                logger.error("Falha ao reprocessar lead followize_id=%s: %s", raw.get("id"), exc)
                continue
            if result == "inserted":
                inserted += 1
            elif result == "skipped":
                pass
            else:
                updated += 1
        db.commit()

    counts = f"{inserted} inseridos, {updated} atualizados" + (f", {failed} falharam" if failed else "")
    _save_sync_status(True, counts=counts)
    return {"success": True, "date_from": date_from, "inserted": inserted, "updated": updated, "failed": failed, "failed_ids": failed_ids}


@router.post("/backfill-status-history")
def backfill_status_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from sqlalchemy import text
    result = db.execute(text("""
        INSERT INTO lead_status_history (id, lead_id, from_status, to_status, changed_at, changed_by)
        SELECT gen_random_uuid(), l.id, NULL, COALESCE(l.status, 'novo'), COALESCE(l.created_at, NOW()), 'sistema'
        FROM leads l
        WHERE NOT EXISTS (
            SELECT 1 FROM lead_status_history h WHERE h.lead_id = l.id
        )
    """))
    db.commit()
    return {"inserted": result.rowcount}


@router.post("/sync-receita-real")
def sync_receita_real_endpoint(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from app.sheets_receita import sync_receita_real
    try:
        return sync_receita_real(db)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/transfer-leads")
def transfer_leads(
    body: TransferLeadsRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reatribui em massa a Origin de leads 'em andamento' (nao vendidos nem
    perdidos) de um agente pra outro -- so' troca o campo Origin, sem tocar
    em status/historico. dry_run=True (padrao) so' lista o que seria afetado,
    sem gravar nada."""
    _require_admin(current_user)
    from app.api.gestao_comercial_routes import VENDA_STATUSES, CANCELADO_STATUS
    venda_set = {s.lower() for s in VENDA_STATUSES}
    leads = db.query(Lead).filter(Lead.origin == body.from_origin).all()
    affected = [
        lead for lead in leads
        if (lead.status or "").lower() not in venda_set and (lead.status or "").lower() != CANCELADO_STATUS
    ]
    if not body.dry_run:
        for lead in affected:
            lead.origin = body.to_origin
        db.commit()
    return {
        "dry_run": body.dry_run,
        "count": len(affected),
        "leads": [{"id": str(lead.id), "name": lead.name, "status": lead.status} for lead in affected],
    }


@router.get("/distinct-attendants")
def distinct_attendants(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from sqlalchemy import func as sqlfunc
    rows = (
        db.query(Lead.attendant, sqlfunc.count(Lead.id).label("count"))
        .filter(Lead.attendant.isnot(None))
        .group_by(Lead.attendant)
        .order_by(sqlfunc.count(Lead.id).desc())
        .all()
    )
    return [{"attendant": r.attendant, "count": r.count} for r in rows]


@router.post("/transfer-attendant-clara")
def transfer_attendant_clara(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from app.models.lead import Lead, LeadNote
    from datetime import date
    import uuid

    leads = db.query(Lead).filter(Lead.origin.ilike("%clara%")).all()
    if not leads:
        return {"transferred": 0, "message": "Nenhum lead encontrado com origem Clara"}

    today = date.today().strftime("%d/%m/%Y")
    for lead in leads:
        db.add(LeadNote(
            id=uuid.uuid4(),
            lead_id=lead.id,
            user_id=current_user.id,
            content=f"Origem anterior: Clara — transferido para O2 Solution em {today}",
        ))
        lead.origin = "O2 Solution"

    db.commit()
    return {"transferred": len(leads)}


@router.post("/rename-origin-lucas-cardoso")
def rename_origin_lucas_cardoso(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from app.models.lead import Lead
    from sqlalchemy import text
    result = db.execute(text("""
        UPDATE leads SET origin = 'Lucas Carvalho'
        WHERE LOWER(origin) LIKE '%lucas cardoso%'
           OR LOWER(attendant) LIKE '%lucas cardoso%'
    """))
    db.commit()
    return {"updated": result.rowcount}


@router.get("/users", response_model=list[UserAdminResponse])
def list_users(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # coordenador também usa essa lista pra atribuir leads (renutrição) --
    # não pode gerenciar contas, só ler quem existe.
    if current_user.role not in ("admin", "coordenador"):
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    from sqlalchemy import func as sqlfunc
    users = db.query(User).order_by(User.created_at.asc()).all()
    last = dict(
        db.query(LoginEvent.user_id, sqlfunc.max(LoginEvent.created_at))
        .filter(LoginEvent.success.is_(True), LoginEvent.user_id.isnot(None))
        .group_by(LoginEvent.user_id)
        .all()
    )
    for u in users:
        u.last_login_at = last.get(u.id)
    return users


@router.post("/users", response_model=UserAdminCreateResponse, status_code=201)
def create_user(
    body: UserAdminCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(status_code=409, detail="Email já cadastrado")
    if db.query(User).filter(User.username == body.username).first():
        raise HTTPException(status_code=409, detail="Username já cadastrado")
    temp_password = generate_temp_password()
    user = User(
        email=body.email,
        username=body.username,
        password_hash=hash_password(temp_password),
        first_name=body.first_name,
        role=body.role,
        team=body.team,
        contract_type=body.contract_type,
        must_change_password=True,
        birth_date=body.birth_date,
        phone=body.phone,
        cpf=body.cpf,
        hire_date=body.hire_date,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return UserAdminCreateResponse(**UserAdminResponse.model_validate(user).model_dump(), temp_password=temp_password)


@router.patch("/users/{user_id}", response_model=UserAdminResponse)
def update_user(
    user_id: str,
    body: UserAdminUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    if body.role is not None:
        user.role = body.role
    if body.team is not None:
        user.team = body.team
    if body.contract_type is not None:
        user.contract_type = body.contract_type
    if body.is_active is not None:
        user.is_active = body.is_active
    if body.first_name is not None:
        user.first_name = body.first_name
    if body.email is not None:
        existing = db.query(User).filter(User.email == body.email, User.id != user_id).first()
        if existing:
            raise HTTPException(status_code=409, detail="Email já cadastrado")
        user.email = body.email
    if body.username is not None:
        existing = db.query(User).filter(User.username == body.username, User.id != user_id).first()
        if existing:
            raise HTTPException(status_code=409, detail="Username já cadastrado")
        user.username = body.username
    if body.password is not None and body.password.strip():
        user.password_hash = hash_password(body.password)
        user.must_change_password = True
    if body.birth_date is not None:
        user.birth_date = body.birth_date
    if body.phone is not None:
        user.phone = body.phone
    if body.cpf is not None:
        user.cpf = body.cpf
    if body.hire_date is not None:
        user.hire_date = body.hire_date
    if body.termination_date is not None:
        user.termination_date = body.termination_date
        # data de desligamento preenchida desativa o acesso automaticamente
        user.is_active = False
    if body.horario_estendido is not None:
        user.horario_estendido = body.horario_estendido
    if body.acesso_externo_liberado is not None:
        user.acesso_externo_liberado = body.acesso_externo_liberado
    if body.is_campanha_operador is not None:
        if body.is_campanha_operador:
            # só um operador de Campanhas por vez -- tira a flag de quem tinha
            db.query(User).filter(User.id != user.id, User.is_campanha_operador.is_(True)).update({"is_campanha_operador": False})
        user.is_campanha_operador = body.is_campanha_operador
    if body.pode_editar_scripts is not None:
        user.pode_editar_scripts = body.pode_editar_scripts
    db.commit()
    db.refresh(user)
    return user


@router.post("/users/{user_id}/reset-password")
def reset_user_password(
    user_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Gera nova senha temporária (troca obrigatória no próximo login)."""
    _require_admin(current_user)
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    temp_password = generate_temp_password()
    user.password_hash = hash_password(temp_password)
    user.must_change_password = True
    db.commit()
    return {"email": user.email, "temp_password": temp_password}


_ACCESS_KEYS = {"janela_ativa": "acesso_janela_ativa", "dispositivo_ativo": "acesso_dispositivo_ativo"}


@router.get("/access-settings")
def get_access_settings(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    rows = {r.key: r.value for r in db.query(AppSettings).filter(AppSettings.key.in_(_ACCESS_KEYS.values())).all()}
    return {name: rows.get(key) == "1" for name, key in _ACCESS_KEYS.items()}


class AccessSettingsBody(BaseModel):
    janela_ativa: bool | None = None
    dispositivo_ativo: bool | None = None


@router.post("/access-settings")
def set_access_settings(
    body: AccessSettingsBody,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    for name, key in _ACCESS_KEYS.items():
        v = getattr(body, name)
        if v is None:
            continue
        val = "1" if v else "0"
        row = db.query(AppSettings).filter(AppSettings.key == key).first()
        if row:
            row.value = val
        else:
            db.add(AppSettings(key=key, value=val))
        logger.warning("Acesso: %s %s por %s", name, "LIGADO" if v else "DESLIGADO", current_user.email)
    db.commit()
    rows = {r.key: r.value for r in db.query(AppSettings).filter(AppSettings.key.in_(_ACCESS_KEYS.values())).all()}
    return {name: rows.get(key) == "1" for name, key in _ACCESS_KEYS.items()}


@router.get("/trusted-devices")
def list_trusted_devices(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from app.models.trusted_device import TrustedDevice
    rows = (
        db.query(TrustedDevice, User.first_name, User.username, User.is_active)
        .join(User, User.id == TrustedDevice.user_id)
        .order_by(TrustedDevice.approved.asc(), TrustedDevice.last_seen_at.desc().nullslast())
        .all()
    )
    return [
        {
            "id": str(d.id),
            "user_id": str(d.user_id),
            "user_active": bool(ativo),
            "usuario": fn or un,
            "label": d.label,
            "approved": d.approved,
            "approved_by": d.approved_by,
            "last_seen_at": d.last_seen_at.isoformat() if d.last_seen_at else None,
            "created_at": d.created_at.isoformat() if d.created_at else None,
        }
        for d, fn, un, ativo in rows
    ]


@router.post("/trusted-devices/{device_pk}/approve")
def approve_trusted_device(
    device_pk: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from app.models.trusted_device import TrustedDevice
    dev = db.query(TrustedDevice).filter(TrustedDevice.id == device_pk).first()
    if not dev:
        raise HTTPException(status_code=404, detail="Dispositivo não encontrado")
    dev.approved = True
    dev.approved_by = current_user.first_name or current_user.username
    db.commit()
    logger.warning("Dispositivo %s aprovado por %s", device_pk, current_user.email)
    return {"success": True}


@router.delete("/trusted-devices/{device_pk}")
def revoke_trusted_device(
    device_pk: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(current_user)
    from app.models.trusted_device import TrustedDevice
    dev = db.query(TrustedDevice).filter(TrustedDevice.id == device_pk).first()
    if not dev:
        raise HTTPException(status_code=404, detail="Dispositivo não encontrado")
    db.delete(dev)
    db.commit()
    logger.warning("Dispositivo %s revogado por %s", device_pk, current_user.email)
    return {"success": True}


@router.get("/login-events")
def list_login_events(
    limit: int = Query(60, ge=1, le=500),
    only_new: bool = Query(False, description="só logins de IP novo pro usuário"),
    only_failed: bool = Query(False, description="só tentativas que falharam"),
    user_id: str | None = Query(None),
    days: int | None = Query(None, ge=1, le=90, description="só os últimos N dias"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Histórico de acesso — quem logou, quando, de qual IP e dispositivo."""
    _require_admin(current_user)
    from datetime import datetime, timedelta
    q = (
        db.query(LoginEvent, User.first_name, User.username)
        .outerjoin(User, User.id == LoginEvent.user_id)
        .order_by(LoginEvent.created_at.desc())
    )
    if only_new:
        q = q.filter(LoginEvent.new_ip.is_(True), LoginEvent.success.is_(True))
    if only_failed:
        q = q.filter(LoginEvent.success.is_(False))
    if user_id:
        q = q.filter(LoginEvent.user_id == user_id)
    if days:
        q = q.filter(LoginEvent.created_at >= datetime.utcnow() - timedelta(days=days))
    rows = q.limit(limit).all()
    return [
        {
            "id": str(ev.id),
            "user_id": str(ev.user_id) if ev.user_id else None,
            "nome": fn or un or ev.email_tried or "—",
            "email": ev.email_tried,
            "success": ev.success,
            "ip": ev.ip,
            "user_agent": ev.user_agent,
            "new_ip": ev.new_ip,
            "created_at": ev.created_at.isoformat() if ev.created_at else None,
        }
        for ev, fn, un in rows
    ]
