"""Pruebas del pipeline de ingesta RAG para el catálogo UBE."""

import json
from pathlib import Path

import pytest
from app.rag import ingest_catalog

CATALOG_PDF = Path("data/catalogs/Catalogo_Carreras_UBE_Noviembre_2026_v2.pdf")
VERSION_TAG = "ube-2026-11-v2"


@pytest.fixture(scope="module")
def ingestion_result(tmp_path_factory: pytest.TempPathFactory):
    output_dir = tmp_path_factory.mktemp("rag_out")
    return ingest_catalog(CATALOG_PDF, version_tag=VERSION_TAG, output_dir=output_dir)


def test_counts_and_version_tag(ingestion_result) -> None:
    manifest = ingestion_result.manifest
    assert manifest.version_tag == VERSION_TAG
    assert manifest.total_pages == 77
    assert manifest.excluded_script_pages == "74-77"
    assert manifest.programs_by_category == {
        "grado": 22,  # 21 fichas + 1 cerrada (Auditoría y Control de Gestión)
        "programa_especial": 15,  # 14 fichas + 1 cerrada (Auditoría y Control de Gestión)
        "validacion_trayectoria": 9,
        "maestria": 59,
    }
    assert manifest.programs_by_status == {
        "activa": 102,
        "cerrada": 2,
        "sin_cupo": 1,
    }
    assert manifest.style_scripts_excluded_count == 25
    assert all(p.version_tag == VERSION_TAG for p in ingestion_result.programs)
    assert all(c.version_tag == VERSION_TAG for c in ingestion_result.academic_chunks)
    assert all(s.version_tag == VERSION_TAG for s in ingestion_result.style_reference_scripts)


def test_new_programs_flagged_by_category(ingestion_result) -> None:
    new_programs = {(p.category, p.name) for p in ingestion_result.programs if p.is_new_in_version}
    assert new_programs == {
        ("grado", "Ingeniería Automotriz"),
        ("grado", "Licenciatura en Optometría"),
        ("grado", "Licenciatura en Laboratorio Clínico"),
        ("programa_especial", "Programa especial en Licenciatura en Enfermería"),
        ("maestria", "Maestría en Atención Primaria de la Salud"),
    }


def test_auditoria_control_gestion_rule_derivar(ingestion_result) -> None:
    auditoria_records = [
        p for p in ingestion_result.programs if "auditoria-y-control-de-gestion" in p.program_id
    ]
    assert len(auditoria_records) == 2
    for record in auditoria_records:
        assert record.status == "cerrada"
        assert record.routing_action == "derivar"
        assert record.allow_enrollment is False
        assert "Licenciatura en Contabilidad y Finanzas" in record.alternatives
        assert "Maestría en Contabilidad y Auditoría" in record.alternatives

    policy_chunks = [
        c
        for c in ingestion_result.academic_chunks
        if "auditoria-y-control-de-gestion" in c.program_id and c.chunk_type == "policy_notice"
    ]
    assert len(policy_chunks) == 2
    assert all(c.routing_action == "derivar" for c in policy_chunks)


def test_enfermeria_programa_especial_sin_cupo_lista_espera(ingestion_result) -> None:
    especial = next(
        p
        for p in ingestion_result.programs
        if p.category == "programa_especial" and "enfermeria" in p.program_id
    )
    assert especial.status == "sin_cupo"
    assert especial.routing_action == "lista_de_espera"
    assert especial.allow_enrollment is False
    assert especial.waitlist_enabled is True
    assert especial.pricing.program_total_itb_usd == 9300.0
    assert especial.pricing.program_total_other_ies_usd == 9500.0
    assert especial.pricing.convalidation_waived_for_itb is True

    # La carrera de grado en Enfermería debe permanecer activa.
    grado = next(
        p
        for p in ingestion_result.programs
        if p.category == "grado" and "enfermeria" in p.program_id
    )
    assert grado.status == "activa"
    assert grado.routing_action == "ofrecer"
    assert grado.allow_enrollment is True


def test_itb_vs_otras_ies_conditions_extracted(ingestion_result) -> None:
    by_id = {p.program_id: p for p in ingestion_result.programs}

    optometria = by_id["programa_especial:programa-especial-en-licenciatura-en-optometria"]
    assert optometria.conditions_itb is not None
    assert optometria.conditions_other_ies is not None
    assert optometria.conditions_itb.program_total_usd == 3900.0
    assert optometria.conditions_other_ies.program_total_usd == 4800.0
    assert optometria.conditions_itb.direct_admission is True
    assert optometria.conditions_itb.requires_convenio_selection is True
    assert optometria.conditions_other_ies.additional_documents

    electricidad = by_id["programa_especial:programa-especial-en-ingenieria-en-electricidad"]
    assert electricidad.pricing.program_total_itb_usd == 2950.0
    assert electricidad.pricing.program_total_other_ies_usd == 3130.0
    assert electricidad.modality == "mixta"

    trafico = by_id["programa_especial:programa-especial-en-ingenieria-en-trafico"]
    totals = sorted(opt.program_total_usd for opt in trafico.pricing.installment_options)
    assert totals == [3130.0, 3450.0, 4090.0]

    comunicacion = by_id["programa_especial:programa-especial-en-licenciatura-en-comunicacion"]
    comm_totals = sorted(opt.program_total_usd for opt in comunicacion.pricing.installment_options)
    assert comm_totals == [2820.0, 3660.0]


def test_scripts_excluded_from_prices_and_rag(ingestion_result) -> None:
    assert ingestion_result.style_reference_scripts
    for script in ingestion_result.style_reference_scripts:
        assert script.usage == "style_reference_only"
        assert script.indexed_for_prices is False
        assert script.indexed_for_rag is False
        assert script.page_range == "74-77"

    # Ningún chunk académico debe contener guiones comerciales ni precios en dólares.
    for chunk in ingestion_result.academic_chunks:
        assert "Asesor:" not in chunk.text
        assert "Guiones de" not in chunk.text
        assert "$" not in chunk.text
        assert chunk.metadata["contains_prices"] is False

    # Ninguna fila de precios debe provenir de los guiones finales.
    for option in ingestion_result.pricing_options:
        assert "58 maestrías" not in option.label


def test_output_files_written_as_valid_jsonl(ingestion_result) -> None:
    output_files = ingestion_result.manifest.output_files
    assert set(output_files.keys()) == {
        "programs",
        "program_pricing_options",
        "program_policy_rules",
        "academic_chunks",
        "style_reference_scripts",
        "manifest",
    }
    for name, path_str in output_files.items():
        path = Path(path_str)
        assert path.is_file()
        if name == "manifest":
            manifest_data = json.loads(path.read_text(encoding="utf-8"))
            assert manifest_data["version_tag"] == VERSION_TAG
        else:
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            assert len(rows) > 0


def test_empty_version_tag_rejected() -> None:
    with pytest.raises(ValueError, match="version_tag"):
        ingest_catalog(CATALOG_PDF, version_tag="   ", output_dir=None)
