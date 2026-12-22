"""Pruebas del webhook de WhatsApp Business (allowlist, debounce, lock y SEND_MODE)."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.logging import configure_logging
from ube_copilot_hitl.main import create_app
from ube_copilot_hitl.metrics import (
    WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL,
    WHATSAPP_LOCKS_ACQUIRED_TOTAL,
    WHATSAPP_MESSAGES_DUPLICATES_TOTAL,
    WHATSAPP_MESSAGES_IGNORED_ALLOWLIST_TOTAL,
)
from ube_copilot_hitl.whatsapp import (
    InMemoryHandoffTicketStore,
    InMemoryRedis,
    NormalizedWebhookEvent,
    RouterResult,
    WhatsAppWebhookService,
    normalize_phone_number,
)


class SpyRouterRAG:
    """Dobles de router/RAG para auditar invocaciones."""

    def __init__(self, *, needs_handoff: bool = False) -> None:
        self.calls: list[dict[str, object]] = []
        self.needs_handoff = needs_handoff

    async def route_and_answer(
        self,
        *,
        thread_id: str,
        phone_normalized: str,
        messages: list[str],
    ) -> RouterResult:
        self.calls.append(
            {
                "thread_id": thread_id,
                "phone_normalized": phone_normalized,
                "messages": list(messages),
            }
        )
        return RouterResult(
            reply_text="Respuesta de prueba UBE.",
            intent="program_inquiry",
            needs_handoff=self.needs_handoff,
            handoff_reason="test_handoff" if self.needs_handoff else None,
        )


class SpyWhatsAppSender:
    """Doble de envío saliente para verificar SEND_MODE."""

    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    async def send_text(
        self,
        *,
        to_phone_normalized: str,
        text: str,
        thread_id: str,
    ) -> dict[str, str]:
        self.sent.append(
            {
                "to": to_phone_normalized,
                "text": text,
                "thread_id": thread_id,
            }
        )
        return {"status": "sent", "to": to_phone_normalized}


def _meta_inbound_payload(event_id: str, phone: str, text: str) -> dict[str, object]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messages": [
                                {
                                    "id": event_id,
                                    "from": phone,
                                    "type": "text",
                                    "text": {"body": text},
                                    "timestamp": "1766320000",
                                }
                            ]
                        },
                    }
                ]
            }
        ],
    }


def _meta_human_echo_payload(event_id: str, recipient: str, text: str) -> dict[str, object]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "smb_message_echoes",
                        "value": {
                            "message_echoes": [
                                {
                                    "id": event_id,
                                    "to": recipient,
                                    "type": "text",
                                    "text": {"body": text},
                                    "timestamp": "1766320005",
                                }
                            ]
                        },
                    }
                ]
            }
        ],
    }


def test_normalize_phone_number() -> None:
    assert normalize_phone_number("0984239035") == "593984239035"
    assert normalize_phone_number("+593 984-239-035") == "593984239035"
    assert normalize_phone_number("00593984239035") == "593984239035"
    assert normalize_phone_number("984239035") == "593984239035"
    assert normalize_phone_number("593984239035") == "593984239035"


def test_webhook_verification_endpoint() -> None:
    settings = Settings(app_env="test", whatsapp_verify_token="secret-verify")  # type: ignore[arg-type]
    client = TestClient(create_app(settings, redis_client=InMemoryRedis()))

    ok = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "secret-verify",
            "hub.challenge": "12345",
        },
    )
    assert ok.status_code == 200
    assert ok.text == "12345"

    bad = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong",
            "hub.challenge": "12345",
        },
    )
    assert bad.status_code == 403


def test_scenario_a_real_customer_blocked_by_allowlist(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """(a) Cliente real bloqueado por allowlist sin tocar Redis, timers ni LLM."""
    configure_logging(level="INFO", service="ube-copilot-hitl", environment="test")
    redis = InMemoryRedis()
    router = SpyRouterRAG()
    tickets = InMemoryHandoffTicketStore()
    sender = SpyWhatsAppSender()

    settings = Settings(
        app_env="test",
        send_mode="LIVE",
        allowed_test_numbers="0984239035",
        debounce_ttl_seconds=20,
    )
    client = TestClient(
        create_app(
            settings,
            redis_client=redis,
            router_rag=router,
            ticket_store=tickets,
            sender=sender,
        )
    )

    before_ignored = WHATSAPP_MESSAGES_IGNORED_ALLOWLIST_TOTAL._value.get()
    response = client.post(
        "/webhooks/whatsapp",
        json=_meta_inbound_payload("evt-real-1", "0991112233", "Quiero info de Derecho"),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["results"][0]["status"] == "ignored"
    assert body["results"][0]["reason"] == "ignored_non_allowlisted"
    assert body["results"][0]["phone_normalized"] == "593991112233"

    # Sin efectos secundarios en Redis, router, tickets ni envíos.
    assert redis.keys_count == 0
    assert router.calls == []
    assert tickets.tickets == []
    assert sender.sent == []

    # Métrica incrementada y log JSON estructurado emitido.
    after_ignored = WHATSAPP_MESSAGES_IGNORED_ALLOWLIST_TOTAL._value.get()
    assert after_ignored == before_ignored + 1

    log_lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert any(line["message"] == "ignored_non_allowlisted" for line in log_lines)


def test_scenario_b_allowlisted_number_flows_dedup_debounce_and_send_modes() -> None:
    """(b) Número 593984239035 pasando por dedup, debounce, lock atómico y SEND_MODE."""

    async def _run_case(send_mode: str, *, needs_handoff: bool = False):
        redis = InMemoryRedis()
        router = SpyRouterRAG(needs_handoff=needs_handoff)
        tickets = InMemoryHandoffTicketStore()
        sender = SpyWhatsAppSender()
        recorded_ttls: list[float] = []

        async def fast_sleep(seconds: float) -> None:
            recorded_ttls.append(seconds)
            await asyncio.sleep(0.03)

        settings = Settings(
            app_env="test",
            send_mode=send_mode,  # type: ignore[arg-type]
            allowed_test_numbers="593984239035",
            debounce_ttl_seconds=20,
        )
        service = WhatsAppWebhookService(
            settings=settings,
            redis_client=redis,
            router_rag=router,
            ticket_store=tickets,
            sender=sender,
            sleep_fn=fast_sleep,
        )

        # Primer mensaje en formato local (se normaliza a 593984239035).
        r1 = await service.handle_event(
            NormalizedWebhookEvent(
                event_id=f"evt-{send_mode}-1",
                phone_raw="0984239035",
                text="Hola",
            )
        )
        assert r1.status == "accepted"
        assert r1.reason == "debounce_scheduled"
        assert r1.phone_normalized == "593984239035"
        await asyncio.sleep(0)  # Permitir que el primer timer arranque antes del reinicio.

        # Duplicado con mismo event_id → ignorado.
        before_dup = WHATSAPP_MESSAGES_DUPLICATES_TOTAL._value.get()
        r_dup = await service.handle_event(
            NormalizedWebhookEvent(
                event_id=f"evt-{send_mode}-1",
                phone_raw="0984239035",
                text="Hola",
            )
        )
        assert r_dup.status == "ignored"
        assert r_dup.reason == "duplicate"
        assert WHATSAPP_MESSAGES_DUPLICATES_TOTAL._value.get() == before_dup + 1

        # Segundo mensaje dentro de la ventana → reinicia el timer y acumula ambos.
        r2 = await service.handle_event(
            NormalizedWebhookEvent(
                event_id=f"evt-{send_mode}-2",
                phone_raw="+593 984-239-035",
                text="Quiero info de Contabilidad",
            )
        )
        assert r2.status == "accepted"
        assert r2.reason == "debounce_reset"

        before_locks = WHATSAPP_LOCKS_ACQUIRED_TOTAL._value.get()
        await asyncio.sleep(0.08)

        assert recorded_ttls == [20.0, 20.0]
        assert WHATSAPP_LOCKS_ACQUIRED_TOTAL._value.get() == before_locks + 1
        assert len(router.calls) == 1
        assert router.calls[0]["messages"] == ["Hola", "Quiero info de Contabilidad"]
        # El lock atómico fue liberado tras finalizar.
        assert await redis.get("wa:lock:wa:593984239035") is None

        await service.shutdown()
        return router, tickets, sender

    # OFF: solo registra (ni ticket ni envío).
    _, off_tickets, off_sender = asyncio.run(_run_case("OFF"))
    assert off_tickets.tickets == []
    assert off_sender.sent == []

    # SHADOW sin escalado: solo registra el borrador (ni ticket ni envío).
    _, auto_tickets, auto_sender = asyncio.run(_run_case("SHADOW", needs_handoff=False))
    assert auto_tickets.tickets == []
    assert auto_sender.sent == []

    # SHADOW con escalado: crea ticket en borrador sin enviar.
    _, shadow_tickets, shadow_sender = asyncio.run(_run_case("SHADOW", needs_handoff=True))
    assert len(shadow_tickets.tickets) == 1
    assert shadow_tickets.tickets[0].status == "draft"
    assert shadow_tickets.tickets[0].send_mode == "SHADOW"
    assert shadow_sender.sent == []

    # LIVE sin escalado: envía solo al número permitido.
    _, live_tickets, live_sender = asyncio.run(_run_case("LIVE", needs_handoff=False))
    assert len(live_sender.sent) == 1
    assert live_sender.sent[0]["to"] == "593984239035"
    assert live_tickets.tickets == []

    # LIVE con escalado: crea ticket abierto SIN enviar respuesta automática.
    _, esc_tickets, esc_sender = asyncio.run(_run_case("LIVE", needs_handoff=True))
    assert esc_sender.sent == []
    assert len(esc_tickets.tickets) == 1
    assert esc_tickets.tickets[0].status == "open"


def test_scenario_b_live_blocks_send_if_allowlist_is_empty() -> None:
    """En modo LIVE no envía si ALLOWED_TEST_NUMBERS está vacío."""

    async def _run() -> None:
        redis = InMemoryRedis()
        router = SpyRouterRAG()
        sender = SpyWhatsAppSender()
        settings = Settings(
            app_env="test",
            send_mode="LIVE",
            allowed_test_numbers="",
            debounce_ttl_seconds=0,
        )
        service = WhatsAppWebhookService(
            settings=settings,
            redis_client=redis,
            router_rag=router,
            sender=sender,
        )
        res = await service.handle_event(
            NormalizedWebhookEvent(
                event_id="evt-live-empty-allowlist",
                phone_raw="593984239035",
                text="Hola",
            )
        )
        assert res.status == "accepted"
        await asyncio.sleep(0.05)
        assert len(router.calls) == 1
        assert sender.sent == []
        await service.shutdown()

    asyncio.run(_run())


def test_scenario_c_human_reply_cancels_pending_job_before_20s() -> None:
    """(c) Si el humano responde antes de vencer los 20s, cancela el job y bloquea el hilo."""

    async def _run() -> None:
        redis = InMemoryRedis()
        router = SpyRouterRAG()
        tickets = InMemoryHandoffTicketStore()
        sender = SpyWhatsAppSender()
        timer_started = asyncio.Event()
        never_finish = asyncio.Event()
        observed_ttls: list[float] = []

        async def gated_sleep(seconds: float) -> None:
            observed_ttls.append(seconds)
            timer_started.set()
            await never_finish.wait()

        settings = Settings(
            app_env="test",
            send_mode="LIVE",
            allowed_test_numbers="593984239035",
            debounce_ttl_seconds=20,
        )
        service = WhatsAppWebhookService(
            settings=settings,
            redis_client=redis,
            router_rag=router,
            ticket_store=tickets,
            sender=sender,
            sleep_fn=gated_sleep,
        )

        # 1) Lead escribe → arranca ventana de 20s.
        lead_res = await service.handle_event(
            NormalizedWebhookEvent(
                event_id="evt-lead-cancel-1",
                phone_raw="593984239035",
                text="¿Tienen becas?",
            )
        )
        assert lead_res.status == "accepted"
        assert lead_res.job_id is not None
        await timer_started.wait()
        assert observed_ttls == [20.0]

        # 2) Humano responde antes de que venza el TTL.
        before_cancelled = WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL.labels(
            reason="human_reply"
        )._value.get()
        human_res = await service.handle_event(
            NormalizedWebhookEvent(
                event_id="evt-human-reply-1",
                phone_raw="593984239035",
                text="Hola, ya te atiendo personalmente.",
                direction="human_reply",
            )
        )
        assert human_res.status == "accepted"
        assert human_res.reason == "human_locked"
        assert await redis.get("wa:state:wa:593984239035") == "HUMAN_LOCKED"
        assert await redis.get("wa:debounce_job:wa:593984239035") is None

        # Permitir que el loop procese la cancelación.
        await asyncio.sleep(0.02)

        assert (
            WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL.labels(reason="human_reply")._value.get()
            == before_cancelled + 1
        )
        assert router.calls == []
        assert tickets.tickets == []
        assert sender.sent == []

        # 3) Nuevo mensaje del lead mientras está HUMAN_LOCKED → ignorado.
        follow_res = await service.handle_event(
            NormalizedWebhookEvent(
                event_id="evt-lead-while-locked",
                phone_raw="593984239035",
                text="Gracias, espero tu respuesta",
            )
        )
        assert follow_res.status == "ignored"
        assert follow_res.reason == "human_locked"
        assert router.calls == []

        await service.shutdown()

    asyncio.run(_run())


def test_revalidation_blocks_execution_if_locked_before_lock_acquired() -> None:
    """Al vencer el TTL, revalida state != HUMAN_LOCKED tras adquirir el lock atómico."""

    async def _run() -> None:
        redis = InMemoryRedis()
        router = SpyRouterRAG()
        tickets = InMemoryHandoffTicketStore()
        settings = Settings(
            app_env="test",
            send_mode="SHADOW",
            allowed_test_numbers="593984239035",
            debounce_ttl_seconds=20,
        )
        service = WhatsAppWebhookService(
            settings=settings,
            redis_client=redis,
            router_rag=router,
            ticket_store=tickets,
        )

        # Simular job pendiente + transición a HUMAN_LOCKED justo antes de ejecutar.
        await redis.set("wa:debounce_job:wa:593984239035", "job-race-1", ex=60)
        await redis.rpush("wa:pending:wa:593984239035", "Mensaje antiguo")
        await redis.set("wa:state:wa:593984239035", "HUMAN_LOCKED")

        before_reval = WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL.labels(
            reason="revalidation_locked"
        )._value.get()
        executed = await service.execute_job(
            thread_id="wa:593984239035",
            phone_normalized="593984239035",
            job_id="job-race-1",
        )
        assert executed is False
        assert router.calls == []
        assert tickets.tickets == []
        assert (
            WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL.labels(
                reason="revalidation_locked"
            )._value.get()
            == before_reval + 1
        )
        assert await redis.get("wa:lock:wa:593984239035") is None

    asyncio.run(_run())


def test_metrics_expose_whatsapp_counters_and_latency() -> None:
    """Verifica que /metrics exponga todas las métricas requeridas de WhatsApp."""
    redis = InMemoryRedis()
    settings = Settings(
        app_env="test",
        send_mode="SHADOW",
        allowed_test_numbers="593984239035",
    )
    client = TestClient(create_app(settings, redis_client=redis))
    client.post(
        "/webhooks/whatsapp",
        json=_meta_human_echo_payload("evt-metric-echo-1", "593984239035", "Asesor"),
    )

    metrics_text = client.get("/metrics").text
    assert "whatsapp_messages_ignored_allowlist_total" in metrics_text
    assert "whatsapp_messages_duplicates_total" in metrics_text
    assert "whatsapp_jobs_cancelled_human_locked_total" in metrics_text
    assert "whatsapp_locks_acquired_total" in metrics_text
    assert "whatsapp_webhook_latency_seconds" in metrics_text
    assert "whatsapp_processing_latency_seconds" in metrics_text
