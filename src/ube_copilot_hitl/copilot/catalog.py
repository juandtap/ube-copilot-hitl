"""Base de conocimiento local: `programs`, RAG híbrido (BM25 + TF coseno) y estilo."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_STOPWORDS = frozenset(
    {
        "de",
        "la",
        "el",
        "en",
        "y",
        "a",
        "los",
        "las",
        "del",
        "un",
        "una",
        "unos",
        "unas",
        "por",
        "para",
        "con",
        "que",
        "es",
        "me",
        "quiero",
        "info",
        "informacion",
        "hola",
        "buenas",
        "sobre",
        "tienen",
        "hay",
        "cual",
        "como",
        "cuanto",
        "cuesta",
        "precio",
        "vale",
        "mi",
        "su",
        "se",
        "al",
        "o",
        "si",
        "no",
    }
)


def normalize_for_search(value: str) -> str:
    """Normaliza acentos y símbolos para búsqueda léxica."""
    decomposed = unicodedata.normalize("NFKD", value.lower())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", without_accents)).strip()


def tokenize(value: str) -> list[str]:
    """Tokeniza texto normalizado removiendo stopwords frecuentes."""
    tokens = normalize_for_search(value).split()
    filtered = [tok for tok in tokens if tok not in _STOPWORDS and len(tok) > 1]
    return filtered or tokens


def _cosine_similarity(vec_a: Counter[str], vec_b: Counter[str]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    common = set(vec_a) & set(vec_b)
    if not common:
        return 0.0
    dot = sum(vec_a[t] * vec_b[t] for t in common)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _format_usd(value: float | int | None) -> str | None:
    if value is None:
        return None
    val = float(value)
    if val.is_integer():
        return f"${int(val):,}"
    return f"${val:,.2f}"


@dataclass(slots=True)
class RankedChunk:
    chunk: dict[str, Any]
    score: float


_PRICE_QUERY_RE = re.compile(
    r"\b(precios?|cuestan?|costos?|costar\w*|cuanto|valor(?:es)?|vale|inversion|cuotas?|"
    r"mensualidad(?:es)?|aranceles?|matricula|inscripcion|descuentos?|pronto pago|contado|"
    r"financia\w*|pagos?|pagar|total)\b"
)


def is_price_query(text: str) -> bool:
    """Indica si el lead pregunta por precio, inversión, costos o formas de pago."""
    return bool(_PRICE_QUERY_RE.search(normalize_for_search(text)))


# Rubros que el lead puede pedir por nombre y campos de `pricing` que los publican.
_PRICE_ITEMS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"\binscripcion"), ("inscription_usd",)),
    (re.compile(r"\bpreuniversitario"), ("preuniversitario_usd",)),
    (re.compile(r"\bmatricula"), ("enrollment_usd",)),
    (re.compile(r"\b(?:cuotas?|mensual)"), ("monthly_fee_usd", "installment_options")),
    (
        re.compile(r"\b(?:descuentos?|pronto pago)"),
        ("discounts_text", "monthly_fee_early_payment_usd"),
    ),
    (re.compile(r"\bcontado"), ("cash_total_usd",)),
    (re.compile(r"\btotal"), ("program_total_usd", "program_total_itb_usd")),
)


def has_published_price_evidence(program: dict[str, Any] | None, query: str) -> bool:
    """Indica si `pricing`/`raw_pricing_text` cubre la consulta de precio del lead.

    Es falso si pide por nombre un rubro no publicado (p. ej. el total de una carrera
    cuyo `program_total_usd` es `null`).
    """
    pricing = (program or {}).get("pricing") or {}
    raw = normalize_for_search(pricing.get("raw_pricing_text") or "")
    if not raw or not is_price_query(query):
        return False
    norm_q = normalize_for_search(query)
    return all(
        pattern.search(raw) or any(pricing.get(field) for field in fields)
        for pattern, fields in _PRICE_ITEMS
        if pattern.search(norm_q)
    )


def extract_pricing_note(pricing: dict[str, Any], label: str) -> str | None:
    """Extrae completa la nota `label: ...` de `raw_pricing_text`, uniendo líneas partidas.

    `discounts_text` puede venir cortado en el salto de línea del PDF; el texto crudo no.
    """
    match = re.search(
        rf"^{label}:.*(?:\n[a-záéíóúñ(].*)*",
        pricing.get("raw_pricing_text") or "",
        re.MULTILINE,
    )
    return " ".join(match.group(0).split()) if match else None


class CatalogKnowledgeBase:
    """Carga los artefactos procesados del catálogo UBE sin mezclar guiones en precios."""

    def __init__(
        self,
        *,
        programs: list[dict[str, Any]],
        chunks: list[dict[str, Any]],
        style_scripts: list[dict[str, Any]],
        version_tag: str = "",
    ) -> None:
        self.version_tag = version_tag
        self.programs = programs
        self.programs_by_id: dict[str, dict[str, Any]] = {p["program_id"]: p for p in programs}
        self.chunks = chunks
        # Guiones finales: estrictamente solo referencia de estilo.
        self.style_scripts = [
            s
            for s in style_scripts
            if s.get("usage") == "style_reference_only" and not s.get("indexed_for_prices", False)
        ]

        self._chunk_tokens: list[list[str]] = [
            tokenize(c.get("bm25_text") or c.get("text", "")) for c in self.chunks
        ]
        self._chunk_vecs: list[Counter[str]] = [Counter(toks) for toks in self._chunk_tokens]
        self._avg_dl = (
            sum(len(t) for t in self._chunk_tokens) / len(self._chunk_tokens)
            if self._chunk_tokens
            else 1.0
        )
        df: Counter[str] = Counter()
        for toks in self._chunk_tokens:
            for tok in set(toks):
                df[tok] += 1
        self._idf: dict[str, float] = {}
        total_docs = len(self._chunk_tokens)
        for tok, freq in df.items():
            self._idf[tok] = math.log((total_docs - freq + 0.5) / (freq + 0.5) + 1.0)

    @classmethod
    def load_from_dir(cls, data_dir: str | Path, version_tag: str) -> CatalogKnowledgeBase:
        """Carga `programs.jsonl`, `academic_chunks.jsonl` y `style_reference_scripts.jsonl`."""
        base = Path(data_dir) / version_tag
        if not base.is_dir():
            return cls(programs=[], chunks=[], style_scripts=[], version_tag=version_tag)

        def _read_jsonl(filename: str) -> list[dict[str, Any]]:
            path = base / filename
            if not path.is_file():
                return []
            return [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]

        return cls(
            programs=_read_jsonl("programs.jsonl"),
            chunks=_read_jsonl("academic_chunks.jsonl"),
            style_scripts=_read_jsonl("style_reference_scripts.jsonl"),
            version_tag=version_tag,
        )

    def get_program(self, program_id: str | None) -> dict[str, Any] | None:
        if not program_id:
            return None
        return self.programs_by_id.get(program_id)

    def search_programs(self, query: str, *, top_k: int = 3) -> list[tuple[dict[str, Any], float]]:
        """Rankea programas combinando coincidencia léxica, frase exacta y categoría."""
        norm_q = normalize_for_search(query)
        q_tokens = tokenize(query)
        if not q_tokens:
            return []

        wants_especial = any(
            kw in norm_q
            for kw in ("especial", "tecnologo", "tecnico", "homologa", "homologacion", "itb")
        )
        wants_validacion = any(
            kw in norm_q for kw in ("validacion", "trayectoria", "experiencia laboral")
        )
        wants_maestria = any(kw in norm_q for kw in ("maestria", "posgrado", "master"))

        scored: list[tuple[dict[str, Any], float]] = []
        q_vec = Counter(q_tokens)

        for program in self.programs:
            name = program.get("name", "")
            norm_name = normalize_for_search(name)
            p_tokens = tokenize(f"{name} {program.get('degree_title') or ''}")
            p_vec = Counter(p_tokens)

            cosine = _cosine_similarity(q_vec, p_vec)
            overlap = len(set(q_tokens) & set(p_tokens)) / max(len(set(q_tokens)), 1)
            phrase_bonus = 0.45 if (norm_name and norm_name in norm_q) else 0.0

            cat = program.get("category", "")
            category_bonus = 0.0
            if (
                (wants_especial and cat == "programa_especial")
                or (wants_validacion and cat == "validacion_trayectoria")
                or (wants_maestria and cat == "maestria")
            ):
                category_bonus = 0.35
            elif not (wants_especial or wants_validacion or wants_maestria) and cat == "grado":
                category_bonus = 0.08

            # Regla explícita de alta sensibilidad para Auditoría y Control de Gestión.
            if (
                "auditoria" in norm_q
                and "control" in norm_q
                and "auditoria-y-control" in program["program_id"]
            ):
                phrase_bonus = 0.8

            score = round(cosine * 0.45 + overlap * 0.35 + phrase_bonus + category_bonus, 4)
            if score >= 0.28:
                scored.append((program, score))

        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]

    def hybrid_search_chunks(
        self,
        query: str,
        *,
        program_id: str | None = None,
        top_k: int = 4,
    ) -> list[RankedChunk]:
        """Búsqueda híbrida BM25 + similitud coseno TF sobre chunks académicos."""
        q_tokens = tokenize(query)
        if not q_tokens or not self.chunks:
            return []
        q_vec = Counter(q_tokens)

        k1 = 1.5
        b = 0.75
        bm25_scores: dict[int, float] = {}
        cos_scores: dict[int, float] = {}

        for idx, chunk in enumerate(self.chunks):
            if program_id and chunk.get("program_id") != program_id:
                continue
            doc_tokens = self._chunk_tokens[idx]
            dl = len(doc_tokens)
            tf = self._chunk_vecs[idx]

            bm25 = 0.0
            for term in set(q_tokens):
                freq = tf.get(term, 0)
                if freq == 0:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = freq + k1 * (1.0 - b + b * dl / max(self._avg_dl, 1.0))
                bm25 += idf * (freq * (k1 + 1.0)) / denom

            cos = _cosine_similarity(q_vec, tf)
            if bm25 > 0.0 or cos > 0.0:
                bm25_scores[idx] = bm25
                cos_scores[idx] = cos

        if not bm25_scores and not cos_scores:
            return []

        max_bm25 = max(bm25_scores.values(), default=1.0) or 1.0
        max_cos = max(cos_scores.values(), default=1.0) or 1.0
        results: list[RankedChunk] = []
        for idx in set(bm25_scores) | set(cos_scores):
            norm_bm25 = bm25_scores.get(idx, 0.0) / max_bm25
            norm_cos = cos_scores.get(idx, 0.0) / max_cos
            hybrid_score = 0.6 * norm_bm25 + 0.4 * norm_cos
            results.append(RankedChunk(chunk=self.chunks[idx], score=round(hybrid_score, 4)))

        results.sort(key=lambda item: item.score, reverse=True)
        return results[:top_k]

    def format_style_examples(self, *, limit: int = 2) -> str:
        """Devuelve extractos de guiones finales solo como referencia de tono y estilo."""
        if not self.style_scripts:
            return ""
        snippets: list[str] = []
        for script in self.style_scripts[:limit]:
            dialogue = str(script.get("dialogue_text", "")).strip()
            if dialogue:
                snippets.append(f"[{script.get('stage_title', 'Estilo')}] {dialogue[:260]}")
        return "\n".join(snippets)

    def format_exact_evidence(
        self,
        program: dict[str, Any] | None,
        *,
        include_pricing_detail: bool = False,
    ) -> str:
        """Formatea evidencia exacta de un programa (`programs.jsonl`).

        Con `include_pricing_detail` añade el texto literal de precios del catálogo
        (descuentos, inglés y opciones de pago).
        """
        if program is None:
            return "Sin programa candidato con evidencia exacta."

        lines: list[str] = [
            f"Programa: {program['name']} ({program['category']})",
            f"Estado: {program['status']} (acción: {program.get('routing_action', 'ofrecer')})",
        ]
        if program.get("modality_raw"):
            lines.append(f"Modalidad: {program['modality_raw']}")
        if program.get("duration_text"):
            lines.append(f"Duración: {program['duration_text']}")
        if program.get("schedule_text"):
            lines.append(f"Horario (literal): {program['schedule_text']}")

        pricing = program.get("pricing") or {}
        fees: list[str] = []
        if (val := _format_usd(pricing.get("inscription_usd"))) is not None:
            fees.append(f"Inscripción {val}")
        if (val := _format_usd(pricing.get("preuniversitario_usd"))) is not None:
            fees.append(f"PRE {val}")
        if (val := _format_usd(pricing.get("enrollment_usd"))) is not None:
            fees.append(f"Matrícula {val}")
        if fees:
            lines.append("Rubros iniciales: " + ", ".join(fees))

        if (monthly := _format_usd(pricing.get("monthly_fee_usd"))) is not None:
            early = _format_usd(pricing.get("monthly_fee_early_payment_usd"))
            if early:
                lines.append(f"Cuota mensual: {monthly} normal / {early} con pronto pago")
            else:
                lines.append(f"Cuota mensual: {monthly}")

        if (itb_total := _format_usd(pricing.get("program_total_itb_usd"))) is not None:
            other_total = _format_usd(pricing.get("program_total_other_ies_usd"))
            if other_total:
                lines.append(f"Total: {itb_total} (ITB) / {other_total} (otras IES)")
            else:
                lines.append(f"Total ITB: {itb_total}")
        elif (total := _format_usd(pricing.get("program_total_usd"))) is not None:
            lines.append(f"Total del programa: {total}")

        if (cash := _format_usd(pricing.get("cash_total_usd"))) is not None:
            lines.append(f"Pago de contado: {cash}")

        if include_pricing_detail and (raw := (pricing.get("raw_pricing_text") or "").strip()):
            lines.append(f"Precios del catálogo (texto literal):\n{raw}")
            if itb_total is None and pricing.get("program_total_usd") is None:
                lines.append("Total del programa: no publicado; no calcularlo ni estimarlo.")

        if program.get("alternatives"):
            lines.append("Alternativas: " + ", ".join(program["alternatives"]))
        if program.get("status_note"):
            lines.append(f"Nota de estado: {program['status_note']}")

        return "\n".join(lines)
