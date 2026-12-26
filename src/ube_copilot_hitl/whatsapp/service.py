"""Lógica de webhook WhatsApp: allowlist, dedup, debounce, lock atómico y SEND_MODE."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from time import perf_counter
from uuid import uuid4

from loguru import logger

from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.metrics import (
    WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL,
    WHATSAPP_LOCKS_ACQUIRED_TOTAL,
    WHATSAPP_MESSAGES_DUPLICATES_TOTAL,
    WHATSAPP_MESSAGES_IGNORED_ALLOWLIST_TOTAL,
    WHATSAPP_PROCESSING_LATENCY_SECONDS,
    WHATSAPP_SEND_ACTIONS_TOTAL,
    WHATSAPP_WEBHOOK_LATENCY_SECONDS,
)
from ube_copilot_hitl.whatsapp.phone import normalize_phone_number
from ube_copilot_hitl.whatsapp.ports import (
    AsyncRedisProtocol,
    DefaultRouterRAG,
    HandoffTicketStore,
    InMemoryHandoffTicketStore,
    LoggingWhatsAppSender,
    RouterRAGPort,
    WhatsAppSender,
)
from ube_copilot_hitl.whatsapp.schemas import (
    HandoffTicket,
    NormalizedWebhookEvent,
    WebhookEventResult,
)

# Compare-and-delete: libera locks y también confirma jobs de debounce.
RELEASE_LOCK_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

HUMAN_LOCKED_STATE = "HUMAN_LOCKED"
AUTO_ACTIVE_STATE = "AUTO_ACTIVE"


def _dedup_key(event_id: str) -> str:
    return f"wa:dedup:{event_id}"


def _job_key(thread_id: str) -> str:
    return f"wa:debounce_job:{thread_id}"


def _pending_key(thread_id: str) -> str:
    return f"wa:pending:{thread_id}"


def _phone_key(thread_id: str) -> str:
    return f"wa:debounce_phone:{thread_id}"


def _state_key(thread_id: str) -> str:
    return f"wa:state:{thread_id}"


def _lock_key(thread_id: str) -> str:
    return f"wa:lock:{thread_id}"


class WhatsAppWebhookService:
    """Orquesta seguridad allowlist, deduplicación, debounce, lock atómico y envío."""

    def __init__(
        self,
        *,
        settings: Settings,
        redis_client: AsyncRedisProtocol,
        router_rag: RouterRAGPort | None = None,
        ticket_store: HandoffTicketStore | None = None,
        sender: WhatsAppSender | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.settings = settings
        self.redis = redis_client
        self.router_rag: RouterRAGPort = router_rag or DefaultRouterRAG()
        self.ticket_store: HandoffTicketStore = ticket_store or InMemoryHandoffTicketStore()
        self.sender: WhatsAppSender = sender or LoggingWhatsAppSender()
        self._sleep: Callable[[float], Awaitable[None]] = sleep_fn or asyncio.sleep
        self._pending_tasks: dict[str, asyncio.Task[None]] = {}

    def _is_allowlisted(self, phone_normalized: str) -> bool:
        allowlist = self.settings.allowed_test_numbers_normalized
        if not allowlist:
            return True
        return phone_normalized in allowlist

    @property
    def _pending_ttl(self) -> int:
        return max(int(self.settings.debounce_ttl_seconds * 4), 300)

    async def recover_pending_jobs(self) -> int:
        """Reprograma al arrancar los debounce que quedaron en Redis tras un reinicio."""
        prefix = _pending_key("")
        thread_ids = {key.removeprefix(prefix) async for key in self.redis.scan_iter(f"{prefix}*")}
        recovered = 0
        for thread_id in thread_ids:
            phone_normalized = await self.redis.get(_phone_key(thread_id))
            if phone_normalized is None:
                # Mensajes previos a `wa:debounce_phone`: solo si el hilo es `wa:<teléfono>`.
                candidate = thread_id.removeprefix("wa:")
                if not candidate.isdigit():
                    logger.bind(thread_id=thread_id).warning("debounce_recovery_missing_phone")
                    continue
                phone_normalized = candidate

            # La allowlist pudo cambiar entre arranques.
            if not self._is_allowlisted(phone_normalized):
                await self.redis.delete(
                    _pending_key(thread_id), _job_key(thread_id), _phone_key(thread_id)
                )
                logger.bind(thread_id=thread_id).info("debounce_recovery_not_allowlisted")
                continue

            job_id = await self.redis.get(_job_key(thread_id)) or str(uuid4())
            await self.redis.set(_job_key(thread_id), job_id, ex=self._pending_ttl)
            await self.redis.set(_phone_key(thread_id), phone_normalized, ex=self._pending_ttl)
            await self.redis.expire(_pending_key(thread_id), self._pending_ttl)

            # Un cierre abrupto deja el lock tomado: esperar a que expire por TTL.
            delay = self.settings.debounce_ttl_seconds
            if await self.redis.get(_lock_key(thread_id)) is not None:
                delay = max(delay, self.settings.lock_ttl_seconds + 1.0)

            self._pending_tasks[thread_id] = asyncio.create_task(
                self._run_debounced_job(
                    thread_id=thread_id,
                    phone_normalized=phone_normalized,
                    job_id=job_id,
                    delay_seconds=delay,
                )
            )
            recovered += 1
            logger.bind(thread_id=thread_id, job_id=job_id, delay_seconds=delay).info(
                "debounce_job_recovered"
            )
        return recovered

    async def _ack_job(self, thread_id: str, job_id: str, messages_count: int) -> None:
        """Retira de Redis solo los mensajes procesados, conservando los que llegaron después."""
        await self.redis.ltrim(_pending_key(thread_id), messages_count, -1)
        await self.redis.eval(RELEASE_LOCK_SCRIPT, 1, _job_key(thread_id), job_id)

    async def handle_event(self, event: NormalizedWebhookEvent) -> WebhookEventResult:
        """Procesa un evento normalizado aplicando allowlist → dedup → debounce/lock."""
        start = perf_counter()
        phone_normalized = normalize_phone_number(
            event.phone_raw,
            default_country_code=self.settings.whatsapp_default_country_code,
        )

        # 1) Filtro de seguridad (Allowlist) antes de tocar Redis, timers o LLM/RAG.
        if not self._is_allowlisted(phone_normalized):
            WHATSAPP_MESSAGES_IGNORED_ALLOWLIST_TOTAL.inc()
            WHATSAPP_WEBHOOK_LATENCY_SECONDS.labels(outcome="ignored_non_allowlisted").observe(
                perf_counter() - start
            )
            logger.bind(
                event_id=event.event_id,
                phone_normalized=phone_normalized,
                direction=event.direction,
                reason="ignored_non_allowlisted",
            ).info("ignored_non_allowlisted")
            return WebhookEventResult(
                event_id=event.event_id,
                phone_normalized=phone_normalized,
                thread_id=None,
                status="ignored",
                reason="ignored_non_allowlisted",
            )

        thread_id = event.thread_id or f"wa:{phone_normalized}"

        # 2) Deduplicación atómica por event_id en Redis.
        is_new = await self.redis.set(
            _dedup_key(event.event_id),
            "1",
            nx=True,
            ex=self.settings.dedup_ttl_seconds,
        )
        if not is_new:
            WHATSAPP_MESSAGES_DUPLICATES_TOTAL.inc()
            WHATSAPP_WEBHOOK_LATENCY_SECONDS.labels(outcome="duplicate").observe(
                perf_counter() - start
            )
            logger.bind(
                event_id=event.event_id,
                thread_id=thread_id,
                phone_normalized=phone_normalized,
                reason="duplicate",
            ).info("duplicate_event_ignored")
            return WebhookEventResult(
                event_id=event.event_id,
                phone_normalized=phone_normalized,
                thread_id=thread_id,
                status="ignored",
                reason="duplicate",
            )

        # 3) Respuesta humana → cancelar debounce pendiente y pasar a HUMAN_LOCKED.
        if event.direction == "human_reply":
            result = await self._handle_human_reply(event, thread_id, phone_normalized)
            WHATSAPP_WEBHOOK_LATENCY_SECONDS.labels(outcome="human_locked").observe(
                perf_counter() - start
            )
            return result

        # 4) Mensaje entrante del lead → verificar si ya está en HUMAN_LOCKED.
        state = await self.redis.get(_state_key(thread_id))
        if state == HUMAN_LOCKED_STATE:
            WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL.labels(reason="state_already_locked").inc()
            WHATSAPP_WEBHOOK_LATENCY_SECONDS.labels(outcome="human_locked").observe(
                perf_counter() - start
            )
            logger.bind(
                event_id=event.event_id,
                thread_id=thread_id,
                phone_normalized=phone_normalized,
                state=HUMAN_LOCKED_STATE,
            ).info("lead_message_skipped_human_locked")
            return WebhookEventResult(
                event_id=event.event_id,
                phone_normalized=phone_normalized,
                thread_id=thread_id,
                status="ignored",
                reason="human_locked",
            )

        # 5) Acumular mensaje y reiniciar ventana TTL de debounce.
        pending_ttl = self._pending_ttl
        # El teléfono permite recuperar el job tras un reinicio (thread_id puede no contenerlo).
        await self.redis.set(_phone_key(thread_id), phone_normalized, ex=pending_ttl)
        await self.redis.rpush(_pending_key(thread_id), event.text)
        await self.redis.expire(_pending_key(thread_id), pending_ttl)

        job_id = str(uuid4())
        await self.redis.set(_job_key(thread_id), job_id, ex=pending_ttl)

        previous_task = self._pending_tasks.pop(thread_id, None)
        reset_timer = False
        if previous_task is not None and not previous_task.done():
            previous_task.cancel()
            reset_timer = True

        task = asyncio.create_task(
            self._run_debounced_job(
                thread_id=thread_id,
                phone_normalized=phone_normalized,
                job_id=job_id,
            )
        )
        self._pending_tasks[thread_id] = task

        WHATSAPP_WEBHOOK_LATENCY_SECONDS.labels(outcome="scheduled").observe(perf_counter() - start)
        logger.bind(
            event_id=event.event_id,
            thread_id=thread_id,
            phone_normalized=phone_normalized,
            job_id=job_id,
            debounce_ttl_seconds=self.settings.debounce_ttl_seconds,
            timer_reset=reset_timer,
        ).info("debounce_job_scheduled")
        return WebhookEventResult(
            event_id=event.event_id,
            phone_normalized=phone_normalized,
            thread_id=thread_id,
            status="accepted",
            reason="debounce_reset" if reset_timer else "debounce_scheduled",
            job_id=job_id,
        )

    async def get_thread_state(self, thread_id: str) -> str:
        """Devuelve el estado actual del hilo (`HUMAN_LOCKED` o `AUTO_ACTIVE`)."""
        state = await self.redis.get(_state_key(thread_id))
        return state or AUTO_ACTIVE_STATE

    async def take_thread(self, thread_id: str) -> dict[str, object]:
        """Toma el hilo en modo HUMAN_LOCKED y cancela cualquier debounce pendiente."""
        had_pending_task = False
        pending_task = self._pending_tasks.pop(thread_id, None)
        if pending_task is not None and not pending_task.done():
            pending_task.cancel()
            had_pending_task = True
        existing_job = await self.redis.get(_job_key(thread_id))
        await self.redis.delete(_job_key(thread_id), _pending_key(thread_id))
        await self.redis.set(_state_key(thread_id), HUMAN_LOCKED_STATE)
        return {
            "thread_id": thread_id,
            "state": HUMAN_LOCKED_STATE,
            "cancelled_job_id": existing_job,
            "had_pending_task": had_pending_task,
        }

    async def release_thread(self, thread_id: str) -> dict[str, object]:
        """Devuelve el hilo al flujo automático (`AUTO_ACTIVE`)."""
        await self.redis.set(_state_key(thread_id), AUTO_ACTIVE_STATE)
        logger.bind(thread_id=thread_id, state=AUTO_ACTIVE_STATE).info("thread_released_to_auto")
        return {"thread_id": thread_id, "state": AUTO_ACTIVE_STATE}

    async def _handle_human_reply(
        self,
        event: NormalizedWebhookEvent,
        thread_id: str,
        phone_normalized: str,
    ) -> WebhookEventResult:
        had_pending_task = False
        pending_task = self._pending_tasks.pop(thread_id, None)
        if pending_task is not None and not pending_task.done():
            pending_task.cancel()
            had_pending_task = True

        existing_job = await self.redis.get(_job_key(thread_id))
        await self.redis.delete(_job_key(thread_id), _pending_key(thread_id))
        await self.redis.set(_state_key(thread_id), HUMAN_LOCKED_STATE)

        WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL.labels(reason="human_reply").inc()
        logger.bind(
            event_id=event.event_id,
            thread_id=thread_id,
            phone_normalized=phone_normalized,
            state=HUMAN_LOCKED_STATE,
            cancelled_job_id=existing_job,
            had_pending_task=had_pending_task,
        ).info("debounce_cancelled_human_locked")
        return WebhookEventResult(
            event_id=event.event_id,
            phone_normalized=phone_normalized,
            thread_id=thread_id,
            status="accepted",
            reason="human_locked",
            job_id=existing_job,
        )

    async def _run_debounced_job(
        self,
        *,
        thread_id: str,
        phone_normalized: str,
        job_id: str,
        delay_seconds: float | None = None,
    ) -> None:
        try:
            await self._sleep(
                self.settings.debounce_ttl_seconds if delay_seconds is None else delay_seconds
            )
            await self.execute_job(
                thread_id=thread_id,
                phone_normalized=phone_normalized,
                job_id=job_id,
            )
        except asyncio.CancelledError:
            logger.bind(thread_id=thread_id, job_id=job_id).debug("debounce_task_cancelled")
            raise
        except Exception:
            logger.bind(thread_id=thread_id, job_id=job_id).exception("debounce_job_failed")
        finally:
            if self._pending_tasks.get(thread_id) is asyncio.current_task():
                self._pending_tasks.pop(thread_id, None)

    async def execute_job(
        self,
        *,
        thread_id: str,
        phone_normalized: str,
        job_id: str,
    ) -> bool:
        """Adquiere lock atómico, revalida HUMAN_LOCKED y aplica política SEND_MODE."""
        # Verificar vigencia del job antes de competir por el lock.
        current_job = await self.redis.get(_job_key(thread_id))
        if current_job != job_id:
            return False

        lock_token = str(uuid4())
        acquired = await self.redis.set(
            _lock_key(thread_id),
            lock_token,
            nx=True,
            ex=self.settings.lock_ttl_seconds,
        )
        if not acquired:
            logger.bind(thread_id=thread_id, job_id=job_id).debug("atomic_lock_busy")
            return False

        WHATSAPP_LOCKS_ACQUIRED_TOTAL.inc()
        proc_start = perf_counter()
        send_mode = self.settings.send_mode

        try:
            # Revalidar job y estado HUMAN_LOCKED DESPUÉS de adquirir el lock atómico.
            if await self.redis.get(_job_key(thread_id)) != job_id:
                return False

            state = await self.redis.get(_state_key(thread_id))
            if state == HUMAN_LOCKED_STATE:
                WHATSAPP_JOBS_CANCELLED_HUMAN_LOCKED_TOTAL.labels(
                    reason="revalidation_locked"
                ).inc()
                await self.redis.delete(_job_key(thread_id), _pending_key(thread_id))
                logger.bind(
                    thread_id=thread_id,
                    phone_normalized=phone_normalized,
                    job_id=job_id,
                    state=HUMAN_LOCKED_STATE,
                ).info("execution_cancelled_human_locked")
                return False

            messages = await self.redis.lrange(_pending_key(thread_id), 0, -1)
            if not messages:
                await self.redis.eval(RELEASE_LOCK_SCRIPT, 1, _job_key(thread_id), job_id)
                return False

            router_result = await self.router_rag.route_and_answer(
                thread_id=thread_id,
                phone_normalized=phone_normalized,
                messages=messages,
            )

            # Durante el LLM un asesor pudo tomar el hilo (borra el job) o llegar otro mensaje.
            if await self.redis.get(_job_key(thread_id)) != job_id:
                logger.bind(thread_id=thread_id, job_id=job_id).info("execution_superseded")
                return False

            # Los mensajes se confirman tras registrar el resultado, para sobrevivir a un
            # reinicio. Excepción: antes de un envío LIVE, para no duplicarlo al cliente.
            if send_mode == "LIVE" and not router_result.needs_handoff:
                await self._ack_job(thread_id, job_id, len(messages))

            summary_lines = router_result.summary_3_lines or [
                f"Programa: {router_result.program_id or 'N/D'}.",
                f"Mensaje: {' / '.join(messages)[:140]}",
                f"Motivo: {router_result.handoff_reason or 'auto_reply'}.",
            ]

            if send_mode == "OFF":
                WHATSAPP_SEND_ACTIONS_TOTAL.labels(send_mode="OFF", action="logged").inc()
                logger.bind(
                    thread_id=thread_id,
                    phone_normalized=phone_normalized,
                    job_id=job_id,
                    send_mode="OFF",
                    program_id=router_result.program_id,
                    confidence_score=router_result.confidence,
                    handoff_reason=router_result.handoff_reason,
                    intent=router_result.intent,
                    needs_handoff=router_result.needs_handoff,
                    messages_count=len(messages),
                ).info("send_mode_off_logged")
            elif send_mode == "SHADOW" and not router_result.needs_handoff:
                # Auto-respuesta válida: el borrador solo queda en el log, sin ticket ni envío.
                WHATSAPP_SEND_ACTIONS_TOTAL.labels(
                    send_mode="SHADOW",
                    action="shadow_auto_reply",
                ).inc()
                logger.bind(
                    thread_id=thread_id,
                    phone_normalized=phone_normalized,
                    job_id=job_id,
                    send_mode="SHADOW",
                    program_id=router_result.program_id,
                    confidence_score=router_result.confidence,
                    handoff_reason=None,
                    intent=router_result.intent,
                    draft_reply=router_result.reply_text,
                ).info("send_mode_shadow_auto_reply_logged")
            elif send_mode == "SHADOW":
                ticket = HandoffTicket(
                    ticket_id=job_id,  # Idempotente si el job se repite tras un reinicio.
                    thread_id=thread_id,
                    phone_normalized=phone_normalized,
                    program_id=router_result.program_id,
                    confidence_score=router_result.confidence,
                    status="draft",
                    send_mode="SHADOW",
                    reason=router_result.handoff_reason or "router_handoff",
                    summary_3_lines=summary_lines[:3],
                    draft_reply=router_result.reply_text,
                    lead_messages=messages,
                    metadata={"intent": router_result.intent},
                )
                await self.ticket_store.create_ticket(ticket)
                WHATSAPP_SEND_ACTIONS_TOTAL.labels(
                    send_mode="SHADOW",
                    action="shadow_draft",
                ).inc()
                logger.bind(
                    thread_id=thread_id,
                    phone_normalized=phone_normalized,
                    job_id=job_id,
                    send_mode="SHADOW",
                    ticket_id=ticket.ticket_id,
                    program_id=router_result.program_id,
                    confidence_score=router_result.confidence,
                    handoff_reason=router_result.handoff_reason,
                    intent=router_result.intent,
                ).info("send_mode_shadow_draft_created")
            else:  # LIVE
                if router_result.needs_handoff:
                    # Regla estricta: en escalado NO se envía respuesta automática.
                    ticket = HandoffTicket(
                        ticket_id=job_id,  # Idempotente si el job se repite tras un reinicio.
                        thread_id=thread_id,
                        phone_normalized=phone_normalized,
                        program_id=router_result.program_id,
                        confidence_score=router_result.confidence,
                        status="open",
                        send_mode="LIVE",
                        reason=router_result.handoff_reason or "router_handoff",
                        summary_3_lines=summary_lines[:3],
                        draft_reply=router_result.reply_text,
                        lead_messages=messages,
                        metadata={"intent": router_result.intent},
                    )
                    await self.ticket_store.create_ticket(ticket)
                    WHATSAPP_SEND_ACTIONS_TOTAL.labels(
                        send_mode="LIVE",
                        action="live_ticket",
                    ).inc()
                    logger.bind(
                        thread_id=thread_id,
                        phone_normalized=phone_normalized,
                        job_id=job_id,
                        send_mode="LIVE",
                        ticket_id=ticket.ticket_id,
                        program_id=router_result.program_id,
                        confidence_score=router_result.confidence,
                        handoff_reason=router_result.handoff_reason,
                        intent=router_result.intent,
                    ).info("send_mode_live_escalated_no_auto_send")
                    await self._ack_job(thread_id, job_id, len(messages))
                    return True

                allowlist = self.settings.allowed_test_numbers_normalized
                if not allowlist or phone_normalized not in allowlist:
                    WHATSAPP_MESSAGES_IGNORED_ALLOWLIST_TOTAL.inc()
                    WHATSAPP_SEND_ACTIONS_TOTAL.labels(
                        send_mode="LIVE",
                        action="live_blocked",
                    ).inc()
                    logger.bind(
                        thread_id=thread_id,
                        phone_normalized=phone_normalized,
                        job_id=job_id,
                        send_mode="LIVE",
                        program_id=router_result.program_id,
                        confidence_score=router_result.confidence,
                        handoff_reason="live_requires_allowlisted_number",
                    ).warning("live_send_blocked_not_allowlisted")
                    return False

                await self.sender.send_text(
                    to_phone_normalized=phone_normalized,
                    text=router_result.reply_text,
                    thread_id=thread_id,
                )
                WHATSAPP_SEND_ACTIONS_TOTAL.labels(send_mode="LIVE", action="live_sent").inc()
                logger.bind(
                    thread_id=thread_id,
                    phone_normalized=phone_normalized,
                    job_id=job_id,
                    send_mode="LIVE",
                    program_id=router_result.program_id,
                    confidence_score=router_result.confidence,
                    handoff_reason=None,
                    intent=router_result.intent,
                ).info("send_mode_live_sent")

            if send_mode != "LIVE":
                await self._ack_job(thread_id, job_id, len(messages))
            return True
        finally:
            WHATSAPP_PROCESSING_LATENCY_SECONDS.labels(send_mode=send_mode).observe(
                perf_counter() - proc_start
            )
            await self.redis.eval(RELEASE_LOCK_SCRIPT, 1, _lock_key(thread_id), lock_token)

    async def shutdown(self) -> None:
        """Cancela tareas de debounce pendientes al cerrar el servicio."""
        tasks = list(self._pending_tasks.values())
        self._pending_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
