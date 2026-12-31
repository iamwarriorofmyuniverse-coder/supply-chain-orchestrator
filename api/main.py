"""FastAPI application factory, lifespan wiring, and JSON observability middleware."""

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from agents.graph import build_supply_chain_graph
from agents.llm.gemini_adapter import GeminiLLMAdapter
from agents.llm.ollama_adapter import OllamaLLMAdapter
from agents.llm.router import LLMRouter
from agents.mcp_client import MCPToolBridge, build_stdio_server_targets
from agents.recovery import reconcile_workflows
from api.dependencies import AppRuntime
from api.event_bus import RunEventBus
from api.routes.dashboard import router as dashboard_router
from api.routes.health import router as health_router
from api.routes.orchestrator import router as orchestrator_router
from shared.config import Settings, get_settings
from shared.db import initialize_database
from shared.exceptions import (
    ApprovalConflictError,
    DuplicatePendingOrderError,
    OrchestratorError,
    RecordNotFoundError,
    ValidationDomainError,
)
from shared.logging import configure_logging, get_logger


def create_app(
    settings: Settings | None = None,
    *,
    mcp_bridge: MCPToolBridge | None = None,
    llm_router: LLMRouter | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)
    logger = get_logger("api.main")

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        await initialize_database(active_settings.database_path)
        active_settings.checkpoints_db_path.parent.mkdir(parents=True, exist_ok=True)

        ollama_adapter = OllamaLLMAdapter(active_settings)
        gemini_adapter = GeminiLLMAdapter(active_settings)
        if active_settings.llm_primary_provider == "gemini" and active_settings.gemini_api_key:
            active_router = llm_router or LLMRouter(
                primary=gemini_adapter,
                fallback=ollama_adapter,
                allow_deterministic_fallback=True,
            )
        else:
            active_router = llm_router or LLMRouter(
                primary=ollama_adapter,
                fallback=gemini_adapter,
                allow_deterministic_fallback=True,
            )
        active_bridge = mcp_bridge or MCPToolBridge(build_stdio_server_targets(active_settings))
        event_bus = RunEventBus()

        async with AsyncSqliteSaver.from_conn_string(
            str(active_settings.checkpoints_db_path)
        ) as checkpointer:
            compiled_graph = build_supply_chain_graph(
                checkpointer=checkpointer,
                mcp_bridge=active_bridge,
                llm_router=active_router,
                db_path=active_settings.database_path,
                emitter=event_bus.publish,
            )
            await reconcile_workflows(
                graph=compiled_graph,
                db_path=active_settings.database_path,
            )
            runtime = AppRuntime(
                settings=active_settings,
                mcp_bridge=active_bridge,
                llm_router=active_router,
                event_bus=event_bus,
                graph=compiled_graph,
                ollama_health_fn=ollama_adapter.health_check,
                gemini_configured=active_settings.gemini_api_key is not None,
            )
            app_instance.state.runtime = runtime
            logger.info(
                "fastapi_lifespan_started",
                database_path=str(active_settings.database_path),
                ollama_model=active_settings.ollama_model,
            )
            try:
                yield
            finally:
                for task in list(runtime.background_tasks):
                    task.cancel()
                logger.info("fastapi_lifespan_stopped")

    application = FastAPI(
        title="Supply Chain & Inventory Orchestrator API",
        version="0.1.0",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.cors_origins_list(),
        allow_origin_regex=active_settings.cors_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def trace_logging_middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        trace_id = request.headers.get("X-Trace-Id") or f"TRC-{uuid4().hex[:10].upper()}"
        started = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        response.headers["X-Trace-Id"] = trace_id
        logger.info(
            "http_request",
            trace_id=trace_id,
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        return response

    @application.exception_handler(RecordNotFoundError)
    async def handle_not_found(_req: Request, exc: RecordNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"code": exc.code, "message": exc.message})

    @application.exception_handler(ApprovalConflictError)
    async def handle_approval_conflict(_req: Request, exc: ApprovalConflictError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"code": exc.code, "message": exc.message, "details": exc.details},
        )

    @application.exception_handler(DuplicatePendingOrderError)
    async def handle_duplicate_pending(
        _req: Request, exc: DuplicatePendingOrderError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"code": exc.code, "message": exc.message, "details": exc.details},
        )

    @application.exception_handler(ValidationDomainError)
    async def handle_validation(_req: Request, exc: ValidationDomainError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"code": exc.code, "message": exc.message})

    @application.exception_handler(OrchestratorError)
    async def handle_orchestrator_error(_req: Request, exc: OrchestratorError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"code": exc.code, "message": exc.message})

    application.include_router(health_router)
    application.include_router(dashboard_router)
    application.include_router(orchestrator_router)
    return application


app = create_app()
