"""HITL Gate node: pauses LangGraph execution via interrupt() when PO exceeds $5,000."""

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from langgraph.types import interrupt

from agents.mcp_client import EventEmitter, StepToolMetrics
from agents.state import AgentNodeFn, OrchestratorState
from agents.telemetry import record_agent_telemetry
from shared.db import open_sqlite_connection
from shared.schemas.orchestrator import (
    AgentStreamEvent,
    ApprovalDecisionRequest,
    ComplianceAssessment,
    HITLInterruptPayload,
    MitigationActionPlan,
)


async def _apply_hitl_decision(
    db_path: Path,
    *,
    approval_id: str,
    decision: ApprovalDecisionRequest,
) -> str | None:
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    created_po_id: str | None = None

    async with open_sqlite_connection(db_path) as conn:
        await conn.execute(
            """
            UPDATE pending_approvals
            SET status = ?, reviewed_at = ?, reviewer_id = ?
            WHERE approval_id = ?;
            """,
            (decision.decision, now_iso, decision.reviewer_id, approval_id),
        )

        if decision.decision == "APPROVED":
            async with conn.execute(
                """
                SELECT pa.po_reference, pa.sku_id, pa.supplier_id, pa.quantity,
                       pa.unit_price_usd, pa.estimated_total_usd, pa.shipping_mode,
                       s.lead_time_days
                FROM pending_approvals AS pa
                JOIN suppliers AS s ON pa.supplier_id = s.supplier_id
                WHERE pa.approval_id = ?;
                """,
                (approval_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is not None:
                created_po_id = str(row["po_reference"]).replace("DRAFT-", "")
                expected_iso = (now + timedelta(days=int(row["lead_time_days"]))).isoformat()
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO purchase_orders (
                        po_id, sku_id, supplier_id, quantity, unit_price_usd,
                        total_cost_usd, shipping_mode, status, ordered_at,
                        expected_delivery_at, actual_delivery_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, NULL);
                    """,
                    (
                        created_po_id,
                        row["sku_id"],
                        row["supplier_id"],
                        int(row["quantity"]),
                        float(row["unit_price_usd"]),
                        float(row["estimated_total_usd"]),
                        row["shipping_mode"],
                        now_iso,
                        expected_iso,
                    ),
                )
        await conn.commit()
    return created_po_id


def make_hitl_gate_node(
    *,
    db_path: Path,
    emitter: EventEmitter | None = None,
) -> AgentNodeFn:
    """Create the LangGraph Human-in-the-Loop interrupt gate node."""

    async def hitl_gate_node(state: OrchestratorState) -> dict[str, Any]:
        plan = MitigationActionPlan.model_validate(state["mitigation_plan"] or {})
        compliance = ComplianceAssessment.model_validate(state["compliance_assessment"] or {})
        approval_id = plan.approval_id or state.get("pending_approval_id") or "UNKNOWN"

        async with open_sqlite_connection(db_path) as conn:
            async with conn.execute(
                "SELECT sku_id, supplier_id, quantity FROM pending_approvals WHERE approval_id = ?;",
                (approval_id,),
            ) as cur:
                row = await cur.fetchone()

        interrupt_payload = HITLInterruptPayload(
            approval_id=approval_id,
            po_reference=plan.po_reference or f"DRAFT-{approval_id}",
            sku_id=str(row["sku_id"]) if row else "UNKNOWN",
            supplier_id=str(row["supplier_id"]) if row else compliance.selected_supplier_id,
            quantity=int(row["quantity"]) if row else 1,
            estimated_total_usd=plan.estimated_total_usd,
            shipping_mode=compliance.allowed_shipping_mode,
            threshold_usd=5000.0,
            reason=(
                f"Drafted PO {plan.po_reference} (${plan.estimated_total_usd:,.2f}) exceeds $5,000.00 HITL guardrail."
            ),
        )

        # Pause graph execution until human approval/rejection via Command(resume=...)
        resume_data = interrupt(interrupt_payload.model_dump())

        started = time.perf_counter()
        decision = ApprovalDecisionRequest.model_validate(resume_data)
        created_po_id = await _apply_hitl_decision(
            db_path, approval_id=approval_id, decision=decision
        )
        final_status = "COMPLETED" if decision.decision == "APPROVED" else "REJECTED"
        summary_msg = (
            f"Human reviewer '{decision.reviewer_id}' {decision.decision} {approval_id}"
            + (f" (created PO {created_po_id})." if created_po_id else ".")
        )

        await record_agent_telemetry(
            db_path,
            trace_id=state["trace_id"],
            thread_id=state["thread_id"],
            agent_name="hitl_gate",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            llm_result=None,
            tool_metrics=StepToolMetrics(),
            status="SUCCESS",
        )
        if emitter is not None:
            await emitter(
                AgentStreamEvent(
                    event_type="run_resumed",
                    thread_id=state["thread_id"],
                    trace_id=state["trace_id"],
                    agent_name="hitl_gate",
                    message=summary_msg,
                    data={
                        "approval_id": approval_id,
                        "decision": decision.decision,
                        "created_po_id": created_po_id,
                    },
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )
        return {
            "active_agent": "hitl_gate",
            "hitl_decision": decision.decision,
            "reviewer_id": decision.reviewer_id,
            "final_status": final_status,
            "thoughts": [f"[HITL Gate] {summary_msg}"],
        }

    return hitl_gate_node
