"""Parser de PDF para el Catálogo de Carreras UBE."""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader

from app.rag.rules import normalize_text, slugify
from app.rag.schemas import (
    ApplicantOrigin,
    ConditionProfile,
    InstallmentOption,
    PricingInfo,
    ProgramCategory,
    ProgramRecord,
    StyleReferenceScript,
)

FOOTER_PATTERN = re.compile(r"Catálogo de Carreras UBE\s*·\s*.+?\s*·\s*Página\s+\d+", re.IGNORECASE)
CARD_DELIMITER = "↑ Volver al listado"

SECTION_HEADERS: dict[str, ProgramCategory] = {
    "carreras de grado": "grado",
    "programas especiales para tecnicos y tecnologos": "programa_especial",
    "validacion de trayectoria profesional": "validacion_trayectoria",
    "maestrias": "maestria",
}

SCRIPTS_START_PATTERN = re.compile(
    r"Guiones\s+de\s+di[aá]logos\s+reales",
    re.IGNORECASE,
)


def _parse_money(raw: str) -> float:
    return float(raw.replace(",", "").replace("$", "").strip())


def _clean_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _strip_footer(text: str) -> str:
    return FOOTER_PATTERN.sub("", text)


def _unwrap_bullets(block: str) -> list[str]:
    """Convierte líneas con viñetas (y sus continuaciones) en una lista limpia."""
    items: list[str] = []
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("•", "-", "*")):
            items.append(_clean_whitespace(line.lstrip("•-* ")))
        elif items:
            items[-1] = _clean_whitespace(f"{items[-1]} {line}")
        else:
            items.append(_clean_whitespace(line))
    return items


def extract_pages(pdf_path: Path) -> list[str]:
    """Extrae el texto de cada página del PDF usando pypdf."""
    reader = PdfReader(str(pdf_path))
    return [page.extract_text() or "" for page in reader.pages]


def _detect_section_boundaries(pages: list[str]) -> tuple[int, int]:
    """Devuelve índices (0-based) `(body_start, scripts_start)` dentro de `pages`."""
    body_start = 0
    for idx, page in enumerate(pages):
        if CARD_DELIMITER in page:
            body_start = idx
            break

    scripts_start = len(pages)
    for idx in range(body_start, len(pages)):
        if SCRIPTS_START_PATTERN.search(pages[idx]):
            scripts_start = idx
            break

    return body_start, scripts_start


def _extract_new_program_keys(index_text: str) -> set[tuple[ProgramCategory, str]]:
    """Detecta pares `(categoría, nombre normalizado)` marcados con NUEVO en el índice."""
    new_keys: set[tuple[ProgramCategory, str]] = set()
    current_category: ProgramCategory | None = None

    for raw_line in index_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        norm = normalize_text(line)
        matched_section = False
        for header, category in SECTION_HEADERS.items():
            if norm.startswith(header):
                current_category = category
                matched_section = True
                break
        if matched_section:
            continue
        if "NUEVO" in line and current_category is not None:
            cleaned = re.sub(r"^[•\-*\s]+", "", line)
            cleaned = re.sub(r"\s*NUEVO\s*$", "", cleaned).strip()
            if cleaned:
                new_keys.add((current_category, normalize_text(cleaned)))
    return new_keys


def _is_new_program(
    category: ProgramCategory,
    title: str,
    new_keys: set[tuple[ProgramCategory, str]],
) -> bool:
    norm_title = normalize_text(title)
    if (category, norm_title) in new_keys:
        return True
    stripped = re.sub(r"^programa especial en ", "", norm_title).strip()
    return (category, stripped) in new_keys


def _extract_labeled_line(text: str, label_pattern: str) -> str | None:
    match = re.search(label_pattern, text, re.IGNORECASE)
    if not match:
        return None
    return _clean_whitespace(match.group(1))


def _extract_between(text: str, start_pattern: str, end_patterns: list[str]) -> str:
    start_match = re.search(start_pattern, text, re.IGNORECASE)
    if not start_match:
        return ""
    remainder = text[start_match.end() :]
    earliest_end = len(remainder)
    for end_pat in end_patterns:
        end_match = re.search(end_pat, remainder, re.IGNORECASE)
        if end_match and end_match.start() < earliest_end:
            earliest_end = end_match.start()
    return remainder[:earliest_end].strip()


