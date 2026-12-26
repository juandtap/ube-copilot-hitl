"""API REST mínima para handoff_tickets, control HUMAN_LOCKED y curation_queue."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from ube_copilot_hitl.copilot.catalog import CatalogKnowledgeBase
from ube_copilot_hitl.copilot.curation import CurationStore
from ube_copilot_hitl.copilot.schemas import CurationItem, CurationStatus
from ube_copilot_hitl.whatsapp.ports import HandoffTicketStore
from ube_copilot_hitl.whatsapp.schemas import HandoffTicket
from ube_copilot_hitl.whatsapp.service import WhatsAppWebhookService


class CurrentUser(BaseModel):
    """Identidad que opera la consola HITL."""

    username: str


async def get_current_user(request: Request) -> CurrentUser:
    """Punto único de autenticación de `/api/*`; hoy deja pasar a un operador local.

    PENDIENTE antes de LIVE o de exponer el servicio: sesión con usuario y contraseña.
    Al implementarla, reemplazar solo el cuerpo de esta función:
    - Leer la sesión (cookie HttpOnly + Secure + SameSite, o JWT) desde `request`.
    - Validar al usuario en PostgreSQL (contraseñas con argon2 o bcrypt).
    - Devolver `CurrentUser`, o lanzar 401 si la sesión falta o venció.
    - El login debe ir en otro router: todo lo de este exige sesión.

    Un endpoint que necesite la identidad puede pedir `Depends(get_current_user)`.
    """
    if request.app.state.settings.hitl_auth_enabled:
        # Sin login implementado se cierra la API, para no aparentar una protección inexistente.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="HITL_AUTH_ENABLED=true, pero el login con usuario y contraseña no existe aún.",
        )
    return CurrentUser(username="local")


router = APIRouter(prefix="/api", tags=["hitl"], dependencies=[Depends(get_current_user)])

ReasonCategory = Literal["LOW_CONFIDENCE", "RULE_BLOCK", "HIGH_INTENT", "USER_REQUEST"]

_RULE_BLOCK_REASONS = frozenset(
    {
        "auditoria_control_gestion_derivar",
        "programa_especial_enfermeria_sin_cupo",
        "programa_cerrado",
        "bloqueo_comercial",
    }
)
_HIGH_INTENT_REASONS = frozenset({"cierre_pago_matricula", "cierre_pago"})
_USER_REQUEST_REASONS = frozenset({"pide_humano", "user_request"})


def classify_reason_category(reason: str) -> ReasonCategory:
    """Asigna categoría con precedencia: RULE_BLOCK → HIGH_INTENT → USER_REQUEST.

    El resto es LOW_CONFIDENCE, incluido `precio_no_verificado`.
    """
    if reason in _RULE_BLOCK_REASONS:
        return "RULE_BLOCK"
    if reason in _HIGH_INTENT_REASONS:
        return "HIGH_INTENT"
    if reason in _USER_REQUEST_REASONS:
        return "USER_REQUEST"
    return "LOW_CONFIDENCE"


async def _serialize_ticket(
    ticket: HandoffTicket,
    *,
    kb: CatalogKnowledgeBase | None,
    service: WhatsAppWebhookService,
) -> dict[str, Any]:
    data = ticket.model_dump(mode="json")
    program = kb.get_program(ticket.program_id) if kb is not None else None
    data["program_name"] = program.get("name") if program else None
    data["modality"] = program.get("modality_raw") or program.get("modality") if program else None
    data["thread_state"] = await service.get_thread_state(ticket.thread_id)
    data["reason_category"] = classify_reason_category(ticket.reason)
    return data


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
    ticket_status: Annotated[str | None, Query(alias="status")] = None,
    reason_category: Annotated[ReasonCategory | None, Query()] = None,
) -> dict[str, Any]:
    """Lista tickets en `handoff_tickets` enriquecidos con modalidad, estado y categoría."""
    store: HandoffTicketStore = request.app.state.ticket_store
    kb: CatalogKnowledgeBase | None = getattr(request.app.state, "knowledge_base", None)
    service: WhatsAppWebhookService = request.app.state.whatsapp_service
    raw_tickets = await store.list_tickets(status=ticket_status)
    serialized = [await _serialize_ticket(t, kb=kb, service=service) for t in raw_tickets]
    if reason_category is not None:
        serialized = [t for t in serialized if t["reason_category"] == reason_category]
    return {
        "count": len(serialized),
        "tickets": serialized,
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
