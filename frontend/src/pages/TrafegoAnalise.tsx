import { useEffect, useMemo, useRef, useState } from 'react'
import api from '../api'

// Equipe › Tráfego pago › Análise da campanha
// Funil (MQL → SQL → cotação → em andamento → venda), onde os leads estão hoje e por que
// cancelaram. Conta os leads que ENTRARAM no período e mostra a situação deles hoje.

type Plataforma = 'meta' | 'google'
interface Camp {
  nome: string; leads: number; mql: number; uma_vida: number; sql: number; cotacoes: number
  andamento: number; andamento_proposta: number; andamento_retorno: number; valor_andamento: number
  vendas: number; cancelados: number; cancelados_antes: number; cancelados_apos: number; vendas_canceladas: number
  status: Record<string, number>
}
interface Canc { fase: string; causa: string; grupo: string; por_campanha: Record<string, number>; total: number }
interface Analise {
  de: string; ate: string; campanhas: Camp[]; total: Camp; cancelamentos: Canc[]
  esforco: Record<string, { leads: number; media_tentativas: number; media_dias: number }>
}

const MAX_DIAS = 400
const pad = (n: number) => String(n).padStart(2, '0')
const iso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
const hojeIso = () => iso(new Date())
const inicioMesIso = () => { const d = new Date(); return iso(new Date(d.getFullYear(), d.getMonth(), 1)) }
const dataValida = (s: string) => /^\d{4}-\d{2}-\d{2}$/.test(s) && !Number.isNaN(new Date(s + 'T12:00').getTime())
const diasEntre = (a: string, b: string) => Math.round((new Date(b + 'T12:00').getTime() - new Date(a + 'T12:00').getTime()) / 86400000)
const nf = (v: number, d = 0) => v.toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d })
const brl = (v: number) => v.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL', minimumFractionDigits: 2, maximumFractionDigits: 2 })
const pctDe = (v: number, base: number) => (base ? `${nf((v / base) * 100)}%` : '—')
// "Meta SulAmerica - BH" → "SulAmerica BH"
const nomeCurto = (n: string) => n.replace(/^(meta|google)\s+/i, '').replace(/\s+-\s+/g, ' ')

const ETAPAS: { k: keyof Camp; nome: string; dica: string }[] = [
  { k: 'leads', nome: 'Leads', dica: 'Leads que entraram no período.' },
  { k: 'mql', nome: 'MQL', dica: 'CNPJ ou MEI e plano para 2 vidas ou mais.' },
  { k: 'sql', nome: 'SQL', dica: 'Conversou com a atendente e não foi cancelado, ou já recebeu cotação.' },
  { k: 'cotacoes', nome: 'Cotações enviadas no período', dica: 'Leads do período que passaram por Proposta. Cada lead conta uma vez.' },
  { k: 'andamento', nome: 'Cotações em andamento', dica: 'Recebeu cotação, não foi cancelada e não virou venda. Inclui quem voltou para Agendado com retorno marcado.' },
  { k: 'vendas', nome: 'Vendas', dica: 'Emitida, fechada ou com data de venda.' },
]

// linhas da tabela por campanha: [campo, rótulo, sub-linha?, mostra %?, dica]
const LINHAS: [keyof Camp, string, boolean, boolean, string?][] = [
  ['leads', 'Leads', false, false],
  ['mql', 'MQL', false, true, 'CNPJ ou MEI e plano para 2 vidas ou mais.'],
  ['uma_vida', 'só 1 vida', true, false],
  ['sql', 'SQL', false, true, 'Conversou com a atendente e não foi cancelado, ou já recebeu cotação.'],
  ['cotacoes', 'Cotações enviadas no período', false, true],
  ['andamento', 'Cotações em andamento', false, true, 'Recebeu cotação, não foi cancelada e não virou venda.'],
  ['andamento_proposta', 'em Proposta', true, false],
  ['andamento_retorno', 'com retorno agendado', true, false],
  ['vendas', 'Vendas', false, true],
  ['cancelados', 'Cancelados', false, true, 'Status Venda não realizada.'],
  ['cancelados_antes', 'antes da cotação', true, false],
  ['cancelados_apos', 'após a cotação', true, false],
  ['vendas_canceladas', 'vendas canceladas (estorno)', true, false],
]

