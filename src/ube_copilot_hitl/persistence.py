"""Almacenes PostgreSQL para tickets, curación y estados HITL persistentes."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import asyncpg
from loguru import logger

from ube_copilot_hitl.copilot.schemas import ApprovedFAQ, CurationItem, CurationStatus
from ube_copilot_hitl.whatsapp.schemas import HandoffTicket

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS handoff_tickets (
    ticket_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    phone_normalized TEXT NOT NULL,
    program_id TEXT,
    confidence_score DOUBLE PRECISION,
    status TEXT NOT NULL CHECK (status IN ('draft', 'open', 'resolved')),
    send_mode TEXT NOT NULL CHECK (send_mode IN ('OFF', 'SHADOW', 'LIVE')),
    reason TEXT NOT NULL,
    summary_3_lines JSONB NOT NULL DEFAULT '[]'::jsonb,
    draft_reply TEXT NOT NULL,
    lead_messages JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_handoff_tickets_status ON handoff_tickets(status);
CREATE INDEX IF NOT EXISTS idx_handoff_tickets_thread ON handoff_tickets(thread_id);

CREATE TABLE IF NOT EXISTS curation_queue (
    item_id TEXT PRIMARY KEY,
    ticket_id TEXT,
    thread_id TEXT NOT NULL,
    program_id TEXT,
    question TEXT NOT NULL,
    original_draft TEXT NOT NULL DEFAULT '',
    proposed_answer TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    created_at TIMESTAMPTZ NOT NULL,
    reviewed_at TIMESTAMPTZ,
    reviewer_notes TEXT
);
CREATE INDEX IF NOT EXISTS idx_curation_queue_status ON curation_queue(status);

CREATE TABLE IF NOT EXISTS approved_faqs (
    faq_id TEXT PRIMARY KEY,
    curation_item_id TEXT UNIQUE,
    program_id TEXT,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL
);
"""