def _normalize_modality(modality_raw: str | None) -> str:
    if not modality_raw:
        return "desconocida"
    norm = normalize_text(modality_raw)
    has_online = any(k in norm for k in ("en linea", "online", "virtual"))
    has_presencial = "presencial" in norm
    has_hibrida = "hibrida" in norm

    if has_presencial and has_hibrida:
        return "mixta"
    if has_hibrida:
        return "hibrida"
    if has_presencial and has_online:
        return "mixta"
    if has_presencial:
        return "presencial"
    if has_online:
        return "en_linea"
    return "desconocida"


def _parse_header_and_title(
    card_lines: list[str],
) -> tuple[str, str | None, str | None, str | None]:
    """Separa título (puede ocupar 1-2 líneas), nota de cupos, tagline y resolución."""
    stop_markers = (
        "Detalles del Programa",
        "Avalado y reconocido",
        "Avalada y reconocida",
        "Títulos registrados",
        "CUPOS:",
        "¡",
        "¿",
        "Para ",
        "Convalida ",
        "Lidera ",
        "Forma ",
    )

    title_parts: list[str] = []
    idx = 0
    while idx < len(card_lines):
        line = card_lines[idx]
        if idx > 0 and (
            line.startswith(stop_markers)
            or re.match(r"^(RPC|Resoluci[oó]n|Aval\s)", line, re.IGNORECASE)
        ):
            break
        if idx == 0:
            title_parts.append(line)
            idx += 1
            # Si la línea termina en preposición/conjunción/artículo, el título continúa.
            if not re.search(r"\b(de|del|en|y|e|a|la|las|el|los|con|para)$", line, re.IGNORECASE):
                break
            continue
        title_parts.append(line)
        idx += 1
        if len(title_parts) >= 3:
            break

    title = _clean_whitespace(" ".join(title_parts))
    rest = "\n".join(card_lines[idx:])
    resolution = _extract_labeled_line(
        rest,
        r"((?:RPC-[A-Z0-9\-\.]+)|(?:Resoluci[oó]n\s+No\.\s*[^\n]+))",
    )

    tagline: str | None = None
    accreditation_lines: list[str] = []
    for line in card_lines[idx:]:
        if line.startswith("Detalles del Programa"):
            break
        if line.startswith("CUPOS:"):
            continue
        if line.startswith(("Avalad", "Títulos registrados", "Educación Superior (CACES)")):
            accreditation_lines.append(line)
        elif line.startswith(("RPC-", "Resolución", "Aval institucional:")):
            continue
        elif tagline is None:
            tagline = line
    accreditation = _clean_whitespace(" ".join(accreditation_lines)) or None
    return title, tagline, accreditation, resolution


