import { useState, useEffect } from 'react'
import api from '../../api'
import { type UserItem, type DeviceItem, type LoginEventItem, isToday } from './shared'

export interface AttentionCounts { pendentes: number; senhas: number; errosHoje: number; inativosComAparelho: number }

/** Contagens da faixa "Precisa de atenção". Recarrega quando `refreshKey` muda (troca de aba). */
export function useAttention(refreshKey: unknown, enabled: boolean): AttentionCounts | null {
  const [c, setC] = useState<AttentionCounts | null>(null)
  useEffect(() => {
    if (!enabled) return
    let alive = true
    Promise.all([
      api.get<UserItem[]>('/api/v1/admin/users').then(r => r.data).catch(() => [] as UserItem[]),
      api.get<DeviceItem[]>('/api/v1/admin/trusted-devices').then(r => r.data).catch(() => [] as DeviceItem[]),
      api.get<LoginEventItem[]>('/api/v1/admin/login-events?only_failed=true&days=2&limit=500').then(r => r.data).catch(() => [] as LoginEventItem[]),
    ]).then(([users, devices, falhas]) => {
      if (!alive) return
      setC({
        pendentes: devices.filter(d => !d.approved).length,
        senhas: users.filter(u => u.is_active && u.must_change_password).length,
        errosHoje: falhas.filter(e => isToday(e.created_at)).length,
        inativosComAparelho: new Set(devices.filter(d => d.approved && d.user_active === false).map(d => d.user_id)).size,
      })
    })
    return () => { alive = false }
  }, [refreshKey, enabled])
  return c
}

export default function AttentionBar({ counts, onDevices, onPasswords, onErrors }: {
  counts: AttentionCounts | null
  onDevices: () => void
  onPasswords: () => void
  onErrors: () => void
}) {
  if (!counts) return null
  const items: { n: number; label: string; go: () => void }[] = []
  const pl = (n: number, um: string, varios: string) => n === 1 ? um : varios
  if (counts.pendentes) items.push({ n: counts.pendentes, label: pl(counts.pendentes, 'aparelho aguardando aprovação', 'aparelhos aguardando aprovação'), go: onDevices })
  if (counts.senhas) items.push({ n: counts.senhas, label: pl(counts.senhas, 'senha temporária não trocada', 'senhas temporárias não trocadas'), go: onPasswords })
  if (counts.errosHoje) items.push({ n: counts.errosHoje, label: pl(counts.errosHoje, 'login com erro hoje', 'logins com erro hoje'), go: onErrors })
  if (counts.inativosComAparelho) items.push({ n: counts.inativosComAparelho, label: pl(counts.inativosComAparelho, 'pessoa inativa com aparelho liberado', 'pessoas inativas com aparelho liberado'), go: onDevices })
  if (!items.length) return null
  return (
    <div className="us-attn" role="region" aria-label="Precisa de atenção">
      <span className="us-attn-t">Precisa de atenção</span>
      {items.map(it => (
        <button key={it.label} onClick={it.go}><b>{it.n}</b> {it.label}</button>
      ))}
    </div>
  )
}
