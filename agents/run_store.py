"""SQLite persistence and snapshot loader for workflow_runs and agent_telemetry."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shared.db import open_sqlite_connection
from shared.exceptions import RecordNotFoundError
from shared.schemas.orchestrator import (
    AuditFindings,
    ComplianceAssessment,
    HITLInterruptPayload,
    MitigationActionPlan,
    RunStatusResponse,
    TelemetryRecord,
    WorkflowStatus,
)


async def upsert_workflow_run(
    db_path: Path,
    *,
    thread_id: str,
    trace_id: str,
    trigger_prompt: str,
    target_sku_id: str | None,
    status: WorkflowStatus,
    active_agent: str,
    approval_id: str | None = None,
    summary: dict[str, Any] | None = None,
) -> None:
    """Create or update workflow run metadata in SQLite."""
    now_iso = datetime.now(UTC).isoformat()
    summary_json = json.dumps(summary) if summary is not None else None
    async with open_sqlite_connection(db_path) as conn:
        await conn.execute(
            """
            INSERT INTO workflow_runs (
                thread_id, trace_id, trigger_prompt, target_sku_id, status,
                active_agent, approval_id, summary_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                status = excluded.status,
                active_agent = excluded.active_agent,
                approval_id = COALESCE(excluded.approval_id, workflow_runs.approval_id),
                summary_json = COALESCE(excluded.summary_json, workflow_runs.summary_json),
                updated_at = excluded.updated_at;
            """,
            (
                thread_id,
                trace_id,
                trigger_prompt,
                target_sku_id,
                status,
                active_agent,
                approval_id,
                summary_json,
                now_iso,
                now_iso,
            ),
        )
        await conn.commit()


async def get_run_snapshot(
    *,
    graph: Any,
    db_path: Path,
    thread_id: str,
) -> RunStatusResponse:
    """Load persisted workflow state, active HITL interrupt, and telemetry rows."""
    async with open_sqlite_connection(db_path) as conn:
        async with conn.execute(
            "SELECT * FROM workflow_runs WHERE thread_id = ?;", (thread_id,)
        ) as cur:
            run_row = await cur.fetchone()
        if run_row is None:
            raise RecordNotFoundError(
                f"Workflow run '{thread_id}' not found.",
                details={"thread_id": thread_id},
            )
        async with conn.execute(
            "SELECT * FROM agent_telemetry WHERE thread_id = ? ORDER BY created_at ASC;",
            (thread_id,),
        ) as tel_cur:
            tel_rows = await tel_cur.fetchall()

    state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    values: dict[str, Any] = dict(getattr(state, "values", {}) or {})
    tasks = getattr(state, "tasks", ()) or ()
    interrupt_payload: HITLInterruptPayload | None = None
    if run_row["status"] == "AWAITING_APPROVAL":
        for task in tasks:
            if getattr(task, "interrupts", None):
                interrupt_payload = HITLInterruptPayload.model_validate(task.interrupts[0].value)
                break

    telemetry = [
        TelemetryRecord(
            telemetry_id=str(r["telemetry_id"]),
            trace_id=str(r["trace_id"]),
            thread_id=str(r["thread_id"]),
            agent_name=str(r["agent_name"]),
            llm_provider=str(r["llm_provider"]),
            model_name=str(r["model_name"]),
            latency_ms=float(r["latency_ms"]),
            prompt_tokens=int(r["prompt_tokens"]),
            completion_tokens=int(r["completion_tokens"]),
            tokens_per_sec=float(r["tokens_per_sec"]),
            tool_calls_total=int(r["tool_calls_total"]),
            tool_calls_succeeded=int(r["tool_calls_succeeded"]),
            tool_call_success_rate=float(r["tool_call_success_rate"]),
            status=r["status"],
            error_message=r["error_message"],
            created_at=str(r["created_at"]),
        )
        for r in tel_rows
    ]

    return RunStatusResponse(
        thread_id=str(run_row["thread_id"]),
        trace_id=str(run_row["trace_id"]),
        status=run_row["status"],
        active_agent=str(run_row["active_agent"]),
        trigger_prompt=str(run_row["trigger_prompt"]),
        audit_findings=(
            AuditFindings.model_validate(values["audit_findings"])
            if values.get("audit_findings")
            else None
        ),
        compliance_assessment=(
            ComplianceAssessment.model_validate(values["compliance_assessment"])
            if values.get("compliance_assessment")
            else None
        ),
        mitigation_plan=(
            MitigationActionPlan.model_validate(values["mitigation_plan"])
            if values.get("mitigation_plan")
            else None
        ),
        pending_approval_id=(
            str(run_row["approval_id"]) if run_row["approval_id"] is not None else None
        ),
        hitl_interrupt_payload=interrupt_payload,
        telemetry=telemetry,
        created_at=str(run_row["created_at"]),
        updated_at=str(run_row["updated_at"]),
    )
