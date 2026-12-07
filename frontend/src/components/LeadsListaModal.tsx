import { useEffect, useState } from 'react'
import { X, Search } from 'lucide-react'
import { statusLabel } from '../utils/statusLabel'
import { parseUTC, calendarDaysAgo } from '../utils/date'
import { reportStatusColor, reportPerceptionColor } from '../utils/reportColors'
import LeadPeekDrawer from './LeadPeekDrawer'
import '../styles/leads-report-theme.css'
import '../styles/fluxo-vendas.css'

// Janela com a lista de leads (mesma tabela e painel do Fluxo de vendas / Relatório de Leads).
// Recebe os leads prontos; a lista é a "foto" de quando abriu: o lead não some ao trocar o
// status pelo painel.

export interface ListaLead {
  id: string; name: string; email: string | null; phone: string | null; attendant: string | null
  origem: string | null; conversion_point: string | null; status: string | null; perception: string | null
  value_potential: number | null; operadoras_enviadas: string | null; modalidade: string | null
  created_at: string | null; updated_at: string | null; retrabalhado_em: string | null
  is_renutrucao: boolean; vidas: number | null
}

const brl = (n: number) => 'R$ ' + n.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const leadsTxt = (q: number) => (q === 1 ? 'lead' : 'leads')
const fmtDate = (iso: string) => new Date(parseUTC(iso)).toLocaleDateString('pt-BR')
function fmtAgo(iso: string | null): string {
  if (!iso) return '—'
  const days = calendarDaysAgo(parseUTC(iso))
  if (days <= 0) return 'hoje'
  if (days === 1) return 'ontem'
  if (days < 30) return `há ${days} dias`
  const m = Math.floor(days / 30)
  if (m < 12) return `há ${m} ${m === 1 ? 'mês' : 'meses'}`
  const y = Math.floor(m / 12)
  return `há ${y} ${y === 1 ? 'ano' : 'anos'}`
}
function initials(name: string) {
  const p = name.trim().split(/\s+/)
  return ((p[0]?.[0] ?? '') + (p.length > 1 ? p[p.length - 1][0] : '')).toUpperCase()
}

function TonalPill({ color, children }: { color: string; children: React.ReactNode }) {
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center', gap: 5, whiteSpace: 'nowrap',
      fontSize: 11.5, fontWeight: 600, padding: '3px 9px', borderRadius: 20,
      background: `color-mix(in srgb, ${color} 10%, transparent)`, color,
      border: `1px solid color-mix(in srgb, ${color} 30%, transparent)`,
    }}>
      <span style={{ width: 6, height: 6, borderRadius: '50%', background: 'currentColor', flexShrink: 0 }} />
      {children}
    </span>
  )
}

const COLUMNS: { key: keyof ListaLead; label: string }[] = [
  { key: 'name', label: 'Cliente' },
  { key: 'attendant', label: 'Atendente' },
  { key: 'origem', label: 'Origem' },
  { key: 'vidas', label: 'Vidas' },
  { key: 'value_potential', label: 'Cotação' },
  { key: 'operadoras_enviadas', label: 'Operadora' },
  { key: 'perception', label: 'Temperatura' },
  { key: 'status', label: 'Status' },
  { key: 'created_at', label: 'Entrada' },
  { key: 'updated_at', label: 'Atualização' },
]

interface Props { titulo: string; subtitulo: string; cor?: string; leads: ListaLead[]; onClose: () => void }

