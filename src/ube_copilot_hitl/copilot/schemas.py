"""Esquemas estructurados para el router LLM, redactor y cola de curación."""

from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

RouterIntent = Literal[
    "consulta_programa",
    "objecion",
    "cierre_pago",
    "pide_humano",
    "otro",
]

CurationStatus = Literal["PENDING", "APPROVED", "REJECTED"]


class RouterDecision(BaseModel):
    """Salida estructurada del LLM router + evaluación de certeza."""

    intent: RouterIntent = "otro"
    program_id: str | None = None
    program_name: str | None = None
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0)
    has_direct_evidence: bool = False
    has_commercial_block: bool = False
    is_scholarship_or_homologation_doubt: bool = False
    missing_evidence_reason: str | None = None
    reasoning_short: str = ""


class WriterOutput(BaseModel):
    """Salida estructurada del LLM redactor."""

    reply_text: str
    summary_3_lines: list[str] = Field(default_factory=list, max_length=3)


class CurationItem(BaseModel):
    """Ítem registrado en `curation_queue` tras edición o respuesta humana."""

    item_id: str = Field(default_factory=lambda: str(uuid4()))
    ticket_id: str | None = None
    thread_id: str
    program_id: str | None = None
    question: str
    original_draft: str = ""
    proposed_answer: str
    status: CurationStatus = "PENDING"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reviewed_at: datetime | None = None
    reviewer_notes: str | None = None


class ApprovedFAQ(BaseModel):
    """FAQ aprobada promovida desde `curation_queue`."""

    faq_id: str = Field(default_factory=lambda: str(uuid4()))
    curation_item_id: str
    program_id: str | None = None
    question: str
    answer: str
    approved_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
