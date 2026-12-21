"""API REST mínima para handoff_tickets, control HUMAN_LOCKED y curation_queue."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from ube_copilot_hitl.copilot.curation import CurationStore
from ube_copilot_hitl.copilot.schemas import CurationItem, CurationStatus
from ube_copilot_hitl.whatsapp.ports import HandoffTicketStore
from ube_copilot_hitl.whatsapp.service import WhatsAppWebhookService

router = APIRouter(prefix="/api", tags=["hitl"])


class TicketRespondRequest(BaseModel):
    """Respuesta o edición humana sobre un ticket abierto."""

    final_answer: str = Field(min_length=1)
    question: str | None = None


class CreateCurationRequest(BaseModel):
    """Registro manual de una respuesta/edición nueva en `curation_queue`."""

    thread_id: str = Field(min_length=1)
    program_id: str | None = None
    ticket_id: str | None = None
    question: str = Field(min_length=1)
    original_draft: str = ""
    proposed_answer: str = Field(min_length=1)


class ReviewCurationRequest(BaseModel):
    """Notas opcionales al aprobar o rechazar un ítem de curación."""

    reviewer_notes: str | None = None


@router.get("/tickets")
async def list_tickets(
    request: Request,
    ticket_status: str | None = Query(default=None, alias="status"),
) -> dict[str, Any]:
    """Lista tickets en `handoff_tickets` (opcionalmente filtrados por estado)."""
    store: HandoffTicketStore = request.app.state.ticket_store
    tickets = await store.list_tickets(status=ticket_status)
    return {
        "count": len(tickets),
        "tickets": [t.model_dump(mode="json") for t in tickets],
    }


@router.post("/tickets/{ticket_id}/respond")
async def respond_ticket(
    request: Request,
    ticket_id: str,
    body: TicketRespondRequest,
) -> dict[str, Any]:
    """Resuelve un ticket y registra la edición/respuesta humana en `curation_queue`."""
    ticket_store: HandoffTicketStore = request.app.state.ticket_store
    curation_store: CurationStore = request.app.state.curation_store

    ticket = await ticket_store.resolve_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket no encontrado.",
        )

    item = CurationItem(
        ticket_id=ticket.ticket_id,
        thread_id=ticket.thread_id,
        program_id=ticket.program_id,
        question=body.question or " / ".join(ticket.lead_messages),
        original_draft=ticket.draft_reply,
        proposed_answer=body.final_answer,
        status="PENDING",
    )
    saved = await curation_store.enqueue(item)
    return {
        "ticket": ticket.model_dump(mode="json"),
        "curation_item": saved.model_dump(mode="json"),
    }


@router.get("/threads/{thread_id}/state")
async def get_thread_state(request: Request, thread_id: str) -> dict[str, Any]:
    """Consulta si un hilo está en `HUMAN_LOCKED` o `AUTO_ACTIVE`."""
    service: WhatsAppWebhookService = request.app.state.whatsapp_service
    state = await service.get_thread_state(thread_id)
    return {"thread_id": thread_id, "state": state}


@router.post("/threads/{thread_id}/take")
async def take_thread(request: Request, thread_id: str) -> dict[str, Any]:
    """Toma un hilo (`HUMAN_LOCKED`) y cancela cualquier job pendiente."""
    service: WhatsAppWebhookService = request.app.state.whatsapp_service
    return await service.take_thread(thread_id)


@router.post("/threads/{thread_id}/release")
async def release_thread(request: Request, thread_id: str) -> dict[str, Any]:
    """Devuelve un hilo al bot (`AUTO_ACTIVE`)."""
    service: WhatsAppWebhookService = request.app.state.whatsapp_service
    return await service.release_thread(thread_id)


@router.post("/curation", status_code=status.HTTP_201_CREATED)
async def create_curation_item(
    request: Request,
    body: CreateCurationRequest,
) -> dict[str, Any]:
    """Registra una edición o respuesta nueva en `curation_queue` (`PENDING`)."""
    curation_store: CurationStore = request.app.state.curation_store
    item = CurationItem(
        ticket_id=body.ticket_id,
        thread_id=body.thread_id,
        program_id=body.program_id,
        question=body.question,
        original_draft=body.original_draft,
        proposed_answer=body.proposed_answer,
        status="PENDING",
    )
    saved = await curation_store.enqueue(item)
    return saved.model_dump(mode="json")


@router.get("/curation")
async def list_curation_items(
    request: Request,
    item_status: Annotated[CurationStatus | None, Query(alias="status")] = None,
) -> dict[str, Any]:
    """Lista ítems de `curation_queue` (opcionalmente filtrados por estado)."""
    curation_store: CurationStore = request.app.state.curation_store
    items = await curation_store.list_items(status=item_status)
    return {
        "count": len(items),
        "items": [item.model_dump(mode="json") for item in items],
    }


@router.post("/curation/{item_id}/approve")
async def approve_curation_item(
    request: Request,
    item_id: str,
    body: ReviewCurationRequest | None = None,
) -> dict[str, Any]:
    """Aprueba un ítem de `curation_queue` y lo promueve a FAQs aprobadas."""
    curation_store: CurationStore = request.app.state.curation_store
    result = await curation_store.approve(
        item_id,
        reviewer_notes=body.reviewer_notes if body else None,
    )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ítem de curación no encontrado.",
        )
    item, faq = result
    return {
        "item": item.model_dump(mode="json"),
        "faq": faq.model_dump(mode="json"),
    }


@router.post("/curation/{item_id}/reject")
async def reject_curation_item(
    request: Request,
    item_id: str,
    body: ReviewCurationRequest | None = None,
) -> dict[str, Any]:
    """Rechaza un ítem de `curation_queue`."""
    curation_store: CurationStore = request.app.state.curation_store
    item = await curation_store.reject(
        item_id,
        reviewer_notes=body.reviewer_notes if body else None,
    )
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ítem de curación no encontrado.",
        )
    return {"item": item.model_dump(mode="json")}


@router.get("/faqs")
async def list_approved_faqs(request: Request) -> dict[str, Any]:
    """Lista las FAQs aprobadas desde la cola de curación."""
    curation_store: CurationStore = request.app.state.curation_store
    faqs = await curation_store.list_faqs()
    return {
        "count": len(faqs),
        "faqs": [faq.model_dump(mode="json") for faq in faqs],
    }
