"""Cola de curación (`curation_queue`) y almacén de FAQs aprobadas."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from loguru import logger

from ube_copilot_hitl.copilot.schemas import ApprovedFAQ, CurationItem, CurationStatus


class CurationStore(Protocol):
    """Contrato de persistencia para `curation_queue` y FAQs aprobadas."""

    async def enqueue(self, item: CurationItem) -> CurationItem: ...

    async def list_items(self, status: CurationStatus | None = None) -> list[CurationItem]: ...

    async def get_item(self, item_id: str) -> CurationItem | None: ...

    async def approve(
        self,
        item_id: str,
        *,
        reviewer_notes: str | None = None,
    ) -> tuple[CurationItem, ApprovedFAQ] | None: ...

    async def reject(
        self,
        item_id: str,
        *,
        reviewer_notes: str | None = None,
    ) -> CurationItem | None: ...

    async def list_faqs(self) -> list[ApprovedFAQ]: ...


class InMemoryCurationStore:
    """Almacén en memoria para `curation_queue` y `approved_faqs`."""

    def __init__(self) -> None:
        self._items: dict[str, CurationItem] = {}
        self._faqs: list[ApprovedFAQ] = []

    async def enqueue(self, item: CurationItem) -> CurationItem:
        self._items[item.item_id] = item
        logger.bind(
            curation_item_id=item.item_id,
            thread_id=item.thread_id,
            program_id=item.program_id,
            status=item.status,
        ).info("curation_item_enqueued")
        return item

    async def list_items(self, status: CurationStatus | None = None) -> list[CurationItem]:
        items = list(self._items.values())
        if status is not None:
            items = [item for item in items if item.status == status]
        return items

    async def get_item(self, item_id: str) -> CurationItem | None:
        return self._items.get(item_id)

    async def approve(
        self,
        item_id: str,
        *,
        reviewer_notes: str | None = None,
    ) -> tuple[CurationItem, ApprovedFAQ] | None:
        item = self._items.get(item_id)
        if item is None:
            return None
        item.status = "APPROVED"
        item.reviewed_at = datetime.now(UTC)
        item.reviewer_notes = reviewer_notes
        faq = ApprovedFAQ(
            curation_item_id=item.item_id,
            program_id=item.program_id,
            question=item.question,
            answer=item.proposed_answer,
        )
        self._faqs.append(faq)
        logger.bind(
            curation_item_id=item.item_id,
            faq_id=faq.faq_id,
            program_id=item.program_id,
            status="APPROVED",
        ).info("curation_item_approved")
        return item, faq

    async def reject(
        self,
        item_id: str,
        *,
        reviewer_notes: str | None = None,
    ) -> CurationItem | None:
        item = self._items.get(item_id)
        if item is None:
            return None
        item.status = "REJECTED"
        item.reviewed_at = datetime.now(UTC)
        item.reviewer_notes = reviewer_notes
        logger.bind(
            curation_item_id=item.item_id,
            program_id=item.program_id,
            status="REJECTED",
        ).info("curation_item_rejected")
        return item

    async def list_faqs(self) -> list[ApprovedFAQ]:
        return list(self._faqs)
