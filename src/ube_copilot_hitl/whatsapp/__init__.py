"""Webhook de entrada de WhatsApp Business con allowlist, debounce y lock HITL."""

from ube_copilot_hitl.whatsapp.phone import normalize_phone_number, parse_allowlist
from ube_copilot_hitl.whatsapp.ports import (
    AsyncRedisProtocol,
    DefaultRouterRAG,
    HandoffTicketStore,
    InMemoryHandoffTicketStore,
    InMemoryRedis,
    LoggingWhatsAppSender,
    RouterRAGPort,
    WhatsAppSender,
)
from ube_copilot_hitl.whatsapp.schemas import (
    HandoffTicket,
    NormalizedWebhookEvent,
    RouterResult,
    WebhookEventResult,
    parse_webhook_payload,
)
from ube_copilot_hitl.whatsapp.service import WhatsAppWebhookService

__all__ = [
    "AsyncRedisProtocol",
    "DefaultRouterRAG",
    "HandoffTicket",
    "HandoffTicketStore",
    "InMemoryHandoffTicketStore",
    "InMemoryRedis",
    "LoggingWhatsAppSender",
    "NormalizedWebhookEvent",
    "RouterRAGPort",
    "RouterResult",
    "WebhookEventResult",
    "WhatsAppSender",
    "WhatsAppWebhookService",
    "normalize_phone_number",
    "parse_allowlist",
    "parse_webhook_payload",
]
