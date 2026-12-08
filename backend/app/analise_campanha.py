"""Análise da campanha (Equipe > Tráfego pago > Análise da campanha).

Funil por campanha (MQL -> SQL -> cotação -> em andamento -> venda), onde os leads
estão hoje e a causa real dos cancelamentos.

A causa do cancelamento vem do motivo da ficha quando ele é específico
("Contratou com outro corretor", "Carência / tratamento em andamento"...). Quando o
motivo é genérico ("Sem retorno", "Declinou", "Sem interesse"...), a causa é lida nas
anotações da atendente por palavras-chave. A leitura por anotação é aproximada:
cobre o jeito como a equipe escreve hoje.
"""
import re
from collections import defaultdict
from typing import Iterable, Optional

# Anotações automáticas do sistema (não contam como contato da atendente)
NOTA_SISTEMA = re.compile(
    r"^\s*(Renutrição atribuída|Lead retrabalhado|Lead atribuído|Lead transferido|Ficha editada|"
    r"Respostas do formulário|📋|Tipo de Contratação|Veio de um clique|⚠️)",
    re.IGNORECASE,
)

# Anotação que mostra conversa com o cliente (e não só tentativa)
_CONVERSA = re.compile(
    r"falei com|conversei|disse|contou|pediu|achou|possui|atualmente|ser[aá] para|estou falando|"
    r"aguardando (os )?dados|gostaria|prefer|informou|respondeu|entrou em contato|me passou|enviou os dados",
    re.IGNORECASE,
)
_SEM_CONTATO = re.compile(
    r"n[aã]o (retornou|respondeu|atendeu)|parou de responder|chamada falhou|caixa post|correio de vo",
    re.IGNORECASE,
)


# Sinal forte de contato: vale mesmo se a mesma anotação fala de caixa postal
_CONVERSA_FORTE = re.compile(
    r"falei com|conversei|vai me (encaminhar|enviar|mandar|passar)|me (mandou|enviou|passou)|"
    r"manda uma informa|est[aá] em (um )?atendimento",
    re.IGNORECASE,
)


def eh_conversa(texto: str) -> bool:
    if _CONVERSA_FORTE.search(texto):
        return True
    return bool(_CONVERSA.search(texto)) and not _SEM_CONTATO.search(texto)


# --- causa do cancelamento -------------------------------------------------

GRUPOS = {
    "Nunca conseguimos falar": "Contato",
    "Parou de responder na qualificação": "Contato",
    "Contato inválido": "Contato",
    "Sumiu depois da cotação": "Contato",
    "Finalizado automaticamente": "Contato",
    "Desistiu / sem interesse no momento": "Decisão do cliente",
    "Adiou a decisão": "Decisão do cliente",
    "Ganhou plano pela empresa": "Decisão do cliente",
    "Só queria ajustar o plano atual": "Decisão do cliente",
    "Sem perfil / fora da área": "Perfil do lead",
    "Preço / rede": "Preço, rede e carência",
    "Condição de saúde / carência": "Preço, rede e carência",
    "Já fechou com outro": "Concorrência",
    "Atendimento automático": "Nosso atendimento",
}

# Motivo da ficha que já diz a causa (comparação sem acento/caixa)
_MOTIVO_DIRETO = {
    "trocou de numero": "Contato inválido",
    "contato invalido": "Contato inválido",
    "contratou com outro corretor": "Já fechou com outro",
    "ja fechou com outro corretor": "Já fechou com outro",
    "carencia / tratamento em andamento": "Condição de saúde / carência",
    "ganhou plano pela empresa": "Ganhou plano pela empresa",
    "adiou a decisao": "Adiou a decisão",
    "rede / hospital de preferencia": "Preço / rede",
    "localizacao": "Sem perfil / fora da área",
    "sem perfil": "Sem perfil / fora da área",
    "finalizado automaticamente": "Finalizado automaticamente",
}

