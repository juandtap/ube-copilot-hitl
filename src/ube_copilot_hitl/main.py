"""Punto de entrada de la aplicación FastAPI."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from redis.asyncio import Redis

from ube_copilot_hitl import __version__
from ube_copilot_hitl.api import router as hitl_api_router
from ube_copilot_hitl.config import Settings, get_settings
from ube_copilot_hitl.copilot import (
    CatalogKnowledgeBase,
    CopilotRouterWriter,
    CurationStore,
    InMemoryCurationStore,
    LLMClientProtocol,
)
from ube_copilot_hitl.logging import configure_logging
from ube_copilot_hitl.metrics import (
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_IN_PROGRESS,
    HTTP_REQUESTS_TOTAL,
    metrics_response,
    resolve_route_label,
)
from ube_copilot_hitl.persistence import PostgresPersistenceStore
from ube_copilot_hitl.whatsapp.ports import (
    AsyncRedisProtocol,
    HandoffTicketStore,
    InMemoryHandoffTicketStore,
    RouterRAGPort,
    WhatsAppSender,
)
from ube_copilot_hitl.whatsapp.router import router as whatsapp_router
from ube_copilot_hitl.whatsapp.service import WhatsAppWebhookService


def create_app(
    settings: Settings | None = None,
    *,
    redis_client: AsyncRedisProtocol | None = None,
    router_rag: RouterRAGPort | None = None,
    ticket_store: HandoffTicketStore | None = None,
    curation_store: CurationStore | None = None,
    knowledge_base: CatalogKnowledgeBase | None = None,
    llm_client: LLMClientProtocol | None = None,
    sender: WhatsAppSender | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
) -> FastAPI:
    """Crea y configura la instancia de FastAPI."""
    cfg = settings or get_settings()
    owns_redis = redis_client is None
    active_redis: AsyncRedisProtocol = (
        redis_client
        if redis_client is not None
        else Redis.from_url(cfg.redis_url, decode_responses=True)  # type: ignore[assignment]
    )
    shared_persistence: PostgresPersistenceStore | None = None
    if ticket_store is None and curation_store is None and cfg.app_env != "test":
        shared_persistence = PostgresPersistenceStore(cfg.database_url)

    active_ticket_store: HandoffTicketStore = ticket_store or shared_persistence or (
        InMemoryHandoffTicketStore()
        if cfg.app_env == "test"
        else PostgresPersistenceStore(cfg.database_url)
    )
    active_curation_store: CurationStore = curation_store or shared_persistence or (
        InMemoryCurationStore()
        if cfg.app_env == "test"
        else PostgresPersistenceStore(cfg.database_url)
    )
    active_kb = knowledge_base or CatalogKnowledgeBase.load_from_dir(
        cfg.catalog_data_dir,
        cfg.catalog_version_tag,
    )
    active_router_rag: RouterRAGPort = router_rag or CopilotRouterWriter(
        settings=cfg,
        knowledge_base=active_kb,
        llm_client=llm_client,
    )
    whatsapp_service = WhatsAppWebhookService(
        settings=cfg,
        redis_client=active_redis,
        router_rag=active_router_rag,
        ticket_store=active_ticket_store,
        sender=sender,
        sleep_fn=sleep_fn,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal active_ticket_store, active_curation_store
        configure_logging(
            level=cfg.log_level,
            service=cfg.app_name,
            environment=cfg.app_env,
        )

        persistence_stores = {
            store
            for store in (active_ticket_store, active_curation_store)
            if isinstance(store, PostgresPersistenceStore)
        }
        persistence_ready = True
        for persistence in persistence_stores:
            try:
                await persistence.ensure_schema()
            except Exception as exc:
                persistence_ready = False
                logger.bind(database="postgres").warning(
                    "postgres_persistence_unavailable_fallback_memory",
                    error_type=type(exc).__name__,
                )

        if not persistence_ready:
            if ticket_store is None:
                active_ticket_store = InMemoryHandoffTicketStore()
            if curation_store is None:
                active_curation_store = InMemoryCurationStore()
            whatsapp_service.ticket_store = active_ticket_store
            _app.state.ticket_store = active_ticket_store
            _app.state.curation_store = active_curation_store

        if not active_kb.programs or not active_kb.chunks:
            logger.bind(
                catalog_data_dir=cfg.catalog_data_dir,
                catalog_version=cfg.catalog_version_tag,
                programs=len(active_kb.programs),
                chunks=len(active_kb.chunks),
            ).warning("catalog_not_loaded")

        if not cfg.hitl_api_key.get_secret_value().strip():
            logger.warning("hitl_api_key_not_configured_api_disabled")

        try:
            await whatsapp_service.recover_pending_jobs()
        except Exception as exc:
            logger.warning("debounce_recovery_failed", error_type=type(exc).__name__)

        logger.info("service_started", version=__version__, send_mode=cfg.send_mode)
        try:
            yield
        finally:
            await whatsapp_service.shutdown()
            for persistence in persistence_stores:
                await persistence.close()
            if owns_redis and isinstance(active_redis, Redis):
                await active_redis.aclose()
            logger.info("service_stopped")

    application = FastAPI(
        title=cfg.app_name,
        version=__version__,
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.whatsapp_service = whatsapp_service
    application.state.ticket_store = active_ticket_store
    application.state.curation_store = active_curation_store
    application.state.knowledge_base = active_kb
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_allow_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(whatsapp_router)
    application.include_router(hitl_api_router)

    @application.middleware("http")
    async def observe_http_requests(request: Request, call_next) -> Response:
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        method = request.method
        start = perf_counter()
        status_code = 500
        in_progress = HTTP_REQUESTS_IN_PROGRESS.labels(method=method)
        in_progress.inc()

        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            duration = perf_counter() - start
            resolved_path = resolve_route_label(request)
            in_progress.dec()
            HTTP_REQUESTS_TOTAL.labels(
                method=method,
                path=resolved_path,
                status_code=str(status_code),
            ).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(
                method=method,
                path=resolved_path,
            ).observe(duration)

            log_level = "DEBUG" if resolved_path == "/metrics" else "INFO"
            logger.bind(
                request_id=request_id,
                method=method,
                path=request.url.path,
                route=resolved_path,
                status_code=status_code,
                duration_ms=round(duration * 1000, 2),
            ).log(log_level, "http_request")

    @application.get("/", tags=["meta"])
    async def root() -> dict[str, str]:
        return {
            "service": cfg.app_name,
            "version": __version__,
            "environment": cfg.app_env,
        }

    @application.get("/health", tags=["meta"])
    async def health() -> dict[str, Any]:
        """Liveness con diagnóstico: responde 200 también en `degraded`."""
        # Se lee de app.state porque el arranque puede sustituir PostgreSQL por memoria.
        stores = {application.state.ticket_store, application.state.curation_store}
        postgres_stores = [s for s in stores if isinstance(s, PostgresPersistenceStore)]
        uses_postgres = len(postgres_stores) == len(stores)
        persistence_available = all([await store.ping() for store in postgres_stores])
        catalog_loaded = bool(active_kb.programs and active_kb.chunks)

        warnings: list[str] = []
        if not uses_postgres and cfg.app_env != "test":
            warnings.append("persistence_in_memory_data_lost_on_restart")
        if not persistence_available:
            warnings.append("postgres_unavailable")
        if not catalog_loaded:
            warnings.append("catalog_not_loaded")

        return {
            "status": "degraded" if warnings else "ok",
            "service": cfg.app_name,
            "environment": cfg.app_env,
            "persistence": {
                "backend": "postgres" if uses_postgres else "memory",
                "available": persistence_available,
            },
            "catalog": {
                "loaded": catalog_loaded,
                "version": active_kb.version_tag,
                "programs": len(active_kb.programs),
                "chunks": len(active_kb.chunks),
            },
            "warnings": warnings,
        }

    @application.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return metrics_response()

    return application


app = create_app()
