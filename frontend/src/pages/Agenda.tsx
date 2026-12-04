import { useState, useEffect, useMemo, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowRight, Check, ChevronLeft, ChevronRight, X } from 'lucide-react'
import api from '../api'
import { parseUTC } from '../utils/date'
import { statusLabel } from '../utils/statusLabel'
import { useTheme } from '../ThemeContext'

interface AgendaItem {
  id: string
  name: string
  email: string | null
  phone: string | null
  company: string | null
  attendant: string | null
  origem: string | null
  conversion_point: string | null
  status: string | null
  perception: string | null
  value_potential: number | null
  current_plan: string | null
  created_at: string
  followize_id: number | null
  scheduled_at: string
  schedule_id: string
}

const WEEKDAYS = ['Dom.', 'Seg.', 'Ter.', 'Qua.', 'Qui.', 'Sex.', 'Sáb.']
const WEEKDAYS_LONG = ['Domingo', 'Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado']
const MONTHS = [
  'Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
  'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro',
]

const STATUS_DOT: Record<string, string> = {
  novo: '#3B82F6', new: '#3B82F6', pending: '#3B82F6', aguardando_dados: '#6366F1', sem_retorno: 'var(--status-sem-retorno)',
  // Agendado em rosa (10/11/2026): o verde se confundia com Fechado
  qualificado: '#EC4899', qualified: '#EC4899', scheduled: '#EC4899', agendado: '#EC4899',
  proposta: '#F59E0B', proposal_sent: '#F59E0B', 'proposal sent': '#F59E0B',
  negociacao: '#8B5CF6', negociação: '#8B5CF6',
  pendencia: '#D97706', documentacao_pendente: '#DB2777', emissao: '#0891B2',
  waiting_billing: '#059669', fechado: '#059669', closed: '#059669',
  won: '#059669', convertido: '#059669', sale_performed: '#059669', 'sale performed': '#059669',
  sale_not_performed: '#EF4444', 'sale not performed': '#EF4444',
}
const LEGEND = [
  { status: 'novo', label: 'Novo' },
  { status: 'qualificado', label: 'Agendado' },
  { status: 'proposta', label: 'Proposta enviada' },
  { status: 'negociacao', label: 'Negociação' },
  { status: 'fechado', label: 'Fechado' },
]
const OVERDUE = '#DC2626'
const TODAY_BLUE = '#2563EB'

function dotColor(status: string | null) {
  if (!status) return '#9CA3AF'
  return STATUS_DOT[status.toLowerCase()] ?? '#9CA3AF'
}

// Dia / Semana / Mês com o mesmo bloco (aprovado em 10/11/2026): fundo na cor
// do status, barrinha lateral, horário na cor do status, vencido tracejado.
// Dia e Semana: grade hora x dia, a linha cresce pra caber todos; célula com
// mais de CELL_VISIBLE recolhe atrás de "Ver mais". Mês: mesma ideia por dia.
const ROW_MIN = 52
const DAY_START = 8
const DAY_END = 19
// Dia, Semana e Mês idênticos (pedido 10/11/2026): mesmo bloco, lista em uma
// coluna e o mesmo limite antes do "Ver mais"
const CELL_VISIBLE = 4

function dateKey(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
function startOfDay(d: Date) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate())
}
function startOfWeek(d: Date) {
  const x = startOfDay(d)
  x.setDate(x.getDate() - ((x.getDay() + 6) % 7)) // segunda-feira
  return x
}
function addDays(d: Date, n: number) {
  const x = new Date(d)
  x.setDate(x.getDate() + n)
  return x
}
function fmtTime(iso: string) {
  return new Date(parseUTC(iso)).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })
}
const tint = (c: string, pct: number) => `color-mix(in srgb, ${c} ${pct}%, var(--bg-card, #fff))`
const hourOf = (it: AgendaItem) => new Date(parseUTC(it.scheduled_at)).getHours()
const pad2 = (n: number) => String(n).padStart(2, '0')
const HATCH = 'repeating-linear-gradient(135deg, var(--bg-subtle) 0 6px, transparent 6px 12px)'