def _parse_pricing_and_conditions(
    card_text: str,
    requirements: list[str],
) -> tuple[PricingInfo, ConditionProfile | None, ConditionProfile | None]:
    """Extrae precios, cuotas y condiciones diferenciadas ITB vs. otras IES."""
    inv_block = _extract_between(
        card_text,
        r"Inversi[oó]n\s+Total",
        [
            r"\nDirigido\s+a\b",
            r"\nRequisitos\s+de\s+Admisi[oó]n\b",
            r"\nMaterias\s+destacadas\s*:",
            r"\nPDF(?:\s+informativo|\s+e\s+imagen)?\s*:",
            r"\nImagen\s*:",
        ],
    )
    pricing = PricingInfo(raw_pricing_text=inv_block)

    if not inv_block:
        return pricing, None, None

    # Cargos únicos
    if m := re.search(r"Inscripci[oó]n:\s*\$([\d,]+(?:\.\d{1,2})?)", inv_block, re.I):
        pricing.inscription_usd = _parse_money(m.group(1))
    if m := re.search(r"Preuniversitario\s*\(PRE\):\s*\$([\d,]+(?:\.\d{1,2})?)", inv_block, re.I):
        pricing.preuniversitario_usd = _parse_money(m.group(1))
    if m := re.search(r"Matr[ií]cula:\s*\$([\d,]+(?:\.\d{1,2})?)", inv_block, re.I):
        pricing.enrollment_usd = _parse_money(m.group(1))
    if m := re.search(r"Homologaci[oó]n:\s*\$([\d,]+(?:\.\d{1,2})?)", inv_block, re.I):
        pricing.homologation_usd = _parse_money(m.group(1))
    if m := re.search(
        r"Convalidaci[oó]n:\s*\$([\d,]+(?:\.\d{1,2})?)([^\n]*)",
        inv_block,
        re.I,
    ):
        pricing.convalidation_usd = _parse_money(m.group(1))
        if re.search(r"exonerad[oa]\s+para\s+graduados\s+del\s+ITB", m.group(2), re.I):
            pricing.convalidation_waived_for_itb = True

    if m := re.search(r"Pago\s+de\s+contado:\s*\$([\d,]+(?:\.\d{1,2})?)", inv_block, re.I):
        pricing.cash_total_usd = _parse_money(m.group(1))

    # Mensualidades de carreras de grado
    if m := re.search(
        r"Cuota\s+mensual\s+normal:\s*\$([\d,]+(?:\.\d{1,2})?)"
        r"(?:\s*[·•\-]\s*con\s+pronto\s+pago:\s*\$([\d,]+(?:\.\d{1,2})?))?"
        r"(?:\s*\((\d+)\s+cuotas\s+por\s+(?:semestre|per[ií]odo)\))?",
        inv_block,
        re.I,
    ):
        pricing.monthly_fee_usd = _parse_money(m.group(1))
        if m.group(2):
            pricing.monthly_fee_early_payment_usd = _parse_money(m.group(2))
        pricing.installment_options.append(
            InstallmentOption(
                label=m.group(0).strip(),
                origin="general",
                installment_amount_usd=pricing.monthly_fee_usd,
                early_payment_amount_usd=pricing.monthly_fee_early_payment_usd,
                installments_per_period=int(m.group(3)) if m.group(3) else None,
            )
        )
    elif m := re.search(
        r"(?:Mensualidad\s+de|Cuota\s+mensual:)\s*\$([\d,]+(?:\.\d{1,2})?)"
        r"(?:\s*\((\d+)\s+cuotas\s+por\s+(?:semestre|per[ií]odo)\))?",
        inv_block,
        re.I,
    ):
        pricing.monthly_fee_usd = _parse_money(m.group(1))
        pricing.installment_options.append(
            InstallmentOption(
                label=m.group(0).strip(),
                origin="general",
                installment_amount_usd=pricing.monthly_fee_usd,
                installments_per_period=int(m.group(2)) if m.group(2) else None,
            )
        )

    # Descuentos e inglés
    disc_lines = [
        line.strip()
        for line in inv_block.splitlines()
        if re.search(r"(^Descuentos?:|^Beneficio:|\d+%\s+de\s+descuento)", line.strip(), re.I)
    ]
    if disc_lines:
        pricing.discounts_text = _clean_whitespace(" ".join(disc_lines))

    if eng := _extract_labeled_line(inv_block, r"Ingl[eé]s:\s*(.+?)(?:\n|$)"):
        pricing.english_requirement = eng

    # Condiciones ITB vs otras IES
    itb_cond: ConditionProfile | None = None
    other_cond: ConditionProfile | None = None

    def ensure_itb() -> ConditionProfile:
        nonlocal itb_cond
        if itb_cond is None:
            itb_cond = ConditionProfile(origin="itb")
        return itb_cond

    def ensure_other() -> ConditionProfile:
        nonlocal other_cond
        if other_cond is None:
            other_cond = ConditionProfile(origin="otras_ies")
        return other_cond

    # Caso A: Total dual en una sola línea (ITB · otras instituciones)
    if m := re.search(
        r"Total\s+del\s+programa:\s*\$([\d,]+(?:\.\d{1,2})?)\s*\(graduados\s+del\s+ITB\)"
        r"\s*[·•\-]\s*\$([\d,]+(?:\.\d{1,2})?)\s*\(graduados\s+de\s+otras\s+instituciones\)",
        inv_block,
        re.I,
    ):
        pricing.program_total_itb_usd = _parse_money(m.group(1))
        pricing.program_total_other_ies_usd = _parse_money(m.group(2))
        ensure_itb().program_total_usd = pricing.program_total_itb_usd
        ensure_other().program_total_usd = pricing.program_total_other_ies_usd

    # Caso B: Bloques separados "Graduados del ITB:" / "Graduados de otras instituciones (IES):"
    # (Optometría y Laboratorio Clínico)
    itb_block_match = re.search(
        r"Graduados\s+del\s+ITB:\s*\n(.+?)(?=\nGraduados\s+de\s+otras|\nPara\s+aplicar|\nDescuento:)",
        inv_block,
        re.I | re.S,
    )
    other_block_match = re.search(
        r"Graduados\s+de\s+otras\s+instituciones(?:\s*\(IES\))?:\s*\n"
        r"(.+?)(?=\nPara\s+aplicar|\nDescuento:|\nIngl[eé]s:)",
        inv_block,
        re.I | re.S,
    )
    if itb_block_match or other_block_match:
        for origin, match in (("itb", itb_block_match), ("otras_ies", other_block_match)):
            if not match:
                continue
            seg = match.group(1)
            cnt_amt = re.search(
                r"(\d+)\s+mensualidades?\s+de\s+\$([\d,]+(?:\.\d{1,2})?)", seg, re.I
            )
            tuition_m = re.search(r"Total\s+aranceles:\s*\$([\d,]+(?:\.\d{1,2})?)", seg, re.I)
            inv_m = re.search(
                r"Inversi[oó]n\s+del\s+programa:\s*\$([\d,]+(?:\.\d{1,2})?)", seg, re.I
            )
            opt = InstallmentOption(
                label=f"Graduados {'ITB' if origin == 'itb' else 'otras IES'}",
                origin=origin,  # type: ignore[arg-type]
                installments_count=int(cnt_amt.group(1)) if cnt_amt else None,
                installment_amount_usd=_parse_money(cnt_amt.group(2)) if cnt_amt else None,
                tuition_total_usd=_parse_money(tuition_m.group(1)) if tuition_m else None,
                program_total_usd=_parse_money(inv_m.group(1)) if inv_m else None,
            )
            pricing.installment_options.append(opt)
            cond = ensure_itb() if origin == "itb" else ensure_other()
            cond.installments_count = opt.installments_count
            cond.installment_amount_usd = opt.installment_amount_usd
            cond.program_total_usd = opt.program_total_usd
            if origin == "itb":
                pricing.program_total_itb_usd = opt.program_total_usd
            else:
                pricing.program_total_other_ies_usd = opt.program_total_usd
    else:
        # Total simple (si no se capturó un total dual)
        if pricing.program_total_itb_usd is None and (
            m := re.search(r"Total\s+del\s+programa:\s*\$([\d,]+(?:\.\d{1,2})?)", inv_block, re.I)
        ):
            pricing.program_total_usd = _parse_money(m.group(1))

        # Nota tipo Ingeniería en Electricidad: "para graduados del ITB es $2,950"
        if m := re.search(
            r"para\s+graduados\s+del\s+ITB\s+es\s*\$([\d,]+(?:\.\d{1,2})?)",
            inv_block,
            re.I,
        ):
            pricing.program_total_itb_usd = _parse_money(m.group(1))
            ensure_itb().program_total_usd = pricing.program_total_itb_usd
            if pricing.program_total_usd is not None:
                pricing.program_total_other_ies_usd = pricing.program_total_usd
                ensure_other().program_total_usd = pricing.program_total_usd

        # Parsear líneas de cuotas/opciones
        final_inst_match = re.search(
            r"1\s+cuota\s+final\s+de\s*\$([\d,]+(?:\.\d{1,2})?)",
            inv_block,
            re.I,
        )
        final_inst_amt = _parse_money(final_inst_match.group(1)) if final_inst_match else None

        fac_block = _extract_between(
            inv_block,
            r"Facilidades\s+de\s+pago",
            [
                r"\nTotal\s+del\s+programa:",
                r"\nHomologaci[oó]n:",
                r"\nConvalidaci[oó]n:",
                r"\nDescuentos?:",
                r"\n\d+%\s+de\s+descuento",
                r"\nEl\s+costo\s+total",
                r"\nEl\s+valor\s+no\s+incluye",
                r"\nIngl[eé]s:",
            ],
        )
        for raw_line in fac_block.splitlines():
            line = raw_line.strip().lstrip("•-* ").strip()
            if not line or re.match(r"^1\s+cuota\s+final", line, re.I):
                continue
            cuota_m = re.search(
                r"(\d+)\s+cuotas\s+de\s*\$([\d,]+(?:\.\d{1,2})?)"
                r"(?:\s*\(total\s*\$([\d,]+(?:\.\d{1,2})?)\))?",
                line,
                re.I,
            )
            if not cuota_m:
                continue

            origin: ApplicantOrigin = "general"
            if re.search(r"otras\s+(?:IES|instituciones)", line, re.I):
                origin = "otras_ies"
            elif re.search(r"\bITB\b", line, re.I):
                origin = "itb"

            profile: str | None = None
            if ":" in line:
                left = line.split(":", 1)[0].strip()
                if not re.match(r"^Opci[oó]n\s+\d+", left, re.I):
                    profile = left

            opt = InstallmentOption(
                label=line,
                origin=origin,
                profile=profile,
                installments_count=int(cuota_m.group(1)),
                installment_amount_usd=_parse_money(cuota_m.group(2)),
                final_installment_amount_usd=final_inst_amt,
                program_total_usd=(
                    _parse_money(cuota_m.group(3))
                    if cuota_m.group(3)
                    else pricing.program_total_usd
                ),
                cash_total_usd=pricing.cash_total_usd,
            )
            pricing.installment_options.append(opt)
            if origin == "itb":
                cond = ensure_itb()
                cond.installments_count = opt.installments_count
                cond.installment_amount_usd = opt.installment_amount_usd
                if opt.program_total_usd is not None:
                    cond.program_total_usd = opt.program_total_usd
            elif origin == "otras_ies":
                cond = ensure_other()
                cond.installments_count = opt.installments_count
                cond.installment_amount_usd = opt.installment_amount_usd
                if opt.program_total_usd is not None:
                    cond.program_total_usd = opt.program_total_usd

    # Propagar exoneración de convalidación y notas ITB vs otras IES
    if pricing.convalidation_usd is not None:
        if pricing.convalidation_waived_for_itb:
            itb = ensure_itb()
            itb.convalidation_fee_usd = 0.0
            itb.convalidation_waived = True
            other = ensure_other()
            other.convalidation_fee_usd = pricing.convalidation_usd
        elif itb_cond is not None or other_cond is not None:
            ensure_itb().convalidation_fee_usd = pricing.convalidation_usd
            ensure_other().convalidation_fee_usd = pricing.convalidation_usd

    if re.search(r"seleccionar\s+el\s+convenio\s+ITB", inv_block, re.I):
        itb = ensure_itb()
        itb.requires_convenio_selection = True
        itb.notes.append("Al momento de la inscripción se debe seleccionar el convenio ITB.")

    if m := re.search(r"(Graduados\s+del\s+ITB\s+del\s+[aá]rea:\s*[^\n]+)", inv_block, re.I):
        ensure_itb().english_modules_note = _clean_whitespace(m.group(1))

    for req in requirements:
        if re.search(r"Graduados\s+del\s+ITB.*(directa|directamente)", req, re.I):
            ensure_itb().direct_admission = True
            ensure_itb().notes.append(req)
        elif re.search(r"(otras\s+instituciones|otra\s+IES)", req, re.I):
            ensure_other().additional_documents.append(req)

    return pricing, itb_cond, other_cond


