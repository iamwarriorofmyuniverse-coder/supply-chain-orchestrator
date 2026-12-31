"""REST and SSE endpoints for triggering audits, streaming thoughts, and HITL decisions."""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sse_starlette import EventSourceResponse

from agents.mcp_client import unwrap_duplicate_pending_error
from agents.runner import get_run_snapshot, resume_approval_run, start_audit_run
from api.dependencies import AppRuntime, get_runtime
from shared.db import open_sqlite_connection
from shared.exceptions import MCPToolExecutionError
from shared.logging import get_logger
from shared.schemas.orchestrator import (
    ApprovalDecisionRequest,
    AuditTriggerRequest,
    RunStatusResponse,
)

router = APIRouter(prefix="/api/v1", tags=["orchestrator"])
_logger = get_logger("api.routes.orchestrator")


async def _run_background_audit(
    *,
    runtime: AppRuntime,
    prompt: str,
    sku_id: str | None,
    thread_id: str,
    trace_id: str,
) -> None:
    try:
        await start_audit_run(
            graph=runtime.graph,
            mcp_bridge=runtime.mcp_bridge,
            db_path=runtime.settings.database_path,
            prompt=prompt,
            sku_id=sku_id,
            thread_id=thread_id,
            trace_id=trace_id,
            emitter=runtime.event_bus.publish,
        )
    except Exception as exc:
        _logger.error(
            "background_audit_failed",
            thread_id=thread_id,
            trace_id=trace_id,
            error=str(exc),
        )


@router.post("/audits", response_model=None)
async def trigger_audit(
    payload: AuditTriggerRequest,
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
    wait: Annotated[
        bool,
        Query(description="Wait synchronously for completion/interrupt instead of streaming."),
    ] = False,
) -> RunStatusResponse | JSONResponse:
    """Trigger a supply chain audit workflow asynchronously or synchronously."""
    thread_id = f"THR-{uuid4().hex[:10].upper()}"
    trace_id = f"TRC-{uuid4().hex[:10].upper()}"

    if wait:
        try:
            return await start_audit_run(
                graph=runtime.graph,
                mcp_bridge=runtime.mcp_bridge,
                db_path=runtime.settings.database_path,
                prompt=payload.prompt,
                sku_id=payload.sku_id,
                thread_id=thread_id,
                trace_id=trace_id,
                emitter=runtime.event_bus.publish,
            )
        except (MCPToolExecutionError, BaseExceptionGroup) as exc:
            dup_err = unwrap_duplicate_pending_error(exc)
            if dup_err is not None:
                raise dup_err from exc
            raise

    task = asyncio.create_task(
        _run_background_audit(
            runtime=runtime,
            prompt=payload.prompt,
            sku_id=payload.sku_id,
            thread_id=thread_id,
            trace_id=trace_id,
        )
    )
    runtime.background_tasks.add(task)
    task.add_done_callback(runtime.background_tasks.discard)

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "thread_id": thread_id,
            "trace_id": trace_id,
            "status": "RUNNING",
            "stream_url": f"/api/v1/audits/{thread_id}/stream",
        },
    )


@router.get("/audits")
async def list_audits(
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict[str, Any]:
    """List recent supply chain audit runs."""
    async with open_sqlite_connection(runtime.settings.database_path) as conn:
        async with conn.execute(
            "SELECT * FROM workflow_runs ORDER BY updated_at DESC LIMIT ?;",
            (limit,),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    return {"runs": rows, "total_count": len(rows)}


@router.get("/audits/{thread_id}", response_model=RunStatusResponse)
async def get_audit_status(
    thread_id: str,
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
) -> RunStatusResponse:
    """Fetch current workflow state, HITL interrupt payload, and step telemetry."""
    return await get_run_snapshot(
        graph=runtime.graph,
        db_path=runtime.settings.database_path,
        thread_id=thread_id,
    )


@router.get("/audits/{thread_id}/stream")
async def stream_audit_events(
    thread_id: str,
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
    stop_on_terminal: Annotated[bool, Query()] = True,
) -> EventSourceResponse:
    """Stream real-time agent thoughts, tool calls, and HITL interrupts via SSE."""

    async def event_generator() -> AsyncIterator[dict[str, str]]:
        async for event in runtime.event_bus.subscribe(
            thread_id, stop_on_terminal=stop_on_terminal
        ):
            yield {"event": event.event_type, "data": event.model_dump_json()}

    return EventSourceResponse(event_generator())


@router.post("/approvals/{thread_id}/decision", response_model=RunStatusResponse)
async def submit_hitl_decision(
    thread_id: str,
    payload: ApprovalDecisionRequest,
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
) -> RunStatusResponse:
    """Approve or reject a paused HITL purchase order and resume LangGraph."""
    return await resume_approval_run(
        graph=runtime.graph,
        db_path=runtime.settings.database_path,
        thread_id=thread_id,
        decision=payload,
        emitter=runtime.event_bus.publish,
        lock_registry=runtime.resume_locks,
    )
