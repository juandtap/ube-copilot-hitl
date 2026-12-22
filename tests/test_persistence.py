"""Pruebas del repositorio PostgreSQL y su fallback de desarrollo."""

from __future__ import annotations

import asyncio
import os

import pytest
from fastapi.testclient import TestClient

from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.copilot import CurationItem, InMemoryCurationStore
from ube_copilot_hitl.main import create_app
from ube_copilot_hitl.persistence import SCHEMA_SQL, PostgresPersistenceStore
from ube_copilot_hitl.whatsapp import HandoffTicket, InMemoryHandoffTicketStore, InMemoryRedis


def test_test_environment_uses_explicit_memory_stores() -> None:
    app = create_app(Settings(app_env="test"))

    assert isinstance(app.state.ticket_store, InMemoryHandoffTicketStore)
    assert isinstance(app.state.curation_store, InMemoryCurationStore)


def test_schema_sql_is_idempotent_and_defines_handoff_tables() -> None:
    normalized = " ".join(SCHEMA_SQL.upper().split())

    assert "CREATE TABLE IF NOT EXISTS HANDOFF_TICKETS" in normalized
    assert "CREATE TABLE IF NOT EXISTS CURATION_QUEUE" in normalized
    assert "CREATE TABLE IF NOT EXISTS APPROVED_FAQS" in normalized
    assert "CREATE INDEX IF NOT EXISTS" in normalized


def test_health_reports_memory_fallback_when_postgres_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(_self: PostgresPersistenceStore) -> None:
        raise ConnectionRefusedError

    monkeypatch.setattr(PostgresPersistenceStore, "ensure_schema", fail)
    app = create_app(Settings(app_env="development"), redis_client=InMemoryRedis())

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["persistence"] == {"backend": "memory"}
    assert "persistence_in_memory_data_lost_on_restart" in body["warnings"]


def test_health_reports_postgres_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    async def succeed(_self: PostgresPersistenceStore) -> None:
        return None

    monkeypatch.setattr(PostgresPersistenceStore, "ensure_schema", succeed)
    app = create_app(Settings(app_env="development"), redis_client=InMemoryRedis())

    with TestClient(app) as client:
        body = client.get("/health").json()

    assert body["status"] == "ok"
    assert body["persistence"] == {"backend": "postgres"}


def test_postgres_repository_round_trip_when_configured() -> None:
    database_url = os.getenv("TEST_POSTGRES_DATABASE_URL")
    if not database_url:
        pytest.skip("TEST_POSTGRES_DATABASE_URL no está configurada")

    async def run() -> None:
        store = PostgresPersistenceStore(database_url)
        await store.ensure_schema()
        try:
            ticket = HandoffTicket(
                ticket_id="ticket-persistence-test",
                thread_id="wa:persistence-test",
                phone_normalized="593984239035",
                program_id="grado:test",
                confidence_score=0.81,
                status="open",
                send_mode="SHADOW",
                reason="bloqueo_comercial",
                summary_3_lines=["Caso de prueba", "Persistencia", "Sin envío"],
                draft_reply="Respuesta persistente",
                lead_messages=["Mensaje de prueba"],
            )
            await store.create_ticket(ticket)
            assert await store.get_ticket(ticket.ticket_id) is not None

            item = await store.enqueue(_curation_item())
            approved = await store.approve(
                item.item_id,
                reviewer_notes="revisión persistente",
            )
            assert approved is not None
            assert approved[0].status == "APPROVED"
            await store.resolve_ticket(ticket.ticket_id)

            # Simula el reinicio de `app`: cierra el pool y lee desde una instancia nueva.
            await store.close()
            store = PostgresPersistenceStore(database_url)
            await store.ensure_schema()

            assert await store.get_ticket(ticket.ticket_id) == ticket.model_copy(
                update={"status": "resolved"}
            )
            assert await store.get_item(item.item_id) == approved[0]
            faqs = [f for f in await store.list_faqs() if f.curation_item_id == item.item_id]
            assert faqs == [approved[1]]
            assert await store.reject("missing-item") is None
        finally:
            if store.pool is not None:
                async with store.pool.acquire() as connection:
                    await connection.execute(
                        "DELETE FROM approved_faqs WHERE curation_item_id=$1",
                        "curation-persistence-test",
                    )
                    await connection.execute(
                        "DELETE FROM curation_queue WHERE item_id=$1",
                        "curation-persistence-test",
                    )
                    await connection.execute(
                        "DELETE FROM handoff_tickets WHERE ticket_id=$1",
                        "ticket-persistence-test",
                    )
            await store.close()

    asyncio.run(run())


def _curation_item() -> CurationItem:
    return CurationItem(
        item_id="curation-persistence-test",
        ticket_id="ticket-persistence-test",
        thread_id="wa:persistence-test",
        program_id="grado:test",
        question="Pregunta persistente",
        original_draft="Borrador previo",
        proposed_answer="Respuesta aprobada",
        status="PENDING",
    )
