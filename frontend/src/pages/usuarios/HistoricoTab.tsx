import { Fragment, useState, useEffect } from 'react'
import api from '../../api'
import { parseUTC } from '../../utils/date'
import { type UserItem, type LoginEventItem, deviceLabel, displayName, isToday, Avatar } from './shared'

export interface HistFilters { userId: string; period: '1' | '7' | '30'; onlyErr: boolean; onlyNew: boolean }
export const HIST_DEFAULT: HistFilters = { userId: '', period: '7', onlyErr: false, onlyNew: false }

function dayKey(iso: string) {
  const d = new Date(parseUTC(iso))
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`
}
function dayLabel(iso: string) {
  const d = new Date(parseUTC(iso)), now = new Date()
  const dm = d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })
  const y = new Date(now); y.setDate(now.getDate() - 1)
  if (dayKey(iso) === dayKey(now.toISOString())) return `Hoje · ${dm}`
  if (dayKey(iso) === dayKey(y.toISOString())) return `Ontem · ${dm}`
  return d.toLocaleDateString('pt-BR', { weekday: 'short', day: '2-digit', month: '2-digit' })
}

export default function HistoricoTab({ initial, onOpenPerson }: { initial?: Partial<HistFilters>; onOpenPerson: (userId: string) => void }) {
  const [f, setF] = useState<HistFilters>({ ...HIST_DEFAULT, ...initial })
  const [events, setEvents] = useState<LoginEventItem[] | null>(null)
  const [users, setUsers] = useState<UserItem[]>([])

  useEffect(() => {
    api.get<UserItem[]>('/api/v1/admin/users').then(r => setUsers(r.data)).catch(() => setUsers([]))
  }, [])

  // busca sempre 7 dias (ou 30) sem filtro: os números do topo e os filtros saem da mesma lista
  const fetchDays = f.period === '30' ? 30 : 7
  useEffect(() => {
    setEvents(null)
    api.get<LoginEventItem[]>(`/api/v1/admin/login-events?days=${fetchDays}&limit=500`)
      .then(r => setEvents(r.data)).catch(() => setEvents([]))
  }, [fetchDays])

  const all = events ?? []
  const last7 = all.filter(e => e.created_at && Date.now() - parseUTC(e.created_at) <= 7 * 86400000)
  const stats = {
    hoje: all.filter(e => e.success && isToday(e.created_at)).length,
    erros: last7.filter(e => !e.success).length,
    novos: last7.filter(e => e.success && e.new_ip).length,
  }
  const list = all.filter(e =>
    (!f.userId || e.user_id === f.userId)
    && (!f.onlyErr || !e.success)
    && (!f.onlyNew || (e.success && e.new_ip))
    && (f.period !== '1' || isToday(e.created_at))
    && (f.period !== '7' || (e.created_at && Date.now() - parseUTC(e.created_at) <= 7 * 86400000)),
  )
  const byId = new Map(users.map(u => [u.id, u]))
  const set = (p: Partial<HistFilters>) => setF(x => ({ ...x, ...p }))
  const sortedUsers = [...users].sort((a, b) => displayName(a).localeCompare(displayName(b), 'pt-BR'))

  let lastDay = ''
  return (
    <div>
      <div className="us-stats">
        <button className="us-stat" onClick={() => set({ period: '1', onlyErr: false, onlyNew: false })}>
          <b>{events ? stats.hoje : '…'}</b><span>entradas hoje</span>
        </button>
        <button className={`us-stat${stats.erros ? ' bad' : ''}`} onClick={() => set({ period: '7', onlyErr: true, onlyNew: false })}>
          <b>{events ? stats.erros : '…'}</b><span>erros nos últimos 7 dias</span>
        </button>
        <button className="us-stat" onClick={() => set({ period: '7', onlyNew: true, onlyErr: false })}>
          <b>{events ? stats.novos : '…'}</b><span>acessos de local novo (7 dias)</span>
        </button>
      </div>

      <div className="us-bar">
        <select className="us-sel" value={f.userId} onChange={e => set({ userId: e.target.value })} aria-label="Pessoa">
          <option value="">Todas as pessoas</option>
          {sortedUsers.map(u => <option key={u.id} value={u.id}>{displayName(u)}</option>)}
        </select>
        <select className="us-sel" value={f.period} onChange={e => set({ period: e.target.value as HistFilters['period'] })} aria-label="Período">
          <option value="1">Hoje</option>
          <option value="7">Últimos 7 dias</option>
          <option value="30">Últimos 30 dias</option>
        </select>
        <button className={`us-chip${f.onlyErr ? ' on' : ''}`} onClick={() => set({ onlyErr: !f.onlyErr })}>Só erros</button>
        <button className={`us-chip${f.onlyNew ? ' on' : ''}`} onClick={() => set({ onlyNew: !f.onlyNew })}>Só local novo</button>
      </div>

      <div className="us-panel">
        <div className="us-scroll">
          <table className="us-table">
            <thead><tr><th>Hora</th><th>Pessoa</th><th>Resultado</th><th className="us-hide-s">IP</th><th>Aparelho</th></tr></thead>
            <tbody>
              {events === null ? <tr><td colSpan={5} className="us-empty">Carregando...</td></tr>
                : list.length === 0 ? <tr><td colSpan={5} className="us-empty">Nenhum acesso com esses filtros.</td></tr>
                : list.map(ev => {
                  const iso = ev.created_at
                  const k = iso ? dayKey(iso) : ''
                  const header = iso && k !== lastDay
                  if (header) lastDay = k
                  const u = ev.user_id ? byId.get(ev.user_id) : undefined
                  return (
                    <Fragment key={ev.id}>
                      {header && <tr className="us-day"><td colSpan={5}>{dayLabel(iso!)}</td></tr>}
                      <tr>
                        <td className="num">{iso ? new Date(parseUTC(iso)).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : '—'}</td>
                        <td>
                          <div className="us-who">
                            {u && <Avatar u={u} size={26} />}
                            {u ? <button className="us-linkname" onClick={() => onOpenPerson(u.id)}>{displayName(u)}</button>
                              : <span style={{ color: 'var(--text-muted)' }}>{ev.nome}</span>}
                          </div>
                        </td>
                        <td>
                          <span className="us-status" style={{ color: ev.success ? 'var(--text-3)' : 'var(--danger)' }}>
                            <span className="us-dot" style={{ background: ev.success ? 'var(--success)' : 'var(--danger)' }} />
                            {ev.success ? 'Entrou' : 'Não entrou'}
                          </span>
                        </td>
                        <td className="us-hide-s us-mono">{ev.ip || '—'}</td>
                        <td>{deviceLabel(ev.user_agent)} {ev.new_ip && ev.success && <span className="us-badge">local novo</span>}</td>
                      </tr>
                    </Fragment>
                  )
                })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
