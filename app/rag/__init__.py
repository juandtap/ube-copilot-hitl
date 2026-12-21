"""Pipeline de ingesta y preparación RAG para catálogos UBE."""

from app.rag.schemas import (
    AcademicChunk,
    ConditionProfile,
    IngestionManifest,
    IngestionResult,
    PricingInfo,
    PricingOptionRow,
    ProgramCategory,
    ProgramPolicyRule,
    ProgramRecord,
    ProgramStatus,
    RoutingAction,
    StyleReferenceScript,
)

__all__ = [
    "AcademicChunk",
    "ConditionProfile",
    "IngestionManifest",
    "IngestionResult",
    "PricingInfo",
    "PricingOptionRow",
    "ProgramCategory",
    "ProgramPolicyRule",
    "ProgramRecord",
    "ProgramStatus",
    "RoutingAction",
    "StyleReferenceScript",
    "ingest_catalog",
]


def __getattr__(name: str):
    if name == "ingest_catalog":
        from app.rag.pipeline import ingest_catalog

        return ingest_catalog
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