export default function LeadsListaModal({ titulo, subtitulo, cor, leads, onClose }: Props) {
  const [busca, setBusca] = useState('')
  const [buscaDeb, setBuscaDeb] = useState('')
  const [sortCol, setSortCol] = useState<keyof ListaLead>('value_potential')
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc')
  const [peek, setPeek] = useState<ListaLead | null>(null)
  const [statusLocal, setStatusLocal] = useState<Record<string, string>>({})

  useEffect(() => { const t = setTimeout(() => setBuscaDeb(busca), 250); return () => clearTimeout(t) }, [busca])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !peek) onClose() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [peek, onClose])

  const base = leads.map(l => (statusLocal[l.id] ? { ...l, status: statusLocal[l.id] } : l))
  const total = leads.reduce((s, l) => s + (l.value_potential || 0), 0)
  const q = buscaDeb.trim().toLowerCase(), qd = q.replace(/\D/g, '')
  const linhas = base
    .filter(l => !q || l.name.toLowerCase().includes(q) || (qd.length > 0 && (l.phone || '').replace(/\D/g, '').includes(qd)) || (l.email || '').toLowerCase().includes(q))
    .sort((a, b) => {
      const va = a[sortCol] ?? '', vb = b[sortCol] ?? ''
      const r = typeof va === 'number' && typeof vb === 'number' ? va - vb : String(va).localeCompare(String(vb), 'pt-BR')
      return sortDir === 'asc' ? r : -r
    })
  function ordenar(k: keyof ListaLead) {
    if (sortCol === k) setSortDir(d => (d === 'asc' ? 'desc' : 'asc'))
    else { setSortCol(k); setSortDir(k === 'name' || k === 'attendant' || k === 'origem' ? 'asc' : 'desc') }
  }
  const idx = peek ? linhas.findIndex(l => l.id === peek.id) : -1

  return (
    <div className="lr-theme">
      <div className="fv-scrim" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
        <div className="fv-box" role="dialog" aria-modal="true" aria-labelledby="ll-mt">
          <div className="fv-bh">
            <div>
              <h2 id="ll-mt">{cor && <span className="fv-dot" style={{ '--c': cor } as React.CSSProperties} />}{titulo}</h2>
              <p>{leads.length} {leadsTxt(leads.length)} · {brl(total)} · {subtitulo}</p>
            </div>
            <button className="fv-x" onClick={onClose} aria-label="Fechar"><X size={16} /></button>
          </div>
          <label className="fv-search"><Search size={15} /><input autoFocus value={busca} onChange={e => setBusca(e.target.value)} placeholder="Buscar por nome, telefone ou e-mail" aria-label="Buscar lead" /></label>
          <div className="fv-tbl">
            <table>
              <thead>
                <tr>{COLUMNS.map(c => (
                  <th key={c.key} onClick={() => ordenar(c.key)}>
                    {c.label}{sortCol === c.key && <span style={{ marginLeft: 4, opacity: 0.7 }}>{sortDir === 'asc' ? '↑' : '↓'}</span>}
                  </th>
                ))}</tr>
              </thead>
              <tbody>
                {linhas.length === 0 ? (
                  <tr><td colSpan={COLUMNS.length} style={{ padding: '40px 22px', textAlign: 'center', color: 'var(--text-subtle)', cursor: 'default' }}>Nenhum lead encontrado.</td></tr>
                ) : linhas.map(l => {
                  const ops = (l.operadoras_enviadas || '').split(',').map(s => s.trim()).filter(Boolean)
                  const pc = reportPerceptionColor(l.perception)
                  return (
                    <tr key={l.id} onClick={() => setPeek(l)} className={peek?.id === l.id ? 'cur' : undefined}>
                      <td style={{ fontSize: 14, fontWeight: 500, color: 'var(--text-2)' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                          <span style={{ width: 30, height: 30, borderRadius: 9, flexShrink: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 11, fontWeight: 700, color: '#fff', background: '#94A3B8' }}>{initials(l.name)}</span>
                          <div style={{ minWidth: 0 }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                              <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-1)' }}>{l.name}</span>
                              {l.is_renutrucao && <span title={l.retrabalhado_em ? `Reativado em ${fmtDate(l.retrabalhado_em)}` : undefined} style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--accent-strong)', background: 'var(--accent-weak)', borderRadius: 5, padding: '2px 6px', whiteSpace: 'nowrap' }}>Renutrição</span>}
                            </div>
                            {(l.phone || l.email) && <div style={{ fontSize: 12, color: 'var(--text-subtle)', marginTop: 1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: 200 }}>{l.phone || l.email}</div>}
                          </div>
                        </div>
                      </td>
                      <td style={{ fontSize: 13, color: 'var(--text-3b)' }}>{l.attendant ?? '—'}</td>
                      <td style={{ maxWidth: 128 }} title={[l.origem, l.conversion_point].filter(Boolean).join(' · ') || undefined}>
                        <div style={{ fontSize: 13, color: 'var(--text-3b)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{l.origem || '—'}</div>
                        {l.conversion_point && <div style={{ fontSize: 11.5, color: 'var(--text-subtle)', marginTop: 1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{l.conversion_point}</div>}
                      </td>
                      <td style={{ fontSize: 13, color: l.vidas ? 'var(--text-2)' : 'var(--text-subtle)', fontVariantNumeric: 'tabular-nums' }}>{l.vidas ?? '—'}</td>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        <div style={{ fontSize: 13, fontWeight: 700, color: l.value_potential ? 'var(--text-1)' : 'var(--text-subtle)' }}>{l.value_potential ? brl(l.value_potential) : '—'}</div>
                        {l.modalidade && <div style={{ fontSize: 11.5, color: 'var(--text-subtle)', marginTop: 1 }}>{l.modalidade}</div>}
                      </td>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        {ops.length > 0
                          ? <span title={ops.join(', ')} style={{ fontSize: 13, color: 'var(--text-2)' }}>{ops[0]}{ops.length > 1 && <span style={{ fontSize: 11.5, color: 'var(--text-subtle)', marginLeft: 4 }}>+{ops.length - 1}</span>}</span>
                          : <span style={{ fontSize: 13, color: 'var(--text-subtle)' }}>—</span>}
                      </td>
                      <td>{pc ? <TonalPill color={pc}>{l.perception}</TonalPill> : <span style={{ color: 'var(--text-subtle)' }}>—</span>}</td>
                      <td><TonalPill color={reportStatusColor(l.status)}>{statusLabel(l.status)}</TonalPill></td>
                      <td style={{ whiteSpace: 'nowrap' }} title={l.retrabalhado_em ? `Reativado em ${fmtDate(l.retrabalhado_em)}` : undefined}>
                        <div style={{ fontSize: 13, color: 'var(--text-3b)', fontVariantNumeric: 'tabular-nums' }}>{l.created_at ? fmtDate(l.created_at) : '—'}</div>
                        <div style={{ fontSize: 11.5, color: 'var(--text-subtle)', marginTop: 1 }}>{l.retrabalhado_em ? `reativado ${fmtAgo(l.retrabalhado_em)}` : fmtAgo(l.created_at)}</div>
                      </td>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        <div style={{ fontSize: 13, color: 'var(--text-3b)', fontVariantNumeric: 'tabular-nums' }}>{l.updated_at ? fmtDate(l.updated_at) : '—'}</div>
                        {l.updated_at && <div style={{ fontSize: 11.5, color: 'var(--text-subtle)', marginTop: 1 }}>{fmtAgo(l.updated_at)}</div>}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div className="fv-bf">Mostrando {linhas.length} de {base.length} {leadsTxt(base.length)} · clique no lead para abrir o painel.</div>
        </div>

        {peek && (
          <LeadPeekDrawer
            key="peek"
            lead={peek}
            onClose={() => setPeek(null)}
            onOpenFull={() => window.open(`/leads/${peek.id}`, '_blank')}
            position={idx >= 0 ? { index: idx + 1, total: linhas.length } : undefined}
            onPrev={idx > 0 ? () => setPeek(linhas[idx - 1]) : undefined}
            onNext={idx >= 0 && idx < linhas.length - 1 ? () => setPeek(linhas[idx + 1]) : undefined}
            onStatusChanged={(id, status) => setStatusLocal(s => ({ ...s, [id]: status }))}
          />
        )}
      </div>
    </div>
  )
}