class PostgresPersistenceStore:
    """Repositorio PostgreSQL compartido por tickets y curación."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.pool: asyncpg.Pool | None = None
        self._ping_tasks: set[asyncio.Task[bool]] = set()

    async def ensure_schema(self) -> None:
        if self.pool is None:
            self.pool = await asyncpg.create_pool(dsn=self.database_url, min_size=1, max_size=5)
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            for statement in SCHEMA_SQL.split(";"):
                if statement.strip():
                    await connection.execute(statement)

    async def ping(self, *, timeout_seconds: float = 2.0) -> bool:
        """Comprueba si PostgreSQL responde ahora mismo, sin propagar errores."""
        if self.pool is None:
            return False
        # asyncio.wait no espera la limpieza: si PostgreSQL está congelado, asyncpg puede
        # bloquearse al liberar la conexión y un timeout normal no acotaría la respuesta.
        task = asyncio.create_task(self._select_one(self.pool))
        self._ping_tasks.add(task)
        task.add_done_callback(self._ping_tasks.discard)
        done, _ = await asyncio.wait({task}, timeout=timeout_seconds)
        if not done:
            task.cancel()
            return False
        return task.result()

    @staticmethod
    async def _select_one(pool: asyncpg.Pool) -> bool:
        try:
            async with pool.acquire() as connection:
                await connection.fetchval("SELECT 1")
        except (OSError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError):
            return False
        return True

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    def _require_pool(self) -> asyncpg.Pool:
        if self.pool is None:
            raise RuntimeError("PostgreSQL persistence is not initialized")
        return self.pool

    @staticmethod
    def _datetime(value: datetime | None) -> datetime:
        if value is None:
            return datetime.now(UTC)
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value

    async def create_ticket(self, ticket: HandoffTicket) -> HandoffTicket:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO handoff_tickets (
                    ticket_id, thread_id, phone_normalized, program_id, confidence_score,
                    status, send_mode, reason, summary_3_lines, draft_reply, lead_messages,
                    created_at, metadata
                ) VALUES (
                    $1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10, $11::jsonb, $12, $13::jsonb
                )
                ON CONFLICT (ticket_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    reason = EXCLUDED.reason,
                    draft_reply = EXCLUDED.draft_reply,
                    metadata = EXCLUDED.metadata
                """,
                ticket.ticket_id,
                ticket.thread_id,
                ticket.phone_normalized,
                ticket.program_id,
                ticket.confidence_score,
                ticket.status,
                ticket.send_mode,
                ticket.reason,
                json.dumps(ticket.summary_3_lines),
                ticket.draft_reply,
                json.dumps(ticket.lead_messages),
                self._datetime(ticket.created_at),
                json.dumps(ticket.metadata),
            )
        return ticket

    async def list_tickets(self, status: str | None = None) -> list[HandoffTicket]:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            if status is None:
                rows = await connection.fetch(
                    "SELECT * FROM handoff_tickets ORDER BY created_at DESC"
                )
            else:
                rows = await connection.fetch(
                    "SELECT * FROM handoff_tickets WHERE status=$1 ORDER BY created_at DESC",
                    status,
                )
        return [self._ticket_from_row(row) for row in rows]

    async def get_ticket(self, ticket_id: str) -> HandoffTicket | None:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM handoff_tickets WHERE ticket_id=$1",
                ticket_id,
            )
        return self._ticket_from_row(row) if row else None

    async def resolve_ticket(self, ticket_id: str) -> HandoffTicket | None:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                UPDATE handoff_tickets
                SET status='resolved'
                WHERE ticket_id=$1
                RETURNING *
                """,
                ticket_id,
            )
        return self._ticket_from_row(row) if row else None

    @staticmethod
    def _json_value(value: Any, default: Any) -> Any:
        if value is None:
            return default
        if isinstance(value, (dict, list)):
            return value
        if isinstance(value, str):
            return json.loads(value)
        return default

    def _ticket_from_row(self, row: asyncpg.Record) -> HandoffTicket:
        return HandoffTicket(
            ticket_id=row["ticket_id"],
            thread_id=row["thread_id"],
            phone_normalized=row["phone_normalized"],
            program_id=row["program_id"],
            confidence_score=row["confidence_score"],
            status=row["status"],
            send_mode=row["send_mode"],
            reason=row["reason"],
            summary_3_lines=self._json_value(row["summary_3_lines"], []),
            draft_reply=row["draft_reply"],
            lead_messages=self._json_value(row["lead_messages"], []),
            created_at=self._datetime(row["created_at"]),
            metadata=self._json_value(row["metadata"], {}),
        )

    async def enqueue(self, item: CurationItem) -> CurationItem:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO curation_queue (
                    item_id, ticket_id, thread_id, program_id, question,
                    original_draft, proposed_answer, status, created_at,
                    reviewed_at, reviewer_notes
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                ON CONFLICT (item_id) DO UPDATE SET
                    proposed_answer = EXCLUDED.proposed_answer,
                    status = EXCLUDED.status,
                    reviewed_at = EXCLUDED.reviewed_at,
                    reviewer_notes = EXCLUDED.reviewer_notes
                """,
                item.item_id,
                item.ticket_id,
                item.thread_id,
                item.program_id,
                item.question,
                item.original_draft,
                item.proposed_answer,
                item.status,
                self._datetime(item.created_at),
                item.reviewed_at,
                item.reviewer_notes,
            )
        return item

    async def list_items(self, status: CurationStatus | None = None) -> list[CurationItem]:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            if status is None:
                rows = await connection.fetch(
                    "SELECT * FROM curation_queue ORDER BY created_at DESC"
                )
            else:
                rows = await connection.fetch(
                    "SELECT * FROM curation_queue WHERE status=$1 ORDER BY created_at DESC",
                    status,
                )
        return [self._curation_from_row(row) for row in rows]

    async def get_item(self, item_id: str) -> CurationItem | None:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM curation_queue WHERE item_id=$1",
                item_id,
            )
        return self._curation_from_row(row) if row else None

    async def approve(
        self,
        item_id: str,
        *,
        reviewer_notes: str | None = None,
    ) -> tuple[CurationItem, ApprovedFAQ] | None:
        pool = self._require_pool()
        async with pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """
                UPDATE curation_queue
                SET status='APPROVED', reviewed_at=$2, reviewer_notes=$3
                WHERE item_id=$1
                RETURNING *
                """,
                item_id,
                datetime.now(UTC),
                reviewer_notes,
            )
            if row is None:
                return None
            item = self._curation_from_row(row)
            faq = ApprovedFAQ(
                curation_item_id=item.item_id,
                program_id=item.program_id,
                question=item.question,
                answer=item.proposed_answer,
            )
            await connection.execute(
                """
                INSERT INTO approved_faqs (
                    faq_id, curation_item_id, program_id, question, answer, approved_at
                ) VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT (curation_item_id) DO UPDATE SET
                    program_id = EXCLUDED.program_id,
                    question = EXCLUDED.question,
                    answer = EXCLUDED.answer,
                    approved_at = EXCLUDED.approved_at
                """,
                faq.faq_id,
                faq.curation_item_id,
                faq.program_id,
                faq.question,
                faq.answer,
                faq.approved_at,
            )
        logger.bind(curation_item_id=item.item_id, faq_id=faq.faq_id).info("curation_item_approved")
        return item, faq

    async def reject(
        self,
        item_id: str,
        *,
        reviewer_notes: str | None = None,
    ) -> CurationItem | None:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                UPDATE curation_queue
                SET status='REJECTED', reviewed_at=$2, reviewer_notes=$3
                WHERE item_id=$1
                RETURNING *
                """,
                item_id,
                datetime.now(UTC),
                reviewer_notes,
            )
        return self._curation_from_row(row) if row else None

    async def list_faqs(self) -> list[ApprovedFAQ]:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            rows = await connection.fetch(
                "SELECT * FROM approved_faqs ORDER BY approved_at DESC"
            )
        return [
            ApprovedFAQ(
                faq_id=row["faq_id"],
                curation_item_id=row["curation_item_id"],
                program_id=row["program_id"],
                question=row["question"],
                answer=row["answer"],
                approved_at=self._datetime(row["approved_at"]),
            )
            for row in rows
        ]

    @staticmethod
    def _curation_from_row(row: asyncpg.Record) -> CurationItem:
        return CurationItem(
            item_id=row["item_id"],
            ticket_id=row["ticket_id"],
            thread_id=row["thread_id"],
            program_id=row["program_id"],
            question=row["question"],
            original_draft=row["original_draft"],
            proposed_answer=row["proposed_answer"],
            status=row["status"],
            created_at=(
                row["created_at"]
                if row["created_at"].tzinfo
                else row["created_at"].replace(tzinfo=UTC)
            ),
            reviewed_at=row["reviewed_at"],
            reviewer_notes=row["reviewer_notes"],
        )
