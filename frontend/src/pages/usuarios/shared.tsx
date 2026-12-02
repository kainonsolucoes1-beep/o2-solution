import type { ReactNode } from 'react'
import { parseUTC } from '../../utils/date'

// ── Tipos ────────────────────────────────────────────────────────────────────
export interface UserItem {
  id: string; email: string; username: string; first_name: string | null; role: string; team: string | null
  contract_type: string
  is_active: boolean; must_change_password: boolean; created_at: string
  birth_date: string | null; phone: string | null; cpf: string | null
  hire_date: string | null; termination_date: string | null; idade: number | null
  horario_estendido: boolean; acesso_externo_liberado: boolean
  is_campanha_operador: boolean
  pode_editar_scripts: boolean
  last_login_at?: string | null
}
export interface UserCreatedResponse extends UserItem { temp_password: string }

export interface DeviceItem {
  id: string; user_id: string; user_active: boolean; usuario: string; label: string | null; approved: boolean
  approved_by: string | null; last_seen_at: string | null; created_at: string | null
}
export interface LoginEventItem {
  id: string; user_id: string | null; nome: string; email: string | null; success: boolean
  ip: string | null; user_agent: string | null; new_ip: boolean; created_at: string | null
}

// ── Constantes ───────────────────────────────────────────────────────────────
export const RESTRICTED_ROLES = ['usuario', 'comercial', 'supervisor']
export const CONTRACT_LABEL: Record<string, string> = { clt: 'CLT', estagiario: 'Estagiário' }
export const contractEnd = (ct: string) => ct === 'estagiario' ? 16 : 18
export const ROLE_OPTIONS = ['admin', 'diretor', 'financeiro', 'coordenador', 'supervisor', 'comercial', 'usuario', 'trafego']
// O2 Solution / O2 Seguros: equipes de visibilidade (11/2026), em paralelo às
// equipes de rodízio São Paulo / Pernambuco (ainda usadas no rodízio de leads).
export const TEAM_OPTIONS = ['O2 Solution', 'O2 Seguros', 'Equipe São Paulo', 'Equipe Pernambuco']
export const ROLE_STYLE: Record<string, { bg: string; color: string }> = {
  admin:       { bg: 'rgba(139,92,246,0.12)', color: '#7C3AED' },
  diretor:     { bg: 'rgba(37,99,235,0.12)',  color: '#2563EB' },
  financeiro:  { bg: 'rgba(5,150,105,0.12)',  color: '#059669' },
  coordenador: { bg: 'rgba(219,39,119,0.12)', color: '#DB2777' },
  supervisor:  { bg: 'rgba(217,119,6,0.12)',  color: '#D97706' },
  comercial:   { bg: 'rgba(8,145,178,0.12)',  color: '#0891B2' },
  usuario:     { bg: 'rgba(107,114,128,0.12)', color: '#6B7280' },
  trafego:     { bg: 'rgba(0,129,251,0.12)',  color: '#0081FB' },
}

// ── Helpers ──────────────────────────────────────────────────────────────────
export function fmtDate(iso: string) { return new Date(parseUTC(iso)).toLocaleDateString('pt-BR') }
// datas puras (YYYY-MM-DD) sem passar por fuso
export function fmtDay(d: string) { const [y, m, dd] = d.slice(0, 10).split('-'); return `${dd}/${m}/${y}` }

const sameDay = (a: Date, b: Date) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
export function isToday(iso: string | null) { return !!iso && sameDay(new Date(parseUTC(iso)), new Date()) }

/** "Hoje, 09:12" · "Ontem, 17:40" · "29/11/2026" */
export function fmtWhen(iso: string | null | undefined) {
  if (!iso) return ''
  const d = new Date(parseUTC(iso)), now = new Date()
  const hm = d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })
  if (sameDay(d, now)) return `Hoje, ${hm}`
  const y = new Date(now); y.setDate(now.getDate() - 1)
  if (sameDay(d, y)) return `Ontem, ${hm}`
  return d.toLocaleDateString('pt-BR')
}

export function displayName(u: { first_name: string | null; username: string }) { return u.first_name || u.username }
export function initials(u: { first_name: string | null; username: string }) {
  const parts = (u.first_name || u.username || '?').trim().split(/\s+/)
  return (parts[0][0] + (parts[1]?.[0] ?? '')).toUpperCase()
}

export function deviceLabel(ua: string | null): string {
  if (!ua) return '—'
  const os = /Windows/.test(ua) ? 'Windows' : /Mac OS X|Macintosh/.test(ua) ? 'Mac'
    : /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS'
    : /Linux/.test(ua) ? 'Linux' : ''
  const br = /Edg\//.test(ua) ? 'Edge' : /OPR\/|Opera/.test(ua) ? 'Opera'
    : /Chrome\//.test(ua) ? 'Chrome' : /Firefox\//.test(ua) ? 'Firefox'
    : /Safari\//.test(ua) ? 'Safari' : ''
  return [br, os].filter(Boolean).join(' · ') || 'outro'
}

// ── Peças visuais ────────────────────────────────────────────────────────────
export function Avatar({ u, size = 30 }: { u: { role: string; first_name: string | null; username: string }; size?: number }) {
  const rs = ROLE_STYLE[u.role] ?? ROLE_STYLE.usuario
  return <span className="us-av" style={{ width: size, height: size, fontSize: Math.round(size * 0.36), background: rs.bg, color: rs.color }}>{initials(u)}</span>
}
export function RolePill({ role }: { role: string }) {
  const rs = ROLE_STYLE[role] ?? ROLE_STYLE.usuario
  return <span className="us-pill" style={{ background: rs.bg, color: rs.color }}>{role}</span>
}
export function StatusDot({ active }: { active: boolean }) {
  return <span className="us-status"><span className="us-dot" style={{ background: active ? 'var(--success)' : 'var(--text-subtle)' }} />{active ? 'Ativo' : 'Inativo'}</span>
}
export function Tip({ children }: { children: ReactNode }) {
  return <span className="us-tip"><button type="button" aria-label="Mais informações">ⓘ</button><span role="tooltip">{children}</span></span>
}
export function Switch({ on }: { on: boolean }) {
  return <span className={`us-sw${on ? ' on' : ''}`} />
}