// mesmas cores de status da Agenda
const STATUS: { k: string; cor: string; tinta?: string }[] = [
  { k: 'Novo', cor: '#3B82F6', tinta: '#fff' },
  { k: 'Em atendimento, sem cotação', cor: '#EC4899', tinta: '#fff' },
  { k: 'Proposta enviada', cor: '#F59E0B', tinta: '#1f1f1f' },
  { k: 'Retorno após a cotação', cor: 'color-mix(in srgb, #F59E0B 45%, transparent)' },
  { k: 'Venda', cor: '#059669', tinta: '#fff' },
  { k: 'Cancelado', cor: '#EF4444', tinta: '#fff' },
]

const GRUPOS: { g: string; nome: string; cor: string }[] = [
  { g: 'Contato', nome: 'Contato (não atende, sumiu, número errado)', cor: 'var(--warm)' },
  { g: 'Preço, rede e carência', nome: 'Preço, rede e carência', cor: 'var(--coldp)' },
  { g: 'Decisão do cliente', nome: 'Decisão do cliente', cor: 'var(--cold)' },
  { g: 'Perfil do lead', nome: 'Perfil do lead', cor: 'var(--none)' },
  { g: 'Concorrência', nome: 'Concorrência', cor: 'var(--text-subtle)' },
  { g: 'Nosso atendimento', nome: 'Nosso atendimento', cor: 'var(--danger)' },
]
const corGrupo = (g: string) => GRUPOS.find(x => x.g === g)?.cor ?? 'var(--none)'
const FASES = ['Antes da cotação', 'Após a cotação']

function Dica({ t }: { t?: string }) {
  if (!t) return null
  return <span className="ta-dica" title={t} aria-label={t} role="img">ⓘ</span>
}

