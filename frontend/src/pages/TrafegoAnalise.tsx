import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import api from '../api'
import LeadsListaModal, { type ListaLead } from '../components/LeadsListaModal'

// Equipe › Tráfego pago › Análise da campanha
// Funil (MQL → SQL → cotação → em andamento → venda), onde os leads estão hoje e por que
// cancelaram. Conta os leads que ENTRARAM no período e mostra a situação deles hoje.

type Plataforma = 'meta' | 'google' | 'organico'
interface Camp {
  nome: string; leads: number; mql: number; uma_vida: number; sql: number; cotacoes: number
  andamento: number; andamento_proposta: number; andamento_retorno: number; valor_andamento: number; negociacao: number
  vendas: number; cancelados: number; cancelados_antes: number; cancelados_apos: number; vendas_canceladas: number
  status: Record<string, number>
}
interface Canc { fase: string; causa: string; grupo: string; por_campanha: Record<string, number>; total: number }
interface LeadAnalise extends ListaLead { campanha: string; etapas: string[]; situacao: string; fase: string | null; causa: string | null }
interface Investimento { total: number; por_campanha: Record<string, number>; nome_meta: Record<string, string[]>; sem_par: { nome: string; valor: number }[] }
interface Analise {
  de: string; ate: string; campanhas: Camp[]; total: Camp; cancelamentos: Canc[]; leads: LeadAnalise[]
  esforco: Record<string, { leads: number; media_tentativas: number; media_dias: number }>
  investimento?: Investimento | null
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
// "[LAKS] - [CADASTROS | NATIVO] [SP ALICE | 04/11/26]" → "[SP ALICE]"
const nomeMetaCurto = (n: string) => { const g = n.match(/\[[^\]]*\]/g); return g ? `[${g[g.length - 1].slice(1, -1).split('|')[0].trim()}]` : n }
const nomeCurto = (n: string) => n.replace(/^(meta|google)\s+/i, '').replace(/\s+-\s+/g, ' ')

const ETAPAS: { k: keyof Camp; nome: string; dica: string }[] = [
  { k: 'leads', nome: 'Leads', dica: 'Leads que entraram no período.' },
  { k: 'mql', nome: 'MQL', dica: 'CNPJ ou MEI e plano para 2 vidas ou mais.' },
  { k: 'sql', nome: 'SQL', dica: 'Conversou com a atendente e não foi cancelado, ou já recebeu cotação.' },
  { k: 'cotacoes', nome: 'Cotações enviadas no período', dica: 'Leads do período que passaram por Proposta. Cada lead conta uma vez.' },
  { k: 'andamento', nome: 'Cotações em andamento', dica: 'Recebeu cotação, não foi cancelada e não virou venda. Inclui quem voltou para Agendado com retorno marcado.' },
  { k: 'negociacao', nome: 'Em negociação', dica: 'Leads com temperatura Quente que não foram cancelados nem vendidos.' },
  { k: 'vendas', nome: 'Vendas', dica: 'Emitida, fechada ou com data de venda.' },
]

// faixas do funil: azul escurecendo para o claro, Vendas em verde (mesma família do Fluxo de vendas)
const COR_ETAPA: Record<string, string> = {
  leads: '#1E3A8A', mql: '#1E40AF', sql: '#1D4ED8', cotacoes: '#2563EB', andamento: '#3B6FE0', negociacao: '#4F7FE6', vendas: '#047857',
}

const SITUACOES = [
  { id: 'jogo', nome: 'Ainda em jogo', cor: '#2563EB', status: ['Novo', 'Em atendimento, sem cotação', 'Proposta enviada', 'Retorno após a cotação'] },
  { id: 'venda', nome: 'Viraram venda', cor: '#047857', status: ['Venda'] },
  { id: 'canc', nome: 'Cancelados', cor: '#94A3B8', status: ['Cancelado'] },
] as const
const MAX_PONTOS = 8 // Onde estão hoje: o resto vira "Outros"
const MAX_CAUSAS = 6 // por fase; o resto vira "Outros"
const FASES = ['Antes da cotação', 'Após a cotação']

type Vidas = 'todas' | '2+' | '1'
const VIDAS: { id: Vidas; nome: string; sub: string }[] = [
  { id: 'todas', nome: 'Todas', sub: '' },
  { id: '2+', nome: '2 ou mais', sub: '2 vidas ou mais' },
  { id: '1', nome: 'Só 1 vida', sub: 'só 1 vida' },
]
const CAMPOS_FUNIL = ['leads', 'mql', 'uma_vida', 'sql', 'cotacoes', 'andamento', 'andamento_proposta', 'andamento_retorno',
  'negociacao', 'vendas', 'cancelados', 'cancelados_antes', 'cancelados_apos', 'vendas_canceladas'] as const
