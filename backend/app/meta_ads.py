"""Gasto das campanhas da Meta (Marketing API, insights por campanha).

Token de um usuário do sistema da BM (permissão ads_read) em META_ADS_TOKEN e a
conta em META_AD_ACCOUNT_ID (act_...). Consulta na hora, com cache de 30 min
por período; sem token ou com erro na API devolve None e a tela esconde a faixa.
"""
import json
import logging
import os
import re
import time
import unicodedata
from datetime import date

import httpx

logger = logging.getLogger(__name__)

_GRAPH = "https://graph.facebook.com/v22.0"
_TTL = 30 * 60
_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}


def gasto_por_campanha(inicio: date, fim: date) -> list[dict] | None:
    """[{"id", "nome", "valor"}] das campanhas com gasto no período, ou None."""
    token, conta = os.getenv("META_ADS_TOKEN"), os.getenv("META_AD_ACCOUNT_ID")
    if not token or not conta:
        return None
    chave = (inicio.isoformat(), fim.isoformat())
    hit = _cache.get(chave)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    params = {
        "level": "campaign", "fields": "campaign_id,campaign_name,spend", "limit": 200,
        "time_range": json.dumps({"since": chave[0], "until": chave[1]}),
    }
    out: list[dict] = []
    url: str | None = f"{_GRAPH}/{conta}/insights"
    try:
        with httpx.Client(timeout=15) as cli:
            while url:
                r = cli.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
                r.raise_for_status()
                body = r.json()
                for x in body.get("data", []):
                    out.append({"id": x.get("campaign_id"), "nome": x.get("campaign_name") or "", "valor": float(x.get("spend") or 0)})
                url = (body.get("paging") or {}).get("next")
                params = None  # o "next" já traz os parâmetros
    except Exception as exc:  # token vencido, rede, limite da API
        logger.warning("Meta insights falhou (%s a %s): %s", chave[0], chave[1], exc)
        return hit[1] if hit else None
    _cache[chave] = (time.time(), out)
    return out


def _tokens(s: str) -> set[str]:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return {t for t in re.findall(r"[a-z0-9]+", s) if not t.isdigit()}


def casar(nome_meta: str, campanhas: list[str]) -> str | None:
    """Campanha da Meta -> nosso ponto. "[LAKS] - [CADASTROS | NATIVO] [BH SULAMÉRICA | 04/11/26]"
    usa o último colchete antes do "|" ({bh, sulamerica}) e casa com o ponto que tem todas
    essas palavras ("Meta SulAmerica - BH"). Só casa se for um único ponto."""
    grupos = re.findall(r"\[([^\]]*)\]", nome_meta)
    alvo = _tokens(grupos[-1].split("|")[0] if grupos else nome_meta)
    if not alvo:
        return None
    achados = [c for c in campanhas if alvo <= _tokens(c)]
    return achados[0] if len(achados) == 1 else None
