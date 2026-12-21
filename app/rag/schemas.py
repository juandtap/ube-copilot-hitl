"""Esquemas Pydantic para el pipeline de ingesta del catálogo UBE."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ProgramCategory = Literal[
    "grado",
    "programa_especial",
    "validacion_trayectoria",
    "maestria",
]

ProgramStatus = Literal["activa", "cerrada", "sin_cupo"]

RoutingAction = Literal["ofrecer", "derivar", "lista_de_espera"]

ApplicantOrigin = Literal["general", "itb", "otras_ies"]


class InstallmentOption(BaseModel):
    """Opción individual de cuotas/pago dentro de un programa."""

    label: str
    origin: ApplicantOrigin = "general"
    profile: str | None = None
    installments_count: int | None = None
    installment_amount_usd: float | None = None
    final_installment_amount_usd: float | None = None
    early_payment_amount_usd: float | None = None
    tuition_total_usd: float | None = None
    program_total_usd: float | None = None
    cash_total_usd: float | None = None
    installments_per_period: int | None = None


class PricingInfo(BaseModel):
    """Resumen estructurado de costos e inversión de un programa."""

    currency: str = "USD"
    inscription_usd: float | None = None
    preuniversitario_usd: float | None = None
    enrollment_usd: float | None = None
    homologation_usd: float | None = None
    convalidation_usd: float | None = None
    convalidation_waived_for_itb: bool = False
    monthly_fee_usd: float | None = None
    monthly_fee_early_payment_usd: float | None = None
    program_total_usd: float | None = None
    program_total_itb_usd: float | None = None
    program_total_other_ies_usd: float | None = None
    cash_total_usd: float | None = None
    discounts_text: str | None = None
    english_requirement: str | None = None
    installment_options: list[InstallmentOption] = Field(default_factory=list)
    raw_pricing_text: str = ""


class ConditionProfile(BaseModel):
    """Condiciones diferenciadas para graduados ITB vs. otras IES."""

    origin: Literal["itb", "otras_ies"]
    program_total_usd: float | None = None
    installments_count: int | None = None
    installment_amount_usd: float | None = None
    convalidation_fee_usd: float | None = None
    convalidation_waived: bool = False
    direct_admission: bool = False
    requires_convenio_selection: bool = False
    english_modules_note: str | None = None
    additional_documents: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ProgramRecord(BaseModel):
    """Registro estructurado principal de la tabla `programs`."""

    program_id: str
    version_tag: str
    source_file: str
    name: str
    category: ProgramCategory
    degree_title: str | None = None
    modality_raw: str | None = None
    modality: Literal["en_linea", "presencial", "hibrida", "mixta", "desconocida"] = "desconocida"
    duration_text: str | None = None
    campus: str | None = None
    location_text: str | None = None
    schedule_text: str | None = None
    graduation_option: str | None = None
    accreditation_text: str | None = None
    resolution_code: str | None = None
    tagline: str | None = None
    target_audience: list[str] = Field(default_factory=list)
    admission_requirements: list[str] = Field(default_factory=list)
    featured_subjects: list[str] = Field(default_factory=list)
    professional_field: str | None = None
    status: ProgramStatus = "activa"
    status_note: str | None = None
    routing_action: RoutingAction = "ofrecer"
    allow_enrollment: bool = True
    waitlist_enabled: bool = False
    alternatives: list[str] = Field(default_factory=list)
    is_new_in_version: bool = False
    is_catalog_placeholder: bool = False
    pricing: PricingInfo = Field(default_factory=PricingInfo)
    conditions_itb: ConditionProfile | None = None
    conditions_other_ies: ConditionProfile | None = None
    info_pdf_url: str | None = None
    image_url: str | None = None
    raw_text: str = ""


class PricingOptionRow(BaseModel):
    """Fila normalizada para la tabla `program_pricing_options`."""

    option_id: str
    program_id: str
    version_tag: str
    program_name: str
    category: ProgramCategory
    status: ProgramStatus
    modality: str
    origin: ApplicantOrigin
    profile: str | None = None
    inscription_usd: float | None = None
    preuniversitario_usd: float | None = None
    enrollment_usd: float | None = None
    homologation_usd: float | None = None
    convalidation_usd: float | None = None
    convalidation_waived: bool = False
    installments_count: int | None = None
    installment_amount_usd: float | None = None
    final_installment_amount_usd: float | None = None
    early_payment_amount_usd: float | None = None
    installments_per_period: int | None = None
    tuition_total_usd: float | None = None
    program_total_usd: float | None = None
    cash_total_usd: float | None = None
    label: str


class ProgramPolicyRule(BaseModel):
    """Regla explícita de negocio/enrutamiento comercial asociada a un programa."""

    rule_id: str
    version_tag: str
    match_name: str
    categories: list[ProgramCategory]
    status: ProgramStatus
    routing_action: RoutingAction
    allow_enrollment: bool
    waitlist_enabled: bool
    reason: str
    instruction_for_agent: str
    alternatives: list[str] = Field(default_factory=list)
    applied_program_ids: list[str] = Field(default_factory=list)


class AcademicChunk(BaseModel):
    """Chunk académico listo para indexación híbrida (BM25 + embeddings)."""

    chunk_id: str
    program_id: str
    version_tag: str
    source_file: str
    category: ProgramCategory
    program_name: str
    chunk_type: Literal["overview", "admission_and_profile", "policy_notice"]
    status: ProgramStatus
    routing_action: RoutingAction
    modality: str
    text: str
    bm25_text: str
    metadata: dict[str, object] = Field(default_factory=dict)


class StyleReferenceScript(BaseModel):
    """Guion conversacional final excluido de índices de precios y RAG."""

    script_id: str
    version_tag: str
    source_file: str
    stage_number: int | None = None
    stage_title: str
    objective: str | None = None
    example_title: str | None = None
    dialogue_text: str
    page_range: str = "74-77"
    usage: Literal["style_reference_only"] = "style_reference_only"
    indexed_for_prices: Literal[False] = False
    indexed_for_rag: Literal[False] = False
    warning: str = (
        "Excluido del índice de precios y del RAG académico. Usar solo como "
        "referencia de tono y estructura conversacional (puede contener cifras "
        "o conteos desactualizados)."
    )


class IngestionManifest(BaseModel):
    """Resumen y trazabilidad de una ejecución de ingesta."""

    version_tag: str
    source_file: str
    source_sha256: str
    ingested_at: datetime
    total_pages: int
    programs_total: int
    programs_by_category: dict[str, int]
    programs_by_status: dict[str, int]
    pricing_options_total: int
    academic_chunks_total: int
    policy_rules_total: int
    style_scripts_excluded_count: int
    excluded_script_pages: str
    output_files: dict[str, str]


class IngestionResult(BaseModel):
    """Resultado completo en memoria de la ingesta del catálogo."""

    manifest: IngestionManifest
    programs: list[ProgramRecord]
    pricing_options: list[PricingOptionRow]
    policy_rules: list[ProgramPolicyRule]
    academic_chunks: list[AcademicChunk]
    style_reference_scripts: list[StyleReferenceScript]
