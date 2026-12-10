"""Equivalencia de nomes pro comissionamento (promotora, operadora, modalidade).

A planilha da Simone, a janela de emissao e as regras nem sempre escrevem igual
("VIVA SAUDE", "viva saúde", "Viva Saúde"). Dois nomes sao o mesmo quando a
`chave` bate: sem acento, minusculo, so letras e numeros. O que a chave sozinha
nao resolve (apelido, sigla, erro de digitacao) vai nos ALIASES abaixo:
variacao -> nome oficial, os dois escritos como chave. Nome novo apareceu
diferente? Adicionar uma linha aqui.
"""
import re
import unicodedata

PROMOTORA_ALIASES = {
    "vidasaude": "vivasaude",
    # Multinotas Hapvida/NDI = Multinotas NotreDame (confirmado em 10/12/2026)
    "multinotasndi": "multinotashapvidandi",
    "multinotasgndi": "multinotashapvidandi",
    "multinotasnotredame": "multinotashapvidandi",
    "multinotasnotredameintermedica": "multinotashapvidandi",
    "multinotashapvida": "multinotashapvidandi",
    "multinotashapvidanotredame": "multinotashapvidandi",
}

OPERADORA_ALIASES = {
    "ndi": "notredame",
    "gndi": "notredame",
    "notredameintermedica": "notredame",
    "intermedica": "notredame",
}

MODALIDADE_ALIASES = {
    "odontologico": "odonto",
    "odontopj": "odontopme",
}


def chave(nome: str | None) -> str:
    s = unicodedata.normalize("NFKD", nome or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]", "", s)


def chave_canonica(nome: str | None, aliases: dict[str, str]) -> str:
    k = chave(nome)
    return aliases.get(k, k)


def resolver(nome: str | None, oficiais, aliases: dict[str, str]) -> str | None:
    """Nome oficial (da lista `oficiais`) equivalente a `nome`, ou None."""
    alvo = chave_canonica(nome, aliases)
    if not alvo:
        return None
    for o in oficiais:
        if chave_canonica(o, aliases) == alvo:
            return o
    return None


def _apresentavel(nome: str) -> tuple:
    # entre grafias do mesmo nome, prefere a "bem escrita": nem tudo maiusculo nem
    # tudo minusculo, com acento, e por fim a mais longa
    return (nome != nome.upper() and nome != nome.lower(), nome != chave(nome), len(nome))


def unificar(nomes, preferidos=(), aliases: dict[str, str] = PROMOTORA_ALIASES) -> list[str]:
    """Uma grafia por nome. `preferidos` (ex.: os que ja tem regra) ganham sempre."""
    por_chave: dict[str, str] = {}
    for n in preferidos:
        por_chave.setdefault(chave_canonica(n, aliases), n)
    fixas = set(por_chave)
    for n in nomes:
        n = (n or "").strip()
        k = chave_canonica(n, aliases)
        if not k or k in fixas:
            continue
        atual = por_chave.get(k)
        if atual is None or _apresentavel(n) > _apresentavel(atual):
            por_chave[k] = n
    return sorted(por_chave.values(), key=str.casefold)
