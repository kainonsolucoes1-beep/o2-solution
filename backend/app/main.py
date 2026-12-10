import logging
import secrets

from app.api import login_routes
from app.api import me_routes
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
import os
from dotenv import load_dotenv
import asyncio

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

# dados do contrato pedidos na janela "Enviar para emissao" (lead_emissoes)
EMISSAO_CONTRATO_COLS = (
    ("modalidade", "VARCHAR(60)"), ("documento", "VARCHAR(20)"), ("razao_social", "VARCHAR(255)"),
    ("categoria", "VARCHAR(255)"), ("acomodacao", "VARCHAR(20)"), ("coparticipacao", "VARCHAR(20)"),
    ("reducao_carencia", "VARCHAR(5)"),
)
from app.database import engine, Base, get_db, SessionLocal
from app.models import User, Lead, LeadNote, LeadStatusHistory, AppSettings
from app.models.form_user import FormUser
from app.schemas.lead import LeadCreate, LeadResponse
from app.api import auth_routes
from app.api import scripts_routes
from app.api import sugestoes_routes
from app.api import leads_routes
from app.api import dashboard_routes
from app.api import pipeline_routes
from app.api import admin_routes
from app.api import activities_routes
from app.api import forms_routes
from app.api import telefonia_routes
from app.api import kpis_routes
from app.api import gestao_comercial_routes
from app.api import public_routes
from app.api import meta_webhook_routes
from app.api import financeiro_routes
from app.api import trafego_routes
from app.api import campanhas_routes
from app.api import notificacoes_routes
from app.api import emissao_routes
from app.api import macro_routes
from app.api import comissionamento_routes
from app.api.auth_routes import get_current_user
from app.api.leads_routes import _is_admin
from app.sync_followize import start_sync_scheduler, start_token_refresh_scheduler, sync_leads_backfill
from app.security import verify_token
from app.trafego_scope import TRAFEGO_ROLE, trafego_lead_id_da_rota, trafego_lead_criteria

load_dotenv()

# staging (co-hospedado): não roda os schedulers de sync nem os backfills que
# batem no Followize — o ambiente é só pra teste de UI/lógica.
_STAGING = os.getenv("APP_ENV") == "staging"