const campVazia = (nome: string): Camp => ({
  nome, leads: 0, mql: 0, uma_vida: 0, sql: 0, cotacoes: 0, andamento: 0, andamento_proposta: 0, andamento_retorno: 0, negociacao: 0,
  valor_andamento: 0, vendas: 0, cancelados: 0, cancelados_antes: 0, cancelados_apos: 0, vendas_canceladas: 0, status: {},
})
// Reconta a análise só com os leads do recorte (vidas e campanha); as marcas de cada lead vêm
// do backend. O esforço (tentativas/dias) depende das anotações e não é recontado aqui.
// temperatura do lead (perception), com "Sem classificação" para vazio
const TEMPERATURAS = ['Quente', 'Morno', 'Frio plus', 'Frio', 'Sem classificação']
const tempDe = (l: ListaLead) => {
  const p = (l.perception ?? '').trim().toLowerCase()
  return TEMPERATURAS.find(t => t.toLowerCase() === p) ?? 'Sem classificação'
}
function recortar(data: Analise, vidas: Vidas, camp: string, temp = 'Todas'): Analise {
  if (vidas === 'todas' && camp === 'Todas' && temp === 'Todas') return data
  const leads = data.leads.filter(l =>
    (vidas === 'todas' || (vidas === '1' ? l.vidas === 1 : l.vidas != null && l.vidas >= 2))
    && (camp === 'Todas' || l.campanha === camp)
    && (temp === 'Todas' || tempDe(l) === temp))
  const por = new Map(data.campanhas.map(c => [c.nome, campVazia(c.nome)]))
  const total = campVazia('Todas')
  const canc = new Map<string, Canc>()
  for (const l of leads) {
    const c = por.get(l.campanha) ?? campVazia(l.campanha)
    por.set(l.campanha, c)
    for (const x of [c, total]) {
      for (const k of l.etapas) if ((CAMPOS_FUNIL as readonly string[]).includes(k)) (x as unknown as Record<string, number>)[k] += 1
      x.status[l.situacao] = (x.status[l.situacao] ?? 0) + 1
      if (l.etapas.includes('andamento')) x.valor_andamento += l.value_potential || 0
    }
    if (l.fase && l.causa) {
      const key = l.fase + '|' + l.causa
      const r = canc.get(key) ?? { fase: l.fase, causa: l.causa, grupo: '', por_campanha: {}, total: 0 }
      r.por_campanha[l.campanha] = (r.por_campanha[l.campanha] ?? 0) + 1
      r.total += 1
      canc.set(key, r)
    }
  }
  return { ...data, leads, total, campanhas: [...por.values()], cancelamentos: [...canc.values()], esforco: {} }
}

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
  const [temp, setTemp] = useState('Todas')
  const [filtrosAbertos, setFiltrosAbertos] = useState(false)
  const vidas: Vidas = 'todas' // filtro de vidas retirado da tela; o recorte continua suportado
  const [dataAberta, setDataAberta] = useState(false)
  const dataRef = useRef<HTMLDivElement>(null)
  // fecha o painel de data ao clicar fora ou com Esc
  useEffect(() => {
    if (!dataAberta) return
    const fora = (e: MouseEvent) => { if (!dataRef.current?.contains(e.target as Node)) setDataAberta(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setDataAberta(false) }
    document.addEventListener('mousedown', fora); document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', fora); document.removeEventListener('keydown', esc) }
  }, [dataAberta])
  const [lista, setLista] = useState<{ titulo: string; subtitulo: string; cor?: string; leads: ListaLead[] } | null>(null)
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

  // campanha que sumiu do período (ou de outra plataforma) volta para Todas
  useEffect(() => {
    if (data && camp !== 'Todas' && !data.campanhas.some(c => c.nome === camp)) setCamp('Todas')
  }, [data, camp])
  // base = só campanha (custos e contagem de temperatura); view = campanha + temperatura (o resto da tela)
  const base = useMemo(() => (data ? recortar(data, vidas, camp) : null), [data, vidas, camp])
  const view = useMemo(() => (base ? recortar(base, vidas, 'Todas', temp) : null), [base, vidas, temp])
  const nTemp = useMemo(() => {
    const n: Record<string, number> = {}
    for (const l of base?.leads ?? []) n[tempDe(l)] = (n[tempDe(l)] ?? 0) + 1
    return n
  }, [base])
  // temperatura sem nenhum lead na campanha escolhida volta para Todas (senão a tela fica vazia)
  useEffect(() => {
    if (base && temp !== 'Todas' && !nTemp[temp]) setTemp('Todas')
  }, [base, temp, nTemp])
  const linha = view?.total ?? null
  const organico = plat === 'organico'
  const todasTxt = organico ? 'todos os pontos' : 'todas as campanhas'

  const dmy = (s: string) => (dataValida(s) ? s.split('-').reverse().join('/') : '…')
  // celular: os 3 filtros ficam atrás de um botão "Filtros (n)", n = quantos saíram do padrão
  const nFiltros = (de !== inicioMesIso() || ate !== hojeIso() ? 1 : 0) + (camp !== 'Todas' ? 1 : 0) + (temp !== 'Todas' ? 1 : 0)
  const filtro = (
    <div className={`ta-filtro${filtrosAbertos ? ' aberto' : ''}`} role="group" aria-label="Filtros">
      {/* o CSS vai junto dos filtros: eles aparecem em todos os estados da tela (carregando, vazio, erro) */}
      <style>{CSS}</style>
      <button className="ta-fbtn" aria-expanded={filtrosAbertos} onClick={() => setFiltrosAbertos(v => !v)}>
        Filtros{nFiltros > 0 && <span className="n">{nFiltros}</span>}<span className="car" aria-hidden>▾</span>
      </button>
      <div className="ta-data" ref={dataRef}>
        <button className="ta-dbtn" aria-expanded={dataAberta} aria-haspopup="dialog" onClick={() => setDataAberta(v => !v)}>
          <span className="k">Data</span>{dmy(de)} a {dmy(ate)}<span className="car" aria-hidden>▾</span>
        </button>
        {dataAberta && (
          <div className="ta-dpop" role="dialog" aria-label="Período">
            <label>De<input type="date" value={deTxt} max={ateTxt || undefined} onChange={e => setDeTxt(e.target.value)} aria-invalid={!rangeOk} autoFocus /></label>
            <label>Até<input type="date" value={ateTxt} min={deTxt || undefined} max={hojeIso()} onChange={e => setAteTxt(e.target.value)} aria-invalid={!rangeOk} /></label>
            {!rangeOk && <span className="ta-erro">{deTxt > ateTxt ? 'Data final antes da inicial' : 'Período até 400 dias'}</span>}
          </div>
        )}
      </div>
      <select className="ta-select" value={camp} onChange={e => setCamp(e.target.value)} aria-label={organico ? 'Ponto de conversão' : 'Campanha'}>
        <option value="Todas">{organico ? 'Todos os pontos de conversão' : 'Todas as campanhas'}</option>
        {(data?.campanhas ?? []).map(c => <option key={c.nome} value={c.nome}>{nomeCurto(c.nome)}</option>)}
      </select>
      <select className="ta-select" value={temp} onChange={e => setTemp(e.target.value)} aria-label="Temperatura">
        <option value="Todas">Todas as temperaturas</option>
        {TEMPERATURAS.map(x => <option key={x} value={x} disabled={!nTemp[x] && temp !== x}>{x} ({nTemp[x] ?? 0})</option>)}
      </select>
    </div>
  )

  if (loading && !data) return <div className="ta">{filtro}<p className="tp-muted">Carregando…</p></div>
  if (erro && !data) return <div className="ta">{filtro}<div className="tp-muted">Não foi possível carregar a análise. <button className="tp-link" onClick={carregar}>Tentar novamente</button></div></div>
  if (!data || !view || !linha) return null
  if (!data.total.leads) return <div className="ta">{filtro}<p className="tp-muted">Nenhum lead desta plataforma no período.</p></div>
  if (!view.total.leads) return <div className="ta">{filtro}<p className="tp-muted">Nenhum lead nesse recorte no período.</p></div>

  const camps = view.campanhas.filter(c => c.leads > 0)
  const t = view.total
  const sufTemp = temp === 'Todas' ? '' : ` · ${temp}`
  const recorte = (camp === 'Todas' ? '' : ` · ${nomeCurto(camp)}`) + (vidas === 'todas' ? '' : ` · ${VIDAS.find(v => v.id === vidas)?.sub}`) + sufTemp
  const nCanc = (f: string) => view.cancelamentos.filter(c => c.fase === f).reduce((s, c) => s + c.total, 0)
  const maxCausa = Math.max(1, ...view.cancelamentos.map(c => c.total))
  const detCamps = (pc: Record<string, number>) => camps.filter(x => pc[x.nome]).sort((a, b) => pc[b.nome] - pc[a.nome]).map(x => `${nomeCurto(x.nome)} ${pc[x.nome]}`).join(' · ')
  // causas da fase, em ordem; acima de MAX_CAUSAS junta a cauda em "Outros"
  const causasDa = (f: string) => {
    const rows = view.cancelamentos.filter(c => c.fase === f).sort((a, b) => b.total - a.total)
      .map(c => ({ nome: c.causa, n: c.total, det: camp === 'Todas' ? detCamps(c.por_campanha) : '', causas: [c.causa] }))
    if (rows.length <= MAX_CAUSAS) return rows
    const resto = rows.slice(MAX_CAUSAS - 1)
    return [...rows.slice(0, MAX_CAUSAS - 1), { nome: 'Outros', n: resto.reduce((s, r) => s + r.n, 0), det: resto.map(r => `${r.nome} ${r.n}`).join(' · '), causas: resto.map(r => r.nome) }]
  }
  const dm = (d: string) => d.split('-').reverse().slice(0, 2).join('/')
  const periodo = `entrada de ${dm(data.de)} a ${dm(data.ate)}`
  const abrirEtapa = (k: string, nome: string) => setLista({
    titulo: nome, subtitulo: `${camp === 'Todas' ? todasTxt : nomeCurto(camp)}${vidas === 'todas' ? '' : ` · ${VIDAS.find(v => v.id === vidas)?.sub}`}${sufTemp} · ${periodo}`,
    leads: view.leads.filter(l => l.etapas.includes(k)),
  })
  const abrirCausa = (fase: string, nome: string, causas: string[]) => setLista({
    titulo: nome, subtitulo: `cancelados ${fase.toLowerCase()}${recorte} · ${periodo}`,
    leads: view.leads.filter(l => l.fase === fase && l.causa != null && causas.includes(l.causa)),
  })
  // linha clicável: abre a lista de leads (Enter/Espaço pelo teclado)
  const clicavel = (abrir: () => void, rotulo: string) => ({
    onClick: abrir, tabIndex: 0, 'aria-label': rotulo,
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); abrir() } },
  })
  // Onde estão hoje: Todas + os 8 maiores pontos + "Outros"
  const ordenadas = [...camps].sort((a, b) => b.leads - a.leads)
  const somaStatus = (cs: Camp[]) => cs.reduce((acc, c) => { for (const [k, n] of Object.entries(c.status)) acc[k] = (acc[k] ?? 0) + n; return acc }, {} as Record<string, number>)
  const linhaSt = (nome: string, cs: Camp[], tot = false) => ({ nome, leads: cs.reduce((s, c) => s + c.leads, 0), status: somaStatus(cs), membros: cs.map(c => c.nome), tot })
  const linhasStatus = [
    ...(camp === 'Todas' ? [linhaSt('Todas', camps, true)] : []),
    ...(ordenadas.length > MAX_PONTOS + 1
      ? [...ordenadas.slice(0, MAX_PONTOS).map(c => linhaSt(nomeCurto(c.nome), [c])), linhaSt(`Outros ${ordenadas.length - MAX_PONTOS} ${organico ? 'pontos' : 'campanhas'}`, ordenadas.slice(MAX_PONTOS))]
      : ordenadas.map(c => linhaSt(nomeCurto(c.nome), [c]))),
  ]
  const abrirSituacao = (g: typeof SITUACOES[number], r: { nome: string; membros: string[]; tot: boolean }) => setLista({
    titulo: g.nome, subtitulo: `${r.tot ? (camp === 'Todas' ? todasTxt : nomeCurto(camp)) : r.nome}${vidas === 'todas' ? '' : ` · ${VIDAS.find(v => v.id === vidas)?.sub}`}${sufTemp} · ${periodo}`,
    leads: view.leads.filter(l => g.status.includes(l.situacao) && r.membros.includes(l.campanha)),
  })
  const nunca = view.esforco['Nunca conseguimos falar']
  // Orgânico: sem MQL (os sites não trazem vidas) e SQL = recebeu cotação
  const etapas = organico
    ? ETAPAS.filter(e => e.k !== 'mql').map(e => (e.k === 'sql' ? { ...e, dica: 'Recebeu cotação (passou por Proposta), mesmo que depois tenha voltado de status ou sido cancelado.' } : e))
    : ETAPAS
  // R$ de cada etapa = soma do valor da cotação dos leads dela
  const valores: Record<string, number> = {}
  for (const l of view.leads) for (const k of l.etapas) valores[k] = (valores[k] ?? 0) + (l.value_potential || 0)
  const valorDe = (k: string) => valores[k] ?? 0
  const passo = 30 / etapas.length // a última faixa fecha em 40% da largura
  // faixa de investimento (Meta): custos pela campanha inteira -- a temperatura não muda o custo
  const inv = data.investimento
  const bt = base?.total ?? t
  const investido = inv ? (camp === 'Todas' ? inv.total : inv.por_campanha[camp] ?? 0) : 0
  const vendido = (base?.leads ?? []).filter(l => l.etapas.includes('vendas')).reduce((s, l) => s + (l.value_potential || 0), 0)
  const por = (n: number) => (n && investido ? brl(investido / n) : '—')
  const kpis = inv ? [
    { t: 'Investido', v: brl(investido), s: camp === 'Todas' ? `${Object.keys(inv.por_campanha).length + inv.sem_par.length} campanhas · fonte Meta` : (inv.nome_meta[camp]?.length ? `na Meta: ${inv.nome_meta[camp].map(nomeMetaCurto).join(', ')}` : 'sem gasto na Meta no período') },
    { t: 'Custo por lead', v: por(bt.leads), s: `${nf(bt.leads)} ${bt.leads === 1 ? 'lead' : 'leads'}` },
    { t: 'Custo por SQL', v: por(bt.sql), s: `${nf(bt.sql)} SQL` },
    { t: 'Custo por cotação', v: por(bt.cotacoes), s: `${nf(bt.cotacoes)} ${bt.cotacoes === 1 ? 'cotação' : 'cotações'}` },
    { t: 'Retorno', v: bt.vendas && investido ? `${nf(vendido / investido, 1)}x` : '—', s: bt.vendas ? `${brl(vendido)} vendido` : 'nenhuma venda ainda', dica: 'Valor vendido dividido pelo investido.' },
  ] : null

  return (
    <div className="ta" style={{ opacity: loading ? 0.6 : 1 }}>
      {filtro}

      {kpis && (
        <section className="tp-panel ta-kpis" aria-label="Investimento">
          {kpis.map(k => (
            <div key={k.t} className="k">
              <span className="t">{k.t}<Dica t={k.dica} /></span>
              <span className="v">{k.v}</span>
              <span className="s" title={k.s}>{k.s}</span>
            </div>
          ))}
        </section>
      )}

      {/* 1 · Funil */}
      <section className="tp-panel ta-sec" aria-labelledby="ta-funil">
        <div className="ta-head">
          <h2 id="ta-funil">Funil de vendas</h2>
        </div>
        {/* mesmo desenho do Funil de vendas do Fluxo de vendas: faixa + quantidade + R$ */}
        <div className="ta-frs">
          {etapas.map((e, i) => {
            const v = linha[e.k] as number
            // passagem: da etapa anterior; Vendas compara com as cotações enviadas
            const baseK = e.k === 'vendas' ? 'cotacoes' : i ? etapas[i - 1].k : null
            const passTxt = baseK ? `${pctDe(v, linha[baseK] as number)} ${e.k === 'vendas' ? 'das cotações' : 'da etapa anterior'}` : ''
            const a = (i * passo).toFixed(1), b = ((i + 1) * passo).toFixed(1)
            return (
              <Fragment key={e.k}>
                <div className="ta-fx" {...clicavel(() => abrirEtapa(e.k, e.nome), `Ver leads: ${e.nome}, ${v} ${v === 1 ? 'lead' : 'leads'}, ${brl(valorDe(e.k))}`)} role="button"
                  style={{ '--c': COR_ETAPA[e.k], '--a': `${a}%`, '--b': `${b}%` } as React.CSSProperties}>
                  <span className="band"><b>{e.nome}</b><small>{nf(v)} {v === 1 ? 'lead' : 'leads'}</small></span>
                  <span className="info">
                    <span className="tx">
                      <span className="s">{i ? `${pctDe(v, linha.leads)} dos leads` : 'entraram no período'}<Dica t={e.dica} /></span>
                      {passTxt && <span className="d">↓ {passTxt}</span>}
                    </span>
                    <span className="v">{brl(valorDe(e.k))}</span>
                  </span>
                </div>
                {e.k === 'mql' && vidas === 'todas' && linha.uma_vida > 0 && (
                  <div className="ta-fx-1v">
                    <span />
                    <button className="tp-link" onClick={() => abrirEtapa('uma_vida', 'Só 1 vida')}>{nf(linha.uma_vida)} só com 1 vida (fora do MQL)</button>
                  </div>
                )}
              </Fragment>
            )
          })}
        </div>
        <div className="ta-ftot ta-click" {...clicavel(() => abrirEtapa('cancelados', 'Cancelados'), `Ver leads: Cancelados, ${linha.cancelados}`)} role="button">
          <span className="l"><b className="cx">Cancelados</b> {nf(linha.cancelados)} {linha.cancelados === 1 ? 'lead' : 'leads'} ({pctDe(linha.cancelados, linha.leads)})
            <small>{nf(linha.cancelados_antes)} antes da cotação<i className="sep">|</i>{nf(linha.cancelados_apos)} após<i className="sep">|</i>{nf(linha.vendas_canceladas)} {linha.vendas_canceladas === 1 ? 'estorno' : 'estornos'}</small>
          </span>
          <b className="v">{brl(valorDe('cancelados'))}</b>
        </div>
      </section>

      {/* 2 · Por que cancelaram */}
      {t.cancelados > 0 && (
        <section className="tp-panel ta-sec" aria-labelledby="ta-canc">
          <div className="ta-head">
            <h2 id="ta-canc">Por que cancelaram<Dica t="Motivo da ficha quando é específico. Quando é genérico (Sem retorno, Declinou, Sem interesse), a causa é lida nas anotações da atendente." /></h2>
          </div>
          <div className="ta-cgrid">
            {FASES.map(f => {
              const rows = causasDa(f)
              const tot = nCanc(f)
              return (
                <div className="ta-cbox" key={f}>
                  <h3><span>{f}</span><span className="n">{nf(tot)}</span></h3>
                  {rows.length === 0 ? <p className="tp-muted tp-small">Nenhum cancelamento.</p> : rows.map((c, i) => (
                    <div className="ta-cr ta-click" key={c.nome} {...clicavel(() => abrirCausa(f, c.nome, c.causas), `Ver leads: ${c.nome}`)}>
                      <span className="cl">{c.nome}</span>
                      <span className="cv"><b>{nf(c.n)}</b><i>{pctDe(c.n, tot)}</i></span>
                      <span className="ct"><span className={`cb${i === 0 ? ' top' : ''}`} style={{ width: `${(c.n / maxCausa) * 100}%` }} /></span>
                      {c.det && <span className="cd">{c.det}</span>}
                    </div>
                  ))}
                  {f === FASES[0] && nunca && nunca.leads > 0 && <p className="ta-nota">Nunca conseguimos falar: média de {nf(nunca.media_tentativas, 1)} tentativas em {nf(nunca.media_dias, 1)} dias</p>}
                </div>
              )
            })}
          </div>
        </section>
      )}

      {/* 3 · Onde os leads estão hoje */}
      <section className="tp-panel ta-sec" aria-labelledby="ta-status">
        <div className="ta-head">
          <h2 id="ta-status">Onde os leads estão hoje<Dica t="Status atual na ficha. Ainda em jogo: novo, em atendimento, proposta enviada ou retorno após a cotação." /></h2>
        </div>
        <div className="ta-st" role="table" aria-label="Onde os leads estão hoje">
          <div className="ta-sr hd" role="row">
            <span role="columnheader">{organico ? 'Ponto de conversão' : 'Campanha'}</span>
            <span className="sn" role="columnheader">Leads</span>
            {SITUACOES.map(g => <span key={g.id} role="columnheader">{g.nome}</span>)}
          </div>
          {linhasStatus.map(r => (
            <div className={`ta-sr${r.tot ? ' tot' : ''}`} role="row" key={r.nome}>
              <span className="sl" role="rowheader">{r.nome}</span>
              <span className="sn">{nf(r.leads)}</span>
              {SITUACOES.map(g => {
                const n = g.status.reduce((s, k) => s + (r.status[k] ?? 0), 0)
                const p = r.leads ? (n / r.leads) * 100 : 0
                return (
                  <span className="sc ta-click" key={g.id} {...clicavel(() => abrirSituacao(g, r), `Ver leads: ${g.nome}, ${r.nome}`)}>
                    <span className="trk"><span style={{ width: `${p}%`, background: g.cor }} /></span>
                    <span className="v"><b>{nf(p)}%</b> ({nf(n)})</span>
                  </span>
                )
              })}
            </div>
          ))}
        </div>
      </section>
      {lista && <LeadsListaModal {...lista} onClose={() => setLista(null)} />}
    </div>
  )
}

