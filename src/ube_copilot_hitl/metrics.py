"""Definición y exposición de métricas Prometheus."""

from fastapi import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from starlette.requests import Request

HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total de peticiones HTTP procesadas.",
    labelnames=("method", "path", "status_code"),
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "http_request_duration_seconds",
    "Duración de las peticiones HTTP en segundos.",
    labelnames=("method", "path"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

HTTP_REQUESTS_IN_PROGRESS = Gauge(
    "http_requests_in_progress",
    "Número de peticiones HTTP actualmente en curso.",
    labelnames=("method",),
)

WHATSAPP_MESSAGES_IGNORED_ALLOWLIST_TOTAL = Counter(
    "whatsapp_messages_ignored_allowlist_total",
    "Mensajes de WhatsApp ignorados por no estar en ALLOWED_TEST_NUMBERS.",
)

WHATSAPP_MESSAGES_DUPLICATES_TOTAL = Counter(
    "whatsapp_messages_duplicates_total",
    "Mensajes de WhatsApp ignorados por duplicación de event_id.",
)

WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL = Counter(
    "whatsapp_jobs_cancelled_human_locked_total",
    "Jobs de debounce/ejecución cancelados porque el hilo está en HUMAN_LOCKED.",
    labelnames=("reason",),
)

WHATSAPP_LOCKS_ACQUIRED_TOTAL = Counter(
    "whatsapp_locks_acquired_total",
    "Locks atómicos adquiridos en Redis para procesar un hilo de WhatsApp.",
)

WHATSAPP_WEBHOOK_LATENCY_SECONDS = Histogram(
    "whatsapp_webhook_latency_seconds",
    "Latencia de atención del webhook de entrada de WhatsApp en segundos.",
    labelnames=("outcome",),
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)

WHATSAPP_PROCESSING_LATENCY_SECONDS = Histogram(
    "whatsapp_processing_latency_seconds",
    "Latencia de procesamiento post-debounce (router/RAG y política de envío) en segundos.",
    labelnames=("send_mode",),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

WHATSAPP_SEND_ACTIONS_TOTAL = Counter(
    "whatsapp_send_actions_total",
    "Acciones ejecutadas por el webhook según SEND_MODE.",
    labelnames=("send_mode", "action"),
)

COPILOT_AUTO_REPLIES_TOTAL = Counter(
    "copilot_auto_replies_total",
    "Auto-respuestas cortas aprobadas por el router/guardrails.",
    labelnames=("intent",),
)

COPILOT_ESCALATIONS_TOTAL = Counter(
    "copilot_escalations_total",
    "Escalados a handoff_tickets agrupados por motivo.",
    labelnames=("handoff_reason",),
)

COPILOT_LLM_ERRORS_TOTAL = Counter(
    "copilot_llm_errors_total",
    "Errores al invocar los modelos LLM de router o redactor.",
    labelnames=("stage",),
)


def resolve_route_label(request: Request) -> str:
    """Devuelve la plantilla de ruta para evitar alta cardinalidad en etiquetas."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


def metrics_response() -> Response:
    """Genera la respuesta HTTP en formato texto de Prometheus."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
