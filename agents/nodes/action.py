"""Action Agent node: drafts pending PO via inventory_mcp and prepares escalation email."""

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.llm.base import LLMResult
from agents.llm.router import LLMRouter
from agents.mcp_client import EventEmitter, MCPToolBridge, StepToolMetrics
from agents.state import AgentNodeFn, OrchestratorState
from agents.telemetry import record_agent_telemetry
from shared.db import open_sqlite_connection
from shared.schemas.orchestrator import (
    AgentStreamEvent,
    AuditFindings,
    ComplianceAssessment,
    MitigationActionPlan,
)


async def _ensure_moq_quantity(db_path: Path, supplier_id: str, qty: int) -> int:
    async with open_sqlite_connection(db_path) as conn:
        async with conn.execute(
            "SELECT min_order_qty FROM suppliers WHERE supplier_id = ?;", (supplier_id,)
        ) as cur:
            row = await cur.fetchone()
            moq = int(row["min_order_qty"]) if row is not None else 1
    return max(qty, moq)


def make_action_node(
    *,
    mcp_bridge: MCPToolBridge,
    llm_router: LLMRouter,
    db_path: Path,
    emitter: EventEmitter | None = None,
) -> AgentNodeFn:
    """Create the LangGraph Action Agent node."""

    async def action_node(state: OrchestratorState) -> dict[str, Any]:
        started = time.perf_counter()
        thread_id = state["thread_id"]
        trace_id = state["trace_id"]
        metrics = StepToolMetrics()
        llm_res: LLMResult | None = None

        if emitter is not None:
            await emitter(
                AgentStreamEvent(
                    event_type="agent_thought",
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name="action",
                    message="Drafting mitigation plan, pending purchase order, and supplier escalation.",
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )

        try:
            findings = AuditFindings.model_validate(state["audit_findings"] or {})
            compliance = ComplianceAssessment.model_validate(state["compliance_assessment"] or {})

            approval_id: str | None = None
            po_reference: str | None = None
            est_total = 0.0
            action_type: str = "NO_ACTION"

            if findings.primary_target_sku is not None and findings.recommended_order_qty > 0:
                order_qty = await _ensure_moq_quantity(
                    db_path, compliance.selected_supplier_id, findings.recommended_order_qty
                )
                draft_res = await mcp_bridge.call_tool(
                    "inventory",
                    "draft_purchase_order",
                    {
                        "sku_id": findings.primary_target_sku,
                        "supplier_id": compliance.selected_supplier_id,
                        "quantity": order_qty,
                        "urgency_level": "CRITICAL",
                        "shipping_mode": compliance.allowed_shipping_mode,
                        "justification": (
                            f"Mitigation for {findings.primary_target_sku}: {findings.auditor_summary[:220]}"
                        ),
                        "requested_by": "action_agent",
                    },
                    metrics=metrics,
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name="action",
                    emitter=emitter,
                )
                approval_id = str(draft_res["approval_id"])
                po_reference = str(draft_res["po_reference"])
                est_total = float(draft_res["estimated_total_usd"])
                action_type = "DRAFT_PO"

            delayed_flags = [f for f in findings.flagged_skus if f.days_delayed > 0]
            email_subject: str | None = None
            email_body: str | None = None
            if delayed_flags:
                top_delay = delayed_flags[0]
                email_subject = f"[SLA Escalation] Overdue Delivery {top_delay.po_id} ({top_delay.days_delayed}d delayed)"
                fallback_email = (
                    f"Dear Supplier {top_delay.supplier_id},\n\n"
                    f"Purchase Order {top_delay.po_id} for {top_delay.sku_id} ({top_delay.part_name}) "
                    f"is {top_delay.days_delayed} days past expected delivery. Per SOP-SLA-002, "
                    "please confirm expedited recovery ETA within 12 hours.\n"
                )
                llm_res = await llm_router.generate(
                    "Draft a concise, formal supplier SLA escalation email referencing the delayed PO.",
                    fallback_email,
                    deterministic_summary=fallback_email,
                    agent_name="action",
                )
                email_body = llm_res.content
                if action_type == "NO_ACTION":
                    action_type = "SUPPLIER_ESCALATION"
            else:
                fallback_summary = f"Created draft PO {po_reference} (${est_total:,.2f})."
                llm_res = await llm_router.generate(
                    "Summarize the supply chain mitigation plan in 2 concise sentences.",
                    fallback_summary,
                    deterministic_summary=fallback_summary,
                    agent_name="action",
                )

            requires_hitl = est_total > 5000.0
            mitigation_steps = [
                f"Audited {len(findings.flagged_skus)} at-risk SKUs/shipments.",
                f"Applied SOP policies: {', '.join(compliance.policy_citations) or 'baseline'}.",
            ]
            if po_reference:
                mitigation_steps.append(
                    f"Queued {po_reference} (${est_total:,.2f}, {compliance.allowed_shipping_mode}) in pending_approvals."
                )
            if email_subject:
                mitigation_steps.append(f"Prepared escalation notice: {email_subject}")

            plan = MitigationActionPlan(
                action_type=action_type,  # type: ignore[arg-type]
                approval_id=approval_id,
                po_reference=po_reference,
                estimated_total_usd=est_total,
                escalation_email_subject=email_subject,
                escalation_email_body=email_body,
                mitigation_steps=mitigation_steps,
                action_summary=(
                    f"Drafted {po_reference} (${est_total:,.2f})"
                    if po_reference
                    else "Prepared supplier SLA escalation."
                ),
            )
        except Exception as exc:
            await record_agent_telemetry(
                db_path,
                trace_id=trace_id,
                thread_id=thread_id,
                agent_name="action",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                llm_result=llm_res,
                tool_metrics=metrics,
                status="FAILED",
                error_message=str(exc),
            )
            raise

        await record_agent_telemetry(
            db_path,
            trace_id=trace_id,
            thread_id=thread_id,
            agent_name="action",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            llm_result=llm_res,
            tool_metrics=metrics,
            status="SUCCESS",
        )
        if emitter is not None:
            await emitter(
                AgentStreamEvent(
                    event_type="agent_thought",
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name="action",
                    message=plan.action_summary,
                    data={
                        "approval_id": approval_id,
                        "estimated_total_usd": est_total,
                        "requires_hitl": requires_hitl,
                    },
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )

        return {
            "active_agent": "hitl_gate" if requires_hitl else "completed",
            "mitigation_plan": plan.model_dump(),
            "pending_approval_id": approval_id,
            "estimated_total_usd": est_total,
            "requires_hitl": requires_hitl,
            "final_status": "AWAITING_APPROVAL" if requires_hitl else "COMPLETED",
            "thoughts": [f"[Action] {plan.action_summary}"],
        }

    return action_node
