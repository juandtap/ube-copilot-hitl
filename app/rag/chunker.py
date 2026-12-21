"""Generación de chunks académicos para búsqueda híbrida (BM25 + vectores)."""

import re

from app.rag.rules import normalize_text
from app.rag.schemas import AcademicChunk, ProgramRecord


def _strip_inline_prices(text: str) -> str:
    """Elimina precios puntuales en dólares para mantener los chunks libres de tarifas."""
    cleaned = re.sub(r"\s+de\s+\$[\d,]+(?:\.\d{1,2})?(?:\s*c/u)?", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*\(\$[\d,]+(?:\.\d{1,2})?\)", "", cleaned)
    cleaned = re.sub(r"\$[\d,]+(?:\.\d{1,2})?", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


CATEGORY_LABELS: dict[str, str] = {
    "grado": "Carrera de grado",
    "programa_especial": "Programa especial para técnicos y tecnólogos",
    "validacion_trayectoria": "Validación de Trayectoria Profesional",
    "maestria": "Maestría",
}


def _build_overview_chunk(program: ProgramRecord) -> AcademicChunk:
    parts = [
        f"Programa: {program.name} ({CATEGORY_LABELS[program.category]}).",
        f"Versión del catálogo: {program.version_tag}.",
        f"Estado: {program.status}. Acción comercial: {program.routing_action}.",
    ]
    if program.degree_title:
        parts.append(f"Título a obtener: {program.degree_title}.")
    if program.modality_raw:
        parts.append(f"Modalidad: {program.modality_raw}.")
    if program.duration_text:
        parts.append(f"Duración: {program.duration_text}.")
    if program.campus:
        parts.append(f"Campus: {program.campus}.")
    if program.location_text:
        parts.append(f"Ubicación: {program.location_text}.")
    if program.schedule_text:
        parts.append(f"Horarios: {program.schedule_text}.")
    if program.graduation_option:
        parts.append(f"Titulación: {program.graduation_option}.")
    if program.tagline:
        parts.append(f"Descripción: {program.tagline}")
    if program.featured_subjects:
        parts.append(f"Materias destacadas: {', '.join(program.featured_subjects)}.")
    if program.professional_field:
        parts.append(f"Campo profesional: {program.professional_field}.")
    if program.resolution_code:
        parts.append(f"Resolución/Aval: {program.resolution_code}.")

    text = _strip_inline_prices(" ".join(parts))
    return AcademicChunk(
        chunk_id=f"{program.version_tag}:{program.program_id}:overview",
        program_id=program.program_id,
        version_tag=program.version_tag,
        source_file=program.source_file,
        category=program.category,
        program_name=program.name,
        chunk_type="overview",
        status=program.status,
        routing_action=program.routing_action,
        modality=program.modality,
        text=text,
        bm25_text=normalize_text(text),
        metadata={
            "category_label": CATEGORY_LABELS[program.category],
            "degree_title": program.degree_title,
            "modality_raw": program.modality_raw,
            "duration_text": program.duration_text,
            "campus": program.campus,
            "allow_enrollment": program.allow_enrollment,
            "waitlist_enabled": program.waitlist_enabled,
            "is_new_in_version": program.is_new_in_version,
            "contains_prices": False,
        },
    )


def _build_admission_chunk(program: ProgramRecord) -> AcademicChunk | None:
    if not (
        program.target_audience
        or program.admission_requirements
        or program.pricing.english_requirement
    ):
        return None

    parts = [
        f"Perfil de ingreso y requisitos de {program.name} ({CATEGORY_LABELS[program.category]}).",
    ]
    if program.target_audience:
        parts.append(f"Dirigido a: {'; '.join(program.target_audience)}.")
    if program.admission_requirements:
        parts.append(f"Requisitos de admisión: {'; '.join(program.admission_requirements)}.")
    if program.conditions_itb and program.conditions_itb.direct_admission:
        parts.append("Condición ITB: graduados del ITB ingresan de manera directa.")
    if program.conditions_other_ies and program.conditions_other_ies.additional_documents:
        parts.append(
            "Condición otras IES: "
            + "; ".join(program.conditions_other_ies.additional_documents)
            + "."
        )
    if program.pricing.english_requirement:
        parts.append(f"Requisito de inglés: {program.pricing.english_requirement}.")

    text = _strip_inline_prices(" ".join(parts))
    return AcademicChunk(
        chunk_id=f"{program.version_tag}:{program.program_id}:admission",
        program_id=program.program_id,
        version_tag=program.version_tag,
        source_file=program.source_file,
        category=program.category,
        program_name=program.name,
        chunk_type="admission_and_profile",
        status=program.status,
        routing_action=program.routing_action,
        modality=program.modality,
        text=text,
        bm25_text=normalize_text(text),
        metadata={
            "category_label": CATEGORY_LABELS[program.category],
            "allow_enrollment": program.allow_enrollment,
            "waitlist_enabled": program.waitlist_enabled,
            "has_itb_condition": program.conditions_itb is not None,
            "contains_prices": False,
        },
    )


def _build_policy_chunk(program: ProgramRecord) -> AcademicChunk | None:
    if program.status == "activa" and program.routing_action == "ofrecer":
        return None

    parts = [
        f"AVISO DE ESTADO ({program.status.upper()}): {program.name} "
        f"({CATEGORY_LABELS[program.category]}).",
        f"Acción obligatoria: {program.routing_action}.",
    ]
    if program.status_note:
        parts.append(program.status_note)
    if program.alternatives:
        parts.append(f"Alternativas recomendadas: {', '.join(program.alternatives)}.")
    if program.waitlist_enabled:
        parts.append(
            "Tomar datos del interesado para lista de espera y avisarle cuando se abran cupos."
        )

    text = _strip_inline_prices(" ".join(parts))
    return AcademicChunk(
        chunk_id=f"{program.version_tag}:{program.program_id}:policy",
        program_id=program.program_id,
        version_tag=program.version_tag,
        source_file=program.source_file,
        category=program.category,
        program_name=program.name,
        chunk_type="policy_notice",
        status=program.status,
        routing_action=program.routing_action,
        modality=program.modality,
        text=text,
        bm25_text=normalize_text(text),
        metadata={
            "category_label": CATEGORY_LABELS[program.category],
            "allow_enrollment": program.allow_enrollment,
            "waitlist_enabled": program.waitlist_enabled,
            "alternatives": program.alternatives,
            "contains_prices": False,
        },
    )


def build_academic_chunks(programs: list[ProgramRecord]) -> list[AcademicChunk]:
    """Genera chunks académicos (sin precios ni guiones comerciales) para búsqueda híbrida."""
    chunks: list[AcademicChunk] = []
    for program in programs:
        if program.is_catalog_placeholder:
            policy_chunk = _build_policy_chunk(program)
            if policy_chunk is not None:
                chunks.append(policy_chunk)
            continue

        chunks.append(_build_overview_chunk(program))

        admission_chunk = _build_admission_chunk(program)
        if admission_chunk is not None:
            chunks.append(admission_chunk)

        policy_chunk = _build_policy_chunk(program)
        if policy_chunk is not None:
            chunks.append(policy_chunk)

    return chunks
