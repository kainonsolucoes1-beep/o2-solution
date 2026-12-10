import { Fragment, useEffect, useRef, useState } from 'react'
import { Wallet, Plus, Pencil, Trash2, ChevronDown, Check, X } from 'lucide-react'
import api from '../api'
import { fmtBRL, fmtDateOnlyLiteral, parseBRNumber } from '../utils/leadFormat'
import SectionCard from './SectionCard'
import EditPencil from './EditPencil'
import Field from './Field'
import FieldLabel from './FieldLabel'
import Pill from './Pill'
import EditInput from './EditInput'
import Combobox from './Combobox'
import LeadComissaoBloco from './LeadComissaoBloco'

interface ParcelaItem {
  id: string
  numero: number | null
  valor: number
  status: 'recebido' | 'a_receber'
  previsao_recebimento: string | null
  descricao: string | null  // preenchido = sub-linha (reajuste/entrada futura) da parcela de mesmo numero
}

interface ParcelasListResponse {
  receita_origem: string
  receita_real_recebida: number | null
  receita_real_a_receber: number | null
  parcelas: ParcelaItem[]
}

const ORIGEM_STYLE: Record<string, { bg: string; color: string; label: string }> = {
  sheet: { bg: 'var(--accent-weak)', color: 'var(--accent)', label: 'Planilha' },
  manual: { bg: 'var(--info-weak)', color: 'var(--info)', label: 'Manual' },
}

const STATUS_STYLE = {
  recebido: { bg: 'var(--success-weak)', color: 'var(--success)', label: 'Recebido' },
  a_receber: { bg: 'var(--warning-weak)', color: 'var(--warning)', label: 'A Receber' },
}

const PARCELAS_COLLAPSED_LIMIT = 2

function toDateInput(iso: string | null): string {
  return iso ? iso.slice(0, 10) : ''
}

const brl0 = (n: number) => (n || 0).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL', minimumFractionDigits: 0, maximumFractionDigits: 0 })

interface GeralDraft {
  titular: string
  promotora: string
  modalidade: string
  operadora: string
  categoria: string
  data_venda: string
}

