"""Validador determinístico de montos en USD: el borrador solo puede citar los del catálogo."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

UNVERIFIED_PRICE_REASON = "precio_no_verificado"

# Miles con espacio (`1 200`) o dígitos con `.`/`,`; no incluye la puntuación final.
_NUMBER = r"(?:\d{1,3}(?: \d{3})+(?!\d)(?:[.,]\d{1,2}(?!\d))?|\d+(?:[.,]\d+)*)"
_THOUSAND = r"(?:[ \t]*(?P<{name}>mil)\b)?"
_AMOUNT_RE = re.compile(
    rf"(?:US\$|USD[ \t]*\$?|\$)[ \t]*(?P<prefixed>{_NUMBER}){_THOUSAND.format(name='mil_a')}"
    rf"|(?<!\d)(?<!\d[.,])(?P<suffixed>{_NUMBER}){_THOUSAND.format(name='mil_b')}"
    r"(?:[ \t]*(?:de[ \t]+)?(?:USD|US\$|d[oó]lar(?:es)?)(?!\w)|\$(?![ \t]*\d))",
    re.IGNORECASE,
)


def _to_decimal(raw: str) -> Decimal:
    """Interpreta `1,200.50`, `1.200,50`, `1,200`, `1.200`, `1 200` y `100.0`."""
    number = raw.replace(" ", "")
    separators = [ch for ch in number if ch in ".,"]
    if not separators:
        return Decimal(number)
    last = separators[-1]
    decimals = number.rpartition(last)[2]
    # Un único tipo de separador es de miles si se repite o lo siguen 3 dígitos.
    only_thousands = len(set(separators)) == 1 and (len(separators) > 1 or len(decimals) == 3)
    if only_thousands:
        return Decimal(re.sub(r"[.,]", "", number))
    integer = re.sub(r"[.,]", "", number.rpartition(last)[0])
    return Decimal(f"{integer}.{decimals}")


def extract_usd_amounts(text: str) -> set[Decimal]:
    """Extrae los montos en USD de un texto, normalizados (`100.0 == 100`)."""
    # NFKC unifica acentos, espacios duros y símbolos; se quita el énfasis de WhatsApp (`$*100*`).
    clean = unicodedata.normalize("NFKC", text)
    clean = re.sub(r"[*_~`]", "", clean)
    amounts: set[Decimal] = set()
    for match in _AMOUNT_RE.finditer(clean):
        value = _to_decimal(match["prefixed"] or match["suffixed"])
        amounts.add(value * 1000 if match["mil_a"] or match["mil_b"] else value)
    return amounts


def _pricing_amounts(value: Any, key: str = "") -> Iterator[Decimal]:
    """Recorre `pricing`: campos numéricos `*_usd` y montos dentro de sus textos."""
    if isinstance(value, dict):
        for child_key, child in value.items():
            yield from _pricing_amounts(child, child_key)
    elif isinstance(value, list):
        for child in value:
            yield from _pricing_amounts(child, key)
    elif isinstance(value, str):
        yield from extract_usd_amounts(value)
    elif isinstance(value, (int, float)) and key.endswith("_usd"):
        yield Decimal(str(value))


def allowed_usd_amounts(
    program: dict[str, Any] | None,
    rag_chunks: list[dict[str, Any]],
) -> set[Decimal]:
    """Montos publicados para el programa respondido.

    Se descartan chunks de otros programas: un precio real pero ajeno también es un error.
    """
    allowed = set(_pricing_amounts((program or {}).get("pricing") or {}))
    for chunk in rag_chunks:
        if program is None or chunk.get("program_id") == program["program_id"]:
            allowed |= extract_usd_amounts(chunk.get("text", ""))
    return allowed


def find_unverified_amounts(
    reply_text: str,
    *,
    program: dict[str, Any] | None,
    rag_chunks: list[dict[str, Any]],
) -> list[str]:
    """Devuelve los montos del borrador sin respaldo en el catálogo, ordenados (`$4,500`)."""
    unverified = extract_usd_amounts(reply_text) - allowed_usd_amounts(program, rag_chunks)
    return [
        f"${amount:,.0f}" if amount == amount.to_integral_value() else f"${amount:,}"
        for amount in sorted(unverified)
    ]
