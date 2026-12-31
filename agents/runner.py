"""Execution lifecycle and HITL resumption for the supply chain LangGraph."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from langgraph.types import Command

from agents.mcp_client import EventEmitter, MCPToolBridge, unwrap_duplicate_pending_error
from agents.run_store import get_run_snapshot, upsert_workflow_run
from agents.state import OrchestratorState
from shared.db import open_sqlite_connection
from shared.exceptions import ApprovalConflictError
from shared.schemas.orchestrator import (
    AgentStreamEvent,
    ApprovalDecisionRequest,
    RunStatusResponse,
    WorkflowStatus,
)

__all__ = ["get_run_snapshot", "resume_approval_run", "start_audit_run"]


async def start_audit_run(
    *,
    graph: Any,
    mcp_bridge: MCPToolBridge,
    db_path: Path,
    prompt: str,
    sku_id: str | None = None,
    thread_id: str | None = None,
    trace_id: str | None = None,
    emitter: EventEmitter | None = None,
) -> RunStatusResponse:
    """Execute a supply chain audit run until completion or HITL interrupt."""
    run_thread_id = thread_id or f"THR-{uuid4().hex[:10].upper()}"
    run_trace_id = trace_id or f"TRC-{uuid4().hex[:10].upper()}"

    await upsert_workflow_run(
        db_path,
        thread_id=run_thread_id,
        trace_id=run_trace_id,
        trigger_prompt=prompt,
        target_sku_id=sku_id,
        status="RUNNING",
        active_agent="auditor",
    )
    if emitter is not None:
        await emitter(
            AgentStreamEvent(
                event_type="run_started",
                thread_id=run_thread_id,
                trace_id=run_trace_id,
                agent_name="orchestrator",
                message="Started supply chain disruption audit.",
                data={"sku_id": sku_id},
                timestamp=datetime.now(UTC).isoformat(),
            )
        )

    initial_state: OrchestratorState = {
        "thread_id": run_thread_id,
        "trace_id": run_trace_id,
        "trigger_prompt": prompt,
        "target_sku_id": sku_id,
        "active_agent": "auditor",
        "thoughts": [],
    }
    config: dict[str, Any] = {"configurable": {"thread_id": run_thread_id}}

    try:
        async with mcp_bridge.open_sessions():
            result = await graph.ainvoke(initial_state, config)
    except Exception as exc:
        await upsert_workflow_run(
            db_path,
            thread_id=run_thread_id,
            trace_id=run_trace_id,
            trigger_prompt=prompt,
            target_sku_id=sku_id,
            status="FAILED",
            active_agent="error",
        )
        if emitter is not None:
            dup_err = unwrap_duplicate_pending_error(exc)
            error_msg = f"[{dup_err.code}] {dup_err.message}" if dup_err is not None else str(exc)
            error_data = {"code": dup_err.code, **dup_err.details} if dup_err is not None else {}
            await emitter(
                AgentStreamEvent(
                    event_type="run_error",
                    thread_id=run_thread_id,
                    trace_id=run_trace_id,
                    agent_name="orchestrator",
                    message=f"Workflow failed: {error_msg}",
                    data=error_data,
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )
        raise

    interrupts = result.get("__interrupt__") or []
    is_interrupted = bool(interrupts)
    status: WorkflowStatus = "AWAITING_APPROVAL" if is_interrupted else "COMPLETED"
    approval_id = result.get("pending_approval_id")

    await upsert_workflow_run(
        db_path,
        thread_id=run_thread_id,
        trace_id=run_trace_id,
        trigger_prompt=prompt,
        target_sku_id=sku_id,
        status=status,
        active_agent="hitl_gate" if is_interrupted else "completed",
        approval_id=str(approval_id) if approval_id else None,
        summary=result.get("mitigation_plan"),
    )

    if emitter is not None:
        if is_interrupted:
            payload = dict(interrupts[0].value)
            await emitter(
                AgentStreamEvent(
                    event_type="hitl_interrupt",
                    thread_id=run_thread_id,
                    trace_id=run_trace_id,
                    agent_name="hitl_gate",
                    message=str(payload.get("reason", "HITL approval required.")),
                    data=payload,
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )
        else:
            await emitter(
                AgentStreamEvent(
                    event_type="run_completed",
                    thread_id=run_thread_id,
                    trace_id=run_trace_id,
                    agent_name="orchestrator",
                    message="Audit workflow completed without HITL pause.",
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )

    return await get_run_snapshot(graph=graph, db_path=db_path, thread_id=run_thread_id)


async def resume_approval_run(
    *,
    graph: Any,
    db_path: Path,
    thread_id: str,
    decision: ApprovalDecisionRequest,
    emitter: EventEmitter | None = None,
) -> RunStatusResponse:
    """Resume an interrupted LangGraph workflow with human approve/reject decision."""
    snapshot = await get_run_snapshot(graph=graph, db_path=db_path, thread_id=thread_id)
    if snapshot.status != "AWAITING_APPROVAL":
        current_status: str = snapshot.status
        if snapshot.pending_approval_id is not None:
            async with open_sqlite_connection(db_path) as conn:
                async with conn.execute(
                    "SELECT status FROM pending_approvals WHERE approval_id = ?;",
                    (snapshot.pending_approval_id,),
                ) as cur:
                    row = await cur.fetchone()
                    if row is not None:
                        current_status = str(row["status"])
        raise ApprovalConflictError(
            f"Thread '{thread_id}' is not awaiting approval (status={current_status}).",
            details={
                "thread_id": thread_id,
                "approval_id": snapshot.pending_approval_id,
                "current_status": current_status,
            },
        )

    config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
    result = await graph.ainvoke(Command(resume=decision.model_dump()), config)
    final_status: WorkflowStatus = (
        "COMPLETED" if result.get("final_status") == "COMPLETED" else "REJECTED"
    )
    await upsert_workflow_run(
        db_path,
        thread_id=thread_id,
        trace_id=snapshot.trace_id,
        trigger_prompt=snapshot.trigger_prompt,
        target_sku_id=None,
        status=final_status,
        active_agent="hitl_gate",
        approval_id=snapshot.pending_approval_id,
        summary=result.get("mitigation_plan"),
    )
    if emitter is not None:
        await emitter(
            AgentStreamEvent(
                event_type="run_completed",
                thread_id=thread_id,
                trace_id=snapshot.trace_id,
                agent_name="orchestrator",
                message=f"Workflow finalized with status {final_status}.",
                data={"status": final_status},
                timestamp=datetime.now(UTC).isoformat(),
            )
        )
    return await get_run_snapshot(graph=graph, db_path=db_path, thread_id=thread_id)
