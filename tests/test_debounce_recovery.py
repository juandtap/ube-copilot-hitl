"""Recuperación de debounce pendientes en Redis tras reiniciar `app`."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.main import create_app
from ube_copilot_hitl.whatsapp import (
    InMemoryHandoffTicketStore,
    InMemoryRedis,
    NormalizedWebhookEvent,
    RouterResult,
    WhatsAppWebhookService,
)

PHONE = "593984239035"
THREAD = "wa:test-custom"


class Router:
    def __init__(self, *, blocked: bool = False) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        if not blocked:
            self.gate.set()

    async def route_and_answer(
        self, *, thread_id: str, phone_normalized: str, messages: list[str]
    ) -> RouterResult:
        self.calls.append((phone_normalized, list(messages)))
        self.started.set()
        await self.gate.wait()
        return RouterResult(reply_text="ok", needs_handoff=True, handoff_reason="pide_humano")


def _service(redis, router, tickets=None, *, sleeps=None, allowed=PHONE, debounce=0):
    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return WhatsAppWebhookService(
        settings=Settings(
            app_env="test",
            send_mode="SHADOW",
            allowed_test_numbers=allowed,
            debounce_ttl_seconds=debounce,
            lock_ttl_seconds=30,
        ),
        redis_client=redis,
        router_rag=router,
        ticket_store=tickets,
        sleep_fn=record_sleep if sleeps is not None else None,
    )


async def _send(service, event_id: str, text: str) -> None:
    await service.handle_event(
        NormalizedWebhookEvent(event_id=event_id, phone_raw=PHONE, thread_id=THREAD, text=text)
    )


async def _drain(service) -> None:
    await asyncio.gather(*service._pending_tasks.values())


async def _pending_redis() -> InMemoryRedis:
    """Redis con dos mensajes acumulados y la app detenida antes de vencer el debounce."""
    redis = InMemoryRedis()
    router = Router()
    service = _service(redis, router, debounce=60)
    await _send(service, "e1", "Hola")
    await _send(service, "e2", "Precio de Economía")
    await service.shutdown()
    assert router.calls == []
    return redis


def test_pending_messages_survive_restart_and_run_once() -> None:
    async def run() -> None:
        redis = await _pending_redis()
        router, tickets, sleeps = Router(), InMemoryHandoffTicketStore(), []
        service = _service(redis, router, tickets, sleeps=sleeps, debounce=20)

        assert await service.recover_pending_jobs() == 1
        await _drain(service)

        assert sleeps == [20.0]
        assert router.calls == [(PHONE, ["Hola", "Precio de Economía"])]
        assert len(tickets.tickets) == 1
        assert await service.recover_pending_jobs() == 0

    asyncio.run(run())


def test_restart_during_llm_call_does_not_lose_messages() -> None:
    async def run() -> None:
        redis = InMemoryRedis()
        first = Router(blocked=True)
        service = _service(redis, first)
        await _send(service, "e1", "Hola")
        await first.started.wait()
        await service.shutdown()

        router, tickets = Router(), InMemoryHandoffTicketStore()
        restarted = _service(redis, router, tickets)
        assert await restarted.recover_pending_jobs() == 1
        await _drain(restarted)
        assert router.calls == [(PHONE, ["Hola"])]
        assert len(tickets.tickets) == 1

    asyncio.run(run())


def test_message_arriving_during_llm_call_is_processed_with_previous() -> None:
    async def run() -> None:
        redis, router = InMemoryRedis(), Router(blocked=True)
        tickets = InMemoryHandoffTicketStore()
        service = _service(redis, router, tickets)
        await _send(service, "e1", "Hola")
        await router.started.wait()
        router.gate.set()
        await _send(service, "e2", "Precio")
        await _drain(service)
        processed = [m for t in tickets.tickets for m in t.lead_messages]
        assert processed == ["Hola", "Precio"]

    asyncio.run(run())


def test_takeover_during_llm_call_discards_result() -> None:
    async def run() -> None:
        redis, router = InMemoryRedis(), Router(blocked=True)
        tickets = InMemoryHandoffTicketStore()
        service = _service(redis, router, tickets)
        await _send(service, "e1", "Hola")
        await router.started.wait()
        # Otra instancia toma el hilo: aquí no se cancela la tarea local.
        await _service(redis, Router()).take_thread(THREAD)
        router.gate.set()
        await _drain(service)
        assert tickets.tickets == []

    asyncio.run(run())


def test_recovery_respects_human_locked() -> None:
    async def run() -> None:
        redis = await _pending_redis()
        await redis.set(f"wa:state:{THREAD}", "HUMAN_LOCKED")
        router = Router()
        service = _service(redis, router)
        await service.recover_pending_jobs()
        await _drain(service)
        assert router.calls == []
        assert await service.recover_pending_jobs() == 0

    asyncio.run(run())


def test_recovery_respects_current_allowlist() -> None:
    async def run() -> None:
        redis = await _pending_redis()
        service = _service(redis, Router(), allowed="593900000000")
        assert await service.recover_pending_jobs() == 0
        assert await redis.lrange(f"wa:pending:{THREAD}", 0, -1) == []

    asyncio.run(run())


def test_recovery_waits_for_lock_left_by_crash() -> None:
    async def run() -> None:
        redis = await _pending_redis()
        await redis.set(f"wa:lock:{THREAD}", "proceso-muerto", ex=30)
        sleeps: list[float] = []
        service = _service(redis, Router(), sleeps=sleeps, debounce=1)
        await service.recover_pending_jobs()
        await _drain(service)
        assert sleeps == [31.0]

    asyncio.run(run())


def test_app_startup_recovers_and_tolerates_redis_failure() -> None:
    redis = asyncio.run(_pending_redis())
    settings = Settings(
        app_env="test",
        send_mode="SHADOW",
        allowed_test_numbers=PHONE,
        debounce_ttl_seconds=60,
    )
    app = create_app(settings, redis_client=redis)
    with TestClient(app):
        assert THREAD in app.state.whatsapp_service._pending_tasks

    class BrokenRedis(InMemoryRedis):
        async def scan_iter(self, match: str):
            raise ConnectionError(match)
            yield ""

    with TestClient(create_app(settings, redis_client=BrokenRedis())) as client:
        assert client.get("/health").status_code == 200