_R = lambda p: re.compile(p, re.IGNORECASE)
_INVALIDO = _R(r"telefone (est[aá] |[eé] )?(incorreto|errado|inexistente|inv[aá]lido)|n[uú]mero (errado|incorreto|inexistente|inv[aá]lido)|n[aã]o conhece|trocou de n[uú]mero|n[aã]o foi encontrado")
_OUTRO = _R(r"outro corretor|outra corretora|outra operadora|j[aá] (contratou|fechou|assinou)|contratou (com|diretamente)|fechou com")
_IA = _R(r"\bIA\b|rob[oô]|atendimento autom[aá]tico")
_AJUSTE = _R(r"upgrade|s[oó] (deseja|quer) (fazer|incluir|trocar)")
_SAUDE = _R(r"car[eê]ncia|esclerose|autis|tratamento|terapia|doen[cç]a|medica[cç]|cirurgia|gestante|gr[aá]vida")
_EMPRESA = _R(r"pela empresa|novo emprego|emprego novo|mudou de emprego|empresa (vai|ir[aá]) (pagar|custear)|plano (corporativo|empresarial) do trabalho")
_ADIOU = _R(r"parecer|por ora|n[aã]o vai contratar agora|n[aã]o ir[aá] (mais )?trocar|mais (pra|para) frente|ano que vem|in[ií]cio do ano|s[oó] em (janeiro|fevereiro|mar[cç]o)")
_DESISTIU = _R(r"n[aã]o (est[aá] |esta )?(mais )?interessad|n[aã]o (possui|tem) (mais )?interesse|sem interesse|desistiu")
_PRECO = _R(r"\bcaros?\b|pre[cç]o alto|valor(es)? (alto|muito)|acima do (valor|or[cç]amento)|fora do or[cç]amento|pagar (no m[aá]ximo|menos|at[eé])|n[aã]o cabe no")

_ACENTOS = str.maketrans("áàâãéêíóôõúç", "aaaaeeiooouc")


def _norm(s: Optional[str]) -> str:
    return (s or "").strip().lower().translate(_ACENTOS)


def classificar_cancelamento(apos_cotacao: bool, motivo: Optional[str], notas: list[str]) -> str:
    """Causa real de um lead cancelado. `notas`: anotações da atendente, da mais
    recente para a mais antiga (sem as automáticas do sistema)."""
    direto = _MOTIVO_DIRETO.get(_norm(motivo))
    if direto:
        return direto
    txt = " || ".join(notas)
    m = _norm(motivo)
    if apos_cotacao:
        for rx, causa in ((_SAUDE, "Condição de saúde / carência"), (_EMPRESA, "Ganhou plano pela empresa"),
                          (_OUTRO, "Já fechou com outro")):
            if rx.search(txt):
                return causa
        if m == "preco":
            return "Preço / rede"
        if _ADIOU.search(txt):
            return "Adiou a decisão"
        if _PRECO.search(txt):
            return "Preço / rede"
        if m in ("declinou", "sem interesse") or _DESISTIU.search(txt):
            return "Desistiu / sem interesse no momento"
        return "Sumiu depois da cotação"
    for rx, causa in ((_INVALIDO, "Contato inválido"), (_OUTRO, "Já fechou com outro"), (_ADIOU, "Adiou a decisão"),
                      (_AJUSTE, "Só queria ajustar o plano atual"), (_IA, "Atendimento automático"),
                      (_DESISTIU, "Desistiu / sem interesse no momento")):
        if rx.search(txt):
            return causa
    if m == "preco":
        return "Preço / rede"
    if m in ("declinou", "sem interesse"):
        return "Desistiu / sem interesse no momento"
    if any(eh_conversa(n) for n in notas):
        return "Parou de responder na qualificação"
    return "Nunca conseguimos falar"


# --- agregação ---------------------------------------------------------------

PROPOSTA_ABERTA = {"proposta", "proposal_sent", "negociacao", "pendencia", "documentacao_pendente"}
CANCELADO = "sale_not_performed"
STATUS_GRUPOS = ["Novo", "Em atendimento, sem cotação", "Proposta enviada", "Retorno após a cotação", "Venda", "Cancelado"]

FUNIL_CAMPOS = [
    "leads", "mql", "uma_vida", "sql", "cotacoes", "andamento", "andamento_proposta", "andamento_retorno",
    "negociacao", "vendas", "cancelados", "cancelados_antes", "cancelados_apos", "vendas_canceladas",
]


def _vazio(nome: str) -> dict:
    d = {k: 0 for k in FUNIL_CAMPOS}
    d.update({"nome": nome, "valor_andamento": 0.0, "status": {g: 0 for g in STATUS_GRUPOS}})
    return d


