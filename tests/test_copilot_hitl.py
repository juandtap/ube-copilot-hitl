"""Pruebas del router/redactor LLM, reglas HITL, SHADOW y cola de curación REST."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from loguru import logger

from ube_copilot_hitl.api import classify_reason_category
from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.copilot import (
    CatalogKnowledgeBase,
    CopilotRouterWriter,
    InMemoryCurationStore,
    RouterDecision,
    WriterOutput,
)
from ube_copilot_hitl.logging import configure_logging
from ube_copilot_hitl.main import create_app
from ube_copilot_hitl.metrics import (
    COPILOT_AUTO_REPLIES_TOTAL,
    COPILOT_ESCALATIONS_TOTAL,
    COPILOT_LLM_ERRORS_TOTAL,
)
from ube_copilot_hitl.whatsapp import (
    InMemoryHandoffTicketStore,
    InMemoryRedis,
    NormalizedWebhookEvent,
    WhatsAppWebhookService,
)


class SpySender:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    async def send_text(
        self,
        *,
        to_phone_normalized: str,
        text: str,
        thread_id: str,
    ) -> dict[str, str]:
        self.sent.append({"to": to_phone_normalized, "text": text, "thread_id": thread_id})
        return {"status": "sent", "to": to_phone_normalized}


class FailingLLMClient:
    """Simula error de LLM en router para validar escalado seguro y métrica."""

    async def route(self, **_kwargs) -> RouterDecision:
        raise RuntimeError("timeout del proveedor LLM")

    async def write(self, **_kwargs) -> WriterOutput:
        raise AssertionError("No debería invocarse writer si router falla.")


class RoboticLLMClient:
    """Simula LLM que devuelve autopresentación robótica para probar el sanitizador."""

    async def route(self, **_kwargs) -> RouterDecision:
        return RouterDecision(
            intent="consulta_programa",
            program_id="grado:licenciatura-en-contabilidad-y-finanzas",
            program_name="Licenciatura en Contabilidad y Finanzas",
            confidence_score=0.92,
            has_direct_evidence=True,
            has_commercial_block=False,
        )

    async def write(self, **_kwargs) -> WriterOutput:
        return WriterOutput(
            reply_text=(
                "Hola, soy un asistente virtual de UBE.\n"
                "Contabilidad y Finanzas es 100% en línea (8 períodos).\n"
                "Inscripción $100, PRE $150, matrícula $100 y cuota $140 con pronto pago."
            ),
            summary_3_lines=[
                "Consulta cerrada de Contabilidad y Finanzas.",
                "Evidencia exacta disponible.",
                "Sin bloqueo comercial.",
            ],
        )


@pytest.fixture(scope="module")
def catalog_kb() -> CatalogKnowledgeBase:
    return CatalogKnowledgeBase.load_from_dir("data/processed", "ube-2026-11-v2")


def test_scenario_a_closed_fact_short_human_reply(
    catalog_kb: CatalogKnowledgeBase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """(a) Dato cerrado de programa activo → auto-respuesta corta, humana y con logs/métrica."""
    configure_logging(level="INFO", service="ube-copilot-hitl", environment="test")
    settings = Settings(
        app_env="test",
        llm_router_model="router-test-model",
        llm_writer_model="writer-test-model",
        llm_temperature=0.1,
        llm_min_confidence=0.75,
        llm_api_key="",  # type: ignore[arg-type]
    )
    copilot = CopilotRouterWriter(settings=settings, knowledge_base=catalog_kb)
    before_auto = COPILOT_AUTO_REPLIES_TOTAL.labels(intent="consulta_programa")._value.get()

    result = asyncio.run(
        copilot.route_and_answer(
            thread_id="wa:593984239035",
            phone_normalized="593984239035",
            messages=[
                "¿Cuánto cuesta la Licenciatura en Contabilidad y Finanzas y qué modalidad tiene?"
            ],
        )
    )

    assert result.needs_handoff is False
    assert result.handoff_reason is None
    assert result.program_id == "grado:licenciatura-en-contabilidad-y-finanzas"
    assert result.confidence >= 0.75

    lines = [line for line in result.reply_text.splitlines() if line.strip()]
    assert 2 <= len(lines) <= 4
    lower_reply = result.reply_text.lower()
    assert "asistente virtual" not in lower_reply
    assert "soy un bot" not in lower_reply
    assert "100% en línea" in lower_reply
    assert "$140" in result.reply_text

    assert (
        COPILOT_AUTO_REPLIES_TOTAL.labels(intent="consulta_programa")._value.get()
        == before_auto + 1
    )
    logs = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    decision_log = next(entry for entry in logs if entry["message"] == "copilot_decision")
    assert decision_log["thread_id"] == "wa:593984239035"
    assert decision_log["program_id"] == "grado:licenciatura-en-contabilidad-y-finanzas"
    assert decision_log["confidence_score"] >= 0.75
    assert decision_log["handoff_reason"] is None
    assert decision_log["router_model"] == "router-test-model"
    assert decision_log["writer_model"] == "writer-test-model"


def test_robotic_intro_is_stripped(catalog_kb: CatalogKnowledgeBase) -> None:
    """Elimina autopresentaciones robóticas incluso si el LLM las genera."""
    settings = Settings(app_env="test", llm_temperature=0.0)
    copilot = CopilotRouterWriter(
        settings=settings,
        knowledge_base=catalog_kb,
        llm_client=RoboticLLMClient(),
    )
    result = asyncio.run(
        copilot.route_and_answer(
            thread_id="wa:593984239035",
            phone_normalized="593984239035",
            messages=["Precio de Contabilidad y Finanzas"],
        )
    )
    assert result.needs_handoff is False
    assert "asistente virtual" not in result.reply_text.lower()
    assert "Contabilidad y Finanzas" in result.reply_text


def test_scenario_b_enfermeria_and_auditoria_blocked_and_create_ticket(
    catalog_kb: CatalogKnowledgeBase,
) -> None:
    """(b) Bloqueo de Auditoría (derivar) y Enfermería especial (sin cupo) crea ticket sin envío."""

    async def _run() -> None:
        redis = InMemoryRedis()
        tickets = InMemoryHandoffTicketStore()
        sender = SpySender()
        settings = Settings(
            app_env="test",
            send_mode="LIVE",
            allowed_test_numbers="593984239035",
            debounce_ttl_seconds=0,
            llm_api_key="",  # type: ignore[arg-type]
        )
        copilot = CopilotRouterWriter(settings=settings, knowledge_base=catalog_kb)
        service = WhatsAppWebhookService(
            settings=settings,
            redis_client=redis,
            router_rag=copilot,
            ticket_store=tickets,
            sender=sender,
        )

        before_aud = COPILOT_ESCALATIONS_TOTAL.labels(
            handoff_reason="auditoria_control_gestion_derivar"
        )._value.get()
        before_enf = COPILOT_ESCALATIONS_TOTAL.labels(
            handoff_reason="programa_especial_enfermeria_sin_cupo"
        )._value.get()

        # 1) Auditoría y Control de Gestión → derivar, sin envío automático.
        await service.handle_event(
            NormalizedWebhookEvent(
                event_id="evt-aud-1",
                phone_raw="593984239035",
                thread_id="wa:aud",
                text="Quiero información de Auditoría y Control de Gestión",
            )
        )
        # 2) Programa especial de Enfermería → sin cupo / lista de espera, sin envío automático.
        await service.handle_event(
            NormalizedWebhookEvent(
                event_id="evt-enf-1",
                phone_raw="593984239035",
                thread_id="wa:enf",
                text="Información del programa especial en Enfermería",
            )
        )
        pending_tasks = list(service._pending_tasks.values())
        if pending_tasks:
            await asyncio.gather(*pending_tasks)

        # Ni en LIVE se envía respuesta automática cuando hay escalado.
        assert sender.sent == []
        assert len(tickets.tickets) == 2

        aud_ticket = next(t for t in tickets.tickets if t.thread_id == "wa:aud")
        assert aud_ticket.status == "open"
        assert aud_ticket.reason == "auditoria_control_gestion_derivar"
        assert 1 <= len(aud_ticket.summary_3_lines) <= 3
        assert "Contabilidad" in aud_ticket.draft_reply

        enf_ticket = next(t for t in tickets.tickets if t.thread_id == "wa:enf")
        assert enf_ticket.status == "open"
        assert enf_ticket.reason == "programa_especial_enfermeria_sin_cupo"
        assert 1 <= len(enf_ticket.summary_3_lines) <= 3
        assert "lista de espera" in enf_ticket.draft_reply.lower()

        assert (
            COPILOT_ESCALATIONS_TOTAL.labels(
                handoff_reason="auditoria_control_gestion_derivar"
            )._value.get()
            == before_aud + 1
        )
        assert (
            COPILOT_ESCALATIONS_TOTAL.labels(
                handoff_reason="programa_especial_enfermeria_sin_cupo"
            )._value.get()
            == before_enf + 1
        )
        await service.shutdown()

    asyncio.run(_run())


def test_becas_cierre_and_llm_error_escalate(catalog_kb: CatalogKnowledgeBase) -> None:
    """Duda de becas/homologaciones, cierre/pago y error de LLM escalan a ticket."""
    settings = Settings(app_env="test", llm_api_key="")  # type: ignore[arg-type]
    copilot = CopilotRouterWriter(settings=settings, knowledge_base=catalog_kb)

    becas = asyncio.run(
        copilot.route_and_answer(
            thread_id="wa:becas",
            phone_normalized="593984239035",
            messages=["¿Tienen becas o cómo homologo materias en Derecho?"],
        )
    )
    assert becas.needs_handoff is True
    assert becas.handoff_reason == "duda_becas_homologaciones"

    cierre = asyncio.run(
        copilot.route_and_answer(
            thread_id="wa:cierre",
            phone_normalized="593984239035",
            messages=["Ya quiero inscribirme en Derecho, pásame el link de pago"],
        )
    )
    assert cierre.needs_handoff is True
    assert cierre.handoff_reason == "cierre_pago_matricula"

    before_err = COPILOT_LLM_ERRORS_TOTAL.labels(stage="router")._value.get()
    failing = CopilotRouterWriter(
        settings=settings,
        knowledge_base=catalog_kb,
        llm_client=FailingLLMClient(),
    )
    err_res = asyncio.run(
        failing.route_and_answer(
            thread_id="wa:err",
            phone_normalized="593984239035",
            messages=["Hola"],
        )
    )
    assert err_res.needs_handoff is True
    assert err_res.handoff_reason == "llm_error"
    assert COPILOT_LLM_ERRORS_TOTAL.labels(stage="router")._value.get() == before_err + 1


def test_scenario_c_shadow_mode_never_sends_externally(catalog_kb: CatalogKnowledgeBase) -> None:
    """(c) SHADOW registra la auto-respuesta en el log, sin ticket ni envío externo."""
    records: list[dict] = []

    async def _run() -> None:
        redis = InMemoryRedis()
        tickets = InMemoryHandoffTicketStore()
        sender = SpySender()
        settings = Settings(
            app_env="test",
            send_mode="SHADOW",
            allowed_test_numbers="593984239035",
            debounce_ttl_seconds=0,
            llm_api_key="",  # type: ignore[arg-type]
        )
        copilot = CopilotRouterWriter(settings=settings, knowledge_base=catalog_kb)
        service = WhatsAppWebhookService(
            settings=settings,
            redis_client=redis,
            router_rag=copilot,
            ticket_store=tickets,
            sender=sender,
        )
        await service.handle_event(
            NormalizedWebhookEvent(
                event_id="evt-shadow-auto",
                phone_raw="593984239035",
                thread_id="wa:shadow",
                text="¿Cuál es el precio y modalidad de Licenciatura en Economía?",
            )
        )
        pending_tasks = list(service._pending_tasks.values())
        if pending_tasks:
            await asyncio.gather(*pending_tasks)

        assert sender.sent == []
        assert tickets.tickets == []
        await service.shutdown()

    sink_id = logger.add(lambda message: records.append(message.record), level="INFO")
    try:
        asyncio.run(_run())
    finally:
        logger.remove(sink_id)

    drafts = [r for r in records if r["message"] == "send_mode_shadow_auto_reply_logged"]
    assert len(drafts) == 1
    assert drafts[0]["extra"]["program_id"] == "grado:licenciatura-en-economia"
    assert "$140" in drafts[0]["extra"]["draft_reply"]


def test_rest_api_tickets_thread_lock_and_curation_queue(
    catalog_kb: CatalogKnowledgeBase,
) -> None:
    """REST: listar tickets, tomar/devolver hilo y curar ítems (approve -> FAQ / reject)."""
    redis = InMemoryRedis()
    tickets = InMemoryHandoffTicketStore()
    curation = InMemoryCurationStore()
    settings = Settings(
        app_env="test",
        send_mode="SHADOW",
        allowed_test_numbers="593984239035",
        hitl_api_key="test-key",  # type: ignore[arg-type]
    )
    app = create_app(
        settings,
        redis_client=redis,
        ticket_store=tickets,
        curation_store=curation,
        knowledge_base=catalog_kb,
    )
    client = TestClient(app, headers={"X-API-Key": "test-key"})

    # Crear un ticket directamente en el store para probar el flujo REST.
    from ube_copilot_hitl.whatsapp import HandoffTicket

    ticket = asyncio.run(
        tickets.create_ticket(
            HandoffTicket(
                thread_id="wa:593984239035",
                phone_normalized="593984239035",
                program_id="grado:licenciatura-en-contabilidad-y-finanzas",
                confidence_score=0.62,
                status="open",
                send_mode="SHADOW",
                reason="duda_becas_homologaciones",
                summary_3_lines=["Lead pregunta por homologación.", "Programa activo.", "Escalar."],
                draft_reply="Un asesor revisará tu homologación.",
                lead_messages=["¿Cómo homologo materias?"],
            )
        )
    )

    # Listar tickets abiertos (verifica enriquecimiento para la consola HITL).
    resp_tickets = client.get(
        "/api/tickets",
        params={"status": "open", "reason_category": "LOW_CONFIDENCE"},
        headers={"Origin": "http://localhost:5173"},
    )
    assert resp_tickets.status_code == 200
    assert resp_tickets.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert resp_tickets.json()["count"] == 1
    listed_ticket = resp_tickets.json()["tickets"][0]
    assert listed_ticket["ticket_id"] == ticket.ticket_id
    assert listed_ticket["reason_category"] == "LOW_CONFIDENCE"
    assert listed_ticket["modality"] == "100% en línea"
    assert listed_ticket["thread_state"] == "AUTO_ACTIVE"

    # Tomar y devolver hilo (HUMAN_LOCKED / AUTO_ACTIVE).
    take = client.post("/api/threads/wa:593984239035/take")
    assert take.status_code == 200
    assert take.json()["state"] == "HUMAN_LOCKED"
    assert client.get("/api/threads/wa:593984239035/state").json()["state"] == "HUMAN_LOCKED"

    release = client.post("/api/threads/wa:593984239035/release")
    assert release.status_code == 200
    assert release.json()["state"] == "AUTO_ACTIVE"
    assert client.get("/api/threads/wa:593984239035/state").json()["state"] == "AUTO_ACTIVE"

    # Responder ticket → registra edición en curation_queue (PENDING).
    respond = client.post(
        f"/api/tickets/{ticket.ticket_id}/respond",
        json={"final_answer": "Para homologar envía tu malla curricular y certificado de notas."},
    )
    assert respond.status_code == 200
    assert respond.json()["ticket"]["status"] == "resolved"
    item_id = respond.json()["curation_item"]["item_id"]
    assert respond.json()["curation_item"]["status"] == "PENDING"

    # Aprobar ítem → pasa a FAQs aprobadas.
    approve = client.post(f"/api/curation/{item_id}/approve", json={"reviewer_notes": "OK"})
    assert approve.status_code == 200
    assert approve.json()["item"]["status"] == "APPROVED"

    faqs = client.get("/api/faqs")
    assert faqs.status_code == 200
    assert faqs.json()["count"] == 1
    assert "malla curricular" in faqs.json()["faqs"][0]["answer"]

    # Crear y rechazar un segundo ítem de curación.
    created = client.post(
        "/api/curation",
        json={
            "thread_id": "wa:593984239035",
            "question": "¿Aceptan tarjeta?",
            "proposed_answer": "Respuesta incorrecta",
        },
    )
    assert created.status_code == 201
    reject_id = created.json()["item_id"]
    rejected = client.post(
        f"/api/curation/{reject_id}/reject",
        json={"reviewer_notes": "Incompleto"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["item"]["status"] == "REJECTED"

    # Verificar que /metrics expone los nuevos contadores de copilot.
    metrics_text = client.get("/metrics").text
    assert "copilot_auto_replies_total" in metrics_text
    assert "copilot_escalations_total" in metrics_text
    assert "copilot_llm_errors_total" in metrics_text


@pytest.mark.parametrize(
    ("message", "expected_reason"),
    [
        (
            "Ya quiero inscribirme en Auditoría y Control de Gestión",
            "auditoria_control_gestion_derivar",
        ),
        (
            "Ya quiero inscribirme en el Programa especial de Enfermería",
            "programa_especial_enfermeria_sin_cupo",
        ),
    ],
)
def test_blocked_program_with_enrollment_text_is_rule_block(
    catalog_kb: CatalogKnowledgeBase,
    message: str,
    expected_reason: str,
) -> None:
    """Un programa cerrado/sin cupo conserva RULE_BLOCK aunque haya cierre de inscripción."""
    settings = Settings(app_env="test", llm_api_key="")  # type: ignore[arg-type]
    copilot = CopilotRouterWriter(settings=settings, knowledge_base=catalog_kb)

    result = asyncio.run(
        copilot.route_and_answer(
            thread_id="wa:block-rule",
            phone_normalized="593984239035",
            messages=[message],
        )
    )

    assert result.needs_handoff is True
    assert result.handoff_reason == expected_reason
    assert classify_reason_category(result.handoff_reason or "") == "RULE_BLOCK"


class CapturingLLMClient(RoboticLLMClient):
    """Captura la evidencia que recibe el writer."""

    def __init__(self, program_id: str, reply_text: str = "Línea 1\nLínea 2") -> None:
        self.program_id = program_id
        self.reply_text = reply_text
        self.evidence = ""

    async def route(self, **_kwargs) -> RouterDecision:
        return RouterDecision(
            intent="consulta_programa",
            program_id=self.program_id,
            confidence_score=0.95,
            has_direct_evidence=True,
        )

    async def write(self, **kwargs) -> WriterOutput:
        self.evidence = kwargs["exact_evidence"]
        return WriterOutput(reply_text=self.reply_text)


def _ask(kb: CatalogKnowledgeBase, message: str, llm: CapturingLLMClient | None = None):
    settings = Settings(app_env="test", llm_api_key="")  # type: ignore[arg-type]
    copilot = CopilotRouterWriter(settings=settings, knowledge_base=kb, llm_client=llm)
    return asyncio.run(
        copilot.route_and_answer(
            thread_id="wa:precio", phone_normalized="593984239035", messages=[message]
        )
    )


@pytest.mark.parametrize("word", ["precio", "inversión", "costo"])
def test_price_query_gives_writer_exact_catalog_evidence(
    catalog_kb: CatalogKnowledgeBase, word: str
) -> None:
    """El writer recibe el texto literal de precios y horario, sin total inventado."""
    program = catalog_kb.get_program("grado:licenciatura-en-economia")
    assert program is not None
    llm = CapturingLLMClient(program["program_id"])

    _ask(catalog_kb, f"¿Cuál es el {word} de Licenciatura en Economía?", llm)

    assert program["pricing"]["raw_pricing_text"] in llm.evidence
    assert program["schedule_text"] in llm.evidence
    assert "Cuota mensual: $180 normal / $140 con pronto pago" in llm.evidence
    assert "Total del programa: no publicado" in llm.evidence


def test_non_price_query_omits_raw_pricing_but_keeps_schedule(
    catalog_kb: CatalogKnowledgeBase,
) -> None:
    llm = CapturingLLMClient("grado:licenciatura-en-economia")
    _ask(catalog_kb, "¿Qué horario tiene Licenciatura en Economía?", llm)
    assert "texto literal" not in llm.evidence
    assert "Martes, miércoles y jueves 18:00 - 22:00" in llm.evidence


def test_economia_price_reply_keeps_exact_catalog_values(
    catalog_kb: CatalogKnowledgeBase,
) -> None:
    """La respuesta determinística conserva todos los rubros y no publica un total."""
    result = _ask(catalog_kb, "¿Cuál es el precio de Licenciatura en Economía?")

    assert result.needs_handoff is False
    assert result.program_id == "grado:licenciatura-en-economia"
    for exact in (
        "inscripción $100",
        "PRE $150",
        "matrícula $100",
        "cuota $180 ($140 pronto pago)",
        "5% por pago anticipado del nivel y 10% por pago anticipado de la carrera",
        "hasta el día de inicio de clases",
        "7 niveles de $110 c/u",
        "Martes, miércoles y jueves 18:00 - 22:00",
    ):
        assert exact in result.reply_text
    assert "total" not in result.reply_text.lower()
    assert 2 <= len(result.reply_text.splitlines()) <= 4


def test_price_reply_over_four_lines_does_not_lose_values(
    catalog_kb: CatalogKnowledgeBase,
) -> None:
    llm = CapturingLLMClient(
        "grado:licenciatura-en-economia",
        "Inscripción $100\nPRE $150\nMatrícula $100\nCuota $180\nPronto pago $140",
    )
    result = _ask(catalog_kb, "¿Qué precio tiene Licenciatura en Economía?", llm)
    assert len(result.reply_text.splitlines()) == 4
    assert "$140" in result.reply_text


@pytest.mark.parametrize(
    ("configured", "headers", "expected"),
    [
        ("test-key", {}, 401),
        ("test-key", {"X-API-Key": "otra"}, 401),
        ("test-key", {"X-API-Key": "test-key"}, 200),
        ("", {}, 503),
        ("", {"X-API-Key": ""}, 503),
    ],
)
def test_management_api_requires_key(
    catalog_kb: CatalogKnowledgeBase, configured: str, headers: dict[str, str], expected: int
) -> None:
    settings = Settings(app_env="test", hitl_api_key=configured)  # type: ignore[arg-type]
    app = create_app(settings, redis_client=InMemoryRedis(), knowledge_base=catalog_kb)
    client = TestClient(app)

    assert client.get("/api/tickets", headers=headers).status_code == expected
    assert client.post("/api/threads/wa:x/take", headers=headers).status_code == expected
    # Health y métricas siguen abiertos para Docker y Prometheus.
    assert client.get("/health").status_code == 200
    assert client.get("/metrics").status_code == 200


def test_every_api_route_rejects_anonymous_requests(catalog_kb: CatalogKnowledgeBase) -> None:
    settings = Settings(app_env="test", hitl_api_key="test-key")  # type: ignore[arg-type]
    app = create_app(settings, redis_client=InMemoryRedis(), knowledge_base=catalog_kb)
    client = TestClient(app)
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/api/"):
            continue
        for method in operations:
            url = path.replace("{", "").replace("}", "")
            assert client.request(method, url, json={}).status_code == 401, (method, path)
            checked += 1
    assert checked >= 10


def test_cors_preflight_allows_api_key_header(catalog_kb: CatalogKnowledgeBase) -> None:
    settings = Settings(
        app_env="test",
        hitl_api_key="test-key",  # type: ignore[arg-type]
        cors_allow_origins="http://localhost:5173",
    )
    app = create_app(settings, redis_client=InMemoryRedis(), knowledge_base=catalog_kb)
    response = TestClient(app).options(
        "/api/tickets",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-api-key",
        },
    )
    assert response.status_code == 200
    assert "x-api-key" in response.headers["access-control-allow-headers"].lower()