export default function LeadFinanceiroPanel({
  leadId, modalidadeOptions,
  titularLabel, promotoraLabel, modalidadeLabel, operadoraLabel, categoriaLabel, dataVendaLabel, dataVendaRaw,
  entradaLabel, emissaoLabel, ativacaoLabel,
  onSaved, locked,
}: {
  entradaLabel: string
  emissaoLabel: string | null
  ativacaoLabel: string | null
  leadId: string
  modalidadeOptions: string[]
  titularLabel: string
  promotoraLabel: string
  modalidadeLabel: string
  operadoraLabel: string
  categoriaLabel: string
  dataVendaLabel: string
  dataVendaRaw: string | null
  onSaved: () => void
  locked?: boolean
}) {
  const [data, setData] = useState<ParcelasListResponse | null>(null)
  const [loading, setLoading] = useState(true)

  const [editingGeral, setEditingGeral] = useState(false)
  const [savingGeral, setSavingGeral] = useState(false)
  const [geralDraft, setGeralDraft] = useState<GeralDraft>({ titular: '', promotora: '', modalidade: '', operadora: '', categoria: '', data_venda: '' })

  const [addingParcela, setAddingParcela] = useState(false)
  const [savingParcela, setSavingParcela] = useState(false)
  const [newParcela, setNewParcela] = useState({ numero: '', valor: '', status: 'a_receber' as 'recebido' | 'a_receber', previsao_recebimento: '' })

  const [editingParcelaId, setEditingParcelaId] = useState<string | null>(null)
  const [parcelaDraft, setParcelaDraft] = useState({ numero: '', valor: '', status: 'a_receber' as 'recebido' | 'a_receber', previsao_recebimento: '' })
  const [savingParcelaEdit, setSavingParcelaEdit] = useState(false)
  const [deletingParcelaId, setDeletingParcelaId] = useState<string | null>(null)

  const [showAllParcelas, setShowAllParcelas] = useState(false)

  const [addingSubFor, setAddingSubFor] = useState<string | null>(null)
  const [savingSub, setSavingSub] = useState(false)
  const [newSub, setNewSub] = useState({ descricao: '', valor: '', data: '' })

  const [confirmingRecebidoId, setConfirmingRecebidoId] = useState<string | null>(null)
  const [savingQuickRecebidoId, setSavingQuickRecebidoId] = useState<string | null>(null)

  const fetchParcelasGenRef = useRef(0)
  function fetchParcelas() {
    const gen = ++fetchParcelasGenRef.current
    setLoading(true)
    api.get<ParcelasListResponse>(`/api/v1/leads/${leadId}/parcelas`)
      .then(r => { if (fetchParcelasGenRef.current === gen) setData(r.data) })
      .catch(() => { if (fetchParcelasGenRef.current === gen) setData(null) })
      .finally(() => { if (fetchParcelasGenRef.current === gen) setLoading(false) })
  }

  useEffect(() => { fetchParcelas(); setShowAllParcelas(false); setConfirmingRecebidoId(null) }, [leadId])

  function startEditGeral() {
    setGeralDraft({
      titular: titularLabel === 'Não informado' ? '' : titularLabel,
      promotora: promotoraLabel === 'Não informado' ? '' : promotoraLabel,
      modalidade: modalidadeLabel === 'Não informado' ? '' : modalidadeLabel,
      operadora: operadoraLabel === 'Não informado' ? '' : operadoraLabel,
      categoria: categoriaLabel === 'Não informado' ? '' : categoriaLabel,
      data_venda: toDateInput(dataVendaRaw),
    })
    setEditingGeral(true)
  }

  function saveGeral() {
    setSavingGeral(true)
    api.post(`/api/v1/leads/${leadId}/receita`, {
      titular: geralDraft.titular.trim() || null,
      promotora: geralDraft.promotora.trim() || null,
      modalidade: geralDraft.modalidade.trim() || null,
      operadora: geralDraft.operadora.trim() || null,
      categoria: geralDraft.categoria.trim() || null,
      data_venda: geralDraft.data_venda || null,
    })
      .then(() => { setEditingGeral(false); onSaved(); fetchParcelas() })
      .finally(() => setSavingGeral(false))
  }

  function saveNewParcela() {
    if (!newParcela.valor.trim()) return
    setSavingParcela(true)
    api.post(`/api/v1/leads/${leadId}/parcelas`, {
      numero: newParcela.numero.trim() ? Number(newParcela.numero) : null,
      valor: parseBRNumber(newParcela.valor),
      status: newParcela.status,
      previsao_recebimento: newParcela.previsao_recebimento || null,
    })
      .then(() => { setAddingParcela(false); setNewParcela({ numero: '', valor: '', status: 'a_receber', previsao_recebimento: '' }); onSaved(); fetchParcelas() })
      .finally(() => setSavingParcela(false))
  }

  function startEditParcela(p: ParcelaItem) {
    setParcelaDraft({
      numero: p.numero != null ? String(p.numero) : '',
      valor: String(p.valor),
      status: p.status,
      previsao_recebimento: toDateInput(p.previsao_recebimento),
    })
    setEditingParcelaId(p.id)
  }

  function saveEditParcela() {
    if (!editingParcelaId) return
    setSavingParcelaEdit(true)
    api.patch(`/api/v1/leads/${leadId}/parcelas/${editingParcelaId}`, {
      numero: parcelaDraft.numero.trim() ? Number(parcelaDraft.numero) : null,
      valor: parseBRNumber(parcelaDraft.valor),
      status: parcelaDraft.status,
      previsao_recebimento: parcelaDraft.previsao_recebimento || null,
    })
      .then(() => { setEditingParcelaId(null); onSaved(); fetchParcelas() })
      .finally(() => setSavingParcelaEdit(false))
  }

  function quickMarkRecebido(id: string) {
    setSavingQuickRecebidoId(id)
    api.patch(`/api/v1/leads/${leadId}/parcelas/${id}`, { status: 'recebido' })
      .then(() => { setConfirmingRecebidoId(null); onSaved(); fetchParcelas() })
      .finally(() => setSavingQuickRecebidoId(null))
  }

  function saveSub(parent: ParcelaItem) {
    if (!newSub.descricao.trim() || !newSub.valor.trim() || !newSub.data) return
    setSavingSub(true)
    api.post(`/api/v1/leads/${leadId}/parcelas`, {
      numero: parent.numero,
      valor: parseBRNumber(newSub.valor),
      status: 'a_receber',
      previsao_recebimento: newSub.data,
      descricao: newSub.descricao.trim(),
    })
      .then(() => { setAddingSubFor(null); setNewSub({ descricao: '', valor: '', data: '' }); onSaved(); fetchParcelas() })
      .finally(() => setSavingSub(false))
  }

  function deleteParcela(id: string) {
    setDeletingParcelaId(id)
    api.delete(`/api/v1/leads/${leadId}/parcelas/${id}`)
      .then(() => { onSaved(); fetchParcelas() })
      .finally(() => setDeletingParcelaId(null))
  }

  const origem = data?.receita_origem ? ORIGEM_STYLE[data.receita_origem] : null
  const recebida = data?.receita_real_recebida ?? 0
  const aReceber = data?.receita_real_a_receber ?? 0
  const total = recebida + aReceber
  const pct = total > 0 ? Math.round(recebida / total * 100) : 0

  const isEmpty = total === 0
    && titularLabel === 'Não informado'
    && promotoraLabel === 'Não informado'
    && modalidadeLabel === 'Não informado'
    && operadoraLabel === 'Não informado'
    && categoriaLabel === 'Não informado'
    && dataVendaLabel === 'Não informado'
    && (!data || data.parcelas.length === 0)
  const collapsed = isEmpty && !editingGeral && !addingParcela

  const allParcelas = data?.parcelas ?? []
  const mains = allParcelas.filter(p => !p.descricao)
  const subsOf = (p: ParcelaItem) => allParcelas.filter(x => x.descricao && x.numero === p.numero)
  const orphanSubs = allParcelas.filter(x => x.descricao && !mains.some(m => m.numero === x.numero))
  const subInput = { fontSize: 12, padding: '4px 7px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-2)', minWidth: 0, boxSizing: 'border-box' as const }

  function renderSub(x: ParcelaItem) {
    const s = STATUS_STYLE[x.status]
    return (
      <div key={x.id} style={{ display: 'flex', alignItems: 'center', gap: 5, padding: '3px 10px 3px 4px', fontSize: 11.5 }}>
        <span style={{ color: 'var(--text-subtle)', flexShrink: 0 }}>↳</span>
        <span title={x.descricao ?? ''} style={{ flex: 1, minWidth: 0, color: 'var(--text-2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{x.descricao}</span>
        <span style={{ fontWeight: 600, color: 'var(--text-1)', whiteSpace: 'nowrap' }}>{fmtBRL(x.valor)}</span>
        {confirmingRecebidoId === x.id ? (
          <>
            <button onClick={() => quickMarkRecebido(x.id)} disabled={savingQuickRecebidoId === x.id} title="Confirmar recebimento" style={{ display: 'flex', border: 'none', background: 'var(--success)', color: '#fff', borderRadius: 5, padding: 2, cursor: 'pointer' }}><Check size={11} /></button>
            <button onClick={() => setConfirmingRecebidoId(null)} title="Cancelar" style={{ display: 'flex', border: 'none', background: 'var(--border-lt)', color: 'var(--text-subtle)', borderRadius: 5, padding: 2, cursor: 'pointer' }}><X size={11} /></button>
          </>
        ) : (
          <button
            onClick={() => x.status === 'a_receber' && setConfirmingRecebidoId(x.id)}
            title={x.status === 'a_receber' ? 'Marcar como recebida' : undefined}
            style={{ fontSize: 9.5, fontWeight: 600, color: s.color, background: s.bg, padding: '1px 6px', borderRadius: 99, border: 'none', cursor: x.status === 'a_receber' ? 'pointer' : 'default', flexShrink: 0 }}
          >
            {s.label}
          </button>
        )}
        <span style={{ fontSize: 10.5, color: 'var(--text-subtle)', whiteSpace: 'nowrap' }}>{x.previsao_recebimento ? fmtDateOnlyLiteral(x.previsao_recebimento) : '—'}</span>
        <button onClick={() => deleteParcela(x.id)} disabled={deletingParcelaId === x.id} title="Excluir" style={{ display: 'flex', color: 'var(--danger)', background: 'none', border: 'none', cursor: 'pointer', padding: 2, opacity: deletingParcelaId === x.id ? 0.5 : 1 }}>
          <Trash2 size={12} />
        </button>
      </div>
    )
  }

  function renderSubs(p: ParcelaItem) {
    return (
      <div style={{ marginLeft: 14, marginTop: -4, display: 'flex', flexDirection: 'column', gap: 2 }}>
        {subsOf(p).map(renderSub)}
        {addingSubFor === p.id ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, border: '1px dashed var(--border-in)', borderRadius: 7, padding: 8 }}>
            <input placeholder="Descrição (ex.: reajuste de comissão)" value={newSub.descricao} onChange={e => setNewSub(d => ({ ...d, descricao: e.target.value }))} autoFocus style={subInput} />
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
              <input placeholder="Valor" value={newSub.valor} onChange={e => setNewSub(d => ({ ...d, valor: e.target.value }))} style={subInput} />
              <input type="date" value={newSub.data} onChange={e => setNewSub(d => ({ ...d, data: e.target.value }))} style={subInput} />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
              <button onClick={() => setAddingSubFor(null)} style={{ fontSize: 11.5, color: 'var(--text-subtle)', background: 'none', border: 'none', cursor: 'pointer' }}>Cancelar</button>
              <button onClick={() => saveSub(p)} disabled={savingSub || !newSub.descricao.trim() || !newSub.valor.trim() || !newSub.data} style={{ fontSize: 11.5, color: 'var(--accent)', background: 'none', border: 'none', cursor: savingSub ? 'not-allowed' : 'pointer', fontWeight: 600 }}>
                {savingSub ? 'Salvando…' : 'Adicionar'}
              </button>
            </div>
          </div>
        ) : !locked && (
          <button
            onClick={() => { setAddingSubFor(p.id); setNewSub({ descricao: '', valor: '', data: '' }) }}
            style={{ alignSelf: 'flex-start', display: 'flex', alignItems: 'center', gap: 3, fontSize: 10.5, color: 'var(--text-subtle)', background: 'none', border: 'none', cursor: 'pointer', padding: '0 4px' }}
          >
            <Plus size={11} /> adicionar
          </button>
        )}
      </div>
    )
  }

  return (
    <SectionCard
      title="Receita"
      icon={Wallet}
      iconColor="#059669"
      action={
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          {origem && <Pill colors={origem}>{origem.label}</Pill>}
          {locked ? null : editingGeral ? (
            <div style={{ display: 'flex', gap: 10 }}>
              <button onClick={() => setEditingGeral(false)} style={{ fontSize: 12, color: 'var(--text-subtle)', background: 'none', border: 'none', cursor: 'pointer' }}>Cancelar</button>
              <button onClick={saveGeral} disabled={savingGeral} style={{ fontSize: 12, color: 'var(--accent)', background: 'none', border: 'none', cursor: savingGeral ? 'not-allowed' : 'pointer', fontWeight: 600 }}>
                {savingGeral ? 'Salvando…' : 'Salvar'}
              </button>
            </div>
          ) : (
            <EditPencil onClick={startEditGeral} title="Editar dados da venda" />
          )}
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        {(emissaoLabel || ativacaoLabel) && (
          <div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr auto 1fr auto 1fr', alignItems: 'start', gap: 6 }}>
              {([
                ['Entrada', entradaLabel, null],
                ['Emissão', emissaoLabel, 'data da venda'],
                ['Ativação', ativacaoLabel, null],
              ] as const).map(([rotulo, valor, nota], i) => (
                <Fragment key={rotulo}>
                  {i > 0 && <span style={{ color: 'var(--text-subtle)', fontSize: 12, marginTop: 16 }}>→</span>}
                  <div style={{ minWidth: 0 }}>
                    <FieldLabel>{rotulo}</FieldLabel>
                    <div style={{ fontSize: 13, fontWeight: i === 1 ? 700 : 500, color: valor ? 'var(--text-1)' : 'var(--text-subtle)', fontVariantNumeric: 'tabular-nums', marginTop: 2 }}>
                      {valor ?? '—'}
                    </div>
                    {nota && <div style={{ fontSize: 10.5, color: 'var(--text-subtle)', marginTop: 1 }}>{nota}</div>}
                  </div>
                </Fragment>
              ))}
            </div>
            <div style={{ height: 1, background: 'var(--border)', marginTop: 14 }} />
          </div>
        )}
        <LeadComissaoBloco leadId={leadId} refreshKey={`${data?.receita_real_recebida}|${data?.parcelas.length}|${emissaoLabel}`} />
        {collapsed ? (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
            <span style={{ fontSize: 12.5, color: 'var(--text-subtle)' }}>Nenhuma receita registrada ainda</span>
            <button
              onClick={() => setAddingParcela(true)}
              style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 11.5, fontWeight: 600, color: 'var(--accent)', background: 'none', border: 'none', cursor: 'pointer', flexShrink: 0 }}
            >
              <Plus size={13} /> Lançar parcela
            </button>
          </div>
        ) : (
        <>
        {total > 0 && (
          <div>
            <span style={{ fontSize: 10.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--text-3b)' }}>
              Total do negócio
            </span>
            <div style={{ fontSize: 19, fontWeight: 700, lineHeight: 1.1, letterSpacing: '-0.01em', color: 'var(--text-1)', fontVariantNumeric: 'tabular-nums', marginTop: 4 }}>
              {(() => { const [i, d] = fmtBRL(total).split(','); return <>{i}{d != null && <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-muted)' }}>,{d}</span>}</> })()}
            </div>
            <div style={{ height: 7, borderRadius: 99, background: 'var(--warning-weak)', overflow: 'hidden', marginTop: 12 }}>
              <div style={{ width: `${pct}%`, height: '100%', borderRadius: 99, background: 'var(--success)' }} />
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11.5, fontWeight: 600, marginTop: 7 }}>
              <span style={{ color: 'var(--success)' }}>{brl0(recebida)} recebido</span>
              <span style={{ color: 'var(--warning)' }}>{brl0(aReceber)} a receber</span>
            </div>
            <div style={{ height: 1, background: 'var(--border)', marginTop: 14 }} />
          </div>
        )}

        {editingGeral ? (
          <>
            <EditInput label="Titular do Contrato" value={geralDraft.titular} onChange={v => setGeralDraft(d => ({ ...d, titular: v }))} />
            <EditInput label="Promotora" value={geralDraft.promotora} onChange={v => setGeralDraft(d => ({ ...d, promotora: v }))} />
            <div className="flex flex-col gap-1">
              <FieldLabel>Modalidade</FieldLabel>
              <Combobox value={geralDraft.modalidade} onChange={v => setGeralDraft(d => ({ ...d, modalidade: v }))} options={modalidadeOptions} />
            </div>
            <EditInput label="Operadora" value={geralDraft.operadora} onChange={v => setGeralDraft(d => ({ ...d, operadora: v }))} />
            <EditInput label="Categoria" value={geralDraft.categoria} onChange={v => setGeralDraft(d => ({ ...d, categoria: v }))} />
            <div className="flex flex-col gap-1">
              <FieldLabel>Data da Venda</FieldLabel>
              <input
                type="date"
                value={geralDraft.data_venda}
                onChange={e => setGeralDraft(d => ({ ...d, data_venda: e.target.value }))}
                style={{ fontSize: 13, padding: '5px 8px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-2)', width: '100%', boxSizing: 'border-box' }}
              />
            </div>
          </>
        ) : (() => {
          const semDado = (v: string) => v === 'Não informado' || v === '—' || !v
          const trioVazio = semDado(promotoraLabel) && semDado(operadoraLabel) && semDado(categoriaLabel)
          return (
            <>
              <Field label="Titular do Contrato" value={titularLabel} />
              <Field label="Modalidade" value={modalidadeLabel} />
              {trioVazio ? (
                <Field label="Promotora · Operadora · Categoria" value="Não informado" />
              ) : (
                <>
                  {!semDado(promotoraLabel) && <Field label="Promotora" value={promotoraLabel} />}
                  {!semDado(operadoraLabel) && <Field label="Operadora" value={operadoraLabel} />}
                  {!semDado(categoriaLabel) && <Field label="Categoria" value={categoriaLabel} />}
                </>
              )}
              <Field label="Data da Venda" value={dataVendaLabel} />
            </>
          )
        })()}

        <div style={{ marginTop: 4, paddingTop: 14, borderTop: '1px solid var(--border-in)' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
            <p style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-3b)', textTransform: 'uppercase', letterSpacing: '0.05em', margin: 0 }}>
              Parcelas
            </p>
            {!addingParcela && (
              <button
                onClick={() => setAddingParcela(true)}
                style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 11.5, fontWeight: 600, color: 'var(--accent)', background: 'none', border: 'none', cursor: 'pointer' }}
              >
                <Plus size={13} /> Lançar parcela
              </button>
            )}
          </div>

          {loading ? (
            <p style={{ fontSize: 12, color: 'var(--text-subtle)' }}>Carregando…</p>
          ) : !data || allParcelas.length === 0 ? (
            <p style={{ fontSize: 12, color: 'var(--text-subtle)' }}>Nenhuma parcela lançada.</p>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {(showAllParcelas ? mains : mains.slice(0, PARCELAS_COLLAPSED_LIMIT)).map(p => <Fragment key={p.id}>{(() => {
                const s = STATUS_STYLE[p.status]
                if (editingParcelaId === p.id) {
                  return (
                    <div key={p.id} style={{ border: '1px solid var(--border-in)', borderRadius: 8, padding: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                        <EditInput label="Nº" value={parcelaDraft.numero} onChange={v => setParcelaDraft(d => ({ ...d, numero: v }))} />
                        <EditInput label="Valor" value={parcelaDraft.valor} onChange={v => setParcelaDraft(d => ({ ...d, valor: v }))} />
                      </div>
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                        <select
                          value={parcelaDraft.status}
                          onChange={e => setParcelaDraft(d => ({ ...d, status: e.target.value as 'recebido' | 'a_receber' }))}
                          style={{ fontSize: 12.5, padding: '5px 8px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-2)' }}
                        >
                          <option value="a_receber">A Receber</option>
                          <option value="recebido">Recebido</option>
                        </select>
                        <input
                          type="date"
                          value={parcelaDraft.previsao_recebimento}
                          onChange={e => setParcelaDraft(d => ({ ...d, previsao_recebimento: e.target.value }))}
                          style={{ fontSize: 12.5, padding: '5px 8px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-2)' }}
                        />
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
                        <button onClick={() => setEditingParcelaId(null)} style={{ fontSize: 12, color: 'var(--text-subtle)', background: 'none', border: 'none', cursor: 'pointer' }}>Cancelar</button>
                        <button onClick={saveEditParcela} disabled={savingParcelaEdit} style={{ fontSize: 12, color: 'var(--accent)', background: 'none', border: 'none', cursor: savingParcelaEdit ? 'not-allowed' : 'pointer', fontWeight: 600 }}>
                          {savingParcelaEdit ? 'Salvando…' : 'Salvar'}
                        </button>
                      </div>
                    </div>
                  )
                }
                if (confirmingRecebidoId === p.id) {
                  const savingQuick = savingQuickRecebidoId === p.id
                  return (
                    <div key={p.id} style={{ display: 'flex', alignItems: 'center', gap: 8, border: '1px solid var(--border-lt)', background: s.bg, borderRadius: 8, padding: '8px 10px' }}>
                      <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--text-muted)', width: 20, flexShrink: 0 }}>{p.numero ?? '—'}</span>
                      <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-1)' }}>{fmtBRL(p.valor)}</span>
                      <span style={{ flex: 1, fontSize: 11.5, fontWeight: 500, color: 'var(--text-2)' }}>Marcar como recebida?</span>
                      <button
                        onClick={() => quickMarkRecebido(p.id)}
                        disabled={savingQuick}
                        title="Confirmar recebimento"
                        style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', width: 24, height: 24, borderRadius: 6, border: 'none', background: 'var(--success)', color: '#fff', cursor: savingQuick ? 'not-allowed' : 'pointer', opacity: savingQuick ? 0.6 : 1, flexShrink: 0 }}
                      >
                        <Check size={13} />
                      </button>
                      <button
                        onClick={() => setConfirmingRecebidoId(null)}
                        disabled={savingQuick}
                        title="Cancelar"
                        style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', width: 24, height: 24, borderRadius: 6, border: 'none', background: 'var(--border-lt)', color: 'var(--text-subtle)', cursor: savingQuick ? 'not-allowed' : 'pointer', flexShrink: 0 }}
                      >
                        <X size={13} />
                      </button>
                    </div>
                  )
                }
                return (
                  <div key={p.id} style={{ display: 'flex', alignItems: 'center', gap: 5, border: '1px solid var(--border-lt)', borderRadius: 8, padding: '8px 10px' }}>
                    <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--text-muted)', width: 14, flexShrink: 0 }}>{p.numero ?? '—'}</span>
                    <span style={{ flex: 1, fontSize: 13, fontWeight: 600, color: 'var(--text-1)', whiteSpace: 'nowrap' }}>{fmtBRL(p.valor)}</span>
                    {p.status === 'a_receber' ? (
                      <button
                        onClick={() => setConfirmingRecebidoId(p.id)}
                        title="Marcar como recebida"
                        style={{ fontSize: 10, fontWeight: 600, color: s.color, background: s.bg, padding: '2px 7px', borderRadius: 99, flexShrink: 0, minWidth: 56, textAlign: 'center', border: 'none', cursor: 'pointer' }}
                      >
                        {s.label}
                      </button>
                    ) : (
                      <span style={{ fontSize: 10, fontWeight: 600, color: s.color, background: s.bg, padding: '2px 7px', borderRadius: 99, flexShrink: 0, minWidth: 56, textAlign: 'center' }}>{s.label}</span>
                    )}
                    <div style={{ display: 'flex', alignItems: 'center', gap: 2, flexShrink: 0 }}>
                      <span style={{ fontSize: 10.5, color: 'var(--text-subtle)', flexShrink: 0, minWidth: 42, textAlign: 'right', whiteSpace: 'nowrap' }}>
                        {p.previsao_recebimento ? fmtDateOnlyLiteral(p.previsao_recebimento) : '—'}
                      </span>
                      <button onClick={() => startEditParcela(p)} style={{ display: 'flex', color: 'var(--text-subtle)', background: 'none', border: 'none', cursor: 'pointer', padding: 2 }}>
                        <Pencil size={13} />
                      </button>
                      <button
                        onClick={() => deleteParcela(p.id)}
                        disabled={deletingParcelaId === p.id}
                        style={{ display: 'flex', color: 'var(--danger)', background: 'none', border: 'none', cursor: deletingParcelaId === p.id ? 'not-allowed' : 'pointer', padding: 2, opacity: deletingParcelaId === p.id ? 0.5 : 1 }}
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </div>
                )
              })()}{renderSubs(p)}</Fragment>)}
              {orphanSubs.map(renderSub)}
            </div>
          )}

          {mains.length > PARCELAS_COLLAPSED_LIMIT && (
            <button
              onClick={() => setShowAllParcelas(v => !v)}
              style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 6, width: '100%', marginTop: 4, padding: '8px 0 2px', fontSize: 12, fontWeight: 600, color: 'var(--accent)', background: 'none', border: 'none', cursor: 'pointer' }}
            >
              {showAllParcelas ? 'Ver menos' : `Ver mais ${mains.length - PARCELAS_COLLAPSED_LIMIT} parcelas`}
              <ChevronDown size={13} style={{ transform: showAllParcelas ? 'rotate(180deg)' : 'none', transition: 'transform 180ms ease' }} />
            </button>
          )}

          {addingParcela && (
            <div style={{ marginTop: 10, border: '1px solid var(--border-in)', borderRadius: 8, padding: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                <EditInput label="Nº (opcional)" value={newParcela.numero} onChange={v => setNewParcela(d => ({ ...d, numero: v }))} />
                <EditInput label="Valor" value={newParcela.valor} onChange={v => setNewParcela(d => ({ ...d, valor: v }))} />
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                <select
                  value={newParcela.status}
                  onChange={e => setNewParcela(d => ({ ...d, status: e.target.value as 'recebido' | 'a_receber' }))}
                  style={{ fontSize: 12.5, padding: '5px 8px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-2)' }}
                >
                  <option value="a_receber">A Receber</option>
                  <option value="recebido">Recebido</option>
                </select>
                <input
                  type="date"
                  value={newParcela.previsao_recebimento}
                  onChange={e => setNewParcela(d => ({ ...d, previsao_recebimento: e.target.value }))}
                  style={{ fontSize: 12.5, padding: '5px 8px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg-input)', color: 'var(--text-2)' }}
                />
              </div>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
                <button onClick={() => setAddingParcela(false)} style={{ fontSize: 12, color: 'var(--text-subtle)', background: 'none', border: 'none', cursor: 'pointer' }}>Cancelar</button>
                <button onClick={saveNewParcela} disabled={savingParcela || !newParcela.valor.trim()} style={{ fontSize: 12, color: 'var(--accent)', background: 'none', border: 'none', cursor: savingParcela ? 'not-allowed' : 'pointer', fontWeight: 600 }}>
                  {savingParcela ? 'Salvando…' : 'Lançar'}
                </button>
              </div>
            </div>
          )}
        </div>
        </>
        )}
      </div>
    </SectionCard>
  )
}
