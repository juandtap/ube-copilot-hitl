"""Rutas FastAPI para el webhook de entrada de WhatsApp Business."""

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from ube_copilot_hitl.whatsapp.schemas import WebhookEventResult, parse_webhook_payload
from ube_copilot_hitl.whatsapp.service import WhatsAppWebhookService

router = APIRouter(prefix="/webhooks/whatsapp", tags=["whatsapp"])


@router.get("")
async def verify_webhook(
    request: Request,
    hub_mode: str = Query(alias="hub.mode", default=""),
    hub_verify_token: str = Query(alias="hub.verify_token", default=""),
    hub_challenge: str = Query(alias="hub.challenge", default=""),
) -> Response:
    """Verificación estándar del webhook de Meta WhatsApp Business."""
    expected_token = request.app.state.settings.whatsapp_verify_token.get_secret_value()
    if hub_mode == "subscribe" and hub_verify_token and hub_verify_token == expected_token:
        return Response(content=hub_challenge, media_type="text/plain")
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Token de verificación inválido.",
    )


@router.post("", status_code=status.HTTP_200_OK)
async def receive_webhook(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    """Recibe eventos entrantes de WhatsApp Business y ecos de respuesta humana."""
    service: WhatsAppWebhookService = request.app.state.whatsapp_service
    events = parse_webhook_payload(payload)
    results: list[WebhookEventResult] = []
    for event in events:
        results.append(await service.handle_event(event))

    return {
        "status": "ok",
        "processed": len(results),
        "results": [item.model_dump(mode="json") for item in results],
    }
