"""Reglas explícitas de estado, enrutamiento HITL y alternativas del catálogo UBE."""

import re
import unicodedata

from app.rag.schemas import (
    ProgramCategory,
    ProgramPolicyRule,
    ProgramRecord,
)


def normalize_text(value: str) -> str:
    """Normaliza acentos, puntuación y espacios para coincidencias robustas."""
    decomposed = unicodedata.normalize("NFKD", value.lower())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9]+", " ", without_accents)
    return re.sub(r"\s+", " ", cleaned).strip()


def slugify(value: str) -> str:
    """Convierte un nombre en identificador estable URL-safe."""
    return normalize_text(value).replace(" ", "-")


def build_default_policy_rules(version_tag: str) -> list[ProgramPolicyRule]:
    """Devuelve las reglas explícitas requeridas para el catálogo UBE."""
    return [
        ProgramPolicyRule(
            rule_id=f"{version_tag}:rule:auditoria-y-control-de-gestion-cerrada",
            version_tag=version_tag,
            match_name="Auditoría y Control de Gestión",
            categories=["grado", "programa_especial"],
            status="cerrada",
            routing_action="derivar",
            allow_enrollment=False,
            waitlist_enabled=False,
            reason=(
                "Según Novedades del catálogo, Auditoría y Control de Gestión ya no se "
                "ofrece como carrera de grado ni como programa especial."
            ),
            instruction_for_agent=(
                "No ofrecer inscripción en Auditoría y Control de Gestión. Informar que "
                "ya no se ofrece y derivar/ofrecer como alternativas: Licenciatura en "
                "Contabilidad y Finanzas o Maestría en Contabilidad y Auditoría."
            ),
            alternatives=[
                "Licenciatura en Contabilidad y Finanzas",
                "Maestría en Contabilidad y Auditoría",
            ],
        ),
        ProgramPolicyRule(
            rule_id=f"{version_tag}:rule:enfermeria-programa-especial-sin-cupo",
            version_tag=version_tag,
            match_name="Programa especial en Licenciatura en Enfermería",
            categories=["programa_especial"],
            status="sin_cupo",
            routing_action="lista_de_espera",
            allow_enrollment=False,
            waitlist_enabled=True,
            reason=(
                "La ficha del Programa especial en Licenciatura en Enfermería indica "
                "explícitamente que actualmente NO hay cupos disponibles."
            ),
            instruction_for_agent=(
                "No ofrecer para inscripción directa. Informar que actualmente no hay "
                "cupos disponibles y registrar los datos del interesado en lista de "
                "espera para avisarle cuando se abran nuevos cupos."
            ),
            alternatives=[
                "Licenciatura en Enfermería (carrera de grado presencial)",
            ],
        ),
    ]


def _build_discontinued_placeholders(
    version_tag: str,
    source_file: str,
    existing_ids: set[str],
    rule: ProgramPolicyRule,
) -> list[ProgramRecord]:
    """Crea registros explícitos `cerrada` si el programa ya no tiene ficha en el PDF."""
    placeholders: list[ProgramRecord] = []
    if "auditoria y control de gestion" not in normalize_text(rule.match_name):
        return placeholders

    definitions: list[tuple[ProgramCategory, str, str]] = [
        (
            "grado",
            "auditoria-y-control-de-gestion",
            "Licenciatura en Auditoría y Control de Gestión",
        ),
        (
            "programa_especial",
            "programa-especial-auditoria-y-control-de-gestion",
            "Programa especial en Auditoría y Control de Gestión",
        ),
    ]
    for category, slug, display_name in definitions:
        program_id = f"{category}:{slug}"
        if program_id in existing_ids:
            continue
        placeholders.append(
            ProgramRecord(
                program_id=program_id,
                version_tag=version_tag,
                source_file=source_file,
                name=display_name,
                category=category,
                status=rule.status,
                status_note=rule.reason,
                routing_action=rule.routing_action,
                allow_enrollment=rule.allow_enrollment,
                waitlist_enabled=rule.waitlist_enabled,
                alternatives=list(rule.alternatives),
                is_catalog_placeholder=True,
                raw_text=(
                    f"{display_name}. Estado: {rule.status}. "
                    f"{rule.reason} {rule.instruction_for_agent}"
                ),
            )
        )
    return placeholders


def apply_policy_rules(
    programs: list[ProgramRecord],
    *,
    version_tag: str,
    source_file: str,
) -> tuple[list[ProgramRecord], list[ProgramPolicyRule]]:
    """Aplica reglas explícitas de estado/enrutamiento y crea registros cerrados faltantes."""
    rules = build_default_policy_rules(version_tag)
    updated_programs = list(programs)

    for program in updated_programs:
        norm_name = normalize_text(program.name)
        for rule in rules:
            if program.category not in rule.categories:
                continue

            matched = False
            if "auditoria y control de gestion" in normalize_text(rule.match_name):
                matched = "auditoria y control de gestion" in norm_name
            elif "enfermeria" in normalize_text(rule.match_name):
                matched = program.category == "programa_especial" and "enfermeria" in norm_name

            if matched:
                program.status = rule.status
                program.routing_action = rule.routing_action
                program.allow_enrollment = rule.allow_enrollment
                program.waitlist_enabled = rule.waitlist_enabled
                program.status_note = rule.reason
                program.alternatives = list(rule.alternatives)
                rule.applied_program_ids.append(program.program_id)

        # Salvaguarda por texto literal de la ficha ante futuros catálogos
        if program.status == "activa" and re.search(
            r"no\s+hay\s+cupos\s+disponibles",
            program.raw_text,
            re.IGNORECASE,
        ):
            program.status = "sin_cupo"
            program.routing_action = "lista_de_espera"
            program.allow_enrollment = False
            program.waitlist_enabled = True
            if not program.status_note:
                program.status_note = "La ficha indica que actualmente no hay cupos disponibles."

    existing_ids = {p.program_id for p in updated_programs}
    for rule in rules:
        if not rule.applied_program_ids:
            placeholders = _build_discontinued_placeholders(
                version_tag=version_tag,
                source_file=source_file,
                existing_ids=existing_ids,
                rule=rule,
            )
            for placeholder in placeholders:
                updated_programs.append(placeholder)
                existing_ids.add(placeholder.program_id)
                rule.applied_program_ids.append(placeholder.program_id)

    return updated_programs, rules
