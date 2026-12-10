"""Financeiro > Comissionamento: regras de % por promotora x operadora x modalidade."""
import json
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth_routes import get_current_user
from app.comissao_calc import calcular
from app.comissao_nomes import MODALIDADE_ALIASES, OPERADORA_ALIASES, PROMOTORA_ALIASES, resolver, unificar
from app.database import get_db
from app.models.comissao import ComissaoRegra
from app.models.lead import Lead
from app.models.user import User
from app.operadoras import get_operadoras
from app.security import can_see_financials

router = APIRouter(prefix="/api/v1/comissionamento", tags=["comissionamento"])

# as mesmas da janela "Enviar para emissao" -- o calculo casa pelo nome exato
MODALIDADES = ["PF", "PME", "PJ", "Adesão", "Odonto", "Odonto PF", "Odonto PME", "Premiação"]
MAX_PARCELAS = 12


def _check(user: User):
    if not can_see_financials(user):
        raise HTTPException(status_code=403, detail="Acesso restrito")


def _num(v) -> float:
    return float(v) if v is not None else 0.0


def _out(r: ComissaoRegra) -> dict:
    try:
        parcelas = [float(x) for x in json.loads(r.parcelas)]
    except (ValueError, TypeError):
        parcelas = []
    return {
        "id": str(r.id), "promotora": r.promotora, "operadora": r.operadora, "modalidade": r.modalidade,
        "vigente_desde": r.vigente_desde.isoformat(), "comissao": _num(r.comissao), "vitalicio": _num(r.vitalicio),
        "parcelas": parcelas, "updated_by": r.updated_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.get("")
def listar(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _check(current_user)
    regras = db.query(ComissaoRegra).order_by(ComissaoRegra.vigente_desde.desc()).all()
    # promotoras = as que aparecem na planilha de receita + as que ja tem regra
    da_planilha = {
        (p or "").strip() for (p,) in db.query(Lead.receita_promotora).filter(Lead.receita_promotora.isnot(None)).distinct()
    }
    # uma grafia por promotora ("VIVA SAUDE" e "Viva Saúde" sao a mesma); vale a da regra
    nomes = unificar(da_planilha, preferidos=sorted({r.promotora for r in regras}))
    ultima = max(regras, key=lambda r: r.created_at or r.vigente_desde, default=None) if regras else None
    return {
        "promotoras": nomes,
        "operadoras": get_operadoras(db),
        "modalidades": MODALIDADES,
        "regras": [_out(r) for r in regras],
        "ultima_alteracao": {"por": ultima.updated_by, "em": ultima.created_at.isoformat() if ultima.created_at else None} if ultima else None,
    }


@router.get("/opcoes")
def opcoes(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Pra janela "Enviar para emissao" (qualquer usuario): promotoras com regra
    cadastrada e as combinacoes promotora|operadora|modalidade com regra vigente
    hoje. Nao expoe os percentuais."""
    hoje = date.today()
    regras = db.query(ComissaoRegra.promotora, ComissaoRegra.operadora, ComissaoRegra.modalidade, ComissaoRegra.vigente_desde).all()
    return {
        "promotoras": sorted({r.promotora for r in regras}, key=str.casefold),
        "combinacoes": sorted({f"{r.promotora}|{r.operadora}|{r.modalidade}" for r in regras if r.vigente_desde <= hoje}),
    }


class RegraIn(BaseModel):
    promotora: str = Field(min_length=1, max_length=120)
    operadora: str = Field(min_length=1, max_length=60)
    modalidade: str
    vigente_desde: date
    comissao: Decimal = Field(gt=0, le=10000)
    vitalicio: Decimal = Field(ge=0, le=100)
    parcelas: list[Decimal]


@router.post("/regras")
def salvar(body: RegraIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Cria uma regra nova. Mesma promotora/operadora/modalidade/data substitui a
    daquela data (corrigir um lancamento errado); data diferente vira historico."""
    _check(current_user)
    modalidade = resolver(body.modalidade, MODALIDADES, MODALIDADE_ALIASES)
    if not modalidade:
        raise HTTPException(status_code=400, detail="Modalidade inválida")
    if not 1 <= len(body.parcelas) <= MAX_PARCELAS or any(p < 0 for p in body.parcelas):
        raise HTTPException(status_code=400, detail=f"Informe de 1 a {MAX_PARCELAS} parcelas")
    if abs(sum(body.parcelas) - body.comissao) > Decimal("0.01"):
        raise HTTPException(status_code=400, detail="A soma das parcelas precisa ser igual à comissão")

    # grafia diferente de um nome que ja existe vira o nome que ja existe
    existentes = [p for (p,) in db.query(ComissaoRegra.promotora).distinct()]
    promotora = resolver(body.promotora, existentes, PROMOTORA_ALIASES) or body.promotora.strip()
    operadora = resolver(body.operadora, get_operadoras(db), OPERADORA_ALIASES) or body.operadora.strip()
    regra = db.query(ComissaoRegra).filter(
        ComissaoRegra.promotora == promotora, ComissaoRegra.operadora == operadora,
        ComissaoRegra.modalidade == modalidade, ComissaoRegra.vigente_desde == body.vigente_desde,
    ).first()
    if not regra:
        regra = ComissaoRegra(promotora=promotora, operadora=operadora, modalidade=modalidade, vigente_desde=body.vigente_desde)
        db.add(regra)
    regra.comissao = body.comissao
    regra.vitalicio = body.vitalicio
    regra.parcelas = json.dumps([float(p) for p in body.parcelas])
    regra.updated_by = (current_user.first_name or current_user.username or current_user.email)
    db.commit()
    db.refresh(regra)
    return _out(regra)


@router.delete("/regras/{regra_id}")
def excluir(regra_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _check(current_user)
    regra = db.query(ComissaoRegra).filter(ComissaoRegra.id == regra_id).first()
    if not regra:
        raise HTTPException(status_code=404, detail="Regra não encontrada")
    db.delete(regra)
    db.commit()
    return {"ok": True}


@router.get("/lead/{lead_id}")
def comissao_do_lead(lead_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Comissao prevista do contrato do lead (card Receita da ficha). None = sem dados de venda."""
    _check(current_user)
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    return calcular(db, lead)