def agregar(leads: Iterable[dict], venda_statuses: set[str], sql_por_cotacao: bool = False) -> dict:
    """`leads`: dicts com campanha, status, vidas, valor, vendido (bool), estorno (bool),
    cotou (bool: passou por Proposta), notas (lista, mais recente primeiro),
    motivo, dias_ate_cancelar, temperatura (perception); opcional `id` -- quem tem id volta em `marcas` (etapas do
    funil em que o lead conta + causa do cancelamento), para a tela listar os leads.
    `sql_por_cotacao` (Orgânico): SQL = recebeu cotação, mesmo que tenha voltado de status
    ou cancelado depois -- sem a regra de conversa."""
    camps: dict[str, dict] = {}
    marcas: list[dict] = []
    canc = defaultdict(lambda: defaultdict(int))  # (fase, causa) -> campanha -> n
    esforco = defaultdict(lambda: [0, 0, 0.0])    # causa -> [n, notas, dias]
    for l in leads:
        c = camps.setdefault(l["campanha"], _vazio(l["campanha"]))
        st = (l["status"] or "").strip().lower()
        cotou, vidas = l["cotou"], l["vidas"]
        conversou = any(eh_conversa(n) for n in l["notas"])
        cancelado = st == CANCELADO
        vendido = (st in venda_statuses or st == "emissao" or l["vendido"]) and not cancelado
        etapas = ["leads"]
        causa = fase = None
        if vidas is not None and vidas >= 2:
            etapas.append("mql")
        elif vidas == 1:
            etapas.append("uma_vida")
        if cotou or (not sql_por_cotacao and conversou and not cancelado):
            etapas.append("sql")
        if cotou:
            etapas.append("cotacoes")
        if l["estorno"]:
            etapas.append("vendas_canceladas")
        # em negociação = lead Quente ainda em aberto (nem cancelado nem vendido)
        if not cancelado and not vendido and (l.get("temperatura") or "").strip().lower() == "quente":
            etapas.append("negociacao")
        if cancelado:
            grupo = "Cancelado"
            etapas += ["cancelados", "cancelados_apos" if cotou else "cancelados_antes"]
            causa = classificar_cancelamento(cotou, l["motivo"], l["notas"])
            fase = "Após a cotação" if cotou else "Antes da cotação"
            canc[(fase, causa)][l["campanha"]] += 1
            e = esforco[causa]
            e[0] += 1; e[1] += len(l["notas"]); e[2] += l["dias_ate_cancelar"] or 0
        elif vendido:
            grupo = "Venda"
            etapas.append("vendas")
        elif cotou:
            c["valor_andamento"] += float(l["valor"] or 0)
            if st in PROPOSTA_ABERTA:
                grupo = "Proposta enviada"; etapas += ["andamento", "andamento_proposta"]
            else:
                grupo = "Retorno após a cotação"; etapas += ["andamento", "andamento_retorno"]
        elif st in ("", "novo", "new", "pending"):
            grupo = "Novo"
        else:
            grupo = "Em atendimento, sem cotação"
        c["status"][grupo] += 1
        for k in etapas:
            c[k] += 1
        if l.get("id") is not None:
            marcas.append({"id": l["id"], "campanha": l["campanha"], "etapas": etapas, "situacao": grupo, "fase": fase, "causa": causa})

    campanhas = sorted(camps.values(), key=lambda x: -x["leads"])
    total = _vazio("Todas")
    for x in campanhas:
        for k in FUNIL_CAMPOS:
            total[k] += x[k]
        total["valor_andamento"] += x["valor_andamento"]
        for g in STATUS_GRUPOS:
            total["status"][g] += x["status"][g]
    for x in campanhas + [total]:
        x["valor_andamento"] = round(x["valor_andamento"], 2)

    ordem = {"Antes da cotação": 0, "Após a cotação": 1}
    cancelamentos = sorted(
        ({"fase": f, "causa": causa, "grupo": GRUPOS.get(causa, "Contato"), "por_campanha": dict(pc), "total": sum(pc.values())}
         for (f, causa), pc in canc.items()),
        key=lambda r: (ordem[r["fase"]], -r["total"]),
    )
    esf = {k: {"leads": n, "media_tentativas": round(t / n, 1), "media_dias": round(d / n, 1)} for k, (n, t, d) in esforco.items()}
    return {"campanhas": campanhas, "total": total, "cancelamentos": cancelamentos, "esforco": esf, "marcas": marcas}