// Arrastar pra reagendar (04/12/2026): Dia/Semana = dia + hora da linha (mantém
// os minutos); Mês = só o dia. Nunca para trás.
function targetFor(it: AgendaItem, day: Date, hour: number | null) {
  const cur = new Date(parseUTC(it.scheduled_at))
  return new Date(day.getFullYear(), day.getMonth(), day.getDate(), hour ?? cur.getHours(), cur.getMinutes())
}
function fmtShort(d: Date) {
  return `${WEEKDAYS[d.getDay()].toLowerCase()} ${pad2(d.getDate())}/${pad2(d.getMonth() + 1)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}
function localDate(date: string, time: string) {
  const [y, m, d] = date.split('-').map(Number)
  const [h, mi] = time.split(':').map(Number)
  return new Date(y, (m || 1) - 1, d || 1, h || 0, mi || 0)
}

type Reschedule = { item: AgendaItem; date: string; time: string; note: string; tried: boolean; saving: boolean; error: string }

type View = 'dia' | 'semana' | 'mes'
const VIEWS: { key: View; label: string }[] = [
  { key: 'dia', label: 'Dia' },
  { key: 'semana', label: 'Semana' },
  { key: 'mes', label: 'Mês' },
]

export default function Agenda() {
  const navigate = useNavigate()
  const { dark } = useTheme()
  const [view, setView] = useState<View>('semana')
  // uma única data de referência: o dia (Dia), a semana que o contém (Semana) e o mês (Mês)
  const [ref, setRef] = useState(() => startOfDay(new Date()))
  const [items, setItems] = useState<AgendaItem[]>([])
  const [loading, setLoading] = useState(true)
  const [atendente, setAtendente] = useState('')
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [now, setNow] = useState(() => Date.now())
  const [drag, setDrag] = useState<AgendaItem | null>(null)
  const [hover, setHover] = useState<string | null>(null)
  const [resch, setResch] = useState<Reschedule | null>(null)
  const [toast, setToast] = useState<{ id: string; text: string } | null>(null)
  const [reload, setReload] = useState(0)
  const silentReload = useRef(false)

  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(null), 8000)
    return () => clearTimeout(t)
  }, [toast])

  // linha do "agora" e marcação de vencido acompanham o relógio
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 60_000)
    return () => clearInterval(t)
  }, [])

  const weekStart = useMemo(() => startOfWeek(ref), [ref])

  useEffect(() => {
    let cancelled = false
    const from = view === 'dia' ? ref : view === 'semana' ? weekStart : new Date(ref.getFullYear(), ref.getMonth(), 1)
    const to = view === 'dia' ? ref : view === 'semana' ? addDays(weekStart, 6) : new Date(ref.getFullYear(), ref.getMonth() + 1, 0)
    // recarga depois de reagendar não pisca o "Carregando…" nem fecha o "Ver mais"
    if (!silentReload.current) {
      setLoading(true)
      setExpanded(new Set())
    }
    silentReload.current = false
    api.get<{ items: AgendaItem[] }>('/api/v1/agenda', { params: { date_from: dateKey(from), date_to: dateKey(to) } })
      .then(r => { if (!cancelled) setItems(r.data.items) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [view, ref, weekStart, reload])

  const toggleCell = (key: string) => setExpanded(prev => {
    const n = new Set(prev)
    if (n.has(key)) n.delete(key); else n.add(key)
    return n
  })

  const atendentes = useMemo(
    () => Array.from(new Set(items.map(i => (i.attendant || '').trim()).filter(Boolean))).sort((a, b) => a.localeCompare(b, 'pt-BR')),
    [items],
  )
  const byDay = useMemo(() => {
    const map: Record<string, AgendaItem[]> = {}
    items
      .filter(i => !atendente || (i.attendant || '').trim() === atendente)
      .sort((a, b) => parseUTC(a.scheduled_at) - parseUTC(b.scheduled_at))
      .forEach(it => {
        const k = dateKey(new Date(parseUTC(it.scheduled_at)))
        ;(map[k] = map[k] || []).push(it)
      })
    return map
  }, [items, atendente])

  const today = new Date(now)
  const todayKey = dateKey(today)
  const isOverdue = (it: AgendaItem) => parseUTC(it.scheduled_at) < now

  function startDrag(it: AgendaItem, e: React.DragEvent) {
    e.dataTransfer.setData('text/plain', it.schedule_id)
    e.dataTransfer.effectAllowed = 'move'
    // fora do dragstart: re-render no mesmo tick cancela o arraste no Chrome
    setTimeout(() => setDrag(it), 0)
  }
  function endDrag() {
    setDrag(null)
    setHover(null)
  }
  // célula que recebe o bloco arrastado (hour null = visão Mês, mantém o horário)
  function dropZone(day: Date, hour: number | null, cellKey: string) {
    if (!drag) return { handlers: {}, style: {} as React.CSSProperties, label: '' }
    const dragged = drag
    const tg = targetFor(dragged, day, hour)
    const past = tg.getTime() <= Date.now()
    const ok = !past && tg.getTime() !== parseUTC(dragged.scheduled_at)
    const over = ok && hover === cellKey
    return {
      handlers: {
        onDragOver: (e: React.DragEvent) => {
          if (ok) {
            e.preventDefault()
            e.dataTransfer.dropEffect = 'move'
          }
          if (hover !== cellKey) setHover(cellKey)
        },
        onDrop: (e: React.DragEvent) => {
          e.preventDefault()
          if (ok) setResch({ item: dragged, date: dateKey(tg), time: `${pad2(tg.getHours())}:${pad2(tg.getMinutes())}`, note: '', tried: false, saving: false, error: '' })
          endDrag()
        },
      },
      style: (past
        ? { background: HATCH }
        : over ? { background: tint(TODAY_BLUE, 10), outline: `2px dashed ${TODAY_BLUE}`, outlineOffset: -3 } : {}) as React.CSSProperties,
      label: over ? `Soltar · ${fmtShort(tg)}` : '',
    }
  }
  function dropLabel(label: string) {
    return label ? (
      <span style={{ alignSelf: 'flex-start', fontSize: 11, fontWeight: 700, color: '#fff', background: TODAY_BLUE, borderRadius: 6, padding: '2px 7px', position: 'relative', zIndex: 4 }}>{label}</span>
    ) : null
  }
  // prévia tracejada de onde o lead vai ficar enquanto a janela está aberta
  const reschTarget = resch ? localDate(resch.date, resch.time) : null
  function ghost(k: string, hour: number | null) {
    if (!resch || !reschTarget || reschTarget.getTime() <= now || dateKey(reschTarget) !== k) return null
    if (hour !== null && reschTarget.getHours() !== hour) return null
    const c = dotColor(resch.item.status)
    return (
      <div key="ghost" style={{ borderRadius: 7, borderLeft: `3px solid ${c}`, outline: `2px dashed ${c}`, outlineOffset: -2, padding: '5px 8px', fontSize: 12, lineHeight: 1.3, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', position: 'relative', zIndex: 3 }}>
        <b style={{ color: c, fontVariantNumeric: 'tabular-nums', fontWeight: 700 }}>{resch.time}</b>{' '}{resch.item.name}
      </div>
    )
  }

  async function saveResch() {
    if (!resch) return
    const tg = localDate(resch.date, resch.time)
    if (!resch.note.trim() || tg.getTime() <= Date.now()) {
      setResch({ ...resch, tried: true })
      return
    }
    setResch({ ...resch, saving: true, error: '' })
    try {
      const r = await api.post<{ scheduled_at: string }>(`/api/v1/leads/${resch.item.id}/reschedule`, {
        schedule_id: resch.item.schedule_id, scheduled_at: tg.toISOString(), note: resch.note.trim(),
      })
      setToast({ id: resch.item.id, text: `${resch.item.name} reagendado para ${fmtShort(new Date(parseUTC(r.data.scheduled_at)))}` })
      setResch(null)
      silentReload.current = true
      setReload(n => n + 1)
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
      setResch(s => s && { ...s, saving: false, error: typeof detail === 'string' ? detail : 'Não foi possível reagendar. Tente de novo.' })
    }
  }

  // colunas da grade por hora: Dia = 1; Semana = seg–sex + sáb/dom se tiverem agendamento
  const cols = useMemo(() => {
    if (view === 'dia') return [ref]
    return Array.from({ length: 7 }, (_, i) => addDays(weekStart, i)).filter((d, i) => i < 5 || (byDay[dateKey(d)]?.length ?? 0) > 0)
  }, [view, ref, weekStart, byDay])

  const [hStart, hEnd] = useMemo(() => {
    let lo = DAY_START, hi = DAY_END
    for (const d of cols) for (const it of byDay[dateKey(d)] ?? []) {
      lo = Math.min(lo, hourOf(it))
      hi = Math.max(hi, hourOf(it) + 1)
    }
    return [lo, hi]
  }, [cols, byDay])

  const monthWeeks = useMemo(() => {
    const year = ref.getFullYear()
    const month = ref.getMonth()
    const firstDay = new Date(year, month, 1)
    const totalDays = new Date(year, month + 1, 0).getDate()
    const cells: (Date | null)[] = Array(firstDay.getDay()).fill(null)
    for (let d = 1; d <= totalDays; d++) cells.push(new Date(year, month, d))
    while (cells.length % 7 !== 0) cells.push(null)
    const rows: (Date | null)[][] = []
    for (let i = 0; i < cells.length; i += 7) rows.push(cells.slice(i, i + 7))
    return rows
  }, [ref])

  function shift(dir: 1 | -1) {
    if (view === 'dia') setRef(r => addDays(r, dir))
    else if (view === 'semana') setRef(r => addDays(r, 7 * dir))
    else setRef(r => new Date(r.getFullYear(), r.getMonth() + dir, 1))
  }
  function openDay(d: Date) {
    setRef(startOfDay(d))
    setView('dia')
  }

  const weekEnd = addDays(weekStart, 6)
  const title = view === 'dia'
    ? `${WEEKDAYS_LONG[ref.getDay()]}, ${ref.getDate()} de ${MONTHS[ref.getMonth()].toLowerCase()} de ${ref.getFullYear()}`
    : view === 'semana'
      ? weekStart.getMonth() === weekEnd.getMonth()
        ? `${weekStart.getDate()} a ${weekEnd.getDate()} de ${MONTHS[weekEnd.getMonth()].toLowerCase()} de ${weekEnd.getFullYear()}`
        : `${weekStart.getDate()} de ${MONTHS[weekStart.getMonth()].toLowerCase()} a ${weekEnd.getDate()} de ${MONTHS[weekEnd.getMonth()].toLowerCase()}`
      : `${MONTHS[ref.getMonth()]} de ${ref.getFullYear()}`
  const unit = view === 'dia' ? 'Dia' : view === 'semana' ? 'Semana' : 'Mês'

  const navBtn: React.CSSProperties = { width: 30, height: 30, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'pointer' }
  const line = '1px solid var(--border)'

  function block(it: AgendaItem) {
    const c = dotColor(it.status)
    const late = isOverdue(it)
    const moving = drag?.schedule_id === it.schedule_id || resch?.item.schedule_id === it.schedule_id
    return (
      <button
        key={it.schedule_id}
        draggable
        onDragStart={e => startDrag(it, e)}
        onDragEnd={endDrag}
        onClick={() => navigate(`/leads/${it.id}`)}
        title={`${statusLabel(it.status)}${late ? ' · vencido' : ''} · ${it.name}${it.attendant ? ` · ${it.attendant}` : ''}`}
        style={{
          display: 'block', width: '100%', minWidth: 0, borderRadius: 7, border: 'none', borderLeft: `3px solid ${c}`,
          background: tint(c, dark ? 24 : 14), color: 'var(--text-1)', textAlign: 'left',
          padding: '5px 8px', cursor: 'grab', overflow: 'hidden', position: 'relative', zIndex: 3,
          fontSize: 12, lineHeight: 1.3, whiteSpace: 'nowrap', textOverflow: 'ellipsis',
          outline: late ? `1.5px dashed ${OVERDUE}` : undefined, outlineOffset: -1.5,
          opacity: moving ? 0.4 : 1,
        }}
      >
        {/* horário na cor do status (vencido continua em vermelho) */}
        <b style={{ color: late ? OVERDUE : c, fontVariantNumeric: 'tabular-nums', fontWeight: 700 }}>{fmtTime(it.scheduled_at)}</b>{' '}{it.name}
      </button>
    )
  }

  // lista de uma célula com "Ver mais N" / "Ver menos" (igual nas três visões)
  function cellList(cellKey: string, list: AgendaItem[]) {
    const open = expanded.has(cellKey)
    const hidden = list.length - CELL_VISIBLE
    const shown = open || hidden <= 0 ? list : list.slice(0, CELL_VISIBLE)
    const hiddenLate = hidden > 0 ? list.slice(CELL_VISIBLE).filter(isOverdue).length : 0
    return (
      <>
        {shown.map(block)}
        {hidden > 0 && (
          <button
            onClick={() => toggleCell(cellKey)}
            aria-expanded={open}
            style={{
              border: '1px dashed var(--border)', background: 'var(--bg-subtle)', color: 'var(--text-2)', position: 'relative', zIndex: 3,
              borderRadius: 7, padding: '4px 8px', fontSize: 11.5, fontWeight: 700, cursor: 'pointer', textAlign: 'center',
            }}
          >
            {open ? 'Ver menos' : `Ver mais ${hidden}`}
            {!open && hiddenLate > 0 && <span style={{ color: OVERDUE }}> · {hiddenLate} vencido{hiddenLate > 1 ? 's' : ''}</span>}
          </button>
        )}
      </>
    )
  }

  function dayHeader(d: Date) {
    const k = dateKey(d)
    const list = byDay[k] ?? []
    const late = list.filter(isOverdue).length
    const isToday = k === todayKey
    return (
      <button
        key={k}
        onClick={() => view !== 'dia' && openDay(d)}
        title={view !== 'dia' ? 'Ver este dia' : undefined}
        style={{
          padding: '9px 6px', textAlign: 'center', border: 'none', borderLeft: line, cursor: view !== 'dia' ? 'pointer' : 'default',
          background: isToday ? tint(TODAY_BLUE, 8) : 'transparent', color: 'inherit', font: 'inherit',
        }}
      >
        <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--text-subtle)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>{WEEKDAYS[d.getDay()]}</div>
        <div style={{ fontSize: 18, fontWeight: 800, color: 'var(--text-1)', lineHeight: 1.3 }}>
          {isToday
            ? <span style={{ display: 'inline-flex', width: 28, height: 28, borderRadius: '50%', background: TODAY_BLUE, color: '#fff', alignItems: 'center', justifyContent: 'center', fontSize: 14 }}>{d.getDate()}</span>
            : d.getDate()}
        </div>
        <div style={{ fontSize: 11, color: 'var(--text-subtle)' }}>
          {list.length ? `${list.length} agend.` : '—'}
          {late > 0 && <span style={{ color: OVERDUE, fontWeight: 700 }}> · {late} vencido{late > 1 ? 's' : ''}</span>}
        </div>
      </button>
    )
  }

  // Dia e Semana: grade hora x dia
  function renderHourGrid() {
    const hours = Array.from({ length: hEnd - hStart }, (_, i) => hStart + i)
    const gridCols = `52px repeat(${cols.length}, minmax(0, 1fr))`
    const hasToday = cols.some(d => dateKey(d) === todayKey)
    const nowHour = today.getHours()
    return (
      <>
        <div style={{ display: 'grid', gridTemplateColumns: gridCols, borderBottom: '2px solid var(--border)', background: 'var(--bg-subtle)' }}>
          <div />
          {cols.map(dayHeader)}
        </div>
        <div style={{ maxHeight: 720, overflowY: 'auto' }}>
          {hours.map(h => {
            const nowRow = hasToday && nowHour === h
            return (
              <div key={h} style={{ display: 'grid', gridTemplateColumns: gridCols, borderTop: line }}>
                <div style={{ fontSize: 11, color: nowRow ? TODAY_BLUE : 'var(--text-subtle)', fontWeight: nowRow ? 800 : 600, textAlign: 'right', padding: '7px 8px 0 0', fontVariantNumeric: 'tabular-nums' }}>
                  {String(h).padStart(2, '0')}:00
                </div>
                {cols.map(d => {
                  const k = dateKey(d)
                  const isToday = k === todayKey
                  const list = (byDay[k] ?? []).filter(it => hourOf(it) === h)
                  const dz = dropZone(d, h, `${k}-${h}`)
                  return (
                    <div
                      key={k}
                      {...dz.handlers}
                      style={{
                        position: 'relative', borderLeft: line, minHeight: ROW_MIN, padding: 4, minWidth: 0,
                        display: 'flex', flexDirection: 'column', gap: 3,
                        background: isToday ? tint(TODAY_BLUE, 4) : undefined,
                        ...dz.style,
                      }}
                    >
                      {cellList(`${k}-${h}`, list)}
                      {ghost(k, h)}
                      {dropLabel(dz.label)}
                      {/* linha do agora fica por baixo dos blocos (não corta o texto) */}
                      {isToday && nowHour === h && (
                        <div style={{ position: 'absolute', left: 0, right: 0, top: `${(today.getMinutes() / 60) * 100}%`, height: 2, background: TODAY_BLUE, zIndex: 1, pointerEvents: 'none' }}>
                          <span style={{ position: 'absolute', left: -4, top: -3, width: 8, height: 8, borderRadius: '50%', background: TODAY_BLUE }} />
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )
          })}
        </div>
      </>
    )
  }

  function renderMonth() {
    return (
      <>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(7, minmax(0, 1fr))', background: 'var(--bg-subtle)', borderBottom: '2px solid var(--border)' }}>
          {WEEKDAYS.map((w, i) => (
            <div key={w} style={{ padding: '10px 12px', fontSize: 10.5, fontWeight: 700, color: 'var(--text-subtle)', textTransform: 'uppercase', letterSpacing: '0.06em', textAlign: 'center', borderLeft: i ? line : 'none' }}>
              {w}
            </div>
          ))}
        </div>
        {monthWeeks.map((week, wi) => (
          <div key={wi} style={{ display: 'grid', gridTemplateColumns: 'repeat(7, minmax(0, 1fr))', borderTop: wi ? line : 'none' }}>
            {week.map((day, di) => {
              const k = day ? dateKey(day) : null
              const list = k ? (byDay[k] ?? []) : []
              const isToday = k === todayKey
              const late = list.filter(isOverdue).length
              const dz = day && k ? dropZone(day, null, `m-${k}`) : null
              return (
                <div
                  key={di}
                  {...dz?.handlers}
                  style={{
                    minHeight: 120, padding: 6, minWidth: 0, borderLeft: di ? line : 'none',
                    display: 'flex', flexDirection: 'column', gap: 3,
                    background: !day ? 'var(--bg-hover)' : isToday ? tint(TODAY_BLUE, 4) : undefined,
                    opacity: !day ? 0.4 : 1,
                    ...dz?.style,
                  }}
                >
                  {day && (
                    <button
                      onClick={() => openDay(day)}
                      title="Ver este dia"
                      style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4, border: 'none', background: 'none', padding: '0 2px 2px', cursor: 'pointer', font: 'inherit' }}
                    >
                      {isToday
                        ? <span style={{ width: 22, height: 22, borderRadius: '50%', background: TODAY_BLUE, color: '#fff', fontWeight: 800, fontSize: 11.5, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>{day.getDate()}</span>
                        : <span style={{ fontSize: 12, color: 'var(--text-2)', fontWeight: 800 }}>{day.getDate()}</span>}
                      {list.length > 0 && (
                        <span style={{ fontSize: 10.5, color: 'var(--text-subtle)', fontWeight: 600 }}>
                          {list.length}{late > 0 && <span style={{ color: OVERDUE }}> · {late} venc.</span>}
                        </span>
                      )}
                    </button>
                  )}
                  {cellList(`m-${k}`, list)}
                  {k && ghost(k, null)}
                  {dz && dropLabel(dz.label)}
                </div>
              )
            })}
          </div>
        ))}
      </>
    )
  }

  return (
    <main className="px-4 md:px-8 xl:px-12 py-6 flex flex-col gap-6" style={{ background: dark ? 'transparent' : '#EEF1F5', minHeight: '100%' }}>
      <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: 16, flexWrap: 'wrap' }}>
        <div>
          <h1 style={{ fontSize: 22, fontWeight: 700, color: 'var(--text-2)' }}>Agenda / Calendário</h1>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginTop: 2 }}>Leads agendados por data</p>
        </div>
      </div>

      <div className="bg-white rounded-xl" style={{ boxShadow: '0 1px 3px rgba(0,0,0,0.1)', overflow: 'hidden' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', padding: '14px 20px', borderBottom: '1px solid var(--border-lt)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button onClick={() => shift(-1)} aria-label={`${unit} anterior`} style={navBtn}><ChevronLeft size={16} /></button>
            <span style={{ fontSize: 15, fontWeight: 800, color: 'var(--text-1)', minWidth: 220, textAlign: 'center' }}>{title}</span>
            <button onClick={() => shift(1)} aria-label={`Próximo ${unit.toLowerCase()}`} style={navBtn}><ChevronRight size={16} /></button>
            <button onClick={() => setRef(startOfDay(new Date()))} style={{ fontSize: 12.5, fontWeight: 700, padding: '6px 12px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-1)', cursor: 'pointer' }}>Hoje</button>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-subtle)' }}>
              Atendente
              <select value={atendente} onChange={e => setAtendente(e.target.value)} style={{ fontSize: 12.5, padding: '5px 8px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-1)' }}>
                <option value="">Todos</option>
                {atendentes.map(a => <option key={a} value={a}>{a}</option>)}
              </select>
            </label>
            <div style={{ display: 'inline-flex', background: 'var(--bg-subtle)', borderRadius: 9, padding: 2 }}>
              {VIEWS.map(v => (
                <button
                  key={v.key}
                  onClick={() => setView(v.key)}
                  aria-pressed={view === v.key}
                  style={{
                    fontSize: 12.5, padding: '6px 12px', borderRadius: 7, border: 'none', cursor: 'pointer',
                    background: view === v.key ? 'var(--bg-card, #fff)' : 'transparent',
                    color: view === v.key ? 'var(--text-1)' : 'var(--text-subtle)', fontWeight: view === v.key ? 700 : 500,
                    boxShadow: view === v.key ? '0 1px 2px rgba(0,0,0,0.08)' : undefined,
                  }}
                >
                  {v.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        {loading
          ? <p style={{ padding: 24, fontSize: 13, color: 'var(--text-subtle)' }}>Carregando…</p>
          : view === 'mes' ? renderMonth() : renderHourGrid()}

        <div style={{ display: 'flex', alignItems: 'center', gap: 16, flexWrap: 'wrap', padding: '14px 20px', borderTop: '1px solid var(--border-lt)' }}>
          <span style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--text-subtle)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>Status</span>
          {LEGEND.map(l => (
            <div key={l.status} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-3)', fontWeight: 500 }}>
              <span style={{ width: 8, height: 8, borderRadius: '50%', background: dotColor(l.status) }} />
              {l.label}
            </div>
          ))}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-3)', fontWeight: 500 }}>
            <span style={{ width: 14, height: 10, borderRadius: 3, border: `1.5px dashed ${OVERDUE}` }} />
            Vencido (horário já passou)
          </div>
          <span style={{ marginLeft: 'auto', fontSize: 11.5, color: 'var(--text-subtle)' }}>Arraste um agendamento para reagendar · clique no dia para abri-lo na visão Dia</span>
        </div>
      </div>

      {resch && (() => {
        const from = new Date(parseUTC(resch.item.scheduled_at))
        const tg = localDate(resch.date, resch.time)
        const past = !resch.date || !resch.time || tg.getTime() <= now
        const noteEmpty = !resch.note.trim()
        const blocked = past || noteEmpty || resch.saving
        const field: React.CSSProperties = { height: 36, boxSizing: 'border-box', borderRadius: 8, border: `1px solid ${past ? OVERDUE : 'var(--border)'}`, background: 'var(--bg-input)', color: 'var(--text-1)', padding: '0 8px', fontSize: 13, fontFamily: 'inherit' }
        const err: React.CSSProperties = { margin: 0, fontSize: 12, color: OVERDUE, fontWeight: 600 }
        return (
          <div
            onClick={e => { if (e.target === e.currentTarget && !resch.saving) setResch(null) }}
            style={{ position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(10,14,20,.45)', display: 'flex', alignItems: 'flex-start', justifyContent: 'center', padding: '12vh 16px 16px' }}
          >
            <div role="dialog" aria-modal="true" aria-labelledby="resch-title" style={{ width: 470, maxWidth: '100%', background: 'var(--bg-card, #fff)', border: '1px solid var(--border)', borderRadius: 14, boxShadow: '0 20px 50px rgba(0,0,0,.28)', overflow: 'hidden' }}>
              <div style={{ padding: '18px 20px 12px', borderBottom: '1px solid var(--border)' }}>
                <h2 id="resch-title" style={{ margin: 0, fontSize: 16, fontWeight: 800, color: 'var(--text-1)' }}>Reagendar lead</h2>
                <p style={{ margin: '3px 0 0', fontSize: 13, color: 'var(--text-muted)' }}>{resch.item.name}{resch.item.attendant ? ` · ${resch.item.attendant}` : ''}</p>
              </div>
              <div style={{ padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 20px minmax(0, 1.3fr)', alignItems: 'end', gap: 8 }}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                    <span style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--text-muted)' }}>De</span>
                    <div style={{ height: 36, boxSizing: 'border-box', display: 'flex', alignItems: 'center', padding: '0 10px', borderRadius: 8, background: 'var(--bg-subtle)', fontSize: 13, color: 'var(--text-muted)', textDecoration: 'line-through', whiteSpace: 'nowrap' }}>{fmtShort(from)}</div>
                  </div>
                  <ArrowRight size={18} color="var(--text-muted)" style={{ marginBottom: 9 }} aria-hidden />
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                    <span style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--text-muted)' }}>Para</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <input type="date" aria-label="Nova data" min={todayKey} value={resch.date} onChange={e => setResch({ ...resch, date: e.target.value })} style={{ ...field, flex: 1, minWidth: 0 }} />
                      <input type="time" aria-label="Novo horário" value={resch.time} onChange={e => setResch({ ...resch, time: e.target.value })} style={{ ...field, width: 92 }} />
                    </div>
                  </div>
                </div>
                {from.getTime() < now && <p style={err}>Este agendamento estava vencido.</p>}
                {past && <p style={err}>Escolha uma data e hora a partir de agora. Não é possível reagendar para trás.</p>}
                <label style={{ display: 'flex', flexDirection: 'column', gap: 5, fontSize: 11.5, fontWeight: 700, color: 'var(--text-muted)' }}>
                  <span>Anotação do reagendamento <span style={{ color: OVERDUE }}>*</span></span>
                  <textarea
                    autoFocus
                    rows={4}
                    value={resch.note}
                    onChange={e => setResch({ ...resch, note: e.target.value })}
                    placeholder="Ex.: cliente pediu para falar na quinta, depois do almoço"
                    style={{ resize: 'vertical', borderRadius: 8, border: `1px solid ${resch.tried && noteEmpty ? OVERDUE : 'var(--border)'}`, background: 'var(--bg-input)', color: 'var(--text-1)', padding: '8px 10px', fontSize: 13, fontWeight: 400, lineHeight: 1.45, fontFamily: 'inherit' }}
                  />
                </label>
                {resch.tried && noteEmpty && <p style={err}>A anotação é obrigatória para reagendar.</p>}
                {resch.error && <p style={err}>{resch.error}</p>}
              </div>
              <div style={{ padding: '12px 20px 16px', display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <button onClick={() => setResch(null)} disabled={resch.saving} style={{ fontSize: 13, fontWeight: 600, padding: '8px 14px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-1)', cursor: 'pointer' }}>Cancelar</button>
                <button
                  onClick={saveResch}
                  aria-disabled={blocked}
                  style={{ fontSize: 13, fontWeight: 700, padding: '8px 16px', borderRadius: 8, border: 'none', background: blocked ? 'var(--bg-subtle)' : TODAY_BLUE, color: blocked ? 'var(--text-muted)' : '#fff', cursor: blocked ? 'not-allowed' : 'pointer' }}
                >
                  {resch.saving ? 'Salvando…' : 'Salvar reagendamento'}
                </button>
              </div>
            </div>
          </div>
        )
      })()}

      {toast && (
        <div role="status" style={{ position: 'fixed', left: '50%', bottom: 28, transform: 'translateX(-50%)', zIndex: 1000, display: 'flex', alignItems: 'center', gap: 14, background: '#111827', color: '#F9FAFB', borderRadius: 10, padding: '10px 12px 10px 16px', boxShadow: '0 10px 30px rgba(0,0,0,.3)', fontSize: 13, maxWidth: 'calc(100vw - 32px)' }}>
          <Check size={16} color="#34D399" strokeWidth={2.5} aria-hidden />
          <span>{toast.text}</span>
          <button onClick={() => navigate(`/leads/${toast.id}`)} style={{ border: 'none', background: TODAY_BLUE, color: '#fff', fontWeight: 700, fontSize: 12.5, borderRadius: 7, padding: '6px 10px', cursor: 'pointer', whiteSpace: 'nowrap' }}>Ver na ficha</button>
          <button onClick={() => setToast(null)} aria-label="Fechar aviso" style={{ border: 'none', background: 'transparent', color: '#9CA3AF', cursor: 'pointer', padding: 4, display: 'flex' }}><X size={14} strokeWidth={2.5} /></button>
        </div>
      )}
    </main>
  )
}
