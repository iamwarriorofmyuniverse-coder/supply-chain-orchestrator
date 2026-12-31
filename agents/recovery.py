"""Idempotent startup workflow reconciliation for single-worker SQLite deployments.

Safety invariants:
- Never inserts or modifies purchase_orders.
- Never approves, rejects, deletes, or otherwise mutates pending_approvals.
- Never invokes graph.ainvoke() or Command(resume=...).
- Never publishes SSE completion events.
- Uses strictly conditional SQL updates on workflow_runs.
- Assumes a single API worker process owns enterprise.db at startup.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import Field

from shared.db import open_sqlite_connection
from shared.logging import get_logger
from shared.schemas.inventory import StrictModel

_logger = get_logger("agents.recovery")


class ReconciliationReport(StrictModel):
    """Structured summary of one startup reconciliation pass."""

    running_to_awaiting: int = 0
    running_to_completed: int = 0
    running_to_rejected: int = 0
    running_to_failed: int = 0
    awaiting_to_completed: int = 0
    awaiting_to_rejected: int = 0
    checkpoint_divergences: int = 0
    orphaned_pending_approvals: int = 0
    checkpoint_inspection_failures: int = 0
    unreconciled_runs: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class _CheckpointInfo:
    has_interrupt: bool
    approval_id: str | None
    summary: dict[str, Any] | None
    is_completed: bool


def _extract_interrupt_approval_id(interrupts: tuple[Any, ...]) -> str | None:
    for item in interrupts:
        value = getattr(item, "value", None)
        if isinstance(value, Mapping):
            raw_id = value.get("approval_id")
            if isinstance(raw_id, str) and raw_id.strip():
                return raw_id.strip()
    return None


def _parse_checkpoint_state(state: Any) -> _CheckpointInfo:
    """Validate and extract recoverable fields from a LangGraph StateSnapshot."""
    if state is None:
        raise ValueError("Checkpoint state snapshot is None.")

    raw_values = getattr(state, "values", None)
    if not isinstance(raw_values, Mapping):
        raise ValueError(f"Malformed checkpoint values type: {type(raw_values).__name__}.")

    raw_tasks = getattr(state, "tasks", None)
    if raw_tasks is None:
        tasks: tuple[Any, ...] = ()
    elif isinstance(raw_tasks, (tuple, list)):
        tasks = tuple(raw_tasks)
    else:
        raise ValueError(f"Malformed checkpoint tasks type: {type(raw_tasks).__name__}.")

    collected_interrupts: list[Any] = []
    for task in tasks:
        task_interrupts = getattr(task, "interrupts", None)
        if task_interrupts is not None:
            if not isinstance(task_interrupts, (tuple, list)):
                raise ValueError("Malformed task.interrupts container in checkpoint.")
            collected_interrupts.extend(task_interrupts)

    top_interrupts = getattr(state, "interrupts", None)
    if top_interrupts is not None:
        if not isinstance(top_interrupts, (tuple, list)):
            raise ValueError("Malformed state.interrupts container in checkpoint.")
        if not collected_interrupts:
            collected_interrupts.extend(top_interrupts)

    interrupt_tuple = tuple(collected_interrupts)
    has_interrupt = len(interrupt_tuple) > 0

    approval_id = _extract_interrupt_approval_id(interrupt_tuple)
    if approval_id is None:
        raw_approval_id = raw_values.get("pending_approval_id")
        if isinstance(raw_approval_id, str) and raw_approval_id.strip():
            approval_id = raw_approval_id.strip()

    raw_summary = raw_values.get("mitigation_plan")
    summary = dict(raw_summary) if isinstance(raw_summary, Mapping) else None

    raw_next = getattr(state, "next", ())
    if raw_next is None:
        next_nodes: tuple[Any, ...] = ()
    elif isinstance(raw_next, (tuple, list)):
        next_nodes = tuple(raw_next)
    else:
        raise ValueError(f"Malformed checkpoint next type: {type(raw_next).__name__}.")

    is_completed = len(next_nodes) == 0 and raw_values.get("final_status") == "COMPLETED"
    return _CheckpointInfo(
        has_interrupt=has_interrupt,
        approval_id=approval_id,
        summary=summary,
        is_completed=is_completed,
    )


async def _load_checkpoint_info(graph: Any, thread_id: str) -> _CheckpointInfo | None:
    try:
        state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        return _parse_checkpoint_state(state)
    except Exception as exc:
        _logger.error(
            "workflow_reconciliation_checkpoint_error",
            thread_id=thread_id,
            error=str(exc),
        )
        return None


async def reconcile_workflows(
    *,
    graph: Any,
    db_path: Path,
) -> ReconciliationReport:
    """Reconcile interrupted workflow_runs against durable SQLite and checkpoint state.

    Single-worker only: running this while another live worker executes RUNNING audits
    against the same enterprise.db would incorrectly mark active runs as FAILED.
    """
    report = ReconciliationReport()
    now_iso = datetime.now(UTC).isoformat()

    async with open_sqlite_connection(db_path) as conn:
        async with conn.execute(
            "SELECT thread_id, status, approval_id FROM workflow_runs ORDER BY created_at ASC;"
        ) as cur:
            runs = await cur.fetchall()

        for run_row in runs:
            thread_id = str(run_row["thread_id"])
            run_status = str(run_row["status"])
            db_approval_id = (
                str(run_row["approval_id"]) if run_row["approval_id"] is not None else None
            )

            if run_status == "RUNNING":
                info = await _load_checkpoint_info(graph, thread_id)
                if info is None:
                    report.checkpoint_inspection_failures += 1
                    report.unreconciled_runs.append(thread_id)
                    continue

                candidate_approval_id = db_approval_id or info.approval_id
                pa_status: str | None = None
                verified_approval_id: str | None = None
                if candidate_approval_id is not None:
                    async with conn.execute(
                        "SELECT status FROM pending_approvals WHERE approval_id = ?;",
                        (candidate_approval_id,),
                    ) as pa_cur:
                        pa_row = await pa_cur.fetchone()
                    if pa_row is not None:
                        pa_status = str(pa_row["status"])
                        verified_approval_id = candidate_approval_id

                summary_json = json.dumps(info.summary) if info.summary is not None else None

                if pa_status in ("APPROVED", "REJECTED"):
                    target_status = "COMPLETED" if pa_status == "APPROVED" else "REJECTED"
                    async with conn.execute(
                        """
                        UPDATE workflow_runs
                        SET status = ?,
                            active_agent = 'hitl_gate',
                            approval_id = COALESCE(approval_id, ?),
                            summary_json = COALESCE(summary_json, ?),
                            updated_at = ?
                        WHERE thread_id = ? AND status = 'RUNNING';
                        """,
                        (target_status, verified_approval_id, summary_json, now_iso, thread_id),
                    ) as upd:
                        if upd.rowcount == 1:
                            if target_status == "COMPLETED":
                                report.running_to_completed += 1
                            else:
                                report.running_to_rejected += 1
                elif info.has_interrupt:
                    if pa_status != "PENDING_APPROVAL":
                        _logger.warning(
                            "workflow_reconciliation_missing_pending_approval",
                            thread_id=thread_id,
                            approval_id=candidate_approval_id,
                        )
                        report.checkpoint_inspection_failures += 1
                        report.unreconciled_runs.append(thread_id)
                        continue
                    async with conn.execute(
                        """
                        UPDATE workflow_runs
                        SET status = 'AWAITING_APPROVAL',
                            active_agent = 'hitl_gate',
                            approval_id = COALESCE(approval_id, ?),
                            summary_json = COALESCE(summary_json, ?),
                            updated_at = ?
                        WHERE thread_id = ? AND status = 'RUNNING';
                        """,
                        (verified_approval_id, summary_json, now_iso, thread_id),
                    ) as upd:
                        if upd.rowcount == 1:
                            report.running_to_awaiting += 1
                elif info.is_completed:
                    async with conn.execute(
                        """
                        UPDATE workflow_runs
                        SET status = 'COMPLETED',
                            active_agent = 'completed',
                            approval_id = COALESCE(approval_id, ?),
                            summary_json = COALESCE(summary_json, ?),
                            updated_at = ?
                        WHERE thread_id = ? AND status = 'RUNNING';
                        """,
                        (verified_approval_id, summary_json, now_iso, thread_id),
                    ) as upd:
                        if upd.rowcount == 1:
                            report.running_to_completed += 1
                else:
                    async with conn.execute(
                        """
                        UPDATE workflow_runs
                        SET status = 'FAILED',
                            active_agent = 'error',
                            approval_id = COALESCE(approval_id, ?),
                            summary_json = COALESCE(summary_json, ?),
                            updated_at = ?
                        WHERE thread_id = ? AND status = 'RUNNING';
                        """,
                        (verified_approval_id, summary_json, now_iso, thread_id),
                    ) as upd:
                        if upd.rowcount == 1:
                            report.running_to_failed += 1

            elif run_status == "AWAITING_APPROVAL" and db_approval_id is not None:
                async with conn.execute(
                    "SELECT status FROM pending_approvals WHERE approval_id = ?;",
                    (db_approval_id,),
                ) as pa_cur:
                    pa_row = await pa_cur.fetchone()
                if pa_row is not None and str(pa_row["status"]) in ("APPROVED", "REJECTED"):
                    target_status = (
                        "COMPLETED" if str(pa_row["status"]) == "APPROVED" else "REJECTED"
                    )
                    async with conn.execute(
                        """
                        UPDATE workflow_runs
                        SET status = ?,
                            active_agent = 'hitl_gate',
                            updated_at = ?
                        WHERE thread_id = ? AND status = 'AWAITING_APPROVAL';
                        """,
                        (target_status, now_iso, thread_id),
                    ) as upd:
                        if upd.rowcount == 1:
                            if target_status == "COMPLETED":
                                report.awaiting_to_completed += 1
                            else:
                                report.awaiting_to_rejected += 1

            elif run_status in ("COMPLETED", "REJECTED"):
                info = await _load_checkpoint_info(graph, thread_id)
                if info is None:
                    report.checkpoint_inspection_failures += 1
                    report.unreconciled_runs.append(thread_id)
                    continue
                if info.has_interrupt:
                    report.checkpoint_divergences += 1
                    _logger.warning(
                        "checkpoint_state_diverged",
                        thread_id=thread_id,
                        approval_id=db_approval_id,
                        workflow_status=run_status,
                    )

        await conn.commit()

        # Read-only orphan scan: never auto-approve, auto-reject, or delete drafts.
        async with conn.execute(
            """
            SELECT pa.approval_id, pa.sku_id, pa.po_reference
            FROM pending_approvals AS pa
            WHERE pa.status = 'PENDING_APPROVAL'
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_runs AS wr WHERE wr.approval_id = pa.approval_id
              )
            ORDER BY pa.created_at ASC;
            """
        ) as orphan_cur:
            orphans = await orphan_cur.fetchall()

        for orphan in orphans:
            report.orphaned_pending_approvals += 1
            _logger.warning(
                "orphaned_pending_approval_detected",
                approval_id=str(orphan["approval_id"]),
                sku_id=str(orphan["sku_id"]),
                po_reference=str(orphan["po_reference"]),
            )

    _logger.info(
        "startup_reconciliation_completed",
        single_worker_only=True,
        **report.model_dump(),
    )
    return report
