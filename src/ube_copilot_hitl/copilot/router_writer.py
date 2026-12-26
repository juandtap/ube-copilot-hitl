"""Orquestador router + redactor con reglas estrictas de decisión y escalado."""

from __future__ import annotations

import re

from loguru import logger

from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.copilot.catalog import (
    CatalogKnowledgeBase,
    has_published_price_evidence,
    is_price_query,
    normalize_for_search,
)
from ube_copilot_hitl.copilot.llm import (
    LLMClientProtocol,
    OpenAICompatibleLLMClient,
    RuleBasedFallbackLLMClient,
    asks_for_human,
)
from ube_copilot_hitl.copilot.price_guard import (
    UNVERIFIED_PRICE_REASON,
    find_unverified_amounts,
)
from ube_copilot_hitl.copilot.schemas import RouterDecision
from ube_copilot_hitl.metrics import (
    COPILOT_AUTO_REPLIES_TOTAL,
    COPILOT_ESCALATIONS_TOTAL,
    COPILOT_LLM_ERRORS_TOTAL,
)
from ube_copilot_hitl.whatsapp.schemas import RouterResult

_ROBOTIC_INTRO_RE = re.compile(
    r"(?i)(?:^|\n|\s*)(?:hola[,!.\s]*)?"
    r"(?:soy\s+(?:un|una)\s+(?:asistente\s+virtual|bot|chatbot|ia|inteligencia\s+artificial|"
    r"modelo\s+de\s+lenguaje)|como\s+(?:asistente\s+virtual|ia|inteligencia\s+artificial))[^.!?\n]*[.!?]?\s*"
)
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

# Motivo fijo: también es etiqueta de Prometheus, así que nunca lleva texto libre del LLM.
MISSING_EVIDENCE_REASON = "sin_evidencia_directa"
_MAX_EXPLANATION_CHARS = 200


def strip_robotic_intro(text: str) -> str:
    """Elimina autopresentaciones robóticas si el LLM las llegara a incluir."""
    cleaned = _ROBOTIC_INTRO_RE.sub("", text).strip()
    return cleaned or text.strip()


