from sqlalchemy import Column, String, Numeric, Date, Text, TIMESTAMP, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
import uuid
from app.database import Base


class ComissaoRegra(Base):
    """% de comissao + vitalicio que uma promotora paga por operadora e modalidade
    (Financeiro > Comissionamento). Mudar o % cria uma regra nova com outra
    vigente_desde: o contrato usa a regra vigente na data da venda, entao as
    antigas nunca sao sobrescritas. `parcelas` = JSON com o % de cada mes pago
    pelo cliente (soma = comissao); o vitalicio comeca depois da ultima parcela."""
    __tablename__ = "comissao_regras"
    __table_args__ = (UniqueConstraint("promotora", "operadora", "modalidade", "vigente_desde", name="uq_comissao_regra_vigencia"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=text("uuid_generate_v4()"))
    promotora = Column(String(120), nullable=False, index=True)
    operadora = Column(String(60), nullable=False)
    modalidade = Column(String(20), nullable=False)   # PF | PME | Adesão | Odonto
    vigente_desde = Column(Date, nullable=False)
    comissao = Column(Numeric(8, 2), nullable=False)
    vitalicio = Column(Numeric(6, 2), nullable=False, default=0)
    parcelas = Column(Text, nullable=False)           # JSON: [100, 100, 100]
    updated_by = Column(String(255), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.now())
