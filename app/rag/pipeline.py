"""Orquestador y CLI del pipeline de ingesta del catálogo UBE."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from app.rag.chunker import build_academic_chunks
from app.rag.parser import parse_catalog_pdf
from app.rag.rules import apply_policy_rules
from app.rag.schemas import (
    IngestionManifest,
    IngestionResult,
    PricingOptionRow,
    ProgramRecord,
)

DEFAULT_CATALOG_PDF = Path("data/catalogs/Catalogo_Carreras_UBE_Noviembre_2026_v2.pdf")
DEFAULT_OUTPUT_DIR = Path("data/processed")


def _compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _flatten_pricing_options(programs: list[ProgramRecord]) -> list[PricingOptionRow]:
    """Construye la tabla normalizada `program_pricing_options`."""
    rows: list[PricingOptionRow] = []

    for program in programs:
        if program.is_catalog_placeholder:
            continue

        pricing = program.pricing
        if pricing.installment_options:
            for idx, opt in enumerate(pricing.installment_options, start=1):
                convalidation_waived = pricing.convalidation_waived_for_itb and opt.origin == "itb"
                convalidation_usd = 0.0 if convalidation_waived else pricing.convalidation_usd
                program_total = opt.program_total_usd
                if program_total is None:
                    if opt.origin == "itb" and pricing.program_total_itb_usd is not None:
                        program_total = pricing.program_total_itb_usd
                    elif (
                        opt.origin == "otras_ies"
                        and pricing.program_total_other_ies_usd is not None
                    ):
                        program_total = pricing.program_total_other_ies_usd
                    else:
                        program_total = pricing.program_total_usd

                rows.append(
                    PricingOptionRow(
                        option_id=f"{program.version_tag}:{program.program_id}:opt-{idx}",
                        program_id=program.program_id,
                        version_tag=program.version_tag,
                        program_name=program.name,
                        category=program.category,
                        status=program.status,
                        modality=program.modality,
                        origin=opt.origin,
                        profile=opt.profile,
                        inscription_usd=pricing.inscription_usd,
                        preuniversitario_usd=pricing.preuniversitario_usd,
                        enrollment_usd=pricing.enrollment_usd,
                        homologation_usd=pricing.homologation_usd,
                        convalidation_usd=convalidation_usd,
                        convalidation_waived=convalidation_waived,
                        installments_count=opt.installments_count,
                        installment_amount_usd=opt.installment_amount_usd,
                        final_installment_amount_usd=opt.final_installment_amount_usd,
                        early_payment_amount_usd=opt.early_payment_amount_usd,
                        installments_per_period=opt.installments_per_period,
                        tuition_total_usd=opt.tuition_total_usd,
                        program_total_usd=program_total,
                        cash_total_usd=opt.cash_total_usd or pricing.cash_total_usd,
                        label=opt.label,
                    )
                )
        else:
            rows.append(
                PricingOptionRow(
                    option_id=f"{program.version_tag}:{program.program_id}:opt-1",
                    program_id=program.program_id,
                    version_tag=program.version_tag,
                    program_name=program.name,
                    category=program.category,
                    status=program.status,
                    modality=program.modality,
                    origin="general",
                    inscription_usd=pricing.inscription_usd,
                    preuniversitario_usd=pricing.preuniversitario_usd,
                    enrollment_usd=pricing.enrollment_usd,
                    homologation_usd=pricing.homologation_usd,
                    convalidation_usd=pricing.convalidation_usd,
                    convalidation_waived=False,
                    program_total_usd=pricing.program_total_usd,
                    cash_total_usd=pricing.cash_total_usd,
                    label="Tarifa base",
                )
            )

    return rows


def _write_jsonl(path: Path, items: list[BaseModel]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item.model_dump(mode="json"), ensure_ascii=False) + "\n")


def ingest_catalog(
    pdf_path: str | Path = DEFAULT_CATALOG_PDF,
    *,
    version_tag: str,
    output_dir: str | Path | None = DEFAULT_OUTPUT_DIR,
) -> IngestionResult:
    """Ejecuta la ingesta completa separando tablas, chunks RAG y guiones de estilo."""
    clean_tag = version_tag.strip()
    if not clean_tag:
        raise ValueError("version_tag no puede estar vacío.")

    source_path = Path(pdf_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"No se encontró el catálogo PDF en: {source_path}")

    raw_programs, style_scripts, total_pages, excluded_pages = parse_catalog_pdf(
        source_path,
        version_tag=clean_tag,
    )
    programs, policy_rules = apply_policy_rules(
        raw_programs,
        version_tag=clean_tag,
        source_file=str(source_path),
    )
    pricing_options = _flatten_pricing_options(programs)
    academic_chunks = build_academic_chunks(programs)

    by_category = dict(sorted(Counter(p.category for p in programs).items()))
    by_status = dict(sorted(Counter(p.status for p in programs).items()))

    output_files: dict[str, str] = {}
    if output_dir is not None:
        target_dir = Path(output_dir) / clean_tag
        target_dir.mkdir(parents=True, exist_ok=True)

        paths = {
            "programs": target_dir / "programs.jsonl",
            "program_pricing_options": target_dir / "program_pricing_options.jsonl",
            "program_policy_rules": target_dir / "program_policy_rules.jsonl",
            "academic_chunks": target_dir / "academic_chunks.jsonl",
            "style_reference_scripts": target_dir / "style_reference_scripts.jsonl",
            "manifest": target_dir / "manifest.json",
        }
        _write_jsonl(paths["programs"], programs)
        _write_jsonl(paths["program_pricing_options"], pricing_options)
        _write_jsonl(paths["program_policy_rules"], policy_rules)
        _write_jsonl(paths["academic_chunks"], academic_chunks)
        _write_jsonl(paths["style_reference_scripts"], style_scripts)
        output_files = {name: str(path) for name, path in paths.items()}

    manifest = IngestionManifest(
        version_tag=clean_tag,
        source_file=str(source_path),
        source_sha256=_compute_sha256(source_path),
        ingested_at=datetime.now(UTC),
        total_pages=total_pages,
        programs_total=len(programs),
        programs_by_category=by_category,
        programs_by_status=by_status,
        pricing_options_total=len(pricing_options),
        academic_chunks_total=len(academic_chunks),
        policy_rules_total=len(policy_rules),
        style_scripts_excluded_count=len(style_scripts),
        excluded_script_pages=excluded_pages,
        output_files=output_files,
    )

    if output_dir is not None:
        manifest_path = Path(output_files["manifest"])
        manifest_path.write_text(
            json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return IngestionResult(
        manifest=manifest,
        programs=programs,
        pricing_options=pricing_options,
        policy_rules=policy_rules,
        academic_chunks=academic_chunks,
        style_reference_scripts=style_scripts,
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ingesta del catálogo PDF de UBE con separación de precios, RAG y guiones."
    )
    parser.add_argument(
        "--pdf",
        type=Path,
        default=DEFAULT_CATALOG_PDF,
        help="Ruta al archivo PDF del catálogo.",
    )
    parser.add_argument(
        "--version-tag",
        required=True,
        help="Etiqueta de versión para trazabilidad (ej. ube-2026-11-v2).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directorio base de salida (se creará una subcarpeta por version_tag).",
    )
    return parser


def main() -> None:
    args = _build_arg_parser().parse_args()
    result = ingest_catalog(
        args.pdf,
        version_tag=args.version_tag,
        output_dir=args.output_dir,
    )
    print(json.dumps(result.manifest.model_dump(mode="json"), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