def _parse_program_card(
    card_text: str,
    category: ProgramCategory,
    *,
    version_tag: str,
    source_file: str,
    new_keys: set[tuple[ProgramCategory, str]],
    seen_ids: dict[str, int],
) -> ProgramRecord | None:
    cleaned = _strip_footer(card_text)
    raw_lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    while raw_lines and normalize_text(raw_lines[0]) in SECTION_HEADERS:
        raw_lines.pop(0)
    if not raw_lines:
        return None

    card_joined = "\n".join(raw_lines)
    title, tagline, accreditation, resolution = _parse_header_and_title(raw_lines)

    base_id = f"{category}:{slugify(title)}"
    count = seen_ids.get(base_id, 0) + 1
    seen_ids[base_id] = count
    program_id = base_id if count == 1 else f"{base_id}-{count}"

    degree_title = _extract_labeled_line(card_joined, r"T[ií]tulo\s+a\s+obtener:\s*([^\n]+)")
    duration_text = _extract_labeled_line(card_joined, r"Duraci[oó]n:\s*([^\n]+)")
    # Si "Duración:" viene vacía en esa línea, capturar bloque siguiente (ej. Comunicación)
    if not duration_text or duration_text.endswith(":"):
        dur_block = _extract_between(card_joined, r"Duraci[oó]n:\s*", [r"\nModalidad:"])
        duration_text = _clean_whitespace(dur_block) or None

    modality_raw = _extract_labeled_line(card_joined, r"Modalidad:\s*([^\n]+)")
    campus = _extract_labeled_line(card_joined, r"Campus:\s*([^\n]+)")
    graduation_option = _extract_labeled_line(card_joined, r"Titulaci[oó]n:\s*([^\n]+)")

    location_block = _extract_between(
        card_joined,
        r"Ubicaci[oó]n\s*\n",
        [r"\nHorarios?", r"\nInversi[oó]n\s+Total"],
    )
    location_text = _clean_whitespace(location_block) or None

    schedule_block = _extract_between(
        card_joined,
        r"\nHorarios?(?:\s*\([^)]+\))?\s*\n",
        [r"\nTitulaci[oó]n:", r"\nInversi[oó]n\s+Total"],
    )
    schedule_text = " | ".join(_unwrap_bullets(schedule_block)) or None

    target_block = _extract_between(
        card_joined,
        r"\nDirigido\s+a\s*\n",
        [r"\nRequisitos\s+de\s+Admisi[oó]n", r"\nPDF", r"\nImagen:"],
    )
    target_audience = _unwrap_bullets(target_block)

    req_block = _extract_between(
        card_joined,
        r"\nRequisitos\s+de\s+Admisi[oó]n\s*\n",
        [r"\nPDF(?:\s+informativo|\s+e\s+imagen)?\s*:", r"\nImagen\s*:"],
    )
    requirements = _unwrap_bullets(req_block)

    subjects_raw = _extract_between(
        card_joined,
        r"Materias\s+destacadas:\s*",
        [r"\nRequisitos\s+de\s+Admisi[oó]n", r"\nPDF", r"\nImagen:"],
    )
    featured_subjects = (
        [
            _clean_whitespace(s)
            for s in _clean_whitespace(subjects_raw).rstrip(".").split(",")
            if s.strip()
        ]
        if subjects_raw
        else []
    )

    professional_field = _extract_labeled_line(card_joined, r"Campo\s+profesional:\s*([^\n]+)")

    pdf_match = re.search(r"PDF\s+informativo:\s*(https?://\S+)", card_joined, re.I)
    img_match = re.search(r"Imagen:\s*(https?://\S+)", card_joined, re.I)

    pricing, itb_cond, other_cond = _parse_pricing_and_conditions(card_joined, requirements)

    return ProgramRecord(
        program_id=program_id,
        version_tag=version_tag,
        source_file=source_file,
        name=title,
        category=category,
        degree_title=degree_title,
        modality_raw=modality_raw,
        modality=_normalize_modality(modality_raw),  # type: ignore[arg-type]
        duration_text=duration_text,
        campus=campus,
        location_text=location_text,
        schedule_text=schedule_text,
        graduation_option=graduation_option,
        accreditation_text=accreditation,
        resolution_code=resolution,
        tagline=tagline,
        target_audience=target_audience,
        admission_requirements=requirements,
        featured_subjects=featured_subjects,
        professional_field=professional_field,
        is_new_in_version=_is_new_program(category, title, new_keys),
        pricing=pricing,
        conditions_itb=itb_cond,
        conditions_other_ies=other_cond,
        info_pdf_url=pdf_match.group(1) if pdf_match else None,
        image_url=img_match.group(1) if img_match else None,
        raw_text=card_joined,
    )