const CSS = `
.ta{display:flex;flex-direction:column;gap:20px}
.ta-filtro{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:8px 12px}
.ta-filtro label{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text-muted);font-weight:500}
.ta-filtro input{height:36px;padding:0 10px;border:1px solid var(--border);border-radius:10px;background:var(--tp-surface);color:var(--text-1);font:inherit;font-size:14px}
.ta-filtro input[aria-invalid="true"]{border-color:var(--danger)}
.ta-data{position:relative}
.ta-dbtn{height:36px;display:inline-flex;align-items:center;gap:8px;padding:0 12px;border:1px solid var(--border);border-radius:10px;background:var(--tp-surface);color:var(--text-1);font:inherit;font-size:14px;cursor:pointer;font-variant-numeric:tabular-nums}
.ta-dbtn .k{font-weight:600}
.ta-dbtn .car{font-size:11px;color:var(--text-muted)}
.ta-dbtn:hover,.ta-dbtn[aria-expanded="true"]{border-color:var(--accent)}
.ta-dpop{position:absolute;z-index:30;top:calc(100% + 6px);right:0;display:flex;flex-direction:column;gap:10px;padding:14px;min-width:240px;background:var(--bg-card);border:1px solid var(--border);border-radius:12px;box-shadow:0 8px 24px rgba(16,24,40,.12)}
.ta-dpop label{justify-content:space-between}
.ta-fbtn{display:none;height:36px;align-items:center;gap:8px;padding:0 12px;border:1px solid var(--border);border-radius:10px;background:var(--tp-surface);color:var(--text-1);font:inherit;font-size:14px;font-weight:600;cursor:pointer}
.ta-fbtn .n{min-width:20px;height:20px;padding:0 6px;border-radius:10px;background:var(--accent);color:#fff;font-size:12px;display:inline-grid;place-items:center}
.ta-fbtn .car{font-size:11px;color:var(--text-muted);font-weight:400}
.ta-erro{font-size:12px;color:var(--danger)}
.ta-sec{padding:24px}
.ta-head{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;margin-bottom:16px}
.ta-head h2{display:flex;align-items:center}
.ta-dica{margin-left:6px;color:var(--text-subtle);font-size:13px;font-weight:400;cursor:help}
.ta-select{height:36px;padding:0 10px;border:1px solid var(--border);border-radius:10px;background:var(--tp-surface);color:var(--text-1);font:inherit;font-size:14px}
.ta-kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));padding:0}
.ta-kpis .k{padding:18px 22px;display:flex;flex-direction:column;gap:6px;min-width:0;border-left:1px solid var(--border)}
.ta-kpis .k:first-child{border-left:0}
.ta-kpis .t{display:flex;align-items:center;font-size:11px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;color:var(--text-muted)}
.ta-kpis .v{font-size:24px;font-weight:700;letter-spacing:-.01em;color:var(--text-1);font-variant-numeric:tabular-nums;white-space:nowrap}
.ta-kpis .s{font-size:12px;color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ta-frs{display:grid;gap:6px}
.ta-fx{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:26px;cursor:pointer;border-radius:8px}
.ta-fx .band{height:58px;display:grid;place-content:center;text-align:center;color:#fff;background:color-mix(in srgb,var(--c) 84%,var(--bg-card));clip-path:polygon(var(--a) 0,calc(100% - var(--a)) 0,calc(100% - var(--b)) 100%,var(--b) 100%);transition:background .15s}
.ta-fx .band b{font-size:14px;font-weight:700}
.ta-fx .band small{font-size:12px;font-weight:500;opacity:.92}
.ta-fx .info{display:flex;justify-content:space-between;align-items:center;gap:14px;border-left:3px solid var(--c);padding:0 12px 0 14px;border-radius:0 8px 8px 0;transition:background .15s;min-width:0}
.ta-fx .tx{display:flex;flex-direction:column;gap:2px;min-width:0}
.ta-fx .s{font-size:12.5px;font-weight:600;color:var(--c);display:flex;align-items:center}
html.dark .ta-fx .s{color:color-mix(in srgb,var(--c) 45%,#fff)}
.ta-fx .d{font-size:12px;color:var(--text-muted)}
.ta-fx .v{font-size:19px;font-weight:700;white-space:nowrap;font-variant-numeric:tabular-nums}
.ta-fx:hover .band,.ta-fx:focus-visible .band{background:var(--c)}
.ta-fx:hover .info,.ta-fx:focus-visible .info{background:color-mix(in srgb,var(--c) 8%,transparent)}
.ta-fx:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.ta-fx-1v{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:26px;margin:-2px 0 2px}
.ta-fx-1v .tp-link{justify-self:start;font-size:12px;padding-left:17px}
.ta-ftot{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;border-top:1px solid var(--border);margin-top:16px;padding-top:14px;padding-bottom:6px;font-size:13px;color:var(--text-muted)}
.ta-ftot .l{display:flex;flex-direction:column;gap:2px}
.ta-ftot .cx{color:var(--danger);font-weight:600;margin-right:4px}
.ta-ftot small{font-size:12px}
.ta-ftot .sep{font-style:normal;color:var(--text-subtle);margin:0 10px}
.ta-ftot .v{font-size:17px;color:var(--text-1);font-variant-numeric:tabular-nums}
.ta-tw{overflow-x:auto}
.ta-leg{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:12px;color:var(--text-muted)}
.ta-leg i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px}
.ta-leg b{color:var(--text-1);font-weight:600;margin-left:2px}
.ta-cgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:16px 32px}
.ta-cbox h3{display:flex;justify-content:space-between;align-items:baseline;font-size:11px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;color:var(--text-muted);padding-bottom:8px;border-bottom:1px solid var(--border);margin:0 0 4px}
.ta-cbox h3 .n{font-size:13px;letter-spacing:0;color:var(--text-1);font-variant-numeric:tabular-nums}
.ta-cr{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px 12px;padding:8px 0}
.ta-cr .cl{font-size:14px;color:var(--text-1)}
.ta-cr .cv{display:flex;align-items:baseline;gap:6px;font-size:12px;color:var(--text-muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.ta-cr .cv b{color:var(--text-1);font-size:14px;font-weight:600}
.ta-cr .cv i{font-style:normal;min-width:30px;text-align:right}
.ta-cr .ct{grid-column:1/-1;height:4px;background:var(--bg-subtle);border-radius:2px;overflow:hidden}
.ta-cr .cb{display:block;height:100%;border-radius:3px;background:#93C5FD}
.ta-cr .cb.top{background:#2563EB}
.ta-cr .cd{grid-column:1/-1;font-size:12px;color:var(--text-muted)}
.ta-click{cursor:pointer;border-radius:6px;transition:background .12s;margin-inline:-8px;padding-inline:8px}
.ta-click:hover{background:var(--bg-subtle)}
.ta-click:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.ta-nota{margin:10px 0 0;font-size:12px;color:var(--text-muted)}
.ta-st{display:flex;flex-direction:column}
.ta-sr{display:grid;grid-template-columns:minmax(150px,240px) 52px repeat(3,minmax(0,1fr));gap:20px;align-items:center;padding:7px 0;border-bottom:1px solid var(--border-lt)}
.ta-sr.hd{font-size:12px;color:var(--text-muted);border-bottom-color:var(--border);padding-top:0}
.ta-sr.tot{background:var(--bg-subtle);margin-inline:-8px;padding-inline:8px;border-radius:6px}
.ta-sr .sl{font-size:14px;overflow-wrap:anywhere}
.ta-sr.tot .sl{font-weight:600}
.ta-sr .sn{text-align:right;font-size:13px;color:var(--text-muted);font-variant-numeric:tabular-nums}
.ta-sr .sc{display:grid;grid-template-columns:minmax(0,1fr) 78px;gap:10px;align-items:center;padding-block:4px}
.ta-sr .trk{height:8px;border-radius:4px;background:var(--bg-subtle);overflow:hidden}
.ta-sr.tot .trk{background:var(--tp-surface)}
.ta-sr .trk span{display:block;height:100%;border-radius:4px}
.ta-sr .v{font-size:12px;color:var(--text-muted);white-space:nowrap;font-variant-numeric:tabular-nums}
.ta-sr .v b{font-size:13px;color:var(--text-1);font-weight:600}
@media (max-width:720px){
  .ta-sec{padding:16px}
  .ta-fx,.ta-fx-1v{grid-template-columns:1fr;gap:6px}
  .ta-filtro{flex-direction:column;align-items:stretch}
  .ta-fbtn{display:inline-flex;align-self:flex-end}
  .ta-filtro>:not(.ta-fbtn):not(style){display:none}
  .ta-filtro.aberto>:not(.ta-fbtn):not(style){display:flex}
  .ta-filtro .ta-dbtn,.ta-filtro .ta-select{width:100%}
  .ta-dpop{left:0;right:0}
  .ta-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
  .ta-kpis .k{border-left:0;border-top:1px solid var(--border);padding:14px 16px}
  .ta-kpis .v{font-size:20px}
  .ta-sr{grid-template-columns:repeat(3,minmax(0,1fr));gap:4px 12px}
  .ta-sr .sl{grid-column:1/-1}
  .ta-sr .sn,.ta-sr.hd span:first-child{display:none}
  .ta-sr .sc{grid-template-columns:1fr}
}
`
