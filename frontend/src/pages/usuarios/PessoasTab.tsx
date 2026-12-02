import { useState, useEffect, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { UserPlus, X, Pencil, Search, KeyRound, MoreHorizontal, Copy, Check } from 'lucide-react'
import api from '../../api'
import {
  type UserItem, type UserCreatedResponse, type DeviceItem, type LoginEventItem,
  RESTRICTED_ROLES, CONTRACT_LABEL, ROLE_OPTIONS, TEAM_OPTIONS, contractEnd,
  fmtDay, fmtWhen, displayName, deviceLabel, Avatar, RolePill, StatusDot, Switch,
} from './shared'

const EMPTY_FORM = { email: '', username: '', first_name: '', role: 'usuario', team: '', contract_type: 'clt', birth_date: '', phone: '', cpf: '', hire_date: '' }
const EMPTY_EDIT = { first_name: '', email: '', username: '', password: '', team: '', contract_type: 'clt', birth_date: '', phone: '', cpf: '', hire_date: '', termination_date: '' }
const inputStyle = { padding: '8px 12px', borderRadius: 8, border: '1px solid var(--border-in)', fontSize: 13, color: 'var(--text-2)', background: 'var(--bg-input)', outline: 'none' } as const
const labelStyle = { fontSize: 12, fontWeight: 600, color: 'var(--text-3b)' } as const

type Toast = { msg: string; ok: boolean } | null

export default function PessoasTab({ onOpenHistory, initialOpenId = null, initialPwOnly = false }: {
  onOpenHistory?: (userId: string) => void
  initialOpenId?: string | null
  initialPwOnly?: boolean
}) {
  const [pwOnly, setPwOnly] = useState(initialPwOnly)
  const navigate = useNavigate()
  const [users, setUsers]           = useState<UserItem[]>([])
  const [loading, setLoading]       = useState(true)
  const [showModal, setShowModal]   = useState(false)
  const [newOpen, setNewOpen]       = useState(false)
  const [form, setForm]             = useState(EMPTY_FORM)
  const [saving, setSaving]         = useState(false)
  const [formError, setFormError]   = useState('')
  const [toast, setToast]           = useState<Toast>(null)
  const [editUser, setEditUser]     = useState<UserItem | null>(null)
  const [editForm, setEditForm]     = useState(EMPTY_EDIT)
  const [editHorarioEst, setEditHorarioEst] = useState(false)
  const [editAcessoExt, setEditAcessoExt] = useState(false)
  const [editCampanhaOperador, setEditCampanhaOperador] = useState(false)
  const [editPodeScripts, setEditPodeScripts] = useState(false)
  const [editError, setEditError]   = useState('')
  const [editSaving, setEditSaving] = useState(false)
  const [createdCreds, setCreatedCreds] = useState<{ username: string; password: string; reset?: boolean } | null>(null)
  const [credsCopied, setCredsCopied] = useState(false)
  const [statusFilter, setStatusFilter] = useState<'todos' | 'ativos' | 'inativos'>('todos')
  const [teamFilter, setTeamFilter] = useState('')
  const [search, setSearch] = useState('')
  const [openId, setOpenId] = useState<string | null>(initialOpenId)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [bulkBusy, setBulkBusy] = useState(false)

  useEffect(() => {
    if (!localStorage.getItem('token')) { navigate('/login'); return }
    fetchUsers()
  }, [navigate])

  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(null), 3000)
    return () => clearTimeout(t)
  }, [toast])

  function fetchUsers() {
    setLoading(true)
    api.get<UserItem[]>('/api/v1/admin/users')
      .then(r => setUsers(r.data))
      .catch(err => {
        if (err.response?.status === 401) { localStorage.removeItem('token'); navigate('/login') }
        else if (err.response?.status === 403) navigate('/dashboard')
      })
      .finally(() => setLoading(false))
  }

  // PATCH não devolve last_login_at (só a listagem calcula) -- preserva o que já tínhamos
  const mergeUser = (data: UserItem) => setUsers(u => u.map(x => x.id === data.id ? { ...data, last_login_at: x.last_login_at } : x))

  async function handleCreate() {
    if (!form.email.trim() || !form.username.trim()) { setFormError('Email e username são obrigatórios.'); return }
    setSaving(true); setFormError('')
    try {
      const payload = { ...form, birth_date: form.birth_date || null, hire_date: form.hire_date || null }
      const { data } = await api.post<UserCreatedResponse>('/api/v1/admin/users', payload)
      setUsers(u => [...u, data]); setForm(EMPTY_FORM)
      setNewOpen(false)
      setCreatedCreds({ username: data.username, password: data.temp_password })
      setShowModal(true)
    } catch (err: any) {
      setFormError(err.response?.data?.detail ?? 'Erro ao criar usuário.')
    } finally { setSaving(false) }
  }

  function copyCreds() {
    if (!createdCreds) return
    navigator.clipboard.writeText(`Usuário: ${createdCreds.username}\nSenha temporária: ${createdCreds.password}`)
      .then(() => { setCredsCopied(true); setTimeout(() => setCredsCopied(false), 2000) })
  }

  function closeCredsReveal() {
    const wasReset = createdCreds?.reset
    setCreatedCreds(null); setCredsCopied(false); setShowModal(false)
    setToast({ msg: wasReset ? 'Senha redefinida' : 'Usuário criado com sucesso', ok: true })
  }

  async function resetPassword(user: UserItem) {
    if (!confirm(`Redefinir a senha de ${displayName(user)}? A senha atual deixa de funcionar.`)) return
    try {
      const { data } = await api.post<{ email: string; temp_password: string }>(`/api/v1/admin/users/${user.id}/reset-password`)
      setUsers(u => u.map(x => x.id === user.id ? { ...x, must_change_password: true } : x))
      setCreatedCreds({ username: data.email, password: data.temp_password, reset: true })
      setShowModal(true)
    } catch { setToast({ msg: 'Erro ao redefinir senha', ok: false }) }
  }

  async function toggleActive(user: UserItem) {
    if (user.is_active && !confirm(`Desativar ${displayName(user)}? A pessoa deixa de conseguir entrar no sistema.`)) return
    try {
      const { data } = await api.patch<UserItem>(`/api/v1/admin/users/${user.id}`, { is_active: !user.is_active })
      mergeUser(data)
      setToast({ msg: data.is_active ? 'Usuário ativado' : 'Usuário desativado', ok: true })
    } catch { setToast({ msg: 'Erro ao atualizar usuário', ok: false }) }
  }

  function openEdit(user: UserItem) {
    setEditUser(user)
    setEditForm({
      first_name: user.first_name ?? '', email: user.email, username: user.username, password: '', team: user.team ?? '',
      contract_type: user.contract_type || 'clt',
      birth_date: user.birth_date ?? '', phone: user.phone ?? '', cpf: user.cpf ?? '',
      hire_date: user.hire_date ?? '', termination_date: user.termination_date ?? '',
    })
    setEditHorarioEst(!!user.horario_estendido)
    setEditAcessoExt(!!user.acesso_externo_liberado)
    setEditCampanhaOperador(!!user.is_campanha_operador)
    setEditPodeScripts(!!user.pode_editar_scripts)
    setEditError('')
  }

  async function handleEdit() {
    if (!editUser) return
    setEditSaving(true); setEditError('')
    try {
      const payload: Record<string, string | boolean | null> = {}
      if (editHorarioEst !== !!editUser.horario_estendido) payload.horario_estendido = editHorarioEst
      if (editAcessoExt !== !!editUser.acesso_externo_liberado) payload.acesso_externo_liberado = editAcessoExt
      if (editCampanhaOperador !== !!editUser.is_campanha_operador) payload.is_campanha_operador = editCampanhaOperador
      if (editPodeScripts !== !!editUser.pode_editar_scripts) payload.pode_editar_scripts = editPodeScripts
      if (editForm.first_name !== (editUser.first_name ?? '')) payload.first_name = editForm.first_name
      if (editForm.email !== editUser.email) payload.email = editForm.email
      if (editForm.username !== editUser.username) payload.username = editForm.username
      if (editForm.password.trim()) payload.password = editForm.password
      if (editForm.team !== (editUser.team ?? '')) payload.team = editForm.team
      if (editForm.contract_type !== (editUser.contract_type || 'clt')) payload.contract_type = editForm.contract_type
      if (editForm.birth_date !== (editUser.birth_date ?? '')) payload.birth_date = editForm.birth_date || null
      if (editForm.phone !== (editUser.phone ?? '')) payload.phone = editForm.phone
      if (editForm.cpf !== (editUser.cpf ?? '')) payload.cpf = editForm.cpf
      if (editForm.hire_date !== (editUser.hire_date ?? '')) payload.hire_date = editForm.hire_date || null
      if (editForm.termination_date !== (editUser.termination_date ?? '')) payload.termination_date = editForm.termination_date || null
      if (Object.keys(payload).length === 0) { setEditUser(null); return }
      const { data } = await api.patch<UserItem>(`/api/v1/admin/users/${editUser.id}`, payload)
      // o operador de Campanhas é único -- se marcou aqui, os outros perderam a flag
      if (payload.is_campanha_operador === true) setUsers(u => u.map(x => x.id === data.id ? x : { ...x, is_campanha_operador: false }))
      mergeUser(data); setEditUser(null)
      setToast({ msg: 'Usuário atualizado', ok: true })
    } catch (err: any) {
      setEditError(err.response?.data?.detail ?? 'Erro ao atualizar.')
    } finally { setEditSaving(false) }
  }

  async function changeRole(user: UserItem, role: string) {
    if (role === user.role) return
    try {
      const { data } = await api.patch<UserItem>(`/api/v1/admin/users/${user.id}`, { role })
      mergeUser(data)
      setToast({ msg: `Perfil alterado para ${data.role}`, ok: true })
    } catch { setToast({ msg: 'Erro ao alterar perfil', ok: false }) }
  }

  async function bulkPatch(body: Record<string, string | boolean>, verb: string) {
    const ids = Array.from(picked)
    if (!ids.length) return
    if (!confirm(`${verb} ${ids.length} pessoa${ids.length > 1 ? 's' : ''}?`)) return
    setBulkBusy(true)
    let ok = 0
    for (const id of ids) {
      try { const { data } = await api.patch<UserItem>(`/api/v1/admin/users/${id}`, body); mergeUser(data); ok++ } catch { /* segue */ }
    }
    setBulkBusy(false); setPicked(new Set())
    setToast(ok === ids.length ? { msg: `${ok} atualizada${ok > 1 ? 's' : ''}`, ok: true } : { msg: `${ok} de ${ids.length} atualizadas`, ok: false })
  }

  const ativosCount = users.filter(u => u.is_active).length
  const counts = { todos: users.length, ativos: ativosCount, inativos: users.length - ativosCount }
  const teams = Array.from(new Set([...TEAM_OPTIONS, ...users.map(u => u.team).filter((t): t is string => !!t)]))
  const q = search.trim().toLowerCase()
  const filtered = users
    .filter(u => statusFilter === 'ativos' ? u.is_active : statusFilter === 'inativos' ? !u.is_active : true)
    .filter(u => !teamFilter || u.team === teamFilter)
    .filter(u => !pwOnly || (u.is_active && u.must_change_password))
    .filter(u => !q || (u.first_name ?? '').toLowerCase().includes(q) || u.username.toLowerCase().includes(q) || u.email.toLowerCase().includes(q))
    .sort((a, b) => Number(b.is_active) - Number(a.is_active) || displayName(a).localeCompare(displayName(b), 'pt-BR'))
  const opened = users.find(u => u.id === openId) ?? null

  return (
    <>
      {toast && <div className="us-toast" style={{ background: toast.ok ? '#10B981' : '#EF4444' }}>{toast.msg}</div>}

      <div className="us-bar">
        {picked.size > 0 ? (
          <div className="us-bulk">
            <b>{picked.size} selecionada{picked.size > 1 ? 's' : ''}</b>
            <span className="us-spacer" />
            <select className="us-sel" style={{ height: 30 }} value="" disabled={bulkBusy} aria-label="Trocar equipe"
              onChange={e => { const v = e.target.value; if (v) bulkPatch({ team: v === '__none' ? '' : v }, `Mover para ${v === '__none' ? 'sem equipe' : v}`) }}>
              <option value="">Trocar equipe…</option>
              {teams.map(t => <option key={t} value={t}>{t}</option>)}
              <option value="__none">Sem equipe</option>
            </select>
            <button className="us-btn sm dz" disabled={bulkBusy} onClick={() => bulkPatch({ is_active: false }, 'Desativar')}>Desativar</button>
            <button className="us-btn sm" disabled={bulkBusy} style={{ color: 'var(--success)' }} onClick={() => bulkPatch({ is_active: true }, 'Reativar')}>Reativar</button>
            <button className="us-btn sm ghost" disabled={bulkBusy} onClick={() => setPicked(new Set())}>Limpar</button>
          </div>
        ) : (<>
        <label className="us-search">
          <Search size={14} style={{ color: 'var(--text-subtle)', flexShrink: 0 }} />
          <input value={search} onChange={e => setSearch(e.target.value)} placeholder="Buscar por nome ou e-mail" />
        </label>
        <div className="us-seg">
          {([['todos', 'Todos'], ['ativos', 'Ativos'], ['inativos', 'Inativos']] as const).map(([val, label]) => (
            <button key={val} className={statusFilter === val ? 'on' : ''} onClick={() => setStatusFilter(val)}>
              {label}<span className="n">{counts[val]}</span>
            </button>
          ))}
        </div>
        <select className="us-sel" value={teamFilter} onChange={e => setTeamFilter(e.target.value)} aria-label="Equipe">
          <option value="">Todas as equipes</option>
          {teams.map(t => <option key={t} value={t}>{t}</option>)}
        </select>
        {pwOnly && <button className="us-chip on" onClick={() => setPwOnly(false)} aria-label="Tirar filtro de senha pendente">Senha pendente ✕</button>}
        <span className="us-spacer" />
        <button className="us-btn pri" onClick={() => { setOpenId(null); setNewOpen(true); setFormError('') }}>
          <UserPlus size={15} /> Novo usuário
        </button>
        </>)}
      </div>

      {loading ? (
        <p className="us-empty">Carregando...</p>
      ) : (
        <div className="us-panel">
          <div className="us-scroll">
            <table className="us-table">
              <thead>
                <tr>
                  <th className="cb"><input type="checkbox" aria-label="Selecionar todos"
                    checked={filtered.length > 0 && filtered.every(u => picked.has(u.id))}
                    onChange={e => { const on = e.target.checked; setPicked(p => { const n = new Set(p); filtered.forEach(u => on ? n.add(u.id) : n.delete(u.id)); return n }) }} /></th>
                  <th>Pessoa</th><th>Perfil</th><th className="us-hide-s">Equipe</th><th className="us-hide-s">Vínculo</th><th>Último acesso</th><th>Status</th></tr>
              </thead>
              <tbody>
                {filtered.length === 0 ? (
                  <tr><td colSpan={7} className="us-empty">{users.length === 0 ? 'Nenhum usuário cadastrado.' : 'Ninguém encontrado.'}</td></tr>
                ) : filtered.map(u => (
                  <tr key={u.id} className={`click${u.is_active ? '' : ' off'}${openId === u.id ? ' on' : ''}`} onClick={() => setOpenId(u.id)}>
                    <td className="cb" onClick={e => e.stopPropagation()}>
                      <input type="checkbox" aria-label={`Selecionar ${displayName(u)}`} checked={picked.has(u.id)}
                        onChange={e => { const on = e.target.checked; setPicked(p => { const n = new Set(p); on ? n.add(u.id) : n.delete(u.id); return n }) }} />
                    </td>
                    <td>
                      <div className="us-who">
                        <Avatar u={u} />
                        <div><b>{displayName(u)}</b><span>{u.email}</span></div>
                      </div>
                    </td>
                    <td><RolePill role={u.role} /></td>
                    <td className="us-hide-s">{u.team || '—'}</td>
                    <td className="us-hide-s">{CONTRACT_LABEL[u.contract_type] || 'CLT'}</td>
                    <td className="num">{u.must_change_password ? <span className="us-warnflag">Senha pendente</span> : (fmtWhen(u.last_login_at) || '—')}</td>
                    <td><StatusDot active={u.is_active} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {opened && (
        <UserDrawer
          user={opened}
          onClose={() => setOpenId(null)}
          onEdit={() => openEdit(opened)}
          onResetPassword={() => resetPassword(opened)}
          onToggleActive={() => toggleActive(opened)}
          onChangeRole={role => changeRole(opened, role)}
          onOpenHistory={onOpenHistory}
          onToast={setToast}
        />
      )}

      {editUser && (
        <div className="us-modal-wrap" onClick={() => setEditUser(null)}>
          <div className="us-modal" onClick={e => e.stopPropagation()}>
            <div className="us-modal-h">
              <span>Editar usuário</span>
              <button onClick={() => setEditUser(null)} aria-label="Fechar"><X size={18} /></button>
            </div>
            <div className="us-modal-b">
              {[
                { label: 'Nome', field: 'first_name', type: 'text', placeholder: 'Nome do usuário' },
                { label: 'Email', field: 'email', type: 'email', placeholder: 'email@empresa.com' },
                { label: 'Username', field: 'username', type: 'text', placeholder: 'username' },
                { label: 'Nova senha (deixe em branco para manter) — força troca no próximo login', field: 'password', type: 'password', placeholder: '••••••••' },
              ].map(({ label, field, type, placeholder }) => (
                <div key={field} className="us-field">
                  <label style={labelStyle}>{label}</label>
                  <input type={type} placeholder={placeholder} value={editForm[field as keyof typeof editForm]}
                    onChange={e => setEditForm(f => ({ ...f, [field]: e.target.value }))} style={inputStyle} />
                </div>
              ))}
              <div className="us-field">
                <label style={labelStyle}>Equipe (usado pelo perfil supervisor)</label>
                <select value={editForm.team} onChange={e => setEditForm(f => ({ ...f, team: e.target.value }))} style={inputStyle}>
                  <option value="">Nenhuma</option>
                  {TEAM_OPTIONS.map(t => <option key={t} value={t}>{t}</option>)}
                </select>
              </div>
              <div className="us-field">
                <label style={labelStyle}>Vínculo</label>
                <select value={editForm.contract_type} onChange={e => setEditForm(f => ({ ...f, contract_type: e.target.value }))} style={inputStyle}>
                  <option value="clt">CLT — janela 9h–18h</option>
                  <option value="estagiario">Estagiário — janela 9h–16h</option>
                </select>
              </div>

              {RESTRICTED_ROLES.includes(editUser.role) && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                  <label className="us-check">
                    <input type="checkbox" checked={editHorarioEst} onChange={e => setEditHorarioEst(e.target.checked)} />
                    <span><b>Horário estendido</b> — libera o acesso fora da janela do vínculo (para quem faz hora extra).</span>
                  </label>
                  <label className="us-check">
                    <input type="checkbox" checked={editAcessoExt} onChange={e => setEditAcessoExt(e.target.checked)} />
                    <span><b>Acesso externo liberado</b> — dispensa a aprovação de dispositivo (acessa de qualquer aparelho).</span>
                  </label>
                </div>
              )}

              <label className="us-check">
                <input type="checkbox" checked={editCampanhaOperador} onChange={e => setEditCampanhaOperador(e.target.checked)} />
                <span><b>Operador de Campanhas</b> — é quem faz o disparo em massa e vê a fila de WhatsApp/E-mail/SMS. Só uma conta por vez; marcar aqui desmarca de quem tinha antes.</span>
              </label>

              {editUser.role === 'usuario' && (
                <label className="us-check">
                  <input type="checkbox" checked={editPodeScripts} onChange={e => setEditPodeScripts(e.target.checked)} />
                  <span><b>Pode editar Scripts</b> — o perfil usuário só visualiza a aba Scripts; marcado, pode criar, editar e arquivar (os demais perfis já podem).</span>
                </label>
              )}

              <div className="us-modal-sec">
                <span className="us-modal-sec-t">Dados pessoais</span>
                <div className="us-grid2">
                  {[
                    { label: 'Telefone', field: 'phone', placeholder: '(00) 00000-0000' },
                    { label: 'CPF', field: 'cpf', placeholder: '000.000.000-00' },
                  ].map(({ label, field, placeholder }) => (
                    <div key={field} className="us-field">
                      <label style={labelStyle}>{label}</label>
                      <input type="text" placeholder={placeholder} value={editForm[field as keyof typeof editForm]}
                        onChange={e => setEditForm(f => ({ ...f, [field]: e.target.value }))} style={inputStyle} />
                    </div>
                  ))}
                </div>
                <div className="us-grid2">
                  {[
                    { label: 'Data de nascimento', field: 'birth_date' },
                    { label: 'Data de início', field: 'hire_date' },
                  ].map(({ label, field }) => (
                    <div key={field} className="us-field">
                      <label style={labelStyle}>{label}</label>
                      <input type="date" value={editForm[field as keyof typeof editForm]}
                        onChange={e => setEditForm(f => ({ ...f, [field]: e.target.value }))} style={inputStyle} />
                    </div>
                  ))}
                </div>
                <div className="us-field">
                  <label style={labelStyle}>Data de desligamento</label>
                  <input type="date" value={editForm.termination_date}
                    onChange={e => setEditForm(f => ({ ...f, termination_date: e.target.value }))} style={inputStyle} />
                  <span style={{ fontSize: 11, color: 'var(--text-subtle)' }}>Preencher desativa o acesso do usuário automaticamente.</span>
                </div>
              </div>

              {editError && <p style={{ fontSize: 13, color: '#EF4444', margin: 0 }}>{editError}</p>}
              <div className="us-modal-f">
                <button className="us-btn" onClick={() => setEditUser(null)}>Cancelar</button>
                <button className="us-btn pri" onClick={handleEdit} disabled={editSaving}>{editSaving ? 'Salvando...' : 'Salvar'}</button>
              </div>
            </div>
          </div>
        </div>
      )}

      {newOpen && (
        <div className="us-drawer-wrap" onClick={() => setNewOpen(false)}>
          <aside className="us-drawer" aria-label="Novo usuário" onClick={e => e.stopPropagation()}
            onKeyDown={e => { if (e.key === 'Escape') setNewOpen(false) }}>
            <div className="us-drawer-top">
              <span>Cadastro</span>
              <button className="us-btn ghost" onClick={() => setNewOpen(false)} aria-label="Fechar"><X size={16} /></button>
            </div>
            <div className="us-drawer-body">
              <div className="us-fh" style={{ paddingBottom: 4 }}><div className="us-fh-nm">Novo usuário</div></div>
              <div className="us-form">
                <NField label="Nome" full value={form.first_name} onChange={v => setForm(f => ({ ...f, first_name: v }))} placeholder="Nome da pessoa" autoFocus />
                <NField label="E-mail *" type="email" value={form.email} onChange={v => setForm(f => ({ ...f, email: v }))} placeholder="nome@o2solution.com.br" />
                <NField label="Username *" value={form.username} onChange={v => setForm(f => ({ ...f, username: v }))} placeholder="username" />
                <h5>Vínculo e acesso</h5>
                <div className="us-field">
                  <label style={labelStyle} htmlFor="nu-role">Perfil</label>
                  <select id="nu-role" value={form.role} onChange={e => setForm(f => ({ ...f, role: e.target.value }))} style={inputStyle}>
                    {ROLE_OPTIONS.map(r => <option key={r} value={r}>{r}</option>)}
                  </select>
                </div>
                <div className="us-field">
                  <label style={labelStyle} htmlFor="nu-team">Equipe</label>
                  <select id="nu-team" value={form.team} onChange={e => setForm(f => ({ ...f, team: e.target.value }))} style={inputStyle}>
                    <option value="">Nenhuma</option>
                    {TEAM_OPTIONS.map(t => <option key={t} value={t}>{t}</option>)}
                  </select>
                </div>
                <div className="us-field">
                  <label style={labelStyle} htmlFor="nu-ct">Vínculo</label>
                  <select id="nu-ct" value={form.contract_type} onChange={e => setForm(f => ({ ...f, contract_type: e.target.value }))} style={inputStyle}>
                    <option value="clt">CLT — janela 9h–18h</option>
                    <option value="estagiario">Estagiário — janela 9h–16h</option>
                  </select>
                </div>
                <NField label="Data de início" type="date" value={form.hire_date} onChange={v => setForm(f => ({ ...f, hire_date: v }))} />
                <h5>Dados pessoais</h5>
                <NField label="Telefone" value={form.phone} onChange={v => setForm(f => ({ ...f, phone: v }))} placeholder="(00) 00000-0000" />
                <NField label="CPF" value={form.cpf} onChange={v => setForm(f => ({ ...f, cpf: v }))} placeholder="000.000.000-00" />
                <NField label="Data de nascimento" type="date" value={form.birth_date} onChange={v => setForm(f => ({ ...f, birth_date: v }))} />
              </div>
              {formError && <p style={{ fontSize: 13, color: '#EF4444', margin: '14px 0 0' }}>{formError}</p>}
            </div>
            <div className="us-drawer-foot">
              <button className="us-btn" onClick={() => setNewOpen(false)}>Cancelar</button>
              <button className="us-btn pri" onClick={handleCreate} disabled={saving}>{saving ? 'Criando...' : 'Criar e gerar senha'}</button>
            </div>
          </aside>
        </div>
      )}

      {showModal && createdCreds && (
        <div className="us-modal-wrap">
          <div className="us-modal" onClick={e => e.stopPropagation()}>
            {(
              <>
                <div className="us-modal-h"><span>{createdCreds.reset ? 'Senha redefinida' : 'Usuário criado'}</span></div>
                <div className="us-modal-b" style={{ gap: 12 }}>
                  <p style={{ fontSize: 12.5, color: 'var(--text-subtle)', margin: 0 }}>
                    Copie a senha temporária agora — ela não fica visível depois de fechar esta janela. A pessoa vai precisar trocá-la no primeiro login.
                  </p>
                  <div style={{ background: 'var(--bg-subtle)', borderRadius: 8, padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <div><span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-muted)' }}>Usuário: </span><code style={{ fontSize: 13, color: 'var(--text-2)' }}>{createdCreds.username}</code></div>
                    <div><span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-muted)' }}>Senha: </span><code style={{ fontSize: 13, color: 'var(--text-2)' }}>{createdCreds.password}</code></div>
                  </div>
                  <div className="us-modal-f">
                    <button className="us-btn" onClick={copyCreds} style={{ color: credsCopied ? '#10B981' : undefined }}>
                      {credsCopied ? <><Check size={13} /> Copiado</> : <><Copy size={13} /> Copiar</>}
                    </button>
                    <button className="us-btn pri" onClick={closeCredsReveal}>Concluir</button>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </>
  )
}

// ── Painel lateral da pessoa ─────────────────────────────────────────────────
function UserDrawer({ user, onClose, onEdit, onResetPassword, onToggleActive, onChangeRole, onOpenHistory, onToast }: {
  user: UserItem
  onClose: () => void
  onEdit: () => void
  onResetPassword: () => void
  onToggleActive: () => void
  onChangeRole: (role: string) => void
  onOpenHistory?: (userId: string) => void
  onToast: (t: Toast) => void
}) {
  const [menu, setMenu] = useState(false)
  const [devices, setDevices] = useState<DeviceItem[] | null>(null)
  const [events, setEvents] = useState<LoginEventItem[] | null>(null)

  const loadDevices = useCallback(() => {
    api.get<DeviceItem[]>('/api/v1/admin/trusted-devices')
      .then(r => setDevices(r.data.filter(d => d.user_id === user.id)))
      .catch(() => setDevices([]))
  }, [user.id])

  useEffect(() => {
    setMenu(false); setDevices(null); setEvents(null)
    loadDevices()
    api.get<LoginEventItem[]>(`/api/v1/admin/login-events?user_id=${user.id}&limit=5`)
      .then(r => setEvents(r.data)).catch(() => setEvents([]))
  }, [user.id, loadDevices])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      // modal de edição/senha aberto por cima? deixa ele tratar
      if (document.querySelector('.us-modal-wrap')) return
      if (menu) setMenu(false); else onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [menu, onClose])

  async function approve(id: string) {
    try { await api.post(`/api/v1/admin/trusted-devices/${id}/approve`); onToast({ msg: 'Aparelho aprovado', ok: true }) }
    catch { onToast({ msg: 'Erro ao aprovar aparelho', ok: false }) }
    loadDevices()
  }
  async function revoke(d: DeviceItem) {
    if (!confirm(`${d.approved ? 'Revogar' : 'Recusar'} o aparelho ${d.label || ''}?`)) return
    try { await api.delete(`/api/v1/admin/trusted-devices/${d.id}`); onToast({ msg: d.approved ? 'Aparelho revogado' : 'Aparelho recusado', ok: true }) }
    catch { onToast({ msg: 'Erro ao remover aparelho', ok: false }) }
    loadDevices()
  }

  const restricted = RESTRICTED_ROLES.includes(user.role)
  const end = contractEnd(user.contract_type)
  const neverLogged = !user.last_login_at

  return (
    <div className="us-drawer-wrap" onClick={onClose}>
      <aside className="us-drawer" aria-label={`Ficha de ${displayName(user)}`} onClick={e => { e.stopPropagation(); if (menu) setMenu(false) }}>
        <div className="us-drawer-top">
          <span>Pessoa</span>
          <button className="us-btn ghost" onClick={onClose} aria-label="Fechar" title="Fechar (Esc)"><X size={16} /></button>
        </div>
        <div className="us-drawer-body">
          <div className="us-fh">
            <Avatar u={user} size={52} />
            <div className="us-fh-id">
              <div className="us-fh-nm">{displayName(user)}</div>
              <div className="us-fh-tags">
                <RolePill role={user.role} />
                <StatusDot active={user.is_active} />
                <span style={{ color: 'var(--text-muted)' }}>{user.team || 'Sem equipe'}</span>
              </div>
            </div>
            <div className="us-acts">
              <button className="us-btn" style={{ color: 'var(--accent)' }} onClick={onEdit}><Pencil size={13} /> Editar dados</button>
              <button className="us-btn" onClick={onResetPassword}><KeyRound size={13} /> Redefinir senha</button>
              <button className="us-btn ghost" onClick={e => { e.stopPropagation(); setMenu(m => !m) }} aria-label="Mais ações" aria-expanded={menu}><MoreHorizontal size={16} /></button>
              {menu && (
                <div className="us-menu" role="menu">
                  <button role="menuitem" onClick={() => { navigator.clipboard.writeText(user.email).then(() => onToast({ msg: 'E-mail copiado', ok: true })).catch(() => {}); setMenu(false) }}>Copiar e-mail</button>
                  <button role="menuitem" className={user.is_active ? 'dz' : 'okc'} onClick={() => { setMenu(false); onToggleActive() }}>
                    {user.is_active ? 'Desativar usuário' : 'Reativar usuário'}
                  </button>
                </div>
              )}
            </div>
          </div>

          {!user.is_active && (
            <div className="us-banner in">
              {user.termination_date ? `Desligado em ${fmtDay(user.termination_date)}.` : 'Inativo.'} Não consegue entrar no sistema.
              <button className="us-btn" style={{ color: 'var(--success)' }} onClick={onToggleActive}>Reativar</button>
            </div>
          )}
          {user.must_change_password && (
            <div className="us-banner pw">
              {neverLogged ? 'Nunca entrou: senha' : 'Senha'} temporária ainda não trocada.
              <button className="us-btn" onClick={onResetPassword}>Gerar nova senha</button>
            </div>
          )}

          <div className="us-sec">
            <h4>Dados pessoais</h4>
            <div className="us-kv">
              <KV label="E-mail" value={user.email} />
              <KV label="Telefone" value={user.phone} />
              <KV label="CPF" value={user.cpf} />
              <KV label="Nascimento" value={user.birth_date ? `${fmtDay(user.birth_date)}${user.idade ? ` · ${user.idade} anos` : ''}` : null} />
            </div>
          </div>

          <div className="us-sec">
            <h4>Vínculo</h4>
            <div className="us-kv">
              <KV label="Vínculo" value={CONTRACT_LABEL[user.contract_type] || 'CLT'} />
              <KV label="Equipe" value={user.team} />
              <KV label="Data de início" value={user.hire_date ? fmtDay(user.hire_date) : null} />
              {user.termination_date
                ? <KV label="Desligamento" value={fmtDay(user.termination_date)} />
                : <KV label="Username" value={user.username} />}
            </div>
          </div>

          <div className="us-sec">
            <h4>Acesso</h4>
            <div className="us-roleline">
              <label htmlFor={`role-${user.id}`}>Perfil</label>
              <select id={`role-${user.id}`} className="us-sel" value={user.role} onChange={e => onChangeRole(e.target.value)}>
                {ROLE_OPTIONS.map(r => <option key={r} value={r}>{r}</option>)}
              </select>
              <span className="us-muted-s">{restricted ? 'Sujeito às regras de acesso' : 'Sem restrição de horário'}</span>
            </div>
            {restricted && (
              <>
                <div className="us-win">
                  <div className="us-win-track">
                    <div className="us-win-fill" style={{ left: `${9 / 24 * 100}%`, width: `${(end - 9) / 24 * 100}%` }} />
                    {user.horario_estendido && <div className="us-win-ext" style={{ left: `${end / 24 * 100}%`, width: `${(24 - end) / 24 * 100}%` }} />}
                  </div>
                  <div className="us-win-ticks"><span>0h</span><span>6h</span><span>9h</span><span>12h</span><span>{end}h</span><span>24h</span></div>
                  <p>Seg a sex, 9h às {end}h{user.horario_estendido ? ' + horário estendido' : ''}</p>
                </div>
                <div className="us-flags">
                  <div className="us-flag"><span>Horário estendido</span><Switch on={!!user.horario_estendido} /></div>
                  <div className="us-flag"><span>Acesso externo liberado</span><Switch on={!!user.acesso_externo_liberado} /></div>
                </div>
              </>
            )}
          </div>

          <div className="us-sec">
            <h4>Aparelhos {devices?.some(d => !d.approved) && <span className="us-badge">pendente</span>}</h4>
            {devices === null ? <p className="us-empty-s">Carregando...</p>
              : devices.length === 0 ? <p className="us-empty-s">Nenhum aparelho registrado.</p>
              : (
                <ul className="us-log">
                  {devices.map(d => (
                    <li key={d.id}>
                      <span className="d">{d.label || 'aparelho'}</span>
                      <span className="w">{d.approved ? 'Aprovado' : 'Aguardando'}{d.last_seen_at ? ` · ${fmtWhen(d.last_seen_at)}` : ''}</span>
                      <span className="us-row-acts">
                        {!d.approved && <button className="us-btn sm okb" onClick={() => approve(d.id)}>Aprovar</button>}
                        <button className="us-btn sm dz" onClick={() => revoke(d)}>{d.approved ? 'Revogar' : 'Recusar'}</button>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
          </div>

          <div className="us-sec">
            <h4>Atividade recente</h4>
            {events === null ? <p className="us-empty-s">Carregando...</p>
              : events.length === 0 ? <p className="us-empty-s">Nenhum login registrado.</p>
              : (
                <ul className="us-log">
                  {events.map(ev => (
                    <li key={ev.id}>
                      <span className="d">{fmtWhen(ev.created_at)}</span>
                      <span className={`w${ev.success ? '' : ' bad'}`}>{ev.success ? '' : 'Não entrou · '}{deviceLabel(ev.user_agent)}</span>
                      <span className="ip">{ev.ip || '—'}</span>
                    </li>
                  ))}
                </ul>
              )}
            {onOpenHistory && (
              <button className="us-link" onClick={() => onOpenHistory(user.id)}>Ver histórico completo →</button>
            )}
          </div>
        </div>
      </aside>
    </div>
  )
}

function NField({ label, value, onChange, type = 'text', placeholder, full, autoFocus }: {
  label: string; value: string; onChange: (v: string) => void; type?: string; placeholder?: string; full?: boolean; autoFocus?: boolean
}) {
  return (
    <div className={`us-field${full ? ' full' : ''}`}>
      <label style={labelStyle}>{label}</label>
      <input type={type} value={value} placeholder={placeholder} autoFocus={autoFocus} onChange={e => onChange(e.target.value)} style={inputStyle} />
    </div>
  )
}

function KV({ label, value }: { label: string; value: string | null | undefined }) {
  return <div><label>{label}</label><div>{value || '—'}</div></div>
}
