import { useEffect, useMemo, useState, type CSSProperties } from 'react'
import { Plus } from 'lucide-react'
import api from '../api'
import { useTheme } from '../ThemeContext'
import SinoSlot, { VerComoSlot } from '../components/SinoSlot'

interface Regra {
  id: string
  promotora: string
  operadora: string
  modalidade: string
  vigente_desde: string
  comissao: number
  vitalicio: number
  parcelas: number[]
  updated_by: string | null
  created_at: string | null
}
interface Resp {
  promotoras: string[]
  operadoras: string[]
  modalidades: string[]
  regras: Regra[]
  ultima_alteracao: { por: string | null; em: string | null } | null
}
interface Draft { op: string; com: string; vit: string; desde: string; p: string[] }

const N_PARCELAS = [1, 2, 3, 4, 5, 6]

const pct = (n: number) => `${n.toLocaleString('pt-BR', { maximumFractionDigits: 2 })}%`
const num = (s: string) => { const v = parseFloat(String(s).replace(',', '.')); return isNaN(v) ? 0 : v }
const br = (iso: string) => iso.slice(0, 10).split('-').reverse().join('/')
const hojeIso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` }
const proxMesIso = () => { const d = new Date(); const m = new Date(d.getFullYear(), d.getMonth() + 1, 1); return `${m.getFullYear()}-${String(m.getMonth() + 1).padStart(2, '0')}-01` }
const menos1 = (iso: string) => { const d = new Date(`${iso}T12:00:00`); d.setDate(d.getDate() - 1); return br(d.toISOString().slice(0, 10)) }
const txt = (n: number) => String(n).replace('.', ',')
function dividir(total: number, n: number): string[] {
  const base = Math.floor((total / n) * 100) / 100
  const arr = Array(n).fill(base)
  arr[n - 1] = Math.round((total - base * (n - 1)) * 100) / 100
  return arr.map(txt)
}

const INP: CSSProperties = { height: 40, width: '100%', boxSizing: 'border-box', padding: '0 12px', border: '1px solid var(--border)', borderRadius: 8, fontFamily: 'inherit', fontSize: 15, color: 'var(--text-1)', background: 'var(--bg-card)' }

// fora do componente: definido dentro, o input remontaria a cada tecla e perderia o foco
function Pct({ value, onChange, big }: { value: string; onChange: (v: string) => void; big?: boolean }) {
  return (
    <div style={{ position: 'relative' }}>
      <input inputMode="decimal" value={value} onChange={e => onChange(e.target.value)}
        style={big
          ? { ...INP, border: 0, height: 30, padding: '0 22px 0 0', fontSize: 20, fontWeight: 700, background: 'transparent' }
          : { ...INP, textAlign: 'right', paddingRight: 28, fontWeight: 700 }} />
      <b style={{ position: 'absolute', right: big ? 0 : 12, top: '50%', transform: 'translateY(-50%)', fontSize: big ? 16 : 14, color: 'var(--text-muted)', fontWeight: 600 }}>%</b>
    </div>
  )
}

export default function FinanceiroComissionamento() {
  const { dark } = useTheme()
  const C = {
    accent: dark ? '#60A5FA' : '#2563EB',
    accentFg: dark ? '#93C5FD' : '#1D4ED8',
    accentBg: dark ? 'rgba(96,165,250,0.14)' : '#EFF6FF',
    ok: dark ? '#34D399' : '#047857',
    okBg: dark ? 'rgba(52,211,153,0.14)' : '#ECFDF5',
    warn: dark ? '#FBBF24' : '#B45309',
    warnBg: dark ? 'rgba(251,191,36,0.14)' : '#FFFBEB',
    rowOn: dark ? 'rgba(96,165,250,0.07)' : '#F8FAFF',
    soft: dark ? 'rgba(255,255,255,0.03)' : '#FAFAFB',
  }

  const [data, setData] = useState<Resp | null>(null)
  const [erro, setErro] = useState(false)
  const [extras, setExtras] = useState<string[]>([])
  const [prom, setProm] = useState<string | null>(null)
  const [mod, setMod] = useState('PME')
  const [edit, setEdit] = useState<string | null>(null)        // operadora aberta | '__novo'
  const [aba, setAba] = useState<'editar' | 'historico'>('editar')
  const [d, setD] = useState<Draft>({ op: '', com: '', vit: '', desde: proxMesIso(), p: ['', '', ''] })
  const [saving, setSaving] = useState(false)
  const [formErr, setFormErr] = useState('')
  const [toast, setToast] = useState('')
  const [novaProm, setNovaProm] = useState<string | null>(null)

  function carregar() {
    setErro(false)
    api.get<Resp>('/api/v1/comissionamento').then(r => setData(r.data)).catch(() => setErro(true))
  }
  useEffect(carregar, [])

  const regras = data?.regras ?? []
  const promotoras = useMemo(() => {
    const s = new Set([...(data?.promotoras ?? []), ...extras])
    return [...s].sort((a, b) => a.localeCompare(b, 'pt-BR'))
  }, [data, extras])
  useEffect(() => { if (!prom && promotoras.length) setProm(promotoras[0]) }, [promotoras, prom])

  const hoje = hojeIso()
  // por operadora: historico (mais nova primeiro), regra vigente hoje e a proxima agendada
  const grupos = useMemo(() => {
    const m = new Map<string, Regra[]>()
    for (const r of regras) {
      if (r.promotora !== prom || r.modalidade !== mod) continue
      m.set(r.operadora, [...(m.get(r.operadora) ?? []), r])
    }
    return [...m.entries()].map(([op, hist]) => {
      hist.sort((a, b) => b.vigente_desde.localeCompare(a.vigente_desde))
      const vigente = hist.find(h => h.vigente_desde <= hoje) ?? hist[hist.length - 1]
      const futura = hist.find(h => h.vigente_desde > hoje && h !== vigente) ?? null
      return { op, hist, vigente, futura }
    }).sort((a, b) => a.op.localeCompare(b.op, 'pt-BR'))
  }, [regras, prom, mod, hoje])

  const nPorProm = (p: string) => new Set(regras.filter(r => r.promotora === p).map(r => `${r.operadora}|${r.modalidade}`)).size
  const nPorMod = (m: string) => new Set(regras.filter(r => r.promotora === prom && r.modalidade === m).map(r => r.operadora)).size
  const usadas = grupos.map(g => g.op)
  const opsLivres = (data?.operadoras ?? []).filter(o => !usadas.includes(o))
  const grupoAberto = grupos.find(g => g.op === edit) ?? null

  function trocar(fn: () => void) { fn(); setEdit(null); setToast('') }
  function abrir(op: string) {
    if (edit === op) { setEdit(null); return }
    const g = grupos.find(x => x.op === op)
    const base = g?.futura ?? g?.vigente
    setD(base
      ? { op, com: txt(base.comissao), vit: txt(base.vitalicio), desde: proxMesIso(), p: base.parcelas.map(txt) }
      : { op, com: '', vit: '', desde: proxMesIso(), p: ['', '', ''] })
    setAba('editar'); setFormErr(''); setToast(''); setEdit(op)
  }
  function nova() {
    setD({ op: opsLivres[0] ?? '', com: '', vit: '', desde: proxMesIso(), p: ['', '', ''] })
    setAba('editar'); setFormErr(''); setToast(''); setEdit('__novo')
  }

  const com = num(d.com)
  const soma = d.p.reduce((a, x) => a + num(x), 0)
  const somaOk = com > 0 && Math.abs(soma - com) < 0.01
  const valido = !!d.op && somaOk && !!d.desde

  function salvar() {
    if (!valido || !prom || saving) return
    setSaving(true); setFormErr('')
    api.post('/api/v1/comissionamento/regras', {
      promotora: prom, operadora: d.op, modalidade: mod, vigente_desde: d.desde,
      comissao: com, vitalicio: num(d.vit), parcelas: d.p.map(num),
    }).then(() => {
      setEdit(null)
      setToast(`${d.op} · ${mod}: nova regra salva, vale a partir de ${br(d.desde)}.`)
      carregar()
    }).catch(e => setFormErr(e.response?.data?.detail || 'Erro ao salvar a regra'))
      .finally(() => setSaving(false))
  }
  function excluir(r: Regra) {
    if (!window.confirm(`Excluir a regra de ${r.operadora} ${r.modalidade} que vale desde ${br(r.vigente_desde)}?`)) return
    api.delete(`/api/v1/comissionamento/regras/${r.id}`).then(carregar).catch(() => window.alert('Erro ao excluir'))
  }
  function addPromotora() {
    const nome = (novaProm ?? '').trim()
    if (nome) { setExtras(x => [...x, nome]); trocar(() => setProm(nome)) }
    setNovaProm(null)
  }

  // ---------- estilos ----------
  const card: CSSProperties = { background: 'var(--bg-card)', border: '1px solid var(--border)', borderRadius: 12 }
  const btn: CSSProperties = { height: 36, padding: '0 14px', border: '1px solid var(--border)', borderRadius: 8, background: 'var(--bg-card)', color: 'var(--text-2)', fontSize: 14, fontFamily: 'inherit', cursor: 'pointer' }
  const btnPri: CSSProperties = { ...btn, border: 0, background: C.accent, color: dark ? '#0F172A' : '#fff', fontWeight: 600, padding: '0 16px', display: 'inline-flex', alignItems: 'center', gap: 6 }
  const cap: CSSProperties = { fontSize: 11, fontWeight: 700, letterSpacing: '.06em', textTransform: 'uppercase', color: 'var(--text-subtle)' }
  const lbl: CSSProperties = { fontSize: 13, fontWeight: 600, color: 'var(--text-2)', display: 'flex', alignItems: 'center', gap: 6, minHeight: 18 }
  const inp = INP
  const th: CSSProperties = { padding: '10px 14px', fontSize: 11, fontWeight: 600, letterSpacing: '.05em', textTransform: 'uppercase', color: 'var(--text-muted)', borderBottom: '1px solid var(--border)', textAlign: 'left' }
  const td: CSSProperties = { padding: '12px 14px', fontSize: 14, borderBottom: '1px solid var(--border)', color: 'var(--text-1)', verticalAlign: 'middle' }

  const ultima = data?.ultima_alteracao

  return (
    <div style={{ padding: '28px 32px', maxWidth: 1240, margin: '0 auto', background: dark ? 'transparent' : '#EEF1F5', minHeight: '100%' }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', justifyContent: 'space-between', gap: 16, marginBottom: 20 }}>
        <div>
          <h1 style={{ fontSize: 22, fontWeight: 700, color: 'var(--text-1)', margin: 0, letterSpacing: '-0.02em' }}>Comissionamento</h1>
          {ultima?.em && (
            <p style={{ fontSize: 13, color: 'var(--text-muted)', margin: '4px 0 0' }}>
              Última alteração{ultima.por ? ` por ${ultima.por}` : ''} em {br(ultima.em)}
            </p>
          )}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}><VerComoSlot /><SinoSlot /></div>
      </div>

      {erro ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: 'var(--text-2)' }}>
          Não foi possível carregar o comissionamento.
          <button onClick={carregar} style={{ color: C.accent, background: 'none', border: 'none', cursor: 'pointer', fontWeight: 600, padding: 0 }}>Tentar novamente</button>
        </div>
      ) : !data ? (
        <p style={{ fontSize: 13, color: 'var(--text-subtle)' }}>Carregando…</p>
      ) : (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 20, alignItems: 'flex-start' }}>
          {/* promotoras */}
          <nav aria-label="Promotoras" style={{ ...card, flex: '1 1 240px', maxWidth: 280, padding: 8, display: 'flex', flexDirection: 'column', gap: 2 }}>
            <span style={{ ...cap, color: 'var(--text-muted)', padding: '8px 12px' }}>Promotoras</span>
            {promotoras.map(p => {
              const n = nPorProm(p), on = p === prom
              return (
                <button key={p} onClick={() => trocar(() => setProm(p))}
                  style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, minHeight: 44, padding: '0 12px', border: 0, borderRadius: 8, background: on ? C.accentBg : 'transparent', color: on ? C.accentFg : 'var(--text-1)', fontWeight: on ? 600 : 400, fontSize: 14, fontFamily: 'inherit', textAlign: 'left', cursor: 'pointer' }}>
                  <span>{p}</span>
                  <small style={{ fontSize: 12, fontWeight: 500, whiteSpace: 'nowrap', color: on ? C.accentFg : n ? 'var(--text-muted)' : C.warn }}>
                    {n ? `${n} ${n === 1 ? 'regra' : 'regras'}` : 'sem comissão'}
                  </small>
                </button>
              )
            })}
            {novaProm === null ? (
              <button onClick={() => setNovaProm('')}
                style={{ height: 40, marginTop: 6, border: '1px dashed var(--border)', borderRadius: 8, background: 'transparent', color: 'var(--text-2)', fontSize: 13, fontWeight: 500, fontFamily: 'inherit', cursor: 'pointer' }}>
                + Nova promotora
              </button>
            ) : (
              <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
                <input autoFocus value={novaProm} placeholder="Nome da promotora" onChange={e => setNovaProm(e.target.value)}
                  onKeyDown={e => { if (e.key === 'Enter') addPromotora(); if (e.key === 'Escape') setNovaProm(null) }}
                  style={{ ...inp, height: 36, fontSize: 14 }} />
                <button onClick={addPromotora} style={{ ...btnPri, height: 36, padding: '0 12px' }}>OK</button>
              </div>
            )}
          </nav>

          {/* operadoras da promotora */}
          {prom && (
            <section style={{ ...card, flex: '999 1 560px', minWidth: 0, padding: 20, display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                <h2 style={{ margin: 0, fontSize: 18, fontWeight: 600, color: 'var(--text-1)' }}>{prom}</h2>
                {opsLivres.length > 0 && <button onClick={nova} style={btnPri}><Plus size={15} />Adicionar operadora</button>}
              </div>

              <div role="tablist" aria-label="Modalidade" style={{ display: 'flex', gap: 4, borderBottom: '1px solid var(--border)', overflowX: 'auto' }}>
                {data.modalidades.map(m => {
                  const on = m === mod, n = nPorMod(m)
                  return (
                    <button key={m} role="tab" aria-selected={on} onClick={() => trocar(() => setMod(m))}
                      style={{ height: 40, padding: '0 14px', border: 0, borderBottom: `2px solid ${on ? C.accent : 'transparent'}`, background: 'transparent', fontSize: 14, fontFamily: 'inherit', fontWeight: on ? 600 : 400, color: on ? C.accentFg : 'var(--text-2)', cursor: 'pointer', whiteSpace: 'nowrap' }}>
                      {m}{n > 0 && <small style={{ fontSize: 12, color: 'var(--text-subtle)', marginLeft: 5 }}>{n}</small>}
                    </button>
                  )
                })}
              </div>

              {toast && <div style={{ fontSize: 13, fontWeight: 600, color: C.ok, background: C.okBg, borderRadius: 8, padding: '8px 12px' }}>{toast}</div>}

              {grupos.length === 0 && edit !== '__novo' ? (
                <div style={{ border: '1px dashed var(--border)', borderRadius: 10, padding: 28, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 10, color: 'var(--text-muted)', fontSize: 14 }}>
                  Nenhuma operadora com comissão em {mod}.
                  {opsLivres.length > 0 && <button onClick={nova} style={btn}>+ Adicionar operadora</button>}
                </div>
              ) : grupos.length > 0 && (
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'separate', borderSpacing: 0, minWidth: 620, tableLayout: 'fixed' }}>
                    <colgroup><col style={{ width: '24%' }} /><col style={{ width: '14%' }} /><col style={{ width: '14%' }} /><col style={{ width: '17%' }} /><col style={{ width: '17%' }} /><col style={{ width: '14%' }} /></colgroup>
                    <thead>
                      <tr>
                        <th style={th}>Operadora</th>
                        <th style={th}>Comissão</th>
                        <th style={th}>Vitalício</th>
                        <th style={th}>Pagamento</th>
                        <th style={th}>Vale a partir de</th>
                        <th style={th}><span style={{ position: 'absolute', left: -9999 }}>Ações</span></th>
                      </tr>
                    </thead>
                    <tbody>
                      {grupos.map(g => {
                        const v = g.vigente, on = edit === g.op
                        const n = v.parcelas.length
                        return (
                          <tr key={g.op} style={{ background: on ? C.rowOn : undefined }}>
                            <td style={{ ...td, fontWeight: 600 }}>{g.op}</td>
                            <td style={{ ...td, fontWeight: 700, fontSize: 15, fontVariantNumeric: 'tabular-nums' }}>{pct(v.comissao)}</td>
                            <td style={{ ...td, fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>{pct(v.vitalicio)}</td>
                            <td style={td}>
                              <button onClick={() => abrir(g.op)} title="Ver divisão das parcelas"
                                style={{ border: 0, background: 'none', padding: 0, fontSize: 14, fontWeight: 600, fontFamily: 'inherit', color: 'var(--text-1)', textDecoration: 'underline dotted', textDecorationColor: 'var(--text-subtle)', textUnderlineOffset: 4, cursor: 'pointer' }}>
                                {n} {n === 1 ? 'parcela' : 'parcelas'}
                              </button>
                            </td>
                            <td style={td}>
                              {br(v.vigente_desde)}
                              {g.futura && <div style={{ fontSize: 12, color: C.accentFg, marginTop: 2 }}>nova em {br(g.futura.vigente_desde)}: {pct(g.futura.comissao)}</div>}
                            </td>
                            <td style={{ ...td, textAlign: 'right' }}>
                              <button onClick={() => abrir(g.op)}
                                style={{ ...btn, height: 32, padding: '0 10px', fontSize: 13, fontWeight: on ? 600 : 500, background: on ? C.accentBg : 'var(--bg-card)', color: on ? C.accentFg : 'var(--text-2)' }}>
                                {on ? 'Fechar ▴' : 'Analisar ▾'}
                              </button>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              {edit && (
                <div style={{ ...card, boxShadow: '0 1px 3px rgba(16,24,40,.06)', overflow: 'hidden' }}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '14px 20px', borderBottom: '1px solid var(--border)', flexWrap: 'wrap' }}>
                    <div style={{ display: 'flex', alignItems: 'baseline', gap: 10 }}>
                      <span style={{ fontSize: 15, fontWeight: 700, color: 'var(--text-1)' }}>{edit === '__novo' ? `Nova operadora · ${mod}` : `${edit} · ${mod}`}</span>
                      <span style={{ fontSize: 13, color: 'var(--text-muted)' }}>{aba === 'historico' ? 'Histórico de regras' : 'Nova regra'}</span>
                    </div>
                    {grupoAberto && (
                      <div style={{ display: 'inline-flex', border: '1px solid var(--border)', borderRadius: 8, overflow: 'hidden' }}>
                        {(['editar', 'historico'] as const).map((a, i) => (
                          <button key={a} onClick={() => setAba(a)}
                            style={{ border: 0, borderLeft: i ? '1px solid var(--border)' : 0, padding: '6px 12px', fontSize: 13, fontFamily: 'inherit', cursor: 'pointer', background: aba === a ? C.soft : 'transparent', color: aba === a ? 'var(--text-1)' : 'var(--text-muted)', fontWeight: aba === a ? 600 : 400 }}>
                            {a === 'editar' ? 'Editar' : `Histórico (${grupoAberto.hist.length})`}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>

                  {aba === 'editar' || !grupoAberto ? (
                    <>
                      <div style={{ display: 'flex', flexWrap: 'wrap' }}>
                        <div style={{ flex: '1 1 280px', padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 16, borderRight: '1px solid var(--border)' }}>
                          <span style={cap}>Percentuais</span>
                          {edit === '__novo' && (
                            <label style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                              <span style={lbl}>Operadora</span>
                              <select value={d.op} onChange={e => setD({ ...d, op: e.target.value })} style={inp}>
                                {opsLivres.map(o => <option key={o} value={o}>{o}</option>)}
                              </select>
                            </label>
                          )}
                          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 12 }}>
                            <label style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                              <span style={lbl}>Comissão</span>
                              <Pct value={d.com} onChange={v => setD({ ...d, com: v, p: num(v) > 0 ? dividir(num(v), d.p.length) : d.p })} />
                            </label>
                            <label style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                              <span style={lbl}>Vitalício <i title="Pago todo mês, depois da última parcela, enquanto o contrato estiver ativo" style={{ fontStyle: 'normal', fontWeight: 400, color: 'var(--text-subtle)', cursor: 'help' }}>ⓘ</i></span>
                              <Pct value={d.vit} onChange={v => setD({ ...d, vit: v })} />
                            </label>
                          </div>
                          <label style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                            <span style={lbl}>Vale a partir de</span>
                            <input type="date" value={d.desde} onChange={e => setD({ ...d, desde: e.target.value })} style={inp} />
                          </label>
                        </div>
                        <div style={{ flex: '1.4 1 360px', padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 16 }}>
                          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                            <span style={cap}>Pagamento da comissão</span>
                            <span style={{ fontSize: 12, fontWeight: 600, borderRadius: 999, padding: '3px 10px', color: somaOk ? C.ok : C.warn, background: somaOk ? C.okBg : C.warnBg }}>
                              {com <= 0 ? 'informe a comissão' : somaOk ? `${pct(soma)} de ${pct(com)} ✓` : soma < com ? `faltam ${pct(com - soma)}` : `passou ${pct(soma - com)}`}
                            </span>
                          </div>
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                            <span style={lbl}>Parcelas</span>
                            <div style={{ display: 'inline-flex', border: '1px solid var(--border)', borderRadius: 8, overflow: 'hidden', width: 'max-content' }}>
                              {N_PARCELAS.map((n, i) => {
                                const on = n === d.p.length
                                return (
                                  <button key={n} onClick={() => setD({ ...d, p: com > 0 ? dividir(com, n) : Array(n).fill('') })}
                                    style={{ border: 0, borderLeft: i ? '1px solid var(--border)' : 0, padding: '7px 14px', fontSize: 14, fontFamily: 'inherit', cursor: 'pointer', background: on ? C.accent : 'var(--bg-card)', color: on ? (dark ? '#0F172A' : '#fff') : 'var(--text-muted)', fontWeight: on ? 600 : 400 }}>
                                    {n}
                                  </button>
                                )
                              })}
                            </div>
                          </div>
                          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(130px, 1fr))', gap: 10 }}>
                            {d.p.map((v, i) => (
                              <label key={i} style={{ border: '1px solid var(--border)', borderRadius: 10, padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 4 }}>
                                <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>{i + 1}º mês pago</span>
                                <Pct big value={v} onChange={nv => { const p = [...d.p]; p[i] = nv; setD({ ...d, p }) }} />
                              </label>
                            ))}
                          </div>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: 'var(--text-muted)' }}>
                            <span style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--text-subtle)' }} />
                            Do {d.p.length + 1}º mês em diante: vitalício {pct(num(d.vit))} ao mês
                          </div>
                        </div>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 8, padding: '12px 20px', borderTop: '1px solid var(--border)', background: C.soft, flexWrap: 'wrap' }}>
                        {formErr && <span style={{ fontSize: 13, color: C.warn, marginRight: 'auto' }}>{formErr}</span>}
                        <button onClick={() => setEdit(null)} style={btn}>Cancelar</button>
                        <button onClick={salvar} disabled={!valido || saving}
                          style={{ ...btnPri, opacity: valido && !saving ? 1 : 0.45, cursor: valido && !saving ? 'pointer' : 'not-allowed' }}>
                          {saving ? 'Salvando…' : 'Salvar regra'}
                        </button>
                      </div>
                    </>
                  ) : (
                    <>
                      <div style={{ padding: '8px 20px', overflowX: 'auto' }}>
                        <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: 560 }}>
                          <thead>
                            <tr>
                              <th style={{ ...th, width: 16, borderBottom: 0 }} />
                              {['Vigência', 'Comissão', 'Vitalício', 'Parcelas', 'Divisão', ''].map((h, i) => (
                                <th key={i} style={{ ...th, borderBottom: 0, textTransform: 'none', letterSpacing: 0, fontSize: 12, color: 'var(--text-subtle)', textAlign: i >= 1 && i <= 3 ? 'right' : 'left' }}>{h}</th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {grupoAberto.hist.map((h, i) => {
                              const ativa = h === grupoAberto.vigente
                              const ant = grupoAberto.hist[i - 1]
                              const periodo = !ant ? `Desde ${br(h.vigente_desde)}` : `${br(h.vigente_desde)} a ${menos1(ant.vigente_desde)}`
                              const c = ativa || h.vigente_desde > hoje ? 'var(--text-1)' : 'var(--text-muted)'
                              const cel: CSSProperties = { ...td, color: c, padding: '10px 8px' }
                              return (
                                <tr key={h.id}>
                                  <td style={{ ...cel, padding: '10px 0' }}><span style={{ display: 'block', width: 8, height: 8, borderRadius: '50%', background: ativa ? C.ok : 'var(--border)' }} /></td>
                                  <td style={{ ...cel, fontWeight: ativa ? 600 : 400 }}>
                                    {periodo}{h.vigente_desde > hoje && <span style={{ marginLeft: 8, fontSize: 11, fontWeight: 600, color: C.accentFg, background: C.accentBg, borderRadius: 999, padding: '1px 7px' }}>agendada</span>}
                                  </td>
                                  <td style={{ ...cel, textAlign: 'right', fontWeight: ativa ? 700 : 400 }}>{pct(h.comissao)}</td>
                                  <td style={{ ...cel, textAlign: 'right' }}>{pct(h.vitalicio)}</td>
                                  <td style={{ ...cel, textAlign: 'right' }}>{h.parcelas.length}</td>
                                  <td style={{ ...cel, paddingLeft: 24 }}>{h.parcelas.map(pct).join(' · ')}</td>
                                  <td style={{ ...cel, textAlign: 'right' }}>
                                    <button onClick={() => excluir(h)} title={h.updated_by ? `Lançada por ${h.updated_by}` : undefined}
                                      style={{ border: 0, background: 'none', color: 'var(--text-subtle)', fontSize: 12, fontFamily: 'inherit', cursor: 'pointer', padding: 0 }}>Excluir</button>
                                  </td>
                                </tr>
                              )
                            })}
                          </tbody>
                        </table>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '12px 20px', borderTop: '1px solid var(--border)', background: C.soft }}>
                        <button onClick={() => setEdit(null)} style={btn}>Fechar</button>
                        <button onClick={() => setAba('editar')} style={btnPri}>Nova regra</button>
                      </div>
                    </>
                  )}
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </div>
  )
}
