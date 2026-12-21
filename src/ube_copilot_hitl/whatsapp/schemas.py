"""Esquemas de eventos del webhook de WhatsApp Business, tickets y resultados."""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

EventDirection = Literal["inbound_lead", "human_reply"]
ThreadState = Literal["AUTO_ACTIVE", "HUMAN_LOCKED"]


class NormalizedWebhookEvent(BaseModel):
    """Evento normalizado proveniente de Meta Cloud API o payload directo de sandbox."""

    event_id: str
    phone_raw: str
    thread_id: str | None = None
    text: str = ""
    direction: EventDirection = "inbound_lead"
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)


class RouterResult(BaseModel):
    """Salida de la capa router/RAG al procesar un lote de mensajes del lead."""

    reply_text: str
    intent: str = "general_inquiry"
    needs_handoff: bool = False
    handoff_reason: str | None = None
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    program_id: str | None = None
    summary_3_lines: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class HandoffTicket(BaseModel):
    """Ticket creado en `handoff_tickets` para seguimiento humano (SHADOW / LIVE)."""

    ticket_id: str = Field(default_factory=lambda: str(uuid4()))
    thread_id: str
    phone_normalized: str
    program_id: str | None = None
    confidence_score: float | None = None
    status: Literal["draft", "open", "resolved"] = "open"
    send_mode: Literal["OFF", "SHADOW", "LIVE"]
    reason: str
    summary_3_lines: list[str] = Field(default_factory=list)
    draft_reply: str
    lead_messages: list[str]
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)


class WebhookEventResult(BaseModel):
    """Resultado de procesar un evento individual en el webhook."""

    event_id: str
    phone_normalized: str
    thread_id: str | None = None
    status: Literal["accepted", "ignored"]
    reason: str
    job_id: str | None = None


def _extract_meta_message_text(msg: dict[str, Any]) -> str:
    msg_type = msg.get("type", "text")
    if msg_type == "text":
        return str((msg.get("text") or {}).get("body", "")).strip()
    if msg_type == "button":
        return str((msg.get("button") or {}).get("text", "")).strip()
    if msg_type == "interactive":
        interactive = msg.get("interactive") or {}
        if "button_reply" in interactive:
            return str(interactive["button_reply"].get("title", "")).strip()
        if "list_reply" in interactive:
            return str(interactive["list_reply"].get("title", "")).strip()
    return f"[{msg_type}]"


def _parse_meta_timestamp(raw_ts: Any) -> datetime:
    try:
        return datetime.fromtimestamp(float(raw_ts), tz=UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


def parse_webhook_payload(payload: dict[str, Any]) -> list[NormalizedWebhookEvent]:
    """Parsea un payload de Meta WhatsApp Business API o un payload directo simplificado."""
    # 1) Formato Meta WhatsApp Business Cloud API
    if "entry" in payload and isinstance(payload["entry"], list):
        events: list[NormalizedWebhookEvent] = []
        for entry in payload["entry"]:
            for change in entry.get("changes", []) or []:
                value = change.get("value") or {}
                field = change.get("field", "")

                # Mensajes entrantes del lead
                for msg in value.get("messages", []) or []:
                    phone = str(msg.get("from", "")).strip()
                    event_id = str(msg.get("id") or uuid4())
                    events.append(
                        NormalizedWebhookEvent(
                            event_id=event_id,
                            phone_raw=phone,
                            text=_extract_meta_message_text(msg),
                            direction="inbound_lead",
                            timestamp=_parse_meta_timestamp(msg.get("timestamp")),
                            metadata={
                                "source": "meta_cloud_api",
                                "message_type": msg.get("type", "text"),
                                "field": field,
                            },
                        )
                    )

                # Ecos de mensajes enviados por asesor humano (smb_message_echoes / message_echoes)
                for echo in value.get("message_echoes", []) or []:
                    recipient = str(echo.get("to") or echo.get("recipient_id") or "").strip()
                    event_id = str(echo.get("id") or uuid4())
                    events.append(
                        NormalizedWebhookEvent(
                            event_id=event_id,
                            phone_raw=recipient,
                            text=_extract_meta_message_text(echo),
                            direction="human_reply",
                            timestamp=_parse_meta_timestamp(echo.get("timestamp")),
                            metadata={
                                "source": "meta_cloud_api_echo",
                                "field": field,
                            },
                        )
                    )
        return events

    # 2) Formato directo simplificado (sandbox / integraciones internas)
    phone = str(
        payload.get("from")
        or payload.get("phone")
        or payload.get("to")
        or payload.get("recipient")
        or ""
    ).strip()
    if not phone:
        return []

    raw_direction = str(payload.get("direction", "")).lower().strip()
    is_human = bool(
        payload.get("is_human_reply")
        or payload.get("from_me")
        or raw_direction in {"human_reply", "outbound", "human_outbound", "human"}
    )
    event_id = str(payload.get("event_id") or payload.get("id") or uuid4())
    thread_id = payload.get("thread_id")
    text = str(payload.get("text") or payload.get("body") or "").strip()
    raw_meta = payload.get("metadata")
    metadata = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    metadata.setdefault("source", "direct_payload")

    return [
        NormalizedWebhookEvent(
            event_id=event_id,
            phone_raw=phone,
            thread_id=str(thread_id) if thread_id else None,
            text=text,
            direction="human_reply" if is_human else "inbound_lead",
            timestamp=_parse_meta_timestamp(payload.get("timestamp")),
            metadata=metadata,
        )
    ]