def _enforce_2_to_4_lines(text: str, *, keep_overflow: bool = False) -> str:
    """Limita a 4 líneas; con `keep_overflow` une el excedente para no perder valores."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) <= 4:
        return "\n".join(lines)
    if keep_overflow:
        return "\n".join([*lines[:3], " ".join(lines[3:])])
    return "\n".join(lines[:4])


def _catalog_covers_missing_price(
    decision: RouterDecision,
    program: dict,
    combined_query: str,
) -> bool:
    """Detecta el falso "sin evidencia" de precios: están en `pricing`, no en los chunks RAG.

    Solo aplica si lo que el router echa en falta son precios del mismo programa; cualquier
    otro dato faltante sigue escalando.
    """
    return (
        decision.program_id == program["program_id"]
        and is_price_query(decision.missing_evidence_reason or "")
        and has_published_price_evidence(program, combined_query)
    )


def _evaluate_handoff_reason(
    *,
    decision: RouterDecision,
    program: dict | None,
    combined_query: str,
    min_confidence: float,
) -> str | None:
    """Aplica reglas estrictas de negocio; devuelve `handoff_reason` o `None` si auto-responde."""
    norm_q = normalize_for_search(combined_query)

    # 1) RULE_BLOCK tiene máxima prioridad: Auditoría y Control de Gestión deriva siempre,
    # incluso si el lead incluye lenguaje de inscripción o pago en el mismo mensaje.
    if (
        (program is not None and "auditoria-y-control-de-gestion" in program.get("program_id", ""))
        or ("auditoria" in norm_q and "control" in norm_q)
        or (program is not None and program.get("routing_action") == "derivar")
    ):
        return "auditoria_control_gestion_derivar"

    # 2) Programa especial de Enfermería → sin cupo / lista de espera.
    if (
        program is not None
        and program.get("category") == "programa_especial"
        and "enfermeria" in program.get("program_id", "")
    ) or (program is not None and program.get("status") == "sin_cupo"):
        return "programa_especial_enfermeria_sin_cupo"

    # 3) Programa cerrado o con bloqueo comercial.
    if program is not None and program.get("status") == "cerrada":
        return "programa_cerrado"
    if decision.has_commercial_block:
        return "bloqueo_comercial"

    # 4) Solicitud explícita de humano.
    if decision.intent == "pide_humano" or asks_for_human(combined_query):
        return "pide_humano"

    # 5) Señal de cierre / pago / matrícula.
    if decision.intent == "cierre_pago" or _CLOSING_PAYMENT_RE.search(combined_query):
        return "cierre_pago_matricula"

    # 6) Duda de becas u homologaciones.
    if decision.is_scholarship_or_homologation_doubt or _SCHOLARSHIP_HOMOLOG_RE.search(
        combined_query
    ):
        return "duda_becas_homologaciones"

    # 7) Programa inexistente, falta de evidencia exacta o baja confianza.
    if program is None or not (
        decision.has_direct_evidence
        or _catalog_covers_missing_price(decision, program, combined_query)
    ):
        return MISSING_EVIDENCE_REASON
    if decision.confidence_score < min_confidence:
        return "baja_confianza"

    return None


class CopilotRouterWriter:
    """Conecta catálogo híbrido + LLM Router + LLM Writer + guardrails HITL."""

    def __init__(
        self,
        *,
        settings: Settings,
        knowledge_base: CatalogKnowledgeBase | None = None,
        llm_client: LLMClientProtocol | None = None,
    ) -> None:
        self.settings = settings
        self.kb = knowledge_base or CatalogKnowledgeBase.load_from_dir(
            settings.catalog_data_dir,
            settings.catalog_version_tag,
        )
        if llm_client is not None:
            self.llm: LLMClientProtocol = llm_client
        elif settings.llm_api_key.get_secret_value().strip():
            self.llm = OpenAICompatibleLLMClient(
                api_key=settings.llm_api_key.get_secret_value().strip(),
                base_url=settings.llm_base_url,
                timeout_seconds=settings.llm_timeout_seconds,
            )
        else:
            self.llm = RuleBasedFallbackLLMClient(self.kb)

    async def route_and_answer(
        self,
        *,
        thread_id: str,
        phone_normalized: str,
        messages: list[str],
    ) -> RouterResult:
        del phone_normalized
        combined_query = " ".join(m.strip() for m in messages if m.strip())

        candidate_pairs = self.kb.search_programs(combined_query, top_k=3)
        candidate_programs = [p for p, _ in candidate_pairs]
        top_program_id = candidate_programs[0]["program_id"] if candidate_programs else None

        ranked_chunks = self.kb.hybrid_search_chunks(
            combined_query,
            program_id=top_program_id,
            top_k=4,
        )
        if not ranked_chunks:
            ranked_chunks = self.kb.hybrid_search_chunks(combined_query, top_k=4)
        rag_chunks = [item.chunk for item in ranked_chunks]

        # 1) Llamada al LLM Router.
        try:
            decision = await self.llm.route(
                model=self.settings.llm_router_model,
                temperature=self.settings.llm_temperature,
                messages=messages,
                candidate_programs=candidate_programs,
                rag_chunks=rag_chunks,
            )
        except Exception as exc:
            COPILOT_LLM_ERRORS_TOTAL.labels(stage="router").inc()
            COPILOT_ESCALATIONS_TOTAL.labels(handoff_reason="llm_error").inc()
            logger.bind(
                thread_id=thread_id,
                program_id=top_program_id,
                confidence_score=0.0,
                handoff_reason="llm_error",
                router_model=self.settings.llm_router_model,
                error=str(exc),
            ).error("copilot_router_llm_error")
            return RouterResult(
                intent="otro",
                program_id=top_program_id,
                confidence_score=0.0,
                needs_handoff=True,
                handoff_reason="llm_error",
                reply_text="Un asesor revisará tu consulta para darte una respuesta precisa.",
                summary_3_lines=[
                    "Fallo técnico al clasificar la consulta con el router LLM.",
                    f"Mensaje: {combined_query[:140]}",
                    "Acción: revisión manual requerida.",
                ],
                metadata={"router_model": self.settings.llm_router_model},
            )

        selected_program = self.kb.get_program(decision.program_id) or (
            candidate_programs[0] if candidate_programs else None
        )
        program_id = selected_program["program_id"] if selected_program else decision.program_id

        # 2) Guardrails determinísticos (prevalecen sobre el LLM).
        handoff_reason = _evaluate_handoff_reason(
            decision=decision,
            program=selected_program,
            combined_query=combined_query,
            min_confidence=self.settings.llm_min_confidence,
        )
        needs_handoff = handoff_reason is not None

        # 3) Llamada al LLM Writer (respuesta corta o borrador para ticket).
        asks_price = is_price_query(combined_query)
        exact_evidence = self.kb.format_exact_evidence(
            selected_program,
            include_pricing_detail=asks_price,
        )
        style_examples = self.kb.format_style_examples(limit=2)
        try:
            writer_out = await self.llm.write(
                model=self.settings.llm_writer_model,
                temperature=self.settings.llm_temperature,
                messages=messages,
                program=selected_program,
                exact_evidence=exact_evidence,
                rag_chunks=rag_chunks,
                style_examples=style_examples,
                handoff_reason=handoff_reason,
            )
            reply_text = _enforce_2_to_4_lines(
                strip_robotic_intro(writer_out.reply_text),
                keep_overflow=asks_price,
            )
            summary_lines = [s.strip() for s in writer_out.summary_3_lines if s.strip()][:3]
            if not summary_lines:
                summary_lines = [
                    f"Programa: {selected_program['name'] if selected_program else 'N/D'}.",
                    f"Consulta: {combined_query[:140]}",
                    f"Motivo: {handoff_reason or 'auto_reply'}.",
                ]
        except Exception as exc:
            COPILOT_LLM_ERRORS_TOTAL.labels(stage="writer").inc()
            handoff_reason = "llm_error"
            needs_handoff = True
            reply_text = "Un asesor revisará tu consulta para darte información exacta."
            summary_lines = [
                f"Fallo técnico en redactor LLM para programa: {program_id or 'N/D'}.",
                f"Mensaje: {combined_query[:140]}",
                "Acción: revisión manual requerida.",
            ]
            logger.bind(
                thread_id=thread_id,
                program_id=program_id,
                confidence_score=decision.confidence_score,
                handoff_reason=handoff_reason,
                writer_model=self.settings.llm_writer_model,
                error=str(exc),
            ).error("copilot_writer_llm_error")

        # Avisos para el asesor; reemplazan las últimas líneas del resumen (máximo 3).
        review_notes: list[str] = []
        missing_evidence = None
        if handoff_reason == MISSING_EVIDENCE_REASON:
            missing_evidence = " ".join((decision.missing_evidence_reason or "").split()) or None
        if missing_evidence:
            review_notes.append(f"Evidencia faltante: {missing_evidence[:_MAX_EXPLANATION_CHARS]}")

        # 4) Guardrail post-LLM: ningún monto sin respaldo en el catálogo se auto-responde.
        unverified_amounts = find_unverified_amounts(
            reply_text,
            program=selected_program,
            rag_chunks=rag_chunks,
        )
        if unverified_amounts:
            # Un escalado previo conserva su motivo (p. ej. RULE_BLOCK).
            handoff_reason = handoff_reason or UNVERIFIED_PRICE_REASON
            needs_handoff = True
            review_notes.append(
                f"Revisar montos sin respaldo en catálogo: {', '.join(unverified_amounts)}."
            )
            logger.bind(
                thread_id=thread_id,
                program_id=program_id,
                handoff_reason=handoff_reason,
                unverified_amounts=unverified_amounts,
                writer_model=self.settings.llm_writer_model,
            ).warning("copilot_unverified_price")

        summary_lines = [*summary_lines[: 3 - len(review_notes)], *review_notes]

        if needs_handoff:
            COPILOT_ESCALATIONS_TOTAL.labels(handoff_reason=handoff_reason or "unknown").inc()
        else:
            COPILOT_AUTO_REPLIES_TOTAL.labels(intent=decision.intent).inc()

        logger.bind(
            thread_id=thread_id,
            program_id=program_id,
            confidence_score=round(decision.confidence_score, 4),
            handoff_reason=handoff_reason,
            missing_evidence_reason=missing_evidence,
            intent=decision.intent,
            decision="handoff" if needs_handoff else "auto_reply",
            router_model=self.settings.llm_router_model,
            writer_model=self.settings.llm_writer_model,
            temperature=self.settings.llm_temperature,
        ).info("copilot_decision")

        return RouterResult(
            reply_text=reply_text,
            intent=decision.intent,
            needs_handoff=needs_handoff,
            handoff_reason=handoff_reason,
            confidence=decision.confidence_score,
            program_id=program_id,
            summary_3_lines=summary_lines,
            metadata={
                "router_model": self.settings.llm_router_model,
                "writer_model": self.settings.llm_writer_model,
                "temperature": self.settings.llm_temperature,
                "rag_chunk_ids": [c.get("chunk_id") for c in rag_chunks],
            },
        )
