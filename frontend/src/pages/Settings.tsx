import { useState, useEffect, useCallback } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  UserPlus,
  KeyRound, ToggleLeft, ToggleRight, Copy, Check, ChevronDown, ChevronRight,
} from 'lucide-react'
import api from '../api'
import { parseUTC } from '../utils/date'
import { useTheme } from '../ThemeContext'
import OperadorasEmissaoTab from '../components/OperadorasEmissaoTab'
import MotivosPerdaTab from '../components/MotivosPerdaTab'
import ApiDocsTab from '../components/ApiDocsTab'
import { DocShell, Section, Table, C, type DocToc } from '../components/ApiDocShell'
import './usuarios/usuarios.css'
import PessoasTab from './usuarios/PessoasTab'

// ── Configurações tab ────────────────────────────────────────────────────────
interface SyncHealth {
  last_sync_at: string | null; last_sync_ok: boolean
  last_sync_counts: string; last_sync_error: string; tokens_configured: boolean; paused?: boolean
}
function formatAgo(iso: string | null): string {
  if (!iso) return '—'
  const diff = Math.floor((Date.now() - parseUTC(iso)) / 1000)
  if (diff < 60) return `${diff}s atrás`
  if (diff < 3600) return `${Math.floor(diff / 60)}min atrás`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h atrás`
  return `${Math.floor(diff / 86400)}d atrás`
}

function HealthCell({ dot, label, value, sub }: { dot: string; label: string; value: string; sub: string }) {
  return (
    <div style={{ background: 'var(--bg-card)', padding: '13px 15px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
        <span style={{ width: 8, height: 8, borderRadius: 999, background: dot, flexShrink: 0 }} />
        <span style={{ fontSize: 10.5, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-muted)' }}>{label}</span>
      </div>
      <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--text-1)', marginTop: 6 }}>{value}</div>
      <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 2 }}>{sub}</div>
    </div>
  )
}

const CHAVES_TOC: DocToc = [
  { group: 'Começo', items: [{ id: 'visao-geral', label: 'Visão geral' }] },
  { group: 'Chaves', items: [{ id: 'conta', label: 'Chave da conta' }, { id: 'equipes', label: 'Chaves das equipes' }] },
  { group: 'Uso', items: [{ id: 'como-usar', label: 'Como usar' }, { id: 'rotacao', label: 'Rotação e segurança' }] },
]
const SYNC_TOC: DocToc = [
  { group: 'Followize', items: [{ id: 'sync-auto', label: 'Sync automático' }, { id: 'reprocessar', label: 'Reprocessamento' }, { id: 'tokens', label: 'Tokens' }] },
  { group: 'Financeiro', items: [{ id: 'financeiro', label: 'Planilha do Financeiro' }] },
]

function KeyRow({ label, hint, value, revealed, onReveal, copied, onCopy, rotating, onRotate }: {
  label: string; hint: string; value: string; revealed: boolean; onReveal: () => void
  copied: boolean; onCopy: () => void; rotating: boolean; onRotate: () => void
}) {
  return (
    <div className="apidoc-keyrow">
      <div className="apidoc-keyrow-label"><strong>{label}</strong><code className="apidoc-ic">{hint}</code></div>
      <div className="apidoc-keyrow-value">
        <code>{value}</code>
        <button className="apidoc-btn" onClick={onReveal}>{revealed ? 'Ocultar' : 'Mostrar'}</button>
        <button className="apidoc-btn" onClick={onCopy} style={copied ? { color: 'var(--success)' } : undefined}>
          {copied ? <><Check size={13} /> Copiado</> : <><Copy size={13} /> Copiar</>}
        </button>
        <button className="apidoc-btn" onClick={onRotate} disabled={rotating} title="Gera uma nova chave e invalida a atual imediatamente">
          <KeyRound size={13} /> {rotating ? 'Gerando…' : 'Rotacionar'}
        </button>
      </div>
    </div>
  )
}

function ConfiguracoesTab() {
  const navigate = useNavigate()
  const [accessToken, setAccessToken]   = useState('')
  const [refreshToken, setRefreshToken] = useState('')
  const [status, setStatus]             = useState<'idle' | 'loading' | 'success' | 'error'>('idle')
  const [errorMsg, setErrorMsg]         = useState('')
  const [syncStatus, setSyncStatus]     = useState<'idle' | 'loading' | 'success' | 'error'>('idle')
  const [syncMsg, setSyncMsg]           = useState('')
  const [syncDays, setSyncDays]         = useState(90)
  const [receitaSyncStatus, setReceitaSyncStatus] = useState<'idle' | 'loading' | 'success' | 'error'>('idle')
  const [receitaSyncMsg, setReceitaSyncMsg] = useState('')
  const [receitaSyncResult, setReceitaSyncResult] = useState<{ matched: number; unmatched: string[]; ambiguous: string[] } | null>(null)
  const [health, setHealth]             = useState<SyncHealth | null>(null)
  const [healthLoading, setHealthLoading] = useState(true)
  const [publicApiKey, setPublicApiKey] = useState<string | null>(null)
  const [publicKeyLoading, setPublicKeyLoading] = useState(true)
  const [publicKeyCopied, setPublicKeyCopied] = useState(false)
  const [rotatingKey, setRotatingKey] = useState(false)
  const [teamKeys, setTeamKeys] = useState<Record<string, { name: string; value: string }>>({})
  const [teamKeysLoading, setTeamKeysLoading] = useState(true)
  const [teamKeyCopiedSlug, setTeamKeyCopiedSlug] = useState<string | null>(null)
  const [rotatingTeamSlug, setRotatingTeamSlug] = useState<string | null>(null)
  const [apiTab, setApiTab] = useState<'chaves' | 'docs' | 'sync'>('chaves')
  // chaves ficam mascaradas na tela (Mostrar/Ocultar); Copiar sempre leva o valor real
  const [revealedKeys, setRevealedKeys] = useState<Set<string>>(new Set())
  const toggleReveal = (id: string) => setRevealedKeys(prev => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const maskKey = (v: string) => '•'.repeat(16) + v.slice(-4)

  const fetchHealth = useCallback(async () => {
    try { const res = await api.get('/api/v1/admin/sync-status'); setHealth(res.data as SyncHealth) }
    catch {}
    finally { setHealthLoading(false) }
  }, [])

  const [pauseBusy, setPauseBusy] = useState(false)
  const togglePause = async () => {
    if (!health) return
    const next = !health.paused
    if (next && !window.confirm('Pausar o sync com o Followize? Nenhum lead novo do Followize entrará no o2 Sig até você retomar.')) return
    setPauseBusy(true)
    try { await api.post('/api/v1/admin/sync-pause', { paused: next }); await fetchHealth() }
    catch { window.alert('Não foi possível alterar a pausa do sync.') }
    finally { setPauseBusy(false) }
  }

  useEffect(() => {
    fetchHealth()
    const interval = setInterval(fetchHealth, 30_000)
    return () => clearInterval(interval)
  }, [fetchHealth])

  useEffect(() => {
    api.get<{ value: string }>('/api/v1/admin/public-leads-api-key')
      .then(r => setPublicApiKey(r.data.value || null))
      .catch(() => setPublicApiKey(null))
      .finally(() => setPublicKeyLoading(false))
  }, [])

  useEffect(() => {
    api.get<Record<string, { name: string; value: string }>>('/api/v1/admin/public-leads-team-keys')
      .then(r => setTeamKeys(r.data || {}))
      .catch(() => setTeamKeys({}))
      .finally(() => setTeamKeysLoading(false))
  }, [])

  function copyPublicKey() {
    if (!publicApiKey) return
    navigator.clipboard.writeText(publicApiKey).then(() => { setPublicKeyCopied(true); setTimeout(() => setPublicKeyCopied(false), 2000) })
  }

  async function rotatePublicKey() {
    if (!window.confirm('Gerar uma nova chave? A chave atual para de funcionar imediatamente — qualquer webhook usando ela vai passar a receber erro até você colar a nova.')) return
    setRotatingKey(true)
    try {
      const res = await api.post<{ value: string }>('/api/v1/admin/public-leads-api-key/rotate')
      setPublicApiKey(res.data.value)
    } finally {
      setRotatingKey(false)
    }
  }

  function copyTeamKey(slug: string) {
    const value = teamKeys[slug]?.value
    if (!value) return
    navigator.clipboard.writeText(value).then(() => { setTeamKeyCopiedSlug(slug); setTimeout(() => setTeamKeyCopiedSlug(null), 2000) })
  }

  async function rotateTeamKey(slug: string) {
    const name = teamKeys[slug]?.name ?? slug
    if (!window.confirm(`Gerar uma nova chave para ${name}? A chave atual para de funcionar imediatamente — qualquer webhook dessa equipe vai passar a receber erro até você colar a nova.`)) return
    setRotatingTeamSlug(slug)
    try {
      const res = await api.post<{ value: string }>(`/api/v1/admin/public-leads-team-keys/${slug}/rotate`)
      setTeamKeys(prev => ({ ...prev, [slug]: { name, value: res.data.value } }))
    } finally {
      setRotatingTeamSlug(null)
    }
  }

  async function handleSave() {
    if (!accessToken.trim() || !refreshToken.trim()) { setErrorMsg('Preencha os dois campos.'); setStatus('error'); return }
    setStatus('loading'); setErrorMsg('')
    try {
      await api.post('/api/v1/admin/followize-tokens', { access_token: accessToken.trim(), refresh_token: refreshToken.trim() })
      setStatus('success'); setAccessToken(''); setRefreshToken('')
    } catch (err: any) {
      if (err.response?.status === 401) { localStorage.removeItem('token'); navigate('/login'); return }
      setErrorMsg(err.response?.status === 403 ? 'Acesso restrito a administradores.' : 'Erro ao salvar tokens.')
      setStatus('error')
    }
  }

  async function handleSync() {
    setSyncStatus('loading'); setSyncMsg('')
    try {
      const res = await api.post(`/api/v1/admin/sync-historico?days=${syncDays}`)
      const d = res.data as { inserted: number; updated: number; date_from: string }
      setSyncMsg(`Concluído: ${d.inserted} inseridos, ${d.updated} atualizados (desde ${d.date_from})`)
      setSyncStatus('success')
    } catch (err: any) {
      if (err.response?.status === 401) { localStorage.removeItem('token'); navigate('/login'); return }
      setSyncMsg('Erro ao executar reprocessamento.'); setSyncStatus('error')
    }
  }

  async function handleReceitaSync() {
    setReceitaSyncStatus('loading'); setReceitaSyncMsg(''); setReceitaSyncResult(null)
    try {
      const res = await api.post('/api/v1/admin/sync-receita-real')
      setReceitaSyncResult(res.data as { matched: number; unmatched: string[]; ambiguous: string[] })
      setReceitaSyncStatus('success')
    } catch (err: any) {
      if (err.response?.status === 401) { localStorage.removeItem('token'); navigate('/login'); return }
      setReceitaSyncMsg(err.response?.data?.detail || 'Erro ao sincronizar planilha do Financeiro.')
      setReceitaSyncStatus('error')
    }
  }

  const syncDot = healthLoading ? 'var(--text-subtle)' : !health ? 'var(--danger)' : !health.last_sync_at ? '#9CA3AF' : health.last_sync_ok ? '#10B981' : '#EF4444'
  const syncVal = healthLoading ? 'Carregando…' : !health ? 'Indisponível' : !health.last_sync_at ? 'Sem registro' : health.last_sync_ok ? 'Rodando' : 'Falha'
  const syncSub = health?.last_sync_at ? `último ${health.last_sync_ok ? 'OK' : 'erro'} ${formatAgo(health.last_sync_at)} · a cada 5 min` : 'a cada 5 minutos'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 24, maxWidth: 1120 }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 1, border: '1px solid var(--border)', borderRadius: 12, overflow: 'hidden', background: 'var(--border)' }}>
        <HealthCell dot={syncDot} label="Sync automático" value={syncVal} sub={syncSub} />
        <HealthCell dot={healthLoading ? 'var(--text-subtle)' : health?.tokens_configured ? '#10B981' : '#EF4444'} label="Tokens Followize" value={health?.tokens_configured ? 'Configurados' : 'Não encontrados'} sub="renovação automática" />
        <HealthCell dot="#9CA3AF" label="Chaves de leads" value={`1 conta · ${Object.keys(teamKeys).length} equipes`} sub="formulários externos" />
        <HealthCell dot="#9CA3AF" label="Financeiro" value="Sincronização manual" sub="rodar quando a planilha mudar" />
      </div>

      <div role="tablist" aria-label="Seções da API" style={{ display: 'flex', gap: 4, borderBottom: '1px solid var(--border)' }}>
        {([['chaves', 'Chaves'], ['docs', 'Documentação'], ['sync', 'Sincronizações']] as const).map(([id, label]) => (
          <button
            key={id} role="tab" aria-selected={apiTab === id} onClick={() => setApiTab(id)}
            style={{
              padding: '10px 16px', background: 'none', border: 'none', cursor: 'pointer', fontFamily: 'inherit',
              fontSize: 13.5, fontWeight: apiTab === id ? 700 : 600,
              color: apiTab === id ? '#2563EB' : 'var(--text-muted)',
              borderBottom: apiTab === id ? '2px solid #2563EB' : '2px solid transparent', marginBottom: -1,
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {apiTab === 'chaves' && (
        <DocShell
          toc={CHAVES_TOC}
          eyebrow="O2 Solution · Integrações"
          title="Chaves de acesso"
          lead="As chaves que autorizam sites, formulários e campanhas a enviar leads direto para o o2sig. Toda requisição usa duas: a da conta e a da equipe que vai receber o lead."
          meta={[publicKeyLoading ? 'Carregando…' : `1 chave de conta · ${Object.keys(teamKeys).length} de equipe`, 'Mascaradas na tela', 'Copiar leva o valor real']}
        >
          <Section id="visao-geral" title="Visão geral" intro="Cada envio precisa das duas chaves nos cabeçalhos da requisição:">
            <Table head={['Chave', 'Cabeçalho', 'Para que serve']}>
              <tr><td>Conta</td><td><C>X-API-Key</C></td><td>Identifica a O2 Solution. É a mesma para todas as integrações.</td></tr>
              <tr><td>Equipe</td><td><C>X-Team-Key</C></td><td>Define a equipe que recebe o lead e o rodízio de atendentes. Uma por equipe.</td></tr>
            </Table>
          </Section>

          <Section id="conta" title="Chave da conta">
            <div className="apidoc-card">
              {publicKeyLoading ? (
                <p className="apidoc-muted">Carregando…</p>
              ) : publicApiKey ? (
                <KeyRow
                  label="Chave da conta" hint="X-API-Key"
                  value={revealedKeys.has('conta') ? publicApiKey : maskKey(publicApiKey)}
                  revealed={revealedKeys.has('conta')} onReveal={() => toggleReveal('conta')}
                  copied={publicKeyCopied} onCopy={copyPublicKey}
                  rotating={rotatingKey} onRotate={rotatePublicKey}
                />
              ) : (
                <p className="apidoc-muted">Não foi possível carregar a chave.</p>
              )}
            </div>
          </Section>

          <Section id="equipes" title="Chaves das equipes" intro="Use a chave da equipe que deve receber os leads daquela integração (ex.: Meta Ads → Equipe São Paulo).">
            <div className="apidoc-card">
              {teamKeysLoading ? (
                <p className="apidoc-muted">Carregando…</p>
              ) : Object.keys(teamKeys).length === 0 ? (
                <p className="apidoc-muted">Não foi possível carregar as chaves de equipe.</p>
              ) : (
                Object.entries(teamKeys).map(([slug, team]) => (
                  <KeyRow
                    key={slug} label={team.name} hint="X-Team-Key"
                    value={revealedKeys.has(`team:${slug}`) ? team.value : maskKey(team.value)}
                    revealed={revealedKeys.has(`team:${slug}`)} onReveal={() => toggleReveal(`team:${slug}`)}
                    copied={teamKeyCopiedSlug === slug} onCopy={() => copyTeamKey(slug)}
                    rotating={rotatingTeamSlug === slug} onRotate={() => rotateTeamKey(slug)}
                  />
                ))
              )}
            </div>
          </Section>

          <Section id="como-usar" title="Como usar">
            <ol className="apidoc-steps">
              <li>Copie a chave da conta e a chave da equipe de destino.</li>
              <li>Envie as duas para quem vai integrar por um canal privado (nunca na documentação, em e-mail aberto a terceiros ou em grupo).</li>
              <li>Mande junto o link da documentação: <button className="apidoc-link" onClick={() => setApiTab('docs')}>aba Documentação</button>, que tem o link público para compartilhar.</li>
              <li>Peça para validarem com <C>GET /ping</C> antes de ligar a integração.</li>
            </ol>
          </Section>

          <Section id="rotacao" title="Rotação e segurança">
            <div className="apidoc-callout warn"><strong>Rotacionar invalida a chave atual na hora.</strong> Toda integração que usa a chave antiga passa a receber erro <C>403</C> até receber a nova. Rotacione quando a chave vazar ou quando uma integração for desligada.</div>
            <ul>
              <li>As chaves só devem ser usadas em servidor, nunca em código de página, pixel ou tag do Google Tag Manager.</li>
              <li>Trocar a chave de uma equipe não afeta as outras equipes nem a chave da conta.</li>
            </ul>
          </Section>
        </DocShell>
      )}

      {apiTab === 'docs' && (
        <ApiDocsTab accountKey={publicApiKey} teamKeys={teamKeys} />
      )}

      {apiTab === 'sync' && (
        <DocShell
          toc={SYNC_TOC}
          eyebrow="O2 Solution · Integrações"
          title="Sincronizações"
          lead="Como os dados de fora entram no o2sig: o sync automático com o Followize e a planilha de recebimentos do Financeiro."
          meta={['Followize a cada 5 min', 'Financeiro sob demanda']}
        >
          <Section id="sync-auto" title="Sync automático (Followize)" intro="Busca leads novos e alterações no Followize a cada 5 minutos. O token é renovado sozinho quando expira.">
            <div className="apidoc-card">
              {healthLoading ? (
                <p className="apidoc-muted">Carregando…</p>
              ) : health ? (
                <>
                  <div className="apidoc-statusline">
                    <span className="apidoc-dot" style={{ background: !health.last_sync_at ? '#9CA3AF' : health.last_sync_ok ? '#10B981' : '#EF4444' }} />
                    <strong>{!health.last_sync_at ? 'Nenhum sync registrado ainda' : health.last_sync_ok ? `Último sync OK · ${formatAgo(health.last_sync_at)}` : `Falha no último sync · ${formatAgo(health.last_sync_at)}`}</strong>
                  </div>
                  {health.last_sync_ok && health.last_sync_counts && <p className="apidoc-muted" style={{ margin: '6px 0 0 18px' }}>{health.last_sync_counts}</p>}
                  {!health.last_sync_ok && health.last_sync_error && <div className="apidoc-callout err">{health.last_sync_error}</div>}
                  <div className="apidoc-statusline" style={{ marginTop: 10 }}>
                    <span className="apidoc-dot" style={{ background: health.tokens_configured ? '#10B981' : '#EF4444' }} />
                    <span>{health.tokens_configured ? 'Tokens do Followize configurados' : 'Tokens do Followize não encontrados'}</span>
                  </div>
                  {health.paused && <div className="apidoc-callout warn"><strong>Sync pausado.</strong> Leads do Followize não estão entrando no o2sig.</div>}
                  <div className="apidoc-actions">
                    <button className={`apidoc-btn ${health.paused ? 'primary' : ''}`} onClick={togglePause} disabled={pauseBusy}>
                      {pauseBusy ? 'Aguarde…' : health.paused ? 'Retomar sync' : 'Pausar sync'}
                    </button>
                    <button className="apidoc-btn" onClick={fetchHealth}>Atualizar agora</button>
                  </div>
                </>
              ) : (
                <>
                  <p className="apidoc-muted">Não foi possível carregar o status.</p>
                  <div className="apidoc-actions"><button className="apidoc-btn" onClick={fetchHealth}>Tentar de novo</button></div>
                </>
              )}
            </div>
          </Section>

          <Section id="reprocessar" title="Reprocessamento histórico" intro={<>Rebusca do Followize os leads <strong>criados ou alterados</strong> no período escolhido e atualiza status e motivo de cancelamento. Use para recuperar leads antigos que o sync automático não pegou.</>}>
            <div className="apidoc-card">
              {syncStatus === 'success' && <div className="apidoc-callout ok" style={{ marginTop: 0 }}>{syncMsg}</div>}
              {syncStatus === 'error' && <div className="apidoc-callout err" style={{ marginTop: 0 }}>{syncMsg}</div>}
              <div className="apidoc-actions" style={{ marginTop: 0 }}>
                <select className="apidoc-input" value={syncDays} onChange={e => setSyncDays(Number(e.target.value))} disabled={syncStatus === 'loading'}>
                  <option value={90}>Últimos 90 dias</option>
                  <option value={180}>Últimos 6 meses</option>
                  <option value={365}>Últimos 12 meses</option>
                </select>
                <button className="apidoc-btn primary" onClick={handleSync} disabled={syncStatus === 'loading'}>
                  {syncStatus === 'loading' ? 'Processando… (pode demorar)' : 'Reprocessar'}
                </button>
              </div>
            </div>
          </Section>

          <Section id="financeiro" title="Planilha do Financeiro (Google Sheets)" intro="Rebusca a planilha de vendas e atualiza recebido / a receber de cada lead. Rode sempre que a planilha mudar.">
            <div className="apidoc-card">
              {receitaSyncStatus === 'error' && <div className="apidoc-callout err" style={{ marginTop: 0 }}>{receitaSyncMsg}</div>}
              {receitaSyncStatus === 'success' && receitaSyncResult && (
                <>
                  <div className="apidoc-callout ok" style={{ marginTop: 0 }}><strong>{receitaSyncResult.matched} leads sincronizados.</strong></div>
                  {receitaSyncResult.ambiguous.length > 0 && (
                    <div className="apidoc-callout err"><strong>Duplicados: telefone/e-mail bate com mais de um cadastro ({receitaSyncResult.ambiguous.length}).</strong> Não são atualizados até a duplicidade ser corrigida: {receitaSyncResult.ambiguous.join(', ')}</div>
                  )}
                  {receitaSyncResult.unmatched.length > 0 && (
                    <div className="apidoc-callout warn"><strong>Sem lead correspondente no sistema ({receitaSyncResult.unmatched.length}):</strong> {receitaSyncResult.unmatched.join(', ')}</div>
                  )}
                </>
              )}
              <div className="apidoc-actions" style={{ marginTop: 0 }}>
                <button className="apidoc-btn primary" onClick={handleReceitaSync} disabled={receitaSyncStatus === 'loading'}>
                  {receitaSyncStatus === 'loading' ? 'Sincronizando…' : 'Sincronizar planilha agora'}
                </button>
              </div>
            </div>
          </Section>

          <Section id="tokens" title="Tokens do Followize" intro={<>Desativado no dia a dia: a renovação é automática. Só use se o sync acusar token inválido. Cole os tokens gerados pelo script <C>renovar_token.py</C>; o sistema atualiza na hora, sem reiniciar.</>}>
            <div className="apidoc-card">
              <label className="apidoc-label">Access Token</label>
              <textarea className="apidoc-input" value={accessToken} onChange={e => setAccessToken(e.target.value)} rows={4} placeholder="eyJ0eXAiOiJKV1QiLCJhbGciOiJSUzI1NiJ9..." />
              <label className="apidoc-label" style={{ marginTop: 12 }}>Refresh Token</label>
              <textarea className="apidoc-input" value={refreshToken} onChange={e => setRefreshToken(e.target.value)} rows={3} placeholder="def50200..." />
              {status === 'success' && <div className="apidoc-callout ok">Tokens atualizados com sucesso.</div>}
              {status === 'error' && <div className="apidoc-callout err">{errorMsg}</div>}
              <div className="apidoc-actions">
                <button className="apidoc-btn primary" onClick={handleSave} disabled={status === 'loading'}>
                  {status === 'loading' ? 'Salvando…' : 'Salvar tokens'}
                </button>
              </div>
            </div>
          </Section>
        </DocShell>
      )}
    </div>
  )
}

// ── Formulário tab ───────────────────────────────────────────────────────────
interface FormUser { id: string; username: string; first_name: string; last_name: string; email: string; is_active: boolean; created_at: string }
const EMPTY_CREATE = { username: '', first_name: '', last_name: '', email: '', password: '' }
const EMPTY_PWD    = { password: '', confirm: '' }

function FormularioTab() {
  const [users, setUsers]         = useState<FormUser[]>([])
  const [loading, setLoading]     = useState(true)
  const [credKey, setCredKey]     = useState<string | null>(null)
  const [copied, setCopied]       = useState(false)
  const [credOpen, setCredOpen]   = useState(false)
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
      try { const r = await api.get<FormUser[]>('/api/v1/admin/form-users'); setUsers(r.data) } catch {}
    } finally { setLoading(false) }
  }

  useEffect(() => { load() }, [])

  async function toggleActive(u: FormUser) {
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

  function copyCredUrl() {
    if (!credKey) return
    navigator.clipboard.writeText(`http://54.86.238.165/api/v1/forms/credentials?key=${credKey}`).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000) })
  }

  const modalWrap = (title: string, onClose: () => void, children: React.ReactNode) => (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)', zIndex: 50, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
      <div style={{ background: '#1F2937', borderRadius: 12, padding: 28, width: 420, maxWidth: '95vw' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
          <h2 style={{ color: '#F9FAFB', fontSize: 16, fontWeight: 700, margin: 0 }}>{title}</h2>
          <button onClick={onClose} style={{ background: 'none', border: 'none', color: '#9CA3AF', cursor: 'pointer', fontSize: 20, lineHeight: 1 }}>×</button>
        </div>
        {children}
      </div>
    </div>
  )

  const inp = (label: string, value: string, onChange: (v: string) => void, type = 'text', placeholder = '') => (
    <div style={{ marginBottom: 14 }}>
      <label style={{ display: 'block', fontSize: 12, color: '#9CA3AF', marginBottom: 4 }}>{label}</label>
      <input type={type} value={value} onChange={e => onChange(e.target.value)} placeholder={placeholder}
        style={{ width: '100%', background: '#111827', border: '1px solid #374151', borderRadius: 6, padding: '8px 10px', color: '#F9FAFB', fontSize: 13, boxSizing: 'border-box' }} />
    </div>
  )

  return (
    <>
      <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 16 }}>
        <button onClick={() => { setShowCreate(true); setCreateError('') }}
          style={{ display: 'flex', alignItems: 'center', gap: 6, background: '#2563EB', color: '#fff', border: 'none', borderRadius: 8, padding: '8px 14px', fontSize: 13, fontWeight: 600, cursor: 'pointer' }}>
          <UserPlus size={15} /> Novo Acesso
        </button>
      </div>

      {credKey && (
        <div style={{ background: '#111827', border: '1px solid #1F2937', borderRadius: 8, marginBottom: 24, overflow: 'hidden' }}>
          <button onClick={() => setCredOpen(o => !o)}
            style={{ width: '100%', display: 'flex', alignItems: 'center', gap: 8, padding: '12px 16px', background: 'none', border: 'none', cursor: 'pointer', borderBottom: credOpen ? '1px solid #1F2937' : 'none' }}>
            {credOpen ? <ChevronDown size={13} color="#6B7280" /> : <ChevronRight size={13} color="#6B7280" />}
            <span style={{ fontSize: 12, fontWeight: 600, color: '#6B7280' }}>URL de Credenciais</span>
          </button>
          {credOpen && (
            <div style={{ padding: '12px 16px', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
              <div>
                <p style={{ fontSize: 11, color: '#6B7280', margin: '0 0 4px' }}>Adicione ao st.secrets como <code style={{ color: '#93C5FD' }}>FORMS_CREDENTIALS_URL</code></p>
                <code style={{ fontSize: 11, color: '#93C5FD', wordBreak: 'break-all' }}>{`http://54.86.238.165/api/v1/forms/credentials?key=${credKey}`}</code>
              </div>
              <button onClick={copyCredUrl} style={{ flexShrink: 0, background: 'none', border: '1px solid #374151', borderRadius: 6, padding: '6px 10px', cursor: 'pointer', color: copied ? '#34D399' : '#9CA3AF', display: 'flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                {copied ? <><Check size={13} /> Copiado</> : <><Copy size={13} /> Copiar</>}
              </button>
            </div>
          )}
        </div>
      )}

      {loading ? (
        <p style={{ color: '#6B7280', fontSize: 13 }}>Carregando...</p>
      ) : (
        <div style={{ background: '#1F2937', borderRadius: 10, overflow: 'hidden' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
            <thead>
              <tr style={{ background: '#111827' }}>
                {['Usuário', 'Nome', 'Email', 'Status', 'Ações'].map(h => (
                  <th key={h} style={{ padding: '10px 14px', textAlign: 'left', color: '#6B7280', fontWeight: 600, fontSize: 11, textTransform: 'uppercase' }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {users.map(u => (
                <tr key={u.id} style={{ borderTop: '1px solid #374151' }}>
                  <td style={{ padding: '10px 14px', color: '#F9FAFB', fontFamily: 'monospace', fontSize: 12 }}>{u.username}</td>
                  <td style={{ padding: '10px 14px', color: '#E5E7EB' }}>{u.first_name} {u.last_name}</td>
                  <td style={{ padding: '10px 14px', color: '#9CA3AF' }}>{u.email}</td>
                  <td style={{ padding: '10px 14px' }}>
                    <span style={{ fontSize: 11, fontWeight: 600, padding: '3px 8px', borderRadius: 99, background: u.is_active ? '#064E3B' : '#374151', color: u.is_active ? '#34D399' : '#9CA3AF' }}>
                      {u.is_active ? 'Ativo' : 'Inativo'}
                    </span>
                  </td>
                  <td style={{ padding: '10px 14px' }}>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <button onClick={() => toggleActive(u)} style={{ background: 'none', border: '1px solid #374151', borderRadius: 6, padding: '4px 8px', cursor: 'pointer', color: u.is_active ? '#F87171' : '#34D399', display: 'flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
                        {u.is_active ? <ToggleLeft size={13} /> : <ToggleRight size={13} />}
                        {u.is_active ? 'Desativar' : 'Ativar'}
                      </button>
                      <button onClick={() => { setPwdUser(u); setPwdForm(EMPTY_PWD); setPwdError('') }} style={{ background: 'none', border: '1px solid #374151', borderRadius: 6, padding: '4px 8px', cursor: 'pointer', color: '#93C5FD', display: 'flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
                        <KeyRound size={13} /> Senha
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {showCreate && modalWrap('Novo Acesso ao Formulário', () => setShowCreate(false), (
        <>
          {inp('Username *', createForm.username, v => setCreateForm(p => ({ ...p, username: v })), 'text', 'ex: joao')}
          {inp('Nome *', createForm.first_name, v => setCreateForm(p => ({ ...p, first_name: v })), 'text', 'ex: João')}
          {inp('Sobrenome', createForm.last_name, v => setCreateForm(p => ({ ...p, last_name: v })))}
          {inp('Email *', createForm.email, v => setCreateForm(p => ({ ...p, email: v })), 'email', 'ex: joao@equipe.com')}
          {inp('Senha *', createForm.password, v => setCreateForm(p => ({ ...p, password: v })), 'password')}
          {createError && <p style={{ color: '#F87171', fontSize: 12, marginBottom: 10 }}>{createError}</p>}
          <button onClick={handleCreate} disabled={creating}
            style={{ width: '100%', background: '#2563EB', color: '#fff', border: 'none', borderRadius: 8, padding: '10px 0', fontSize: 13, fontWeight: 600, cursor: creating ? 'not-allowed' : 'pointer', opacity: creating ? 0.7 : 1 }}>
            {creating ? 'Criando...' : 'Criar Acesso'}
          </button>
        </>
      ))}

      {pwdUser && modalWrap(`Alterar Senha — ${pwdUser.first_name}`, () => setPwdUser(null), (
        <>
          {inp('Nova senha', pwdForm.password, v => setPwdForm(p => ({ ...p, password: v })), 'password')}
          {inp('Confirmar senha', pwdForm.confirm, v => setPwdForm(p => ({ ...p, confirm: v })), 'password')}
          {pwdError && <p style={{ color: '#F87171', fontSize: 12, marginBottom: 10 }}>{pwdError}</p>}
          <button onClick={handlePwd} disabled={pwdSaving}
            style={{ width: '100%', background: '#2563EB', color: '#fff', border: 'none', borderRadius: 8, padding: '10px 0', fontSize: 13, fontWeight: 600, cursor: pwdSaving ? 'not-allowed' : 'pointer', opacity: pwdSaving ? 0.7 : 1 }}>
            {pwdSaving ? 'Salvando...' : 'Salvar Senha'}
          </button>
        </>
      ))}
    </>
  )
}

// ── Controle de acesso ───────────────────────────────────────────────────────
interface AccessSettings { janela_ativa: boolean; dispositivo_ativo: boolean }
interface DeviceItem {
  id: string; usuario: string; label: string | null; approved: boolean
  approved_by: string | null; last_seen_at: string | null; created_at: string | null
}

function AccessToggle({ on, busy, onClick, title, children }: {
  on: boolean | null; busy: boolean; onClick: () => void; title: string; children: React.ReactNode
}) {
  return (
    <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 16 }}>
      <div style={{ minWidth: 0 }}>
        <p style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--text-1)', margin: 0 }}>{title}</p>
        <p style={{ fontSize: 12.5, color: 'var(--text-muted)', margin: '4px 0 0', lineHeight: 1.5 }}>{children}</p>
      </div>
      <button onClick={onClick} disabled={on === null || busy}
        style={{
          flexShrink: 0, display: 'flex', alignItems: 'center', gap: 7,
          padding: '7px 14px', borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: 'pointer',
          border: '1px solid', borderColor: on ? '#10B981' : 'var(--border)',
          background: on ? 'rgba(16,185,129,0.12)' : 'var(--bg-card)',
          color: on ? '#059669' : 'var(--text-muted)',
        }}>
        {on ? <ToggleRight size={16} /> : <ToggleLeft size={16} />}
        {on === null ? '...' : on ? 'Ligada' : 'Desligada'}
      </button>
    </div>
  )
}

function ControleAcessoTab() {
  const [cfg, setCfg] = useState<AccessSettings | null>(null)
  const [saving, setSaving] = useState(false)
  const [devices, setDevices] = useState<DeviceItem[]>([])

  const loadDevices = useCallback(() => {
    api.get<DeviceItem[]>('/api/v1/admin/trusted-devices').then(r => setDevices(r.data)).catch(() => setDevices([]))
  }, [])

  useEffect(() => {
    api.get<AccessSettings>('/api/v1/admin/access-settings')
      .then(r => setCfg(r.data)).catch(() => setCfg({ janela_ativa: false, dispositivo_ativo: false }))
    loadDevices()
  }, [loadDevices])

  async function patch(body: Partial<AccessSettings>) {
    setSaving(true)
    try {
      const { data } = await api.post<AccessSettings>('/api/v1/admin/access-settings', body)
      setCfg(data)
    } catch { /* ignore */ }
    setSaving(false)
  }

  async function approve(id: string) {
    await api.post(`/api/v1/admin/trusted-devices/${id}/approve`).catch(() => {})
    loadDevices()
  }
  async function revoke(id: string) {
    await api.delete(`/api/v1/admin/trusted-devices/${id}`).catch(() => {})
    loadDevices()
  }

  const pendentes = devices.filter(d => !d.approved)

  return (
    <div className="flex flex-col" style={{ gap: 18 }}>
      <AccessToggle title="Janela de horário" on={cfg?.janela_ativa ?? null} busy={saving}
        onClick={() => cfg && patch({ janela_ativa: !cfg.janela_ativa })}>
        Quando ligada, os perfis <b>usuário, comercial e supervisor</b> só acessam em dias úteis (exceto feriados nacionais), das <b>9h</b> até o fim da janela do vínculo — <b>16h</b> para estagiário, <b>18h</b> para CLT.
        Admin e diretor não são afetados. Exceções pelo campo "Horário estendido" na edição do usuário.
      </AccessToggle>

      <div style={{ height: 1, background: 'var(--border-lt)' }} />

      <AccessToggle title="Dispositivo confiável" on={cfg?.dispositivo_ativo ?? null} busy={saving}
        onClick={() => cfg && patch({ dispositivo_ativo: !cfg.dispositivo_ativo })}>
        Quando ligada, esses perfis só acessam de aparelhos aprovados aqui embaixo. Um aparelho novo entra como <b>pendente</b> no primeiro login.
        Exceção pelo campo "Acesso externo liberado" na edição do usuário.
      </AccessToggle>

      <div>
        <p style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-subtle)', textTransform: 'uppercase', letterSpacing: '0.05em', marginBottom: 8 }}>
          Dispositivos {pendentes.length > 0 && <span style={{ color: '#D97706' }}>· {pendentes.length} pendente{pendentes.length > 1 ? 's' : ''}</span>}
        </p>
        {devices.length === 0 ? (
          <p style={{ fontSize: 12.5, color: 'var(--text-subtle)' }}>Nenhum dispositivo registrado ainda.</p>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column' }}>
            {devices.map((d, i) => (
              <div key={d.id} style={{ display: 'grid', gridTemplateColumns: '1fr 1fr auto', gap: 10, alignItems: 'center', padding: '9px 0', borderTop: i === 0 ? 'none' : '1px solid var(--border-lt)', fontSize: 12.5 }}>
                <span style={{ fontWeight: 600, color: 'var(--text-1)' }}>
                  {d.usuario}
                  {!d.approved && <span style={{ marginLeft: 8, fontSize: 10, fontWeight: 700, color: '#D97706', background: '#FFFBEB', padding: '1px 7px', borderRadius: 99 }}>pendente</span>}
                </span>
                <span style={{ color: 'var(--text-muted)' }}>
                  {d.label || 'dispositivo'}
                  {d.last_seen_at && ` · ${new Date(parseUTC(d.last_seen_at)).toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })}`}
                </span>
                <span style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                  {!d.approved && (
                    <button onClick={() => approve(d.id)} style={{ fontSize: 11.5, fontWeight: 600, padding: '4px 10px', borderRadius: 7, border: 'none', background: '#059669', color: '#fff', cursor: 'pointer' }}>Aprovar</button>
                  )}
                  <button onClick={() => revoke(d.id)} style={{ fontSize: 11.5, fontWeight: 600, padding: '4px 10px', borderRadius: 7, border: '1px solid var(--border)', background: 'var(--bg-card)', color: '#DC2626', cursor: 'pointer' }}>
                    {d.approved ? 'Revogar' : 'Recusar'}
                  </button>
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

// ── Histórico de acesso ──────────────────────────────────────────────────────
interface LoginEventItem {
  id: string; nome: string; email: string | null; success: boolean
  ip: string | null; user_agent: string | null; new_ip: boolean; created_at: string | null
}

function deviceLabel(ua: string | null): string {
  if (!ua) return '—'
  const os = /Windows/.test(ua) ? 'Windows' : /Mac OS X|Macintosh/.test(ua) ? 'Mac'
    : /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS'
    : /Linux/.test(ua) ? 'Linux' : ''
  const br = /Edg\//.test(ua) ? 'Edge' : /OPR\/|Opera/.test(ua) ? 'Opera'
    : /Chrome\//.test(ua) ? 'Chrome' : /Firefox\//.test(ua) ? 'Firefox'
    : /Safari\//.test(ua) ? 'Safari' : ''
  return [br, os].filter(Boolean).join(' · ') || 'outro'
}

function HistoricoAcessoTab() {
  const [events, setEvents] = useState<LoginEventItem[]>([])
  const [loading, setLoading] = useState(true)
  const [onlyNew, setOnlyNew] = useState(false)

  useEffect(() => {
    setLoading(true)
    api.get<LoginEventItem[]>(`/api/v1/admin/login-events?limit=80${onlyNew ? '&only_new=true' : ''}`)
      .then(r => setEvents(r.data))
      .catch(() => setEvents([]))
      .finally(() => setLoading(false))
  }, [onlyNew])

  return (
    <div className="flex flex-col" style={{ gap: 12 }}>
      <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--text-3b)', cursor: 'pointer' }}>
        <input type="checkbox" checked={onlyNew} onChange={e => setOnlyNew(e.target.checked)} />
        Só acessos de local novo
      </label>
      {loading ? (
        <p style={{ fontSize: 13, color: 'var(--text-subtle)' }}>Carregando...</p>
      ) : events.length === 0 ? (
        <p style={{ fontSize: 13, color: 'var(--text-subtle)' }}>Nenhum acesso registrado ainda.</p>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          {events.map((ev, i) => (
            <div key={ev.id} style={{ display: 'grid', gridTemplateColumns: '1.4fr 1.1fr 1fr 1fr auto', gap: 10, alignItems: 'center', padding: '9px 0', borderTop: i === 0 ? 'none' : '1px solid var(--border-lt)', fontSize: 12.5 }}>
              <span style={{ fontWeight: 600, color: ev.success ? 'var(--text-1)' : '#DC2626', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {ev.nome}{!ev.success && ' · falhou'}
              </span>
              <span style={{ color: 'var(--text-muted)', fontVariantNumeric: 'tabular-nums' }}>
                {ev.created_at ? new Date(parseUTC(ev.created_at)).toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—'}
              </span>
              <span style={{ color: 'var(--text-2)', fontFamily: 'ui-monospace, monospace', fontSize: 11.5 }}>{ev.ip || '—'}</span>
              <span style={{ color: 'var(--text-muted)' }}>{deviceLabel(ev.user_agent)}</span>
              <span>
                {ev.new_ip && ev.success && (
                  <span style={{ fontSize: 10, fontWeight: 700, color: '#D97706', background: '#FFFBEB', padding: '1px 7px', borderRadius: 99 }}>local novo</span>
                )}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ── Main ─────────────────────────────────────────────────────────────────────
type UsuariosTabKey = 'pessoas' | 'seguranca' | 'historico' | 'formulario'
const USUARIOS_TABS: [UsuariosTabKey, string][] = [
  ['pessoas', 'Pessoas'], ['seguranca', 'Segurança'], ['historico', 'Histórico'], ['formulario', 'Formulário'],
]

export default function Settings() {
  const { dark } = useTheme()
  const { section } = useParams<{ section: string }>()
  const isUsuarios = section === 'usuarios'
  const [usTab, setUsTab] = useState<UsuariosTabKey>('pessoas')
  const isOperadoras = section === 'operadoras'
  const isMotivos = section === 'motivos-perda'

  return (
    <div style={{ background: dark ? 'transparent' : '#EEF1F5', minHeight: '100%' }}>
    <div style={{ padding: '28px 32px', maxWidth: 1200, margin: '0 auto' }}>
      <div style={{ marginBottom: 24 }}>
        <h1 style={{ fontSize: 22, fontWeight: 700, color: 'var(--text-2)', margin: 0 }}>
          {isUsuarios ? 'Usuários' : isOperadoras ? 'Operadoras' : isMotivos ? 'Motivos de perda' : 'API'}
        </h1>
        <p style={{ fontSize: 13, color: 'var(--text-muted)', marginTop: 4 }}>
          {isUsuarios ? 'Gestão de usuários e acesso ao formulário' : isOperadoras ? 'Operadoras disponíveis no envio de contratos para emissão' : isMotivos ? 'Opções que aparecem ao marcar um lead como Perdido' : 'Integrações, chaves e sincronização'}
        </p>
      </div>

      {isUsuarios ? (
        <div>
          <div className="us-tabs" role="tablist">
            {USUARIOS_TABS.map(([k, label]) => (
              <button key={k} role="tab" aria-selected={usTab === k} className={usTab === k ? 'on' : ''} onClick={() => setUsTab(k)}>{label}</button>
            ))}
          </div>
          {usTab === 'pessoas' && <PessoasTab />}
          {usTab === 'seguranca' && <ControleAcessoTab />}
          {usTab === 'historico' && <HistoricoAcessoTab />}
          {usTab === 'formulario' && <FormularioTab />}
        </div>
      ) : isOperadoras ? (
        <OperadorasEmissaoTab />
      ) : isMotivos ? (
        <MotivosPerdaTab />
      ) : (
        <ConfiguracoesTab />
      )}
    </div>
    </div>
  )
}