export default function TrafegoAnalise({ plat }: { plat: Plataforma }) {
  // período aplicado (de/ate) e o digitado (deTxt/ateTxt): só aplica depois de uma
  // pausa e com as duas datas válidas -- input date sem debounce já derrubou o backend
  const [de, setDe] = useState(inicioMesIso)
  const [ate, setAte] = useState(hojeIso)
  const [deTxt, setDeTxt] = useState(de)
  const [ateTxt, setAteTxt] = useState(ate)
  const [data, setData] = useState<Analise | null>(null)
  const [loading, setLoading] = useState(true)
  const [erro, setErro] = useState(false)
  const [camp, setCamp] = useState('Todas')
  const genRef = useRef(0)

  const rangeOk = dataValida(deTxt) && dataValida(ateTxt) && deTxt <= ateTxt && diasEntre(deTxt, ateTxt) <= MAX_DIAS
  useEffect(() => {
    if (!rangeOk || (deTxt === de && ateTxt === ate)) return
    const t = setTimeout(() => { setDe(deTxt); setAte(ateTxt) }, 600)
    return () => clearTimeout(t)
  }, [deTxt, ateTxt, rangeOk, de, ate])

  function carregar() {
    const gen = ++genRef.current
    setLoading(true); setErro(false)
    api.get<Analise>('/api/v1/financeiro/trafego/analise', { params: { plataforma: plat, de, ate } })
      .then(r => { if (genRef.current === gen) setData(r.data) })
      .catch(() => { if (genRef.current === gen) setErro(true) })
      .finally(() => { if (genRef.current === gen) setLoading(false) })
  }
  useEffect(carregar, [plat, de, ate])

  const linha = useMemo(() => {
    if (!data) return null
    return camp === 'Todas' ? data.total : data.campanhas.find(c => c.nome === camp) ?? data.total
  }, [data, camp])

  const filtro = (
    <div className="ta-filtro" role="group" aria-label="Período">
      <label>De<input type="date" value={deTxt} max={ateTxt || undefined} onChange={e => setDeTxt(e.target.value)} aria-invalid={!rangeOk} /></label>
      <label>Até<input type="date" value={ateTxt} min={deTxt || undefined} max={hojeIso()} onChange={e => setAteTxt(e.target.value)} aria-invalid={!rangeOk} /></label>
      {!rangeOk && <span className="ta-erro">{deTxt > ateTxt ? 'Data final antes da inicial' : 'Período até 400 dias'}</span>}
    </div>
  )

  if (loading && !data) return <div className="ta">{filtro}<p className="tp-muted">Carregando…</p></div>
  if (erro && !data) return <div className="ta">{filtro}<div className="tp-muted">Não foi possível carregar a análise. <button className="tp-link" onClick={carregar}>Tentar novamente</button></div></div>
  if (!data || !linha) return null
  if (!data.total.leads) return <div className="ta">{filtro}<p className="tp-muted">Nenhum lead desta plataforma no período.</p></div>

  const camps = data.campanhas
  const t = data.total
  const nCanc = (f: string) => data.cancelamentos.filter(c => c.fase === f).reduce((s, c) => s + c.total, 0)
  const nGrupo = (f: string, g: string) => data.cancelamentos.filter(c => c.fase === f && c.grupo === g).reduce((s, c) => s + c.total, 0)
  const nunca = data.esforco['Nunca conseguimos falar']
  const gruposUsados = GRUPOS.filter(x => data.cancelamentos.some(c => c.grupo === x.g))

  return (
    <div className="ta" style={{ opacity: loading ? 0.6 : 1 }}>
      {filtro}

      {/* 1 · Funil */}
      <section className="tp-panel ta-sec" aria-labelledby="ta-funil">
        <div className="ta-head">
          <h2 id="ta-funil">Funil de vendas</h2>
          <select className="ta-select" value={camp} onChange={e => setCamp(e.target.value)} aria-label="Campanha">
            <option value="Todas">Todas as campanhas</option>
            {camps.map(c => <option key={c.nome} value={c.nome}>{nomeCurto(c.nome)}</option>)}
          </select>
        </div>
        <div className="ta-fun" role="table" aria-label="Funil de vendas">
          <div className="ta-fr hd" role="row"><span role="columnheader">Etapa</span><span /><span className="c" role="columnheader">Qtd.</span><span className="c hs" role="columnheader">% dos leads</span><span className="c hs" role="columnheader">Da etapa anterior</span></div>
          {ETAPAS.map((e, i) => {
            const v = linha[e.k] as number, prev = i ? linha[ETAPAS[i - 1].k] as number : 0
            return (
              <div className="ta-fr" role="row" key={e.k}>
                <span className="lab" role="rowheader">{e.nome}<Dica t={e.dica} /></span>
                <span className="trk"><span className={`bar s${i}`} style={{ width: `${linha.leads ? (v / linha.leads) * 100 : 0}%` }} /></span>
                <span className="c q">{nf(v)}</span>
                <span className="c p hs">{i ? pctDe(v, linha.leads) : '100%'}</span>
                <span className="c p hs">{i ? pctDe(v, prev) : ''}</span>
              </div>
            )
          })}
          <div className="ta-fr cx" role="row">
            <span className="lab" role="rowheader">Cancelados<Dica t="Status Venda não realizada." /></span>
            <span className="trk"><span className="bar canc" style={{ width: `${linha.leads ? (linha.cancelados / linha.leads) * 100 : 0}%` }} /></span>
            <span className="c q">{nf(linha.cancelados)}</span>
            <span className="c p hs">{pctDe(linha.cancelados, linha.leads)}</span>
            <span className="c p hs" />
          </div>
        </div>
        <div className="ta-subs">
          <span>Em andamento: <b>{nf(linha.andamento_proposta)}</b> em Proposta · <b>{nf(linha.andamento_retorno)}</b> com retorno agendado · <b>{brl(linha.valor_andamento)}</b> em aberto</span>
          <span>Cancelados: <b>{nf(linha.cancelados_antes)}</b> antes da cotação · <b>{nf(linha.cancelados_apos)}</b> após a cotação · <b>{nf(linha.vendas_canceladas)}</b> vendas canceladas (estorno)</span>
        </div>
      </section>

      {/* 2 · Funil por campanha */}
      <section className="tp-panel ta-sec" aria-labelledby="ta-tab">
        <div className="ta-head"><h2 id="ta-tab">Funil por campanha</h2></div>
        <div className="ta-tw">
          <table className="ta-tfun">
            <thead><tr><th scope="col">Etapa</th>{camps.map(c => <th scope="col" key={c.nome}>{nomeCurto(c.nome)}</th>)}<th scope="col" className="tot">Total</th></tr></thead>
            <tbody>
              {LINHAS.map(([k, rot, sub, comPct, dica]) => (
                <tr key={k} className={`${sub ? 'ta-subrow' : ''}${k === 'cancelados' ? ' canc' : ''}`}>
                  <th scope="row">{rot}<Dica t={dica} /></th>
                  {[...camps, t].map((c, i) => (
                    <td key={c.nome + i} className={i === camps.length ? 'tot' : ''}>
                      {nf(c[k] as number)}{comPct && <small>{pctDe(c[k] as number, c.leads)}</small>}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* 3 · Por que cancelaram */}
      {t.cancelados > 0 && (
        <section className="tp-panel ta-sec" aria-labelledby="ta-canc">
          <div className="ta-head"><h2 id="ta-canc">Por que cancelaram<Dica t="Motivo da ficha quando é específico. Quando é genérico (Sem retorno, Declinou, Sem interesse), a causa é lida nas anotações da atendente." /></h2></div>
          <p className="ta-lede">
            {nCanc(FASES[0]) > 0 && <>Antes da cotação, <b>{nGrupo(FASES[0], 'Contato')} de {nCanc(FASES[0])}</b> foram por contato. </>}
            {nCanc(FASES[1]) > 0 && <>Depois da cotação, <b>{nGrupo(FASES[1], 'Preço, rede e carência')} de {nCanc(FASES[1])}</b> foram por preço, rede ou carência.</>}
          </p>
          <div className="ta-leg">{gruposUsados.map(x => <span key={x.g}><i style={{ background: x.cor }} />{x.nome}</span>)}</div>
          <div className="ta-cgrid">
            {FASES.map(f => {
              const rows = data.cancelamentos.filter(c => c.fase === f)
              const tot = rows.reduce((s, c) => s + c.total, 0)
              const max = Math.max(1, ...rows.map(c => c.total))
              return (
                <div className="ta-cbox" key={f}>
                  <h3>{f} <span className="tp-muted">· {nf(tot)}</span></h3>
                  {rows.length === 0 ? <p className="tp-muted tp-small">Nenhum cancelamento.</p> : rows.map(c => {
                    const det = camps.filter(x => c.por_campanha[x.nome]).map(x => `${nomeCurto(x.nome)}: ${c.por_campanha[x.nome]}`).join(' · ')
                    return (
                      <div className="ta-cr" key={c.causa} title={det}>
                        <span className="cl">{c.causa}</span>
                        <span className="ct"><span className="cb" style={{ width: `${(c.total / max) * 100}%`, background: corGrupo(c.grupo) }} /></span>
                        <span className="cv"><b>{nf(c.total)}</b> · {pctDe(c.total, tot)}</span>
                      </div>
                    )
                  })}
                  {f === FASES[0] && nunca && <p className="ta-nota">Nunca conseguimos falar: média de {nf(nunca.media_tentativas, 1)} tentativas em {nf(nunca.media_dias, 1)} dias</p>}
                </div>
              )
            })}
          </div>
          <details className="ta-det">
            <summary>Ver por campanha</summary>
            <div className="ta-tw">
              <table className="ta-tcanc">
                <thead><tr><th scope="col">Causa</th>{camps.map(c => <th scope="col" key={c.nome}>{nomeCurto(c.nome)}</th>)}<th scope="col" className="tot">Total</th></tr></thead>
                {FASES.map(f => (
                  <tbody key={f}>
                    <tr className="fase"><th scope="rowgroup" colSpan={camps.length + 2}>{f}</th></tr>
                    {data.cancelamentos.filter(c => c.fase === f).map(c => (
                      <tr key={c.causa}>
                        <th scope="row"><i style={{ background: corGrupo(c.grupo) }} />{c.causa}</th>
                        {camps.map(x => <td key={x.nome}>{c.por_campanha[x.nome] ? nf(c.por_campanha[x.nome]) : '–'}</td>)}
                        <td className="tot">{nf(c.total)}</td>
                      </tr>
                    ))}
                  </tbody>
                ))}
              </table>
            </div>
          </details>
        </section>
      )}

      {/* 4 · Onde os leads estão hoje */}
      <section className="tp-panel ta-sec" aria-labelledby="ta-status">
        <div className="ta-head"><h2 id="ta-status">Onde os leads estão hoje<Dica t="Status atual na ficha. Quem recebeu cotação e voltou para Agendado aparece como Retorno após a cotação." /></h2></div>
        <div className="ta-leg">{STATUS.map(s => <span key={s.k}><i style={{ background: s.cor }} />{s.k}</span>)}</div>
        <div className="ta-st">
          {[...camps, t].map(c => (
            <div className={`ta-sr${c === t ? ' tot' : ''}`} key={c.nome}>
              <span className="sl">{c === t ? 'Todas' : nomeCurto(c.nome)} <span className="tp-muted">({nf(c.leads)})</span></span>
              <span className="sb" role="img" aria-label={`${nomeCurto(c.nome)}: ${STATUS.map(s => `${s.k} ${c.status[s.k] ?? 0}`).join(', ')}`}>
                {STATUS.map(s => {
                  const n = c.status[s.k] ?? 0
                  if (!n) return null
                  const p = (n / c.leads) * 100
                  return <span key={s.k} style={{ width: `${p}%`, background: s.cor, color: s.tinta ?? 'var(--text-1)' }} title={`${s.k}: ${n} (${nf(p)}%)`}>{p >= 9 ? `${nf(p)}%` : ''}</span>
                })}
              </span>
            </div>
          ))}
        </div>
      </section>
      <style>{CSS}</style>
    </div>
  )
}

const CSS = `
.ta{display:flex;flex-direction:column;gap:20px}
.ta-filtro{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px}
.ta-filtro label{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text-muted);font-weight:500}
.ta-filtro input{height:36px;padding:0 10px;border:1px solid var(--border);border-radius:10px;background:var(--tp-surface);color:var(--text-1);font:inherit;font-size:14px}
.ta-filtro input[aria-invalid="true"]{border-color:var(--danger)}
.ta-erro{font-size:12px;color:var(--danger)}
.ta-sec{padding:24px}
.ta-head{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;margin-bottom:16px}
.ta-head h2{display:flex;align-items:center}
.ta-dica{margin-left:6px;color:var(--text-subtle);font-size:13px;font-weight:400;cursor:help}
.ta-select{height:36px;padding:0 10px;border:1px solid var(--border);border-radius:10px;background:var(--tp-surface);color:var(--text-1);font:inherit;font-size:14px}
.ta-fr{display:grid;grid-template-columns:minmax(150px,230px) 1fr 64px 96px 120px;gap:12px;align-items:center;padding:5px 0}
.ta-fr.hd{font-size:12px;color:var(--text-muted);padding-bottom:8px}
.ta-fr .c{text-align:right;font-variant-numeric:tabular-nums}
.ta-fr .lab{font-size:14px;display:flex;align-items:center}
.ta-fr .q{font-weight:600}
.ta-fr .p{font-size:12px;color:var(--text-muted)}
.ta-fr .trk{display:flex;justify-content:center;height:28px}
.ta-fr .bar{height:100%;border-radius:4px;min-width:3px;transition:width .3s}
.ta-fr .s0{background:var(--none)}.ta-fr .s1{background:var(--hot)}.ta-fr .s2{background:var(--warm)}.ta-fr .s3{background:var(--warm);opacity:.85}
.ta-fr .s4{background:var(--coldp)}.ta-fr .s5{background:#059669}.ta-fr .canc{background:var(--danger)}
.ta-fr.cx{border-top:1px dashed var(--border);margin-top:8px;padding-top:12px}
.ta-fr.cx .lab{color:var(--danger)}
.ta-subs{display:flex;flex-direction:column;gap:4px;margin-top:12px;font-size:12px;color:var(--text-muted)}
.ta-subs b{color:var(--text-1);font-weight:600}
.ta-tw{overflow-x:auto}
.ta table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
.ta th,.ta td{padding:9px 12px;border-bottom:1px solid var(--border);white-space:nowrap}
.ta thead th{font-size:12px;font-weight:600;color:var(--text-muted);text-align:right}
.ta thead th:first-child,.ta tbody th{text-align:left}
.ta td{text-align:right;font-size:14px}
.ta .tot{background:var(--bg-subtle);font-weight:600}
.ta-tfun{min-width:600px}
.ta-tfun tbody th{font-weight:600;font-size:14px}
.ta-tfun td small{display:inline-block;min-width:3.4em;margin-left:8px;font-size:12px;color:var(--text-muted);font-weight:400}
.ta-tfun tr.ta-subrow th{font-weight:400;font-size:12px;color:var(--text-muted);padding:5px 12px 5px 28px}
.ta-tfun tr.ta-subrow td{font-size:12px;color:var(--text-muted);padding-top:5px;padding-bottom:5px}
.ta-tfun tr.ta-subrow td::after{content:'';display:inline-block;min-width:calc(3.4em + 8px)}
.ta-tfun tr.canc th{color:var(--danger)}
.ta-lede{margin:0 0 12px;font-size:14px;color:var(--text-2)}
.ta-lede b{color:var(--text-1);font-weight:600}
.ta-leg{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--text-muted);margin-bottom:12px}
.ta-leg i,.ta-tcanc th i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px}
.ta-cgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:16px}
.ta-cbox{border:1px solid var(--border);border-radius:12px;padding:16px}
.ta-cbox h3{margin-bottom:8px}
.ta-cr{display:grid;grid-template-columns:minmax(120px,45%) 1fr 72px;gap:10px;align-items:center;padding:5px 0;cursor:default}
.ta-cr .cl{font-size:13px;line-height:1.3}
.ta-cr .ct{height:16px;background:var(--bg-subtle);border-radius:4px;overflow:hidden}
.ta-cr .cb{display:block;height:100%;border-radius:4px}
.ta-cr .cv{text-align:right;font-size:12px;color:var(--text-muted);font-variant-numeric:tabular-nums}
.ta-cr .cv b{color:var(--text-1)}
.ta-nota{margin:10px 0 0;font-size:12px;color:var(--text-muted)}
.ta-det{margin-top:16px}
.ta-det summary{cursor:pointer;font-size:13px;font-weight:600;color:var(--accent)}
.ta-det .ta-tw{margin-top:10px}
.ta-tcanc tr.fase th{font-size:12px;font-weight:600;color:var(--text-muted);text-transform:uppercase;letter-spacing:.04em;padding-top:14px}
.ta-tcanc tbody th{font-weight:400;font-size:13px}
.ta-st{display:flex;flex-direction:column;gap:10px}
.ta-sr{display:grid;grid-template-columns:minmax(130px,200px) 1fr;gap:12px;align-items:center}
.ta-sr.tot{border-top:1px solid var(--border);padding-top:10px}
.ta-sr .sl{font-size:13px}
.ta-sr.tot .sl{font-weight:600}
.ta-sr .sb{display:flex;height:26px;border-radius:4px;overflow:hidden;background:var(--bg-subtle)}
.ta-sr .sb span{display:flex;align-items:center;justify-content:center;font-size:11px;font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden}
@media (max-width:720px){
  .ta-sec{padding:16px}
  .ta-fr{grid-template-columns:110px 1fr 48px}
  .ta-fr .hs{display:none}
  .ta-sr{grid-template-columns:1fr}
}
`
