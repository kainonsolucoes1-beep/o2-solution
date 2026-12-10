import { useEffect, useState } from 'react'
import api from '../api'
import { fmtBRL } from '../utils/leadFormat'

interface ParcelaComissao { numero: number; pct: number; valor: number; status: 'recebida' | 'prevista'; planilha_valor: number | null }
interface Comissao {
  promotora: string; operadora: string; modalidade: string; valor_contrato: number; data_venda: string
  regra: { vigente_desde: string; comissao: number; vitalicio: number; promotora: string } | null
  total?: number; recebido?: number; parcelas?: ParcelaComissao[]; vitalicio_mensal?: number; vitalicio_a_partir?: number
}

const pct = (n: number) => `${n.toLocaleString('pt-BR', { maximumFractionDigits: 2 })}%`
const cap: React.CSSProperties = { fontSize: 10.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--text-3b)' }

// Comissão prevista do contrato (Financeiro > Comissionamento): valor do contrato x %
// da regra vigente na data da venda. Parcela recebida = célula verde na planilha.
export default function LeadComissaoBloco({ leadId, refreshKey }: { leadId: string; refreshKey?: unknown }) {
  const [c, setC] = useState<Comissao | null>(null)

  useEffect(() => {
    let vivo = true
    api.get<Comissao | null>(`/api/v1/comissionamento/lead/${leadId}`)
      .then(r => { if (vivo) setC(r.data) })
      .catch(() => { if (vivo) setC(null) })
    return () => { vivo = false }
  }, [leadId, refreshKey])

  if (!c) return null

  if (!c.regra) {
    return (
      <div>
        <span style={cap}>Comissão</span>
        <p style={{ margin: '6px 0 0', padding: '8px 10px', borderRadius: 8, background: 'var(--warning-weak)', color: 'var(--text-2)', fontSize: 12, lineHeight: 1.5 }}>
          Sem regra de comissão para <b>{c.promotora} · {c.operadora} · {c.modalidade}</b> na data da venda.
        </p>
        <div style={{ height: 1, background: 'var(--border)', marginTop: 14 }} />
      </div>
    )
  }

  const parcelas = c.parcelas ?? []
  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 8 }}>
        <span style={cap}>Comissão prevista</span>
        <span style={{ fontSize: 11.5, color: 'var(--text-muted)', textAlign: 'right' }}>{c.regra.promotora} · {pct(c.regra.comissao)}</span>
      </div>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginTop: 4 }}>
        <span style={{ fontSize: 19, fontWeight: 700, color: 'var(--text-1)', fontVariantNumeric: 'tabular-nums', letterSpacing: '-0.01em' }}>{fmtBRL(c.total ?? 0)}</span>
        {(c.recebido ?? 0) > 0 && <span style={{ fontSize: 12, color: 'var(--success)', fontWeight: 600 }}>{fmtBRL(c.recebido ?? 0)} recebido</span>}
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', marginTop: 8 }}>
        {parcelas.map(p => {
          const ok = p.status === 'recebida'
          const difere = p.planilha_valor != null && Math.abs(p.planilha_valor - p.valor) > 0.01
          return (
            <div key={p.numero} style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto auto', alignItems: 'center', gap: 10, padding: '6px 0', borderTop: '1px solid var(--border)', fontSize: 12.5 }}>
              <span style={{ color: 'var(--text-2)' }}>{p.numero}º mês pago <span style={{ color: 'var(--text-subtle)' }}>· {pct(p.pct)}</span></span>
              <span style={{ textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontWeight: 600, color: 'var(--text-1)' }}>
                {fmtBRL(p.valor)}
                {difere && <span title="Valor diferente na planilha" style={{ display: 'block', fontSize: 10.5, fontWeight: 500, color: 'var(--warning)' }}>planilha {fmtBRL(p.planilha_valor!)}</span>}
              </span>
              <span style={{ fontSize: 10.5, fontWeight: 700, borderRadius: 999, padding: '2px 8px', background: ok ? 'var(--success-weak)' : 'var(--bg-subtle)', color: ok ? 'var(--success)' : 'var(--text-muted)' }}>
                {ok ? 'Recebida' : 'Prevista'}
              </span>
            </div>
          )
        })}
        {(c.regra.vitalicio ?? 0) > 0 && (
          <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, padding: '6px 0', borderTop: '1px solid var(--border)', fontSize: 12.5, color: 'var(--text-muted)' }}>
            <span>Vitalício do {c.vitalicio_a_partir}º mês em diante · {pct(c.regra.vitalicio)}</span>
            <span style={{ fontVariantNumeric: 'tabular-nums', fontWeight: 600, color: 'var(--text-2)' }}>{fmtBRL(c.vitalicio_mensal ?? 0)}/mês</span>
          </div>
        )}
      </div>
      <div style={{ height: 1, background: 'var(--border)', marginTop: 10 }} />
    </div>
  )
}
