import { useState, useEffect, useCallback, type ReactNode } from 'react'
import api from '../../api'
import { type UserItem, type DeviceItem, RESTRICTED_ROLES, fmtWhen, displayName, Avatar, Tip } from './shared'

interface AccessSettings { janela_ativa: boolean; dispositivo_ativo: boolean }

export default function SegurancaTab({ onOpenPerson }: { onOpenPerson: (userId: string) => void }) {
  const [cfg, setCfg] = useState<AccessSettings | null>(null)
  const [saving, setSaving] = useState(false)
  const [devices, setDevices] = useState<DeviceItem[] | null>(null)
  const [users, setUsers] = useState<UserItem[]>([])

  const loadDevices = useCallback(() => {
    api.get<DeviceItem[]>('/api/v1/admin/trusted-devices').then(r => setDevices(r.data)).catch(() => setDevices([]))
  }, [])

  useEffect(() => {
    api.get<AccessSettings>('/api/v1/admin/access-settings')
      .then(r => setCfg(r.data)).catch(() => setCfg({ janela_ativa: false, dispositivo_ativo: false }))
    api.get<UserItem[]>('/api/v1/admin/users').then(r => setUsers(r.data)).catch(() => setUsers([]))
    loadDevices()
  }, [loadDevices])

  async function patch(body: Partial<AccessSettings>) {
    setSaving(true)
    try {
      const { data } = await api.post<AccessSettings>('/api/v1/admin/access-settings', body)
      setCfg(data)
    } catch { /* mantém o estado anterior */ }
    setSaving(false)
  }

  async function approve(id: string) {
    await api.post(`/api/v1/admin/trusted-devices/${id}/approve`).catch(() => {})
    loadDevices()
  }
  async function revoke(d: DeviceItem) {
    if (!confirm(`${d.approved ? 'Revogar' : 'Recusar'} o aparelho ${d.label || ''} de ${d.usuario}?`)) return
    await api.delete(`/api/v1/admin/trusted-devices/${d.id}`).catch(() => {})
    loadDevices()
  }

  const restritos = users.filter(u => u.is_active && RESTRICTED_ROLES.includes(u.role))
  const exJanela = restritos.filter(u => u.horario_estendido)
  const exDisp = restritos.filter(u => u.acesso_externo_liberado)
  const byId = new Map(users.map(u => [u.id, u]))
  const pendentes = (devices ?? []).filter(d => !d.approved)
  const aprovados = (devices ?? []).filter(d => d.approved)

  const chips = (list: UserItem[]) => list.length === 0
    ? <span className="us-muted-s">Nenhuma</span>
    : list.map(u => <button key={u.id} className="us-namechip" onClick={() => onOpenPerson(u.id)}>{displayName(u)}</button>)

  const avatarFor = (d: DeviceItem, size: number) => {
    const u = byId.get(d.user_id)
    return <Avatar u={u ?? { role: 'usuario', first_name: d.usuario, username: d.usuario }} size={size} />
  }

  return (
    <div>
      <div className="us-pols">
        <PolicyCard title="Janela de horário" on={cfg?.janela_ativa ?? null} busy={saving}
          onToggle={() => cfg && patch({ janela_ativa: !cfg.janela_ativa })}
          tip={<>Dias úteis, exceto feriados nacionais, das 9h até o fim da janela do vínculo: 16h para estagiário, 18h para CLT. Vale para os perfis usuário, comercial e supervisor.</>}
          reach={restritos.length} exLabel="Horário estendido" ex={chips(exJanela)} />
        <PolicyCard title="Dispositivo confiável" on={cfg?.dispositivo_ativo ?? null} busy={saving}
          onToggle={() => cfg && patch({ dispositivo_ativo: !cfg.dispositivo_ativo })}
          tip={<>Esses perfis só acessam de aparelhos aprovados aqui. Um aparelho novo entra como pendente no primeiro login.</>}
          reach={restritos.length} exLabel="Acesso externo" ex={chips(exDisp)} />
      </div>

      <div className="us-h2">Aguardando aprovação {pendentes.length > 0 && <span className="us-badge">{pendentes.length}</span>}</div>
      {devices === null ? <p className="us-empty-s">Carregando...</p>
        : pendentes.length === 0 ? <p className="us-empty-s">Nenhum aparelho aguardando.</p>
        : (
          <div className="us-queue">
            {pendentes.map(d => (
              <div key={d.id} className="us-qi">
                {avatarFor(d, 36)}
                <div className="us-qi-meta">
                  <button className="us-linkname" onClick={() => onOpenPerson(d.user_id)}>{d.usuario}</button>
                  <span>{d.label || 'aparelho'}{d.last_seen_at ? ` · tentou ${fmtWhen(d.last_seen_at)}` : ''}</span>
                </div>
                <div className="us-row-acts">
                  <button className="us-btn sm okb" onClick={() => approve(d.id)}>Aprovar</button>
                  <button className="us-btn sm dz" onClick={() => revoke(d)}>Recusar</button>
                </div>
              </div>
            ))}
          </div>
        )}

      <div className="us-h2">Aparelhos aprovados</div>
      <div className="us-panel">
        <div className="us-scroll">
          <table className="us-table">
            <thead><tr><th>Pessoa</th><th>Aparelho</th><th>Último uso</th><th className="us-hide-s">Aprovado por</th><th /></tr></thead>
            <tbody>
              {devices === null ? <tr><td colSpan={5} className="us-empty">Carregando...</td></tr>
                : aprovados.length === 0 ? <tr><td colSpan={5} className="us-empty">Nenhum aparelho aprovado.</td></tr>
                : aprovados.map(d => (
                  <tr key={d.id} className={d.user_active ? '' : 'off'}>
                    <td>
                      <div className="us-who">
                        {avatarFor(d, 26)}
                        <button className="us-linkname" onClick={() => onOpenPerson(d.user_id)}>{d.usuario}</button>
                        {!d.user_active && <span className="us-badge">inativo</span>}
                      </div>
                    </td>
                    <td>{d.label || 'aparelho'}</td>
                    <td className="num">{fmtWhen(d.last_seen_at) || '—'}</td>
                    <td className="us-hide-s">{d.approved_by || '—'}</td>
                    <td style={{ textAlign: 'right' }}><button className="us-btn sm dz" onClick={() => revoke(d)}>Revogar</button></td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

function PolicyCard({ title, on, busy, onToggle, tip, reach, exLabel, ex }: {
  title: string; on: boolean | null; busy: boolean; onToggle: () => void; tip: ReactNode
  reach: number; exLabel: string; ex: ReactNode
}) {
  return (
    <div className="us-pol">
      <div className="us-pol-h">
        <b>{title}</b>
        <Tip>{tip}</Tip>
        <button className={`us-toggle${on ? ' on' : ''}`} onClick={onToggle} disabled={on === null || busy} aria-pressed={!!on}>
          <span className={`us-sw${on ? ' on' : ''}`} />{on === null ? '...' : on ? 'Ligada' : 'Desligada'}
        </button>
      </div>
      <dl className="us-pol-k">
        <dt>Atinge</dt><dd>{reach} pessoa{reach === 1 ? '' : 's'} ativa{reach === 1 ? '' : 's'} · usuário, comercial, supervisor</dd>
        <dt>{exLabel}</dt><dd>{ex}</dd>
      </dl>
    </div>
  )
}
