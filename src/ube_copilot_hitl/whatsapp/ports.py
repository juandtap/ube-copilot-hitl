"""Puertos e implementaciones por defecto/prueba (Redis, Router/RAG, Tickets, Sender)."""

from __future__ import annotations

import asyncio
import time as _time
from collections.abc import AsyncIterator
from fnmatch import fnmatchcase
from typing import Protocol

from loguru import logger

from ube_copilot_hitl.whatsapp.schemas import HandoffTicket, RouterResult


class AsyncRedisProtocol(Protocol):
    """Subconjunto asíncrono de Redis requerido para dedup, debounce y locks."""

    async def set(
        self,
        name: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None: ...

    async def get(self, name: str) -> str | None: ...

    async def delete(self, *names: str) -> int: ...

    async def rpush(self, name: str, *values: str) -> int: ...

    async def lrange(self, name: str, start: int, end: int) -> list[str]: ...

    async def ltrim(self, name: str, start: int, end: int) -> bool: ...

    def scan_iter(self, match: str) -> AsyncIterator[str]: ...

    async def expire(self, name: str, time: int) -> bool: ...

    async def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int: ...


class RouterRAGPort(Protocol):
    """Puerto para invocar router/RAG una vez vencido el debounce y validado el lock."""

    async def route_and_answer(
        self,
        *,
        thread_id: str,
        phone_normalized: str,
        messages: list[str],
    ) -> RouterResult: ...


class HandoffTicketStore(Protocol):
    """Puerto de persistencia para la tabla/cola `handoff_tickets`."""

    async def create_ticket(self, ticket: HandoffTicket) -> HandoffTicket: ...

    async def list_tickets(self, status: str | None = None) -> list[HandoffTicket]: ...

    async def get_ticket(self, ticket_id: str) -> HandoffTicket | None: ...

    async def resolve_ticket(self, ticket_id: str) -> HandoffTicket | None: ...


class WhatsAppSender(Protocol):
    """Puerto para el envío real de mensajes por WhatsApp Business API."""

    async def send_text(
        self,
        *,
        to_phone_normalized: str,
        text: str,
        thread_id: str,
    ) -> dict[str, str]: ...


class InMemoryRedis:
    """Implementación en memoria con expiración y lock atómico para pruebas unitarias."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}
        self._lists: dict[str, tuple[list[str], float | None]] = {}
        self._mutex = asyncio.Lock()

    def _is_expired(self, expires_at: float | None) -> bool:
        return expires_at is not None and _time.monotonic() >= expires_at

    def _purge_key(self, name: str) -> None:
        entry = self._store.get(name)
        if entry is not None and self._is_expired(entry[1]):
            self._store.pop(name, None)
        lentry = self._lists.get(name)
        if lentry is not None and self._is_expired(lentry[1]):
            self._lists.pop(name, None)

    @property
    def keys_count(self) -> int:
        for key in list(self._store):
            self._purge_key(key)
        for key in list(self._lists):
            self._purge_key(key)
        return len(self._store) + len(self._lists)

    async def set(
        self,
        name: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        async with self._mutex:
            self._purge_key(name)
            if nx and name in self._store:
                return False
            expires_at = (_time.monotonic() + ex) if ex is not None else None
            self._store[name] = (str(value), expires_at)
            return True

    async def get(self, name: str) -> str | None:
        async with self._mutex:
            self._purge_key(name)
            entry = self._store.get(name)
            return entry[0] if entry is not None else None

    async def delete(self, *names: str) -> int:
        async with self._mutex:
            removed = 0
            for name in names:
                if self._store.pop(name, None) is not None:
                    removed += 1
                if self._lists.pop(name, None) is not None:
                    removed += 1
            return removed

    async def rpush(self, name: str, *values: str) -> int:
        async with self._mutex:
            self._purge_key(name)
            items, expires_at = self._lists.get(name, ([], None))
            items.extend(str(v) for v in values)
            self._lists[name] = (items, expires_at)
            return len(items)

    async def lrange(self, name: str, start: int, end: int) -> list[str]:
        async with self._mutex:
            self._purge_key(name)
            items, _ = self._lists.get(name, ([], None))
            if end == -1:
                return list(items[start:])
            return list(items[start : end + 1])

    async def ltrim(self, name: str, start: int, end: int) -> bool:
        async with self._mutex:
            self._purge_key(name)
            items, expires_at = self._lists.get(name, ([], None))
            kept = items[start:] if end == -1 else items[start : end + 1]
            if kept:
                self._lists[name] = (kept, expires_at)
            else:
                self._lists.pop(name, None)
            return True

    async def scan_iter(self, match: str) -> AsyncIterator[str]:
        for key in [*self._store, *self._lists]:
            self._purge_key(key)
            if (key in self._store or key in self._lists) and fnmatchcase(key, match):
                yield key

    async def expire(self, name: str, time: int) -> bool:
        async with self._mutex:
            self._purge_key(name)
            expires_at = _time.monotonic() + time
            if name in self._store:
                val, _ = self._store[name]
                self._store[name] = (val, expires_at)
                return True
            if name in self._lists:
                items, _ = self._lists[name]
                self._lists[name] = (items, expires_at)
                return True
            return False

    async def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int:
        """Ejecuta compare-and-delete atómico para liberar locks de Redis."""
        del script
        if numkeys != 1 or len(keys_and_args) != 2:
            raise ValueError("Solo se soporta compare-and-delete de 1 llave y 1 token.")
        key, expected_token = keys_and_args
        async with self._mutex:
            self._purge_key(key)
            entry = self._store.get(key)
            if entry is not None and entry[0] == expected_token:
                self._store.pop(key, None)
                return 1
            return 0


class DefaultRouterRAG:
    """Router/RAG mínimo por defecto (sin llamadas externas a LLM)."""

    async def route_and_answer(
        self,
        *,
        thread_id: str,
        phone_normalized: str,
        messages: list[str],
    ) -> RouterResult:
        del thread_id, phone_normalized
        combined = " ".join(messages).lower()
        if "auditor" in combined and "control" in combined:
            return RouterResult(
                intent="discontinued_program",
                needs_handoff=True,
                handoff_reason="auditoria_control_gestion_derivar",
                reply_text=(
                    "Auditoría y Control de Gestión ya no se ofrece. "
                    "Te puedo orientar hacia Licenciatura en Contabilidad y Finanzas "
                    "o la Maestría en Contabilidad y Auditoría."
                ),
            )
        if "enfermer" in combined and "especial" in combined:
            return RouterResult(
                intent="waitlist_program",
                needs_handoff=True,
                handoff_reason="programa_especial_enfermeria_sin_cupo",
                reply_text=(
                    "El Programa especial en Licenciatura en Enfermería no tiene cupos "
                    "disponibles actualmente. ¿Deseas registrarte en la lista de espera?"
                ),
            )
        return RouterResult(
            intent="general_inquiry",
            needs_handoff=False,
            reply_text="Gracias por escribir a UBE. Un asesor te ayudará con los detalles.",
        )


class InMemoryHandoffTicketStore:
    """Repositorio en memoria de tickets de escalamiento (`handoff_tickets`)."""

    def __init__(self) -> None:
        self.tickets: list[HandoffTicket] = []

    async def create_ticket(self, ticket: HandoffTicket) -> HandoffTicket:
        self.tickets.append(ticket)
        logger.bind(
            ticket_id=ticket.ticket_id,
            thread_id=ticket.thread_id,
            program_id=ticket.program_id,
            confidence_score=ticket.confidence_score,
            send_mode=ticket.send_mode,
            status=ticket.status,
            handoff_reason=ticket.reason,
        ).info("handoff_ticket_created")
        return ticket

    async def list_tickets(self, status: str | None = None) -> list[HandoffTicket]:
        if status is None:
            return list(self.tickets)
        return [ticket for ticket in self.tickets if ticket.status == status]

    async def get_ticket(self, ticket_id: str) -> HandoffTicket | None:
        for ticket in self.tickets:
            if ticket.ticket_id == ticket_id:
                return ticket
        return None

    async def resolve_ticket(self, ticket_id: str) -> HandoffTicket | None:
        ticket = await self.get_ticket(ticket_id)
        if ticket is None:
            return None
        ticket.status = "resolved"
        return ticket


class LoggingWhatsAppSender:
    """Sender seguro por defecto que solo registra intentos de envío (sin red)."""

    async def send_text(
        self,
        *,
        to_phone_normalized: str,
        text: str,
        thread_id: str,
    ) -> dict[str, str]:
        logger.bind(
            thread_id=thread_id,
            to=to_phone_normalized,
            text_length=len(text),
        ).info("whatsapp_message_sent_stub")
        return {"status": "sent", "to": to_phone_normalized}
