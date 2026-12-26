"""Clientes LLM con salida estructurada y temperatura baja (0.0–0.2)."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Protocol

import httpx

from ube_copilot_hitl.copilot.catalog import (
    CatalogKnowledgeBase,
    extract_pricing_note,
    is_price_query,
    normalize_for_search,
)
from ube_copilot_hitl.copilot.schemas import RouterDecision, RouterIntent, WriterOutput

_SCHOLARSHIP_HOMOLOG_RE = re.compile(
    r"\b(becas?|homolog\w*|convalid\w*|descuento\s+especial|media\s+beca)\b",
    re.IGNORECASE,
)
_CLOSING_PAYMENT_RE = re.compile(
    r"\b(inscribirme|matricularme|quiero\s+pagar|link\s+de\s+pago|datos\s+de\s+cuenta|"
    r"cuenta\s+bancaria|transferencia|reservar\s+(?:mi\s+)?cupo|enviar\s+comprobante|"
    r"ya\s+quiero\s+empezar|cerrar\s+inscripci[oó]n|enlace\s+de\s+matr[ií]cula)\b",
    re.IGNORECASE,
)
# "Talento Humano" es nombre de programa, no una petición de atención humana.
_ASK_HUMAN_RE = re.compile(
    r"\b(asesor(?:a|es|as)?|(?<!talento )humano|persona real|agente|llamarme|llamada|"
    r"hablar con (?:alguien|una persona))\b",
    re.IGNORECASE,
)
_OBJECTION_RE = re.compile(
    r"\b(muy\s+caro|no\s+me\s+alcanza|no\s+tengo\s+tiempo|dudo|lo\s+voy\s+a\s+pensar|"
    r"costoso|presupuesto)\b",
    re.IGNORECASE,
)


def asks_for_human(text: str) -> bool:
    """Indica si el lead pide hablar con una persona o asesor."""
    return bool(_ASK_HUMAN_RE.search(" ".join(text.split())))


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(
            r"^```(?:json)?\s*|\s*```$",
            "",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        ).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise
        parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("La respuesta LLM no es un objeto JSON.")
    return parsed


def _normalize_summary_lines(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()][:3]
    if isinstance(value, str) and value.strip():
        parts = [
            line.lstrip("-•*0123456789. ").strip()
            for line in value.splitlines()
            if line.strip()
        ]
        return (parts or [value.strip()])[:3]
    return []


def _format_usd_short(value: float | int | None) -> str | None:
    if value is None:
        return None
    val = float(value)
    return f"${int(val):,}" if val.is_integer() else f"${val:,.2f}"


class LLMClientProtocol(Protocol):
    """Contrato para invocaciones estructuradas de router y redactor."""

    async def route(
        self,
        *,
        model: str,
        temperature: float,
        messages: list[str],
        candidate_programs: list[dict[str, Any]],
        rag_chunks: list[dict[str, Any]],
    ) -> RouterDecision: ...

    async def write(
        self,
        *,
        model: str,
        temperature: float,
        messages: list[str],
        program: dict[str, Any] | None,
        exact_evidence: str,
        rag_chunks: list[dict[str, Any]],
        style_examples: str,
        handoff_reason: str | None,
    ) -> WriterOutput: ...


class RuleBasedFallbackLLMClient:
    """Fallback determinístico cuando no hay LLM_API_KEY configurada en el entorno."""

    def __init__(self, kb: CatalogKnowledgeBase) -> None:
        self.kb = kb

    async def route(
        self,
        *,
        model: str,
        temperature: float,
        messages: list[str],
        candidate_programs: list[dict[str, Any]],
        rag_chunks: list[dict[str, Any]],
    ) -> RouterDecision:
        del model, temperature, rag_chunks
        combined = " ".join(messages).strip()
        norm = normalize_for_search(combined)

        is_schol_homolog = bool(_SCHOLARSHIP_HOMOLOG_RE.search(combined))
        is_closing = bool(_CLOSING_PAYMENT_RE.search(combined))
        is_human = asks_for_human(combined)
        is_objection = bool(_OBJECTION_RE.search(combined))

        intent: RouterIntent = "otro"
        if is_human:
            intent = "pide_humano"
        elif is_closing:
            intent = "cierre_pago"
        elif is_objection:
            intent = "objecion"
        elif candidate_programs:
            intent = "consulta_programa"

        top = candidate_programs[0] if candidate_programs else None
        if top is None:
            return RouterDecision(
                intent=intent,
                confidence_score=0.35,
                has_direct_evidence=False,
                has_commercial_block=False,
                is_scholarship_or_homologation_doubt=is_schol_homolog,
                missing_evidence_reason="sin_programa_identificado",
                reasoning_short="No se encontró un programa candidato claro en el catálogo.",
            )

        status = top.get("status", "activa")
        blocked = status in {"cerrada", "sin_cupo"} or top.get("routing_action") in {
            "derivar",
            "lista_de_espera",
        }
        pricing = top.get("pricing") or {}
        has_pricing_or_mod = bool(
            top.get("modality_raw")
            or pricing.get("monthly_fee_usd")
            or pricing.get("program_total_usd")
            or pricing.get("program_total_itb_usd")
        )
        # Pregunta específica sobre tema no cubierto directamente baja certeza.
        asks_unknown_detail = any(k in norm for k in ("convenio especial", "intercambio", "visa"))
        confidence = 0.9 if (has_pricing_or_mod and not asks_unknown_detail) else 0.55

        return RouterDecision(
            intent=intent,
            program_id=top["program_id"],
            program_name=top["name"],
            confidence_score=confidence,
            has_direct_evidence=has_pricing_or_mod and not asks_unknown_detail,
            has_commercial_block=blocked,
            is_scholarship_or_homologation_doubt=is_schol_homolog,
            missing_evidence_reason=("detalle_no_cubierto" if asks_unknown_detail else None),
            reasoning_short=f"Coincidencia directa con {top['name']} (estado={status}).",
        )

    async def write(
        self,
        *,
        model: str,
        temperature: float,
        messages: list[str],
        program: dict[str, Any] | None,
        exact_evidence: str,
        rag_chunks: list[dict[str, Any]],
        style_examples: str,
        handoff_reason: str | None,
    ) -> WriterOutput:
        del model, temperature, exact_evidence, rag_chunks, style_examples
        lead_text = " / ".join(messages).strip()
        prog_name = program["name"] if program else "consulta general"

        if handoff_reason == "auditoria_control_gestion_derivar":
            alts = ", ".join(
                (program or {}).get("alternatives")
                or [
                    "Licenciatura en Contabilidad y Finanzas",
                    "Maestría en Contabilidad y Auditoría",
                ]
            )
            reply = (
                "Auditoría y Control de Gestión ya no se encuentra disponible "
                "en la oferta actual.\n"
                f"Como alternativas vigentes te recomendamos: {alts}.\n"
                "Un asesor puede guiarte para revisar la mejor opción según tu perfil."
            )
            summary = [
                f"Lead consulta por programa cerrado: {prog_name}.",
                f"Mensaje: {lead_text[:140]}",
                f"Acción: derivar y ofrecer alternativas ({alts}).",
            ]
            return WriterOutput(reply_text=reply, summary_3_lines=summary)

        if handoff_reason == "programa_especial_enfermeria_sin_cupo":
            reply = (
                "Actualmente no hay cupos disponibles en el Programa especial en Licenciatura "
                "en Enfermería.\n"
                "Con gusto tomamos tus datos para agregarte a la lista de espera y avisarte "
                "en cuanto se abran nuevos cupos."
            )
            summary = [
                f"Lead solicita {prog_name} (estado sin_cupo).",
                f"Mensaje: {lead_text[:140]}",
                "Acción: registrar en lista de espera sin inscribir.",
            ]
            return WriterOutput(reply_text=reply, summary_3_lines=summary)

        if handoff_reason is not None:
            reply = (
                f"Gracias por escribirnos sobre {prog_name}.\n"
                "Un asesor revisará tu caso para darte información exacta y acompañarte "
                "con el siguiente paso."
            )
            summary = [
                f"Programa candidato: {prog_name}.",
                f"Mensaje del lead: {lead_text[:140]}",
                f"Motivo de escalado: {handoff_reason}.",
            ]
            return WriterOutput(reply_text=reply, summary_3_lines=summary)

        # Auto-respuesta corta (2-4 líneas), tono humano directo y sin autopresentación robótica.
        if program is None:
            return WriterOutput(
                reply_text=(
                    "Gracias por escribirnos.\n"
                    "Cuéntame qué carrera o maestría te interesa para pasarte la "
                    "información exacta."
                ),
                summary_3_lines=[
                    "Consulta general sin programa identificado.",
                    f"Mensaje: {lead_text[:140]}",
                    "Acción: solicitar precisión de programa.",
                ],
            )

        pricing = program.get("pricing") or {}
        lines = [
            f"¡Hola! {program['name']} está disponible en modalidad {program['modality_raw']}."
        ]
        details: list[str] = []
        if program.get("duration_text"):
            details.append(f"Duración: {program['duration_text']}.")
        if program.get("schedule_text"):
            details.append(f"Horario: {program['schedule_text']}.")
        if details:
            lines.append(" ".join(details))

        cost_parts: list[str] = []
        if (ins := _format_usd_short(pricing.get("inscription_usd"))) is not None:
            cost_parts.append(f"inscripción {ins}")
        if (pre := _format_usd_short(pricing.get("preuniversitario_usd"))) is not None:
            cost_parts.append(f"PRE {pre}")
        if (mat := _format_usd_short(pricing.get("enrollment_usd"))) is not None:
            cost_parts.append(f"matrícula {mat}")
        if (monthly := _format_usd_short(pricing.get("monthly_fee_usd"))) is not None:
            early = _format_usd_short(pricing.get("monthly_fee_early_payment_usd"))
            if early:
                cost_parts.append(f"cuota {monthly} ({early} pronto pago)")
            else:
                cost_parts.append(f"cuota mensual {monthly}")
        elif (total := _format_usd_short(pricing.get("program_total_usd"))) is not None:
            cost_parts.append(f"total {total}")
        elif (itb := _format_usd_short(pricing.get("program_total_itb_usd"))) is not None:
            other = _format_usd_short(pricing.get("program_total_other_ies_usd"))
            cost_parts.append(f"total {itb} (ITB)" + (f" / {other} (otras IES)" if other else ""))

        if cost_parts:
            lines.append("Valores: " + ", ".join(cost_parts) + ".")
        notes = [
            note
            for label in ("Descuentos?", "Inglés")
            if (note := extract_pricing_note(pricing, label)) is not None
        ]
        if notes and is_price_query(lead_text):
            lines.append(" ".join(f"{note.rstrip('.')}." for note in notes))
        else:
            lines.append("¿Quieres que te comparta los requisitos de admisión?")

        summary = [
            f"Consulta directa de programa activo: {program['name']}.",
            f"Mensaje: {lead_text[:140]}",
            "Se preparó respuesta corta con datos exactos del catálogo.",
        ]
        return WriterOutput(reply_text="\n".join(lines[:4]), summary_3_lines=summary)

class OpenAICompatibleLLMClient:
    """Cliente HTTP para modelos compatibles con OpenAI Chat Completions (JSON mode)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 15.0,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def _chat_json(
        self,
        *,
        model: str,
        temperature: float,
        system_prompt: str,
        user_prompt: str,
    ) -> dict[str, Any]:
        safe_temp = min(max(temperature, 0.0), 0.2)
        payload = {
            "model": model,
            "temperature": safe_temp,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        last_exc: Exception | None = None
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for attempt in range(3):
                try:
                    response = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    response.raise_for_status()
                    data = response.json()
                    message = data["choices"][0]["message"]
                    content = message.get("content") or ""
                    return _extract_json_object(content)
                except (
                    httpx.HTTPError,
                    json.JSONDecodeError,
                    KeyError,
                    IndexError,
                    ValueError,
                ) as exc:
                    last_exc = exc
                    if attempt < 2:
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    raise
        assert last_exc is not None
        raise last_exc

    async def route(
        self,
        *,
        model: str,
        temperature: float,
        messages: list[str],
        candidate_programs: list[dict[str, Any]],
        rag_chunks: list[dict[str, Any]],
    ) -> RouterDecision:
        compact_candidates = [
            {
                "program_id": p["program_id"],
                "name": p["name"],
                "category": p["category"],
                "status": p["status"],
                "routing_action": p.get("routing_action", "ofrecer"),
                # Los chunks RAG no incluyen precios: sin esto el router los da por faltantes.
                "published_pricing": (p.get("pricing") or {}).get("raw_pricing_text") or None,
            }
            for p in candidate_programs
        ]
        compact_chunks = [c.get("text", "")[:400] for c in rag_chunks]
        system_prompt = (
            "Eres un router de soporte comercial para UBE. Responde SOLO JSON válido con "
            "las claves: intent (consulta_programa|objecion|cierre_pago|pide_humano|otro), "
            "program_id, program_name, confidence_score (0..1), has_direct_evidence (bool), "
            "has_commercial_block (bool), is_scholarship_or_homologation_doubt (bool), "
            "missing_evidence_reason, reasoning_short. published_pricing es evidencia directa del "
            "catálogo para precios, inversión, matrícula, cuotas y descuentos, aunque rag_chunks "
            "no los mencione. Si preguntan algo que no está en published_pricing ni en rag_chunks, "
            "has_direct_evidence es false y missing_evidence_reason indica qué dato falta. "
            "Usa pide_humano solo si piden hablar con una persona o asesor: 'Talento Humano' es el "
            "nombre de una maestría."
        )
        user_prompt = json.dumps(
            {
                "lead_messages": messages,
                "candidate_programs": compact_candidates,
                "rag_chunks": compact_chunks,
            },
            ensure_ascii=False,
        )
        raw = await self._chat_json(
            model=model,
            temperature=temperature,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        return RouterDecision.model_validate(raw)

    async def write(
        self,
        *,
        model: str,
        temperature: float,
        messages: list[str],
        program: dict[str, Any] | None,
        exact_evidence: str,
        rag_chunks: list[dict[str, Any]],
        style_examples: str,
        handoff_reason: str | None,
    ) -> WriterOutput:
        system_prompt = (
            "Redacta mensajes de WhatsApp para UBE en tono humano, cercano y directo "
            "(2 a 4 líneas cortas). PROHIBIDO decir 'soy un asistente virtual', 'soy un bot', "
            "'como IA' o autopresentaciones robóticas. Usa los guiones de referencia SOLO para "
            "estilo y tono, NUNCA para precios ni conteos. Copia montos y horario tal como "
            "aparecen en exact_evidence, sin redondear ni generalizar. Si preguntan por precio, "
            "inversión o costos, incluye todos los rubros publicados (inscripción, PRE, matrícula, "
            "cuota normal y con pronto pago, descuentos e inglés), agrupados en máximo 4 líneas. "
            "NUNCA sumes ni estimes un total que exact_evidence no publique. "
            "Responde SOLO JSON válido con reply_text (str) y "
            "summary_3_lines (lista de hasta 3 frases breves)."
        )
        user_prompt = json.dumps(
            {
                "lead_messages": messages,
                "program_name": program["name"] if program else None,
                "exact_evidence": exact_evidence,
                "rag_context": [c.get("text", "")[:350] for c in rag_chunks],
                "style_reference_only": style_examples,
                "handoff_reason": handoff_reason,
            },
            ensure_ascii=False,
        )
        raw = await self._chat_json(
            model=model,
            temperature=temperature,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        if "summary_3_lines" in raw:
            raw["summary_3_lines"] = _normalize_summary_lines(raw["summary_3_lines"])
        return WriterOutput.model_validate(raw)
