"""Pruebas del validador anti-alucinación de montos en USD."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from loguru import logger

from ube_copilot_hitl.api import classify_reason_category
from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.copilot import (
    CatalogKnowledgeBase,
    CopilotRouterWriter,
    RouterDecision,
    WriterOutput,
)
from ube_copilot_hitl.copilot.price_guard import extract_usd_amounts, find_unverified_amounts
from ube_copilot_hitl.metrics import COPILOT_AUTO_REPLIES_TOTAL, COPILOT_ESCALATIONS_TOTAL
from ube_copilot_hitl.whatsapp import (
    InMemoryHandoffTicketStore,
    InMemoryRedis,
    NormalizedWebhookEvent,
    WhatsAppWebhookService,
)

ECONOMIA = "grado:licenciatura-en-economia"
PHONE = "593984239035"
QUESTION = "¿Cuál es el precio de Licenciatura en Economía?"
VALID_REPLY = (
    "Inscripción $100, PRE $150 y matrícula $100.\n"
    "Cuota $180, o $140 con pronto pago.\n"
    "Inglés: 7 niveles de $110 c/u."
)


class StubLLM:
    def __init__(self, reply: str, program_id: str = ECONOMIA) -> None:
        self.reply = reply
        self.program_id = program_id

    async def route(self, **_kwargs) -> RouterDecision:
        return RouterDecision(
            intent="consulta_programa",
            program_id=self.program_id,
            confidence_score=0.95,
            has_direct_evidence=True,
        )

    async def write(self, **_kwargs) -> WriterOutput:
        return WriterOutput(reply_text=self.reply, summary_3_lines=["Uno", "Dos", "Tres"])


class SpySender:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, *, to_phone_normalized: str, text: str, thread_id: str):
        self.sent.append(text)
        return {"status": "sent"}


@pytest.fixture(scope="module")
def kb() -> CatalogKnowledgeBase:
    return CatalogKnowledgeBase.load_from_dir("data/processed", "ube-2026-11-v2")


def _answer(kb: CatalogKnowledgeBase, llm: StubLLM, message: str = QUESTION):
    settings = Settings(app_env="test", llm_api_key="")  # type: ignore[arg-type]
    copilot = CopilotRouterWriter(settings=settings, knowledge_base=kb, llm_client=llm)
    return asyncio.run(
        copilot.route_and_answer(thread_id="wa:p", phone_normalized=PHONE, messages=[message])
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$100", ["100"]),
        ("$ 100", ["100"]),
        ("$100.00", ["100"]),
        ("$1,200.50", ["1200.5"]),
        ("$1.200,50", ["1200.5"]),
        ("$1,200", ["1200"]),
        ("$1.200", ["1200"]),
        ("$1 200", ["1200"]),
        ("$1,234,567.89", ["1234567.89"]),
        ("100 USD", ["100"]),
        ("USD 100", ["100"]),
        ("US$100", ["100"]),
        ("$100 USD", ["100"]),
        ("100 dólares", ["100"]),
        ("100 dolares", ["100"]),
        ("100 DÓLARES", ["100"]),
        ("100 do\u0301lares", ["100"]),
        ("100$", ["100"]),
        ("$\u00a0100", ["100"]),
        ("$*100*", ["100"]),
        ("$4.5 mil", ["4500"]),
        ("4 mil dólares", ["4000"]),
        ("Cuesta $100. Luego $150, y $180/$140.", ["100", "150", "180", "140"]),
        ("180 USD\n140 USD", ["180", "140"]),
        # Números que no son dinero.
        ("8 períodos (4 años), 100% en línea, 18:00 - 22:00, 7 niveles, código 3027", []),
        ("Descuento del 5% y 10%. Pagos en dólares.", []),
    ],
)
def test_extract_and_normalize_amounts(text: str, expected: list[str]) -> None:
    assert extract_usd_amounts(text) == {Decimal(value) for value in expected}


@pytest.mark.parametrize(
    "reply",
    [
        VALID_REPLY,
        "Cuota normal $ 180.00.\nCon pronto pago 140 USD, e inglés a 110 dólares por nivel.",
        "Es 100% en línea.\nDura 8 períodos académicos (4 años).",
    ],
)
def test_catalog_amounts_auto_reply(kb: CatalogKnowledgeBase, reply: str) -> None:
    before = COPILOT_AUTO_REPLIES_TOTAL.labels(intent="consulta_programa")._value.get()
    result = _answer(kb, StubLLM(reply))
    assert result.needs_handoff is False
    assert result.handoff_reason is None
    after = COPILOT_AUTO_REPLIES_TOTAL.labels(intent="consulta_programa")._value.get()
    assert after == before + 1


@pytest.mark.parametrize(
    ("reply", "unverified"),
    [
        ("Matrícula $100.\nCuota de $120 al mes.", ["$120"]),
        ("Cuota $180.\nEl total de la carrera es $4,500.", ["$4,500"]),
        ("Cuota 180.50 USD.\nInglés 99 dólares.", ["$99", "$180.50"]),
    ],
)
def test_invented_amount_escalates_logs_and_counts(
    kb: CatalogKnowledgeBase, reply: str, unverified: list[str]
) -> None:
    program = kb.get_program(ECONOMIA)
    assert program is not None and program["pricing"]["program_total_usd"] is None
    counter = COPILOT_ESCALATIONS_TOTAL.labels(handoff_reason="precio_no_verificado")
    before = counter._value.get()
    records: list[dict] = []
    sink = logger.add(lambda message: records.append(message.record), level="WARNING")
    try:
        result = _answer(kb, StubLLM(reply))
    finally:
        logger.remove(sink)

    assert result.needs_handoff is True
    assert result.handoff_reason == "precio_no_verificado"
    assert classify_reason_category(result.handoff_reason) == "LOW_CONFIDENCE"
    assert counter._value.get() == before + 1
    assert len(result.summary_3_lines) == 3
    assert all(amount in result.summary_3_lines[-1] for amount in unverified)
    [log] = [r for r in records if r["message"] == "copilot_unverified_price"]
    assert log["extra"]["unverified_amounts"] == unverified


def test_amount_from_another_program_is_not_accepted(kb: CatalogKnowledgeBase) -> None:
    """La búsqueda trae chunks de Economía, pero el LLM responde sobre otra maestría."""
    other = "maestria:maestria-en-economia-circular"
    assert _answer(kb, StubLLM("El total es $2,800.\nGracias.", other)).needs_handoff is False
    result = _answer(kb, StubLLM("El total es $2,350.\nGracias.", other))
    assert result.handoff_reason == "precio_no_verificado"
    foreign_chunk = {"program_id": ECONOMIA, "text": "Cuesta $77"}
    assert find_unverified_amounts(
        "Cuesta $77", program=kb.get_program(other), rag_chunks=[foreign_chunk]
    ) == ["$77"]


def test_any_amount_is_rejected_when_catalog_publishes_none() -> None:
    program = {"program_id": "x", "pricing": {"monthly_fee_usd": None, "raw_pricing_text": ""}}
    assert find_unverified_amounts("Cuesta $100", program=program, rag_chunks=[]) == ["$100"]
    own_chunk = {"program_id": "x", "text": "Seguro $100"}
    assert find_unverified_amounts("Cuesta $100", program=program, rag_chunks=[own_chunk]) == []


def test_rule_block_keeps_precedence_over_unverified_price(kb: CatalogKnowledgeBase) -> None:
    result = _answer(
        kb,
        StubLLM("Cuesta $999.\nGracias.", "grado:auditoria-y-control-de-gestion"),
        "Quiero pagar Auditoría y Control de Gestión",
    )
    assert result.handoff_reason == "auditoria_control_gestion_derivar"
    assert classify_reason_category(result.handoff_reason) == "RULE_BLOCK"
    assert "$999" in result.summary_3_lines[-1]


def test_literal_catalog_pricing_never_raises_false_positives(kb: CatalogKnowledgeBase) -> None:
    for program in kb.programs:
        evidence = kb.format_exact_evidence(program, include_pricing_detail=True)
        unverified = find_unverified_amounts(evidence, program=program, rag_chunks=[])
        assert unverified == [], program["program_id"]


@pytest.mark.parametrize(("send_mode", "status"), [("SHADOW", "draft"), ("LIVE", "open")])
def test_unverified_price_creates_ticket_and_is_never_sent(
    kb: CatalogKnowledgeBase, send_mode: str, status: str
) -> None:
    async def run() -> None:
        settings = Settings(
            app_env="test",
            send_mode=send_mode,  # type: ignore[arg-type]
            allowed_test_numbers=PHONE,
            debounce_ttl_seconds=0,
        )
        tickets, sender = InMemoryHandoffTicketStore(), SpySender()
        service = WhatsAppWebhookService(
            settings=settings,
            redis_client=InMemoryRedis(),
            router_rag=CopilotRouterWriter(
                settings=settings,
                knowledge_base=kb,
                llm_client=StubLLM("Matrícula $100.\nCuota $120."),
            ),
            ticket_store=tickets,
            sender=sender,
        )
        await service.handle_event(
            NormalizedWebhookEvent(event_id="e1", phone_raw=PHONE, text=QUESTION)
        )
        await asyncio.gather(*service._pending_tasks.values())
        assert sender.sent == []
        [ticket] = tickets.tickets
        assert (ticket.status, ticket.reason) == (status, "precio_no_verificado")
        assert "$120" in ticket.summary_3_lines[-1]

    asyncio.run(run())