def parse_programs(
    pages: list[str],
    *,
    version_tag: str,
    source_file: str,
) -> tuple[list[ProgramRecord], int]:
    """Parsea todas las fichas de programas y devuelve `(programs, scripts_start_index)`."""
    body_start, scripts_start = _detect_section_boundaries(pages)
    index_text = "\n".join(pages[:body_start])
    new_keys = _extract_new_program_keys(index_text)

    body = _strip_footer("\n".join(pages[body_start:scripts_start]))
    chunks = body.split(CARD_DELIMITER)[:-1]

    programs: list[ProgramRecord] = []
    seen_ids: dict[str, int] = {}
    current_category: ProgramCategory = "grado"

    for chunk in chunks:
        lines = [line.strip() for line in chunk.splitlines() if line.strip()]
        if lines:
            maybe_header = normalize_text(lines[0])
            if maybe_header in SECTION_HEADERS:
                current_category = SECTION_HEADERS[maybe_header]

        record = _parse_program_card(
            chunk,
            current_category,
            version_tag=version_tag,
            source_file=source_file,
            new_keys=new_keys,
            seen_ids=seen_ids,
        )
        if record is not None:
            programs.append(record)

    return programs, scripts_start


def parse_style_reference_scripts(
    pages: list[str],
    scripts_start: int,
    *,
    version_tag: str,
    source_file: str,
) -> list[StyleReferenceScript]:
    """Extrae los guiones conversacionales finales solo como referencia de estilo."""
    if scripts_start >= len(pages):
        return []

    page_range = f"{scripts_start + 1}-{len(pages)}"
    raw_text = _strip_footer("\n".join(pages[scripts_start:])).strip()
    raw_text = re.sub(r"^Guiones\s+de\s+di[aá]logos\s+reales[^\n]*\n?", "", raw_text, flags=re.I)

    stage_pattern = re.compile(r"^(\d+)\.\s+([^\n]+)$", re.MULTILINE)
    stage_matches = list(stage_pattern.finditer(raw_text))
    if not stage_matches:
        return [
            StyleReferenceScript(
                script_id=f"{version_tag}:style:01",
                version_tag=version_tag,
                source_file=source_file,
                stage_title="Guiones conversacionales UBE",
                dialogue_text=raw_text,
                page_range=page_range,
            )
        ]

    scripts: list[StyleReferenceScript] = []
    for idx, match in enumerate(stage_matches):
        stage_num = int(match.group(1))
        stage_title = _clean_whitespace(match.group(2))
        block_start = match.end()
        block_end = (
            stage_matches[idx + 1].start() if idx + 1 < len(stage_matches) else len(raw_text)
        )
        stage_body = raw_text[block_start:block_end].strip()

        objective = _extract_labeled_line(stage_body, r"Objetivo:\s*([^\n]+)")
        example_pattern = re.compile(r"^(Ejemplo\s+\d+[^\n]*)$", re.MULTILINE)
        ex_matches = list(example_pattern.finditer(stage_body))

        if not ex_matches:
            scripts.append(
                StyleReferenceScript(
                    script_id=f"{version_tag}:style:{stage_num:02d}",
                    version_tag=version_tag,
                    source_file=source_file,
                    stage_number=stage_num,
                    stage_title=stage_title,
                    objective=objective,
                    dialogue_text=stage_body,
                    page_range=page_range,
                )
            )
            continue

        for ex_idx, ex_match in enumerate(ex_matches):
            ex_title = _clean_whitespace(ex_match.group(1))
            ex_start = ex_match.end()
            ex_end = (
                ex_matches[ex_idx + 1].start() if ex_idx + 1 < len(ex_matches) else len(stage_body)
            )
            dialogue = stage_body[ex_start:ex_end].strip()
            scripts.append(
                StyleReferenceScript(
                    script_id=f"{version_tag}:style:{stage_num:02d}-{ex_idx + 1:02d}",
                    version_tag=version_tag,
                    source_file=source_file,
                    stage_number=stage_num,
                    stage_title=stage_title,
                    objective=objective,
                    example_title=ex_title,
                    dialogue_text=dialogue,
                    page_range=page_range,
                )
            )

    return scripts


def parse_catalog_pdf(
    pdf_path: Path,
    *,
    version_tag: str,
) -> tuple[list[ProgramRecord], list[StyleReferenceScript], int, str]:
    """Punto de entrada unificado para parsear el PDF del catálogo."""
    pages = extract_pages(pdf_path)
    source_file = str(pdf_path)
    programs, scripts_start = parse_programs(
        pages,
        version_tag=version_tag,
        source_file=source_file,
    )
    scripts = parse_style_reference_scripts(
        pages,
        scripts_start,
        version_tag=version_tag,
        source_file=source_file,
    )
    excluded_pages = f"{scripts_start + 1}-{len(pages)}" if scripts_start < len(pages) else "none"
    return programs, scripts, len(pages), excluded_pages
