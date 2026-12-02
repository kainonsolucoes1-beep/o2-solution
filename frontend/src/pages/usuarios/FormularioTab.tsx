import { useState, useEffect, type ReactNode } from 'react'
import { UserPlus, KeyRound, Copy, Check, X } from 'lucide-react'
import api from '../../api'
import { StatusDot, Tip } from './shared'

interface FormUser { id: string; username: string; first_name: string; last_name: string; email: string; is_active: boolean; created_at: string }
const EMPTY_CREATE = { username: '', first_name: '', last_name: '', email: '', password: '' }
const EMPTY_PWD    = { password: '', confirm: '' }
const inputStyle = { padding: '8px 12px', borderRadius: 8, border: '1px solid var(--border-in)', fontSize: 13, color: 'var(--text-2)', background: 'var(--bg-input)', outline: 'none' } as const

export default function FormularioTab() {
  const [users, setUsers]         = useState<FormUser[]>([])
  const [loading, setLoading]     = useState(true)
  const [credKey, setCredKey]     = useState<string | null>(null)
  const [showKey, setShowKey]     = useState(false)
  const [copied, setCopied]       = useState(false)
  const [showCreate, setShowCreate] = useState(false)
  const [createForm, setCreateForm] = useState(EMPTY_CREATE)
  const [createError, setCreateError] = useState('')
  const [creating, setCreating]   = useState(false)
  const [pwdUser, setPwdUser]     = useState<FormUser | null>(null)
  const [pwdForm, setPwdForm]     = useState(EMPTY_PWD)
  const [pwdError, setPwdError]   = useState('')
  const [pwdSaving, setPwdSaving] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const [usersRes, keyRes] = await Promise.all([
        api.get<FormUser[]>('/api/v1/admin/form-users'),
        api.get<{ value: string }>('/api/v1/admin/form-credentials-key'),
      ])
      setUsers(usersRes.data); setCredKey(keyRes.data.value ?? null)
    } catch {
      try { const r = await api.get<FormUser[]>('/api/v1/admin/form-users'); setUsers(r.data) } catch { /* sem acesso */ }
    } finally { setLoading(false) }
  }

  useEffect(() => { load() }, [])

  async function toggleActive(u: FormUser) {
    if (u.is_active && !confirm(`Desativar o acesso ${u.username}? O formulário deixa de aceitar esse login.`)) return
    await api.patch(`/api/v1/admin/form-users/${u.id}`, { is_active: !u.is_active })
    setUsers(prev => prev.map(x => x.id === u.id ? { ...x, is_active: !u.is_active } : x))
  }

  async function handleCreate() {
    setCreateError('')
    if (!createForm.username || !createForm.first_name || !createForm.email || !createForm.password) { setCreateError('Preencha todos os campos obrigatórios.'); return }
    setCreating(true)
    try {
      const r = await api.post<FormUser>('/api/v1/admin/form-users', createForm)
      setUsers(prev => [...prev, r.data].sort((a, b) => a.first_name.localeCompare(b.first_name)))
      setShowCreate(false); setCreateForm(EMPTY_CREATE)
    } catch (e: any) {
      const detail = e?.response?.data?.detail
      const status = e?.response?.status
      setCreateError(Array.isArray(detail) ? detail.map((d: any) => d.msg).join(', ') : detail ?? (status ? `Erro ${status} ao criar usuário.` : 'Sem resposta do servidor.'))
    } finally { setCreating(false) }
  }

  async function handlePwd() {
    setPwdError('')
    if (!pwdForm.password) { setPwdError('Digite a nova senha.'); return }
    if (pwdForm.password !== pwdForm.confirm) { setPwdError('As senhas não coincidem.'); return }
    setPwdSaving(true)
    try {
      await api.patch(`/api/v1/admin/form-users/${pwdUser!.id}`, { password: pwdForm.password })
      setPwdUser(null); setPwdForm(EMPTY_PWD)
    } catch (e: any) { setPwdError(e?.response?.data?.detail ?? 'Erro ao alterar senha.') }
    finally { setPwdSaving(false) }
  }

  // endereço de onde o sistema está aberto (oficial ou staging), não um IP fixo
  const credUrl = (key: string) => `${window.location.origin}/api/v1/forms/credentials?key=${key}`
  const maskedKey = (key: string) => `${'•'.repeat(8)}${key.slice(-4)}`

  function copyCredUrl() {
    if (!credKey) return
    navigator.clipboard.writeText(credUrl(credKey)).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000) })
  }

  const inp = (label: string, value: string, onChange: (v: string) => void, type = 'text', placeholder = '') => (
    <div className="us-field">
      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-3b)' }}>{label}</label>
      <input type={type} value={value} onChange={e => onChange(e.target.value)} placeholder={placeholder} style={inputStyle} />
    </div>
  )

  return (
    <div>
      <div className="us-bar">
        <span className="us-spacer" />
        <button className="us-btn pri" onClick={() => { setShowCreate(true); setCreateError('') }}><UserPlus size={15} /> Novo acesso</button>
      </div>

      {credKey && (
        <div className="us-cred">
          <div className="us-cred-l">
            <label>
              URL de credenciais · FORMS_CREDENTIALS_URL
              <Tip>Usada pelo formulário externo (Gravity Forms) para validar os logins abaixo. Vai no st.secrets como FORMS_CREDENTIALS_URL.</Tip>
            </label>
            <code>{credUrl(showKey ? credKey : maskedKey(credKey))}</code>
          </div>
          <button className="us-btn ghost" onClick={() => setShowKey(s => !s)}>{showKey ? 'Ocultar' : 'Mostrar'}</button>
          <button className="us-btn" onClick={copyCredUrl} style={{ color: copied ? 'var(--success)' : undefined }}>
            {copied ? <><Check size={13} /> Copiado</> : <><Copy size={13} /> Copiar</>}
          </button>
        </div>
      )}

      <div className="us-panel">
        <div className="us-scroll">
          <table className="us-table">
            <thead><tr><th>Login</th><th>Nome</th><th className="us-hide-s">E-mail</th><th>Status</th><th /></tr></thead>
            <tbody>
              {loading ? <tr><td colSpan={5} className="us-empty">Carregando...</td></tr>
                : users.length === 0 ? <tr><td colSpan={5} className="us-empty">Nenhum acesso cadastrado.</td></tr>
                : users.map(u => (
                  <tr key={u.id} className={u.is_active ? '' : 'off'}>
                    <td className="us-mono">{u.username}</td>
                    <td style={{ color: 'var(--text-1)', fontWeight: 500 }}>{u.first_name} {u.last_name}</td>
                    <td className="us-hide-s">{u.email}</td>
                    <td><StatusDot active={u.is_active} /></td>
                    <td>
                      <div className="us-row-acts">
                        <button className="us-btn sm" onClick={() => { setPwdUser(u); setPwdForm(EMPTY_PWD); setPwdError('') }}><KeyRound size={12} /> Senha</button>
                        <button className={`us-btn sm${u.is_active ? ' dz' : ''}`} style={u.is_active ? undefined : { color: 'var(--success)' }} onClick={() => toggleActive(u)}>
                          {u.is_active ? 'Desativar' : 'Ativar'}
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </div>

      {showCreate && (
        <Modal title="Novo acesso ao formulário" onClose={() => setShowCreate(false)}>
          {inp('Username *', createForm.username, v => setCreateForm(p => ({ ...p, username: v })), 'text', 'ex: joao')}
          <div className="us-grid2">
            {inp('Nome *', createForm.first_name, v => setCreateForm(p => ({ ...p, first_name: v })), 'text', 'ex: João')}
            {inp('Sobrenome', createForm.last_name, v => setCreateForm(p => ({ ...p, last_name: v })))}
          </div>
          {inp('E-mail *', createForm.email, v => setCreateForm(p => ({ ...p, email: v })), 'email', 'ex: joao@equipe.com')}
          {inp('Senha *', createForm.password, v => setCreateForm(p => ({ ...p, password: v })), 'password')}
          {createError && <p style={{ color: 'var(--danger)', fontSize: 12.5, margin: 0 }}>{createError}</p>}
          <div className="us-modal-f">
            <button className="us-btn" onClick={() => setShowCreate(false)}>Cancelar</button>
            <button className="us-btn pri" onClick={handleCreate} disabled={creating}>{creating ? 'Criando...' : 'Criar acesso'}</button>
          </div>
        </Modal>
      )}

      {pwdUser && (
        <Modal title={`Alterar senha · ${pwdUser.username}`} onClose={() => setPwdUser(null)}>
          {inp('Nova senha', pwdForm.password, v => setPwdForm(p => ({ ...p, password: v })), 'password')}
          {inp('Confirmar senha', pwdForm.confirm, v => setPwdForm(p => ({ ...p, confirm: v })), 'password')}
          {pwdError && <p style={{ color: 'var(--danger)', fontSize: 12.5, margin: 0 }}>{pwdError}</p>}
          <div className="us-modal-f">
            <button className="us-btn" onClick={() => setPwdUser(null)}>Cancelar</button>
            <button className="us-btn pri" onClick={handlePwd} disabled={pwdSaving}>{pwdSaving ? 'Salvando...' : 'Salvar senha'}</button>
          </div>
        </Modal>
      )}
    </div>
  )
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="us-modal-wrap" onClick={onClose}>
      <div className="us-modal" onClick={e => e.stopPropagation()} onKeyDown={e => { if (e.key === 'Escape') onClose() }}>
        <div className="us-modal-h">
          <span>{title}</span>
          <button onClick={onClose} aria-label="Fechar"><X size={18} /></button>
        </div>
        <div className="us-modal-b">{children}</div>
      </div>
    </div>
  )
}
