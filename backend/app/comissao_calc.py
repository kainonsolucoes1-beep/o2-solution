"""Comissao prevista de um contrato: valor do contrato x % da regra do Comissionamento.

Dados do contrato = ultimo envio pra emissao (promotora, operadora, modalidade,
valor); sem envio, cai nos campos da planilha (receita_*). A regra usada e' a
vigente na data da venda (= data da emissao). Parcela N da comissao = N-esimo mes
pago pelo cliente; ela conta como recebida pela mesma regra da Receita: celula
VERDE na planilha (LeadParcela.status 'recebido', numero N). O vitalicio comeca
no mes seguinte a ultima parcela.
"""
import json
from datetime import timedelta

from sqlalchemy.orm import Session

from app.comissao_nomes import MODALIDADE_ALIASES, OPERADORA_ALIASES, PROMOTORA_ALIASES, chave_canonica
from app.models.comissao import ComissaoRegra
from app.models.lead import Lead, LeadEmissao, LeadParcela


def _f(v) -> float:
    return round(float(v), 2) if v is not None else 0.0


def calcular(db: Session, lead: Lead) -> dict | None:
    env = (
        db.query(LeadEmissao).filter(LeadEmissao.lead_id == lead.id)
        .order_by(LeadEmissao.enviado_em.desc()).first()
    )
    promotora = (env.promotora if env else None) or lead.receita_promotora
    operadora = (env.operadora if env else None) or lead.receita_operadora
    modalidade = (env.modalidade if env else None) or lead.receita_modalidade or lead.modalidade
    valor = (env.valor if env and env.valor is not None else None) or lead.value_potential
    if env:
        data_venda = (env.enviado_em - timedelta(hours=3)).date()   # UTC -> horario de Brasilia
    elif lead.receita_data_venda:
        data_venda = lead.receita_data_venda.date()
    else:
        return None
    if not (promotora and operadora and modalidade):
        return None

    base = {
        "promotora": promotora, "operadora": operadora, "modalidade": modalidade,
        "valor_contrato": _f(valor), "data_venda": data_venda.isoformat(),
    }
    kp = chave_canonica(promotora, PROMOTORA_ALIASES)
    ko = chave_canonica(operadora, OPERADORA_ALIASES)
    km = chave_canonica(modalidade, MODALIDADE_ALIASES)
    candidatas = [
        r for r in db.query(ComissaoRegra).filter(ComissaoRegra.vigente_desde <= data_venda).all()
        if chave_canonica(r.promotora, PROMOTORA_ALIASES) == kp
        and chave_canonica(r.operadora, OPERADORA_ALIASES) == ko
        and chave_canonica(r.modalidade, MODALIDADE_ALIASES) == km
    ]
    if not candidatas:
        return {**base, "regra": None}
    regra = max(candidatas, key=lambda r: r.vigente_desde)

    pcts = [float(x) for x in json.loads(regra.parcelas)]
    v = float(valor or 0)
    pagas = {
        p.numero: p for p in db.query(LeadParcela).filter(LeadParcela.lead_id == lead.id, LeadParcela.descricao.is_(None)).all()
        if p.numero is not None
    }
    parcelas = []
    for i, pct in enumerate(pcts, start=1):
        p = pagas.get(i)
        parcelas.append({
            "numero": i, "pct": pct, "valor": round(v * pct / 100, 2),
            "status": "recebida" if p is not None and p.status == "recebido" else "prevista",
            "planilha_valor": _f(p.valor) if p is not None else None,
        })
    return {
        **base,
        "regra": {
            "vigente_desde": regra.vigente_desde.isoformat(), "comissao": _f(regra.comissao),
            "vitalicio": _f(regra.vitalicio), "promotora": regra.promotora,
        },
        "total": round(v * float(regra.comissao) / 100, 2),
        "recebido": round(sum(p["valor"] for p in parcelas if p["status"] == "recebida"), 2),
        "parcelas": parcelas,
        "vitalicio_mensal": round(v * float(regra.vitalicio) / 100, 2),
        "vitalicio_a_partir": len(pcts) + 1,
    }