Base.metadata.create_all(bind=engine)
with engine.connect() as _conn:
    _conn.execute(text("CREATE EXTENSION IF NOT EXISTS unaccent"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS current_plan VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS document VARCHAR(20)"))
    _conn.execute(text("CREATE INDEX IF NOT EXISTS idx_leads_document ON leads(document)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_titular VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_promotora VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_modalidade VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_data_venda TIMESTAMP"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_operadora VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_categoria VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS visibility_tag VARCHAR(50)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS operadoras_enviadas TEXT"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS celular_cor VARCHAR(20)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS campanha_midia VARCHAR(50)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS duplicado_de_id UUID REFERENCES leads(id) ON DELETE SET NULL"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS meta_leadgen_id VARCHAR(64)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS external_id VARCHAR(100)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS vidas INTEGER"))
    # ponto de conversão dos leads da Meta: número do formulário -> nome
    # (mesma lista que o webhook usa, app/lead_utils.py)
    from app.lead_utils import META_FORMULARIOS as _META_FORMS
    for _fid, _fnome in _META_FORMS.items():
        _conn.execute(
            text("UPDATE leads SET conversion_point = :n WHERE conversion_point IN (:a, :b)"),
            {"n": _fnome, "a": _fid, "b": f"Formulário Meta - {_fid}"},
        )
    _conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_leads_meta_leadgen_id ON leads(meta_leadgen_id) WHERE meta_leadgen_id IS NOT NULL"))
    _conn.execute(text("CREATE INDEX IF NOT EXISTS idx_leads_external_id ON leads(external_id) WHERE external_id IS NOT NULL"))
    # busca de "possível duplicado" (app/duplicidade.py): e-mail sem caixa e telefone só com dígitos
    _conn.execute(text("CREATE INDEX IF NOT EXISTS idx_leads_email_norm ON leads ((lower(trim(email))))"))
    _conn.execute(text(r"CREATE INDEX IF NOT EXISTS idx_leads_phone_norm ON leads ((regexp_replace(regexp_replace(coalesce(phone, ''), '\D', '', 'g'), '^55(\d{10,11})$', '\1')))"))
    _conn.execute(text("ALTER TABLE lead_parcelas ADD COLUMN IF NOT EXISTS previsao_recebimento TIMESTAMP"))
    _conn.execute(text("ALTER TABLE lead_parcelas ADD COLUMN IF NOT EXISTS descricao VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE lead_parcelas ADD COLUMN IF NOT EXISTS manual BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_origem VARCHAR(10) NOT NULL DEFAULT 'sheet'"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS retrabalhado_em TIMESTAMP"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS origin_locked BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS sig_locked BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE lead_notes ADD COLUMN IF NOT EXISTS edited_at TIMESTAMP"))
    _conn.execute(text("ALTER TABLE lead_notes ADD COLUMN IF NOT EXISTS edited_by VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS renutricao_owner_id UUID REFERENCES users(id) ON DELETE SET NULL"))
    _conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMP"))
    _conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_ip VARCHAR(64)"))
    _conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS contract_type VARCHAR(20) NOT NULL DEFAULT 'clt'"))
    _conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS horario_estendido BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS acesso_externo_liberado BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS campanha_canal VARCHAR(20)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS campanha_status VARCHAR(30)"))
    _conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_campanha_operador BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS pode_editar_scripts BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE lead_schedules ADD COLUMN IF NOT EXISTS concluido_em TIMESTAMP"))
    _conn.execute(text("ALTER TABLE lead_schedules ADD COLUMN IF NOT EXISTS concluido_por VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE lead_schedules ADD COLUMN IF NOT EXISTS tipo VARCHAR(20)"))
    _conn.execute(text("CREATE INDEX IF NOT EXISTS idx_login_events_user_created ON login_events(user_id, created_at DESC)"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS aviso_previo BOOLEAN NOT NULL DEFAULT false"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS data_faturamento_previsto TIMESTAMP"))
    _conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS titular_menor VARCHAR(255)"))
    _conn.execute(text("ALTER TABLE campanha_sms_lotes ADD COLUMN IF NOT EXISTS respostas_importadas_em TIMESTAMP"))
    _conn.execute(text("ALTER TABLE lead_emissoes ADD COLUMN IF NOT EXISTS promotora VARCHAR(120)"))
    for _col, _tipo in EMISSAO_CONTRATO_COLS:
        _conn.execute(text(f"ALTER TABLE lead_emissoes ADD COLUMN IF NOT EXISTS {_col} {_tipo}"))
    _conn.commit()

# seed via ORM (nao SQL puro) pra que o id UUID seja gerado pelo default do
# modelo — um INSERT em SQL puro deixa a coluna id sem valor e quebra a
# constraint NOT NULL
with SessionLocal() as _seed_db:
    from app.models.sdr_meta import SdrMeta
    for _nome, _tipo, _meta_valor in [
        ("Leticia", "clt", 6000.00),
        ("Isaac", "estagiario", 200.00),
        ("Thaynara", "estagiario", 200.00),
    ]:
        if not _seed_db.query(SdrMeta).filter(SdrMeta.nome == _nome).first():
            _seed_db.add(SdrMeta(nome=_nome, tipo=_tipo, meta_valor=_meta_valor))
    _seed_db.commit()

    # historico mensal de metas: agente sem nenhum registro ganha um a partir do
    # mes em que a meta foi cadastrada, com o valor atual (unico conhecido)
    from app.models.sdr_meta import SdrMetaMensal
    from app.tz_utils import now_br as _now_br
    _com_hist = {r[0] for r in _seed_db.query(SdrMetaMensal.meta_id).distinct()}
    for _m in _seed_db.query(SdrMeta).all():
        if _m.id not in _com_hist:
            _desde = _m.created_at or _now_br()
            _seed_db.add(SdrMetaMensal(meta_id=_m.id, ano_mes=f"{_desde.year:04d}-{_desde.month:02d}", tipo=_m.tipo, meta_valor=_m.meta_valor))
    try:
        _seed_db.commit()
    except IntegrityError:
        # outro worker subindo junto ja' gravou o mesmo backfill
        _seed_db.rollback()

# /docs, /redoc e /openapi.json expõem o mapa inteiro da API (toda rota,
# todo campo) pra qualquer um na internet, sem exigir login. Desligado por
# padrão -- só liga localmente com ENABLE_API_DOCS=1 no ambiente.
_ENABLE_DOCS = os.getenv("ENABLE_API_DOCS", "0") == "1"

app = FastAPI(
    title="O2 Solution API",
    description="Platform SaaS de gestão de leads",
    version="0.1.0",
    docs_url="/docs" if _ENABLE_DOCS else None,
    redoc_url="/redoc" if _ENABLE_DOCS else None,
    openapi_url="/openapi.json" if _ENABLE_DOCS else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173", "http://localhost:3000", "http://localhost", "http://127.0.0.1:3000",
        "https://cotacaodeplanossaude.com.br", "https://www.cotacaodeplanossaude.com.br",
        "https://empresarialsulamericasaude.com.br", "https://www.empresarialsulamericasaude.com.br",
        "https://planoalicesaude.com.br", "https://www.planoalicesaude.com.br",
        "https://planoodontosemcarencia.net.br", "https://www.planoodontosemcarencia.net.br",
        "https://planosmedseniorrecife.com.br", "https://www.planosmedseniorrecife.com.br",
        "https://portobairroriodejaneiro.com.br", "https://www.portobairroriodejaneiro.com.br",
        "https://portosaudelinhabairro.com.br", "https://www.portosaudelinhabairro.com.br",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Rotas que continuam acessiveis mesmo com must_change_password=True,
# pra dar pro usuario um jeito de sair do estado preso.
_PASSWORD_GATE_ALLOWLIST = {
    "/api/v1/auth/login",
    "/api/v1/auth/me",
    "/api/v1/auth/change-password",
}


@app.middleware("http")
async def enforce_password_change(request: Request, call_next):
    if request.url.path in _PASSWORD_GATE_ALLOWLIST or not request.url.path.startswith("/api/v1/"):
        return await call_next(request)
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        user_id = verify_token(auth.split(" ", 1)[1])
        if user_id:
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
            finally:
                db.close()
            if user and user.must_change_password:
                return JSONResponse(status_code=403, content={"detail": "Troca de senha obrigatória", "must_change_password": True})
            # parceiro de tráfego: bloqueado por padrão -- só consulta o
            # Relatório e a ficha de leads do escopo dele (app/trafego_scope.py)
            if user and user.role == TRAFEGO_ROLE:
                liberada, lead_id = trafego_lead_id_da_rota(request.method, request.url.path)
                if not liberada:
                    return JSONResponse(status_code=403, content={"detail": "Sem permissão."})
                if lead_id:
                    db = SessionLocal()
                    try:
                        visivel = db.query(Lead.id).filter(Lead.id == lead_id, trafego_lead_criteria(Lead)).first() is not None
                    finally:
                        db.close()
                    if not visivel:
                        return JSONResponse(status_code=404, content={"detail": "Lead não encontrado"})
    return await call_next(request)


# Registrar rotas de autenticação
app.include_router(auth_routes.router)
app.include_router(login_routes.router)
app.include_router(me_routes.router)
app.include_router(leads_routes.router)
app.include_router(dashboard_routes.router)
app.include_router(pipeline_routes.router)
app.include_router(admin_routes.router)
app.include_router(activities_routes.router)
app.include_router(forms_routes.router)
app.include_router(telefonia_routes.router)
app.include_router(kpis_routes.router)
app.include_router(gestao_comercial_routes.router)
app.include_router(meta_webhook_routes.router)
app.include_router(public_routes.router)
app.include_router(financeiro_routes.router)
app.include_router(trafego_routes.router)
app.include_router(campanhas_routes.router)
app.include_router(notificacoes_routes.router)
app.include_router(emissao_routes.router)
app.include_router(macro_routes.router)
app.include_router(comissionamento_routes.router)
app.include_router(scripts_routes.router)
app.include_router(sugestoes_routes.router)

_FORM_USERS_SEED = [
    ("isaac",        "Isaac",        "",           "isaac@equipe.com",         "$2b$12$nNCX6xqvp1CPBWT2VmQQxeRymHfesflUbRrRt5CTo5Je0TKnKnOTS"),
    ("leticia",      "Leticia",      "Matos Silva","leticia@silva.com",         "$2b$12$FLmNwpf6y2Q3zMGlJ9hATOoctEFYfmZgAevAYn.9avAqttvLM36lm"),
    ("julia",        "Julia",        "",           "julia@equipe.com",          "$2b$12$Le12fc4FL64kbMcjk2Z58ejTvI4HBma46QlMGyqV3YBp81bplgz66"),
    ("anny",         "Anny",         "",           "anny@equipe.com.br",        "$2b$12$8WE445z2aNYQGmD4tfkomOEWE5QtIPcVp4av9J9.al3Cam64Zce7a"),
    ("lucas",        "Lucas",        "",           "lucas@admin.com",           "$2b$12$dg98BTCmfkqLqRJ1sCWpZ.KL/mYWqB5f00KgiFrPBphdXZ6.xXKWO"),
    ("rodolfo",      "Rodolfo",      "",           "rodolfo@equipe.com",        "$2b$12$dfT5JVsAyg.ajCERMIACHuBT0G67PvFDKrsYg6mPkg7JBvNpXCYha"),
    ("mariaeduarda", "Maria Eduarda","",           "mariaeduarda@equipe.com",   "$2b$12$KV.vpUYhdM6KRkzagu17qeEEk9v/AEngGBnvdA86orHQaOlrhrlo6"),
    ("clara",        "Clara",        "",           "clara@equipe.com",          "$2b$12$I3fBDL0RL0s6JRaQyfWkg.cmdX5H86FCNQcQgpmPhZK1o1Dp/2Afe"),
    ("kauany",       "Kauany",       "",           "kauany@equipe.com",         "$2b$12$VIK/QMeEkaj.lDD9Th0FtuUOjDuV0kJg2gqk3uvja2D7OQBvBfqTC"),
    ("gabrieli",     "Gabrieli",     "",           "gabrieli@equipe.com",       "$2b$12$bgOiyeFjqXfT5Djtq.v7hOpyoDm2wkA2FwIrSirOIS0eolp8BWON6"),
    ("pedro",        "Pedro",        "",           "pedro@equipe.com",          "$2b$12$wNAoppwqGn1ZXTkiYepX9.gLA0IFmtf42u9mEvR3wAgmAPFniVxj2"),
    ("guilherme",    "Guilherme",    "",           "guilherme@equipe.com",      "$2b$12$Ugbocn2SkMX1c5dM5jtaYe4m7aoOAqVh1nBsTZ4WpfOd5Bx4dvt.q"),
    ("lucascardoso", "Lucas",        "Cardoso",    "lucascardoso@equipe.com",   "$2b$12$cSr2wmE.hlBBjvqEYehffONEHwt6Ijb.pIye2jigxyWBGz10/SaBa"),
]


def _seed_form_users(db_session):
    import secrets
    for username, first_name, last_name, email, password_hash in _FORM_USERS_SEED:
        existing = db_session.query(FormUser).filter(FormUser.username == username).first()
        if not existing:
            db_session.add(FormUser(
                username=username, first_name=first_name,
                last_name=last_name, email=email,
                password_hash=password_hash,
            ))
        else:
            existing.first_name = first_name
            existing.last_name = last_name
    if not db_session.query(AppSettings).filter(AppSettings.key == "forms_credentials_key").first():
        db_session.add(AppSettings(key="forms_credentials_key", value=secrets.token_urlsafe(32)))
    db_session.commit()


# Startup event para sincronização Followize
@app.on_event("startup")
async def startup_event():
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS conversion_point VARCHAR(255)"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS pode_editar_scripts BOOLEAN NOT NULL DEFAULT false"))
        conn.execute(text("ALTER TABLE lead_schedules ADD COLUMN IF NOT EXISTS concluido_em TIMESTAMP"))
        conn.execute(text("ALTER TABLE lead_schedules ADD COLUMN IF NOT EXISTS concluido_por VARCHAR(255)"))
        conn.execute(text("ALTER TABLE lead_schedules ADD COLUMN IF NOT EXISTS tipo VARCHAR(20)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS celular_cor VARCHAR(20)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS campanha_midia VARCHAR(50)"))
        conn.execute(text("ALTER TABLE lead_parcelas ADD COLUMN IF NOT EXISTS descricao VARCHAR(255)"))
        conn.execute(text("ALTER TABLE lead_parcelas ADD COLUMN IF NOT EXISTS manual BOOLEAN NOT NULL DEFAULT false"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS is_renutrucao BOOLEAN NOT NULL DEFAULT false"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS lost_reason VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS lost_message TEXT"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS modalidade VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS categoria VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS tracking_campaign VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS tracking_medium VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS tracking_term VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS tracking_format VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS fbclid VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS gclid VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS lgpd_processing_opt_in BOOLEAN"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS lgpd_communication_opt_in BOOLEAN"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS first_interaction_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS last_interaction_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE leads ALTER COLUMN phone TYPE VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS team VARCHAR(255)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_real_recebida NUMERIC(12,2)"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS receita_real_a_receber NUMERIC(12,2)"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS team VARCHAR(255)"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT false"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS birth_date DATE"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(20)"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS cpf VARCHAR(14)"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS hire_date DATE"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS termination_date DATE"))
        conn.execute(text("UPDATE users SET role = 'usuario' WHERE role = 'user'"))
        conn.execute(text("UPDATE leads SET categoria = modalidade, modalidade = NULL WHERE modalidade ILIKE '%coparticipa%' AND categoria IS NULL"))
        # anotação feita por usuário conta como atualização do lead (idempotente: só avança a data)
        conn.execute(text(
            "UPDATE leads l SET updated_at = n.ult FROM ("
            " SELECT lead_id, max(created_at) AS ult FROM lead_notes WHERE user_id IS NOT NULL GROUP BY lead_id"
            ") n WHERE n.lead_id = l.id AND (l.updated_at IS NULL OR n.ult > l.updated_at)"
        ))
        conn.execute(text("ALTER TABLE telefonia_daily ADD COLUMN IF NOT EXISTS atendimentos_json TEXT NOT NULL DEFAULT '{}'"))
        conn.execute(text("ALTER TABLE telefonia_daily ADD COLUMN IF NOT EXISTS pausas_json TEXT NOT NULL DEFAULT '{}'"))
        conn.execute(text("ALTER TABLE telefonia_daily ADD COLUMN IF NOT EXISTS tma TEXT NOT NULL DEFAULT '—'"))
        conn.execute(text("ALTER TABLE lead_emissoes ADD COLUMN IF NOT EXISTS promotora VARCHAR(120)"))
        for _col, _tipo in EMISSAO_CONTRATO_COLS:
            conn.execute(text(f"ALTER TABLE lead_emissoes ADD COLUMN IF NOT EXISTS {_col} {_tipo}"))
        conn.execute(text("""
            INSERT INTO lead_status_history (id, lead_id, from_status, to_status, changed_at, changed_by)
            SELECT gen_random_uuid(), l.id, NULL, COALESCE(l.status, 'novo'), l.created_at, 'sistema'
            FROM leads l
            WHERE NOT EXISTS (
                SELECT 1 FROM lead_status_history h WHERE h.lead_id = l.id
            )
        """))
        conn.commit()
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        _seed_form_users(db)
    finally:
        db.close()
    if not _STAGING:
        asyncio.create_task(start_sync_scheduler())
        asyncio.create_task(start_token_refresh_scheduler())
        from app.sheets_receita import start_receita_sync_scheduler
        asyncio.create_task(start_receita_sync_scheduler())
    from app.models.app_settings import AppSettings as _AS
    from app.database import SessionLocal as _SL
    _db = _SL()
    try:
        if not _db.query(_AS).filter(_AS.key == "conversion_point_backfill_done").first():
            _db.add(_AS(key="conversion_point_backfill_done", value="1"))
            _db.commit()
            if not _STAGING:
                asyncio.create_task(sync_leads_backfill(days=365))
        if not _db.query(_AS).filter(_AS.key == "modalidade_id_backfill_done").first():
            _db.add(_AS(key="modalidade_id_backfill_done", value="1"))
            _db.commit()
            if not _STAGING:
                asyncio.create_task(sync_leads_backfill(days=365))
        if not _db.query(_AS).filter(_AS.key == "public_leads_api_key").first():
            _db.add(_AS(key="public_leads_api_key", value=secrets.token_urlsafe(32)))
            _db.commit()
        from app.teams import TEAMS as _TEAMS, team_key_setting as _team_key_setting, team_attendants_setting as _team_attendants_setting, team_rr_index_setting as _team_rr_index_setting
        from app.teams import FIXED_ATTENDANT_SETTING as _FIXO, FIXED_ATTENDANT_SEED as _FIXO_SEED
        # cria só uma vez: se depois apagarem o valor (volta o rodízio), não recria
        if not _db.query(_AS).filter(_AS.key == _FIXO).first():
            _db.add(_AS(key=_FIXO, value=_FIXO_SEED))
            _db.commit()
        for _team in _TEAMS:
            _key_setting = _team_key_setting(_team["slug"])
            if not _db.query(_AS).filter(_AS.key == _key_setting).first():
                _db.add(_AS(key=_key_setting, value=secrets.token_urlsafe(32)))
                _db.commit()
            _attendants_setting = _team_attendants_setting(_team["slug"])
            if not _db.query(_AS).filter(_AS.key == _attendants_setting).first():
                _db.add(_AS(key=_attendants_setting, value=_team["seed_attendants"]))
                _db.commit()
            _rr_setting = _team_rr_index_setting(_team["slug"])
            if not _db.query(_AS).filter(_AS.key == _rr_setting).first():
                _db.add(_AS(key=_rr_setting, value="0"))
                _db.commit()
        if not _db.query(_AS).filter(_AS.key == "current_plan_backfill_done_v3").first():
            _db.add(_AS(key="current_plan_backfill_done_v3", value="1"))
            _db.commit()
            if not _STAGING:
                asyncio.create_task(sync_leads_backfill(days=365))
        if not _db.query(_AS).filter(_AS.key == "document_backfill_done").first():
            _db.add(_AS(key="document_backfill_done", value="1"))
            _db.commit()
            if not _STAGING:
                asyncio.create_task(sync_leads_backfill(days=365))
    finally:
        _db.close()

@app.get("/")
async def root():
    return {"message": "O2 Solution API v0.1.0 - Running"}

@app.get("/health")
async def health():
    return {"status": "ok", "version": "0.1.0"}

@app.get("/api/v1/leads/{lead_id}", response_model=LeadResponse)
def get_lead(lead_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    if not _is_admin(current_user) and lead.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Acesso negado")
    return lead

@app.put("/api/v1/leads/{lead_id}", response_model=LeadResponse)
def update_lead(lead_id: str, lead_data: LeadCreate, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    if not _is_admin(current_user) and lead.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Acesso negado")
    for key, value in lead_data.dict().items():
        setattr(lead, key, value)
    db.commit()
    db.refresh(lead)
    return lead

@app.delete("/api/v1/leads/{lead_id}")
def delete_lead(lead_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    if not _is_admin(current_user) and lead.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Acesso negado")
    db.delete(lead)
    db.commit()
    return {"status": "deleted"}
