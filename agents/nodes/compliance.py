"""Compliance Agent node: verifies SOP thresholds and supplier eligibility via policy_mcp."""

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
from shared.schemas.orchestrator import AgentStreamEvent, AuditFindings, ComplianceAssessment
from shared.schemas.orders import ShippingMode


async def _select_compliant_supplier(
    db_path: Path, primary_supplier_id: str, has_severe_delay: bool
) -> tuple[str, int, float, list[str]]:
    notes: list[str] = []
    async with open_sqlite_connection(db_path) as conn:
        async with conn.execute(
            "SELECT supplier_id, min_order_qty, status FROM suppliers WHERE supplier_id = ?;",
            (primary_supplier_id,),
        ) as cur:
            primary_row = await cur.fetchone()

        needs_failover = (
            primary_row is None
            or str(primary_row["status"]) in ("BLOCKED", "PROBATION")
            or has_severe_delay
        )
        if needs_failover:
            async with conn.execute(
                """
                SELECT supplier_id, min_order_qty
                FROM suppliers
                WHERE status = 'ACTIVE' AND tier IN ('BACKUP', 'SPOT')
                ORDER BY lead_time_days ASC, on_time_rate DESC
                LIMIT 1;
                """
            ) as backup_cur:
                backup_row = await backup_cur.fetchone()
            if backup_row is not None:
                notes.append(
                    f"SOP-SLA-002 backup failover from {primary_supplier_id} to {backup_row['supplier_id']}."
                )
                return (
                    str(backup_row["supplier_id"]),
                    int(backup_row["min_order_qty"]),
                    0.0,
                    notes,
                )

        if primary_row is not None:
            return (
                str(primary_row["supplier_id"]),
                int(primary_row["min_order_qty"]),
                0.0,
                notes,
            )
    return primary_supplier_id, 1, 0.0, notes


async def _lookup_unit_cost(db_path: Path, sku_id: str | None) -> float:
    if sku_id is None:
        return 0.0
    async with open_sqlite_connection(db_path) as conn:
        async with conn.execute(
            "SELECT unit_cost_usd FROM inventory WHERE sku_id = ?;", (sku_id,)
        ) as cur:
            row = await cur.fetchone()
            return float(row["unit_cost_usd"]) if row is not None else 0.0


def _choose_shipping_mode(priority: str, days_of_supply: float) -> ShippingMode:
    if priority in ("CRITICAL", "HIGH") and days_of_supply < 3.0:
        return "EMERGENCY_AIR"
    if priority in ("CRITICAL", "HIGH") and days_of_supply <= 7.0:
        return "EXPEDITED_TRUCK"
    return "STANDARD_GROUND"


def make_compliance_node(
    *,
    mcp_bridge: MCPToolBridge,
    llm_router: LLMRouter,
    db_path: Path,
    emitter: EventEmitter | None = None,
) -> AgentNodeFn:
    """Create the LangGraph Compliance Agent node."""

    async def compliance_node(state: OrchestratorState) -> dict[str, Any]:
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
                    agent_name="compliance",
                    message="Querying policy_mcp for procurement thresholds and vendor SLA clauses.",
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )

        try:
            findings = AuditFindings.model_validate(state["audit_findings"] or {})
            proc_hits = await mcp_bridge.call_tool(
                "policy",
                "search_company_policies",
                {"query": "executive sign-off 15000 MOQ", "category": "PROCUREMENT", "top_k": 2},
                metrics=metrics,
                thread_id=thread_id,
                trace_id=trace_id,
                agent_name="compliance",
                emitter=emitter,
            )
            penalty_hits = await mcp_bridge.call_tool(
                "policy",
                "search_company_policies",
                {
                    "query": "late delivery penalty probation failover",
                    "category": "PENALTY",
                    "top_k": 2,
                },
                metrics=metrics,
                thread_id=thread_id,
                trace_id=trace_id,
                agent_name="compliance",
                emitter=emitter,
            )

            target_flag = next(
                (f for f in findings.flagged_skus if f.sku_id == findings.primary_target_sku),
                findings.flagged_skus[0] if findings.flagged_skus else None,
            )
            days_supply = target_flag.days_of_supply if target_flag else 10.0
            priority = target_flag.priority_tier if target_flag else "STANDARD"
            primary_sup = target_flag.supplier_id if target_flag else "SUP-001"
            severe_delay = bool(target_flag and target_flag.days_delayed >= 4)

            air_hits: dict[str, Any] = {"hits": []}
            if days_supply < 3.0:
                air_hits = await mcp_bridge.call_tool(
                    "policy",
                    "search_company_policies",
                    {
                        "query": "emergency air freight days of supply",
                        "category": "AIR_FREIGHT",
                        "top_k": 2,
                    },
                    metrics=metrics,
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name="compliance",
                    emitter=emitter,
                )

            selected_sup, _moq, _, failover_notes = await _select_compliant_supplier(
                db_path, primary_sup, severe_delay
            )
            shipping_mode = _choose_shipping_mode(priority, days_supply)
            unit_cost = await _lookup_unit_cost(db_path, findings.primary_target_sku)
            est_cost = round(findings.recommended_order_qty * unit_cost, 2)
            requires_hitl = est_cost > 5000.0
            requires_exec = est_cost >= 15000.0 or (
                shipping_mode == "EMERGENCY_AIR" and est_cost > 5000.0
            )

            citations = sorted(
                {
                    f"{h['doc_id']}: {h['section_title']}"
                    for group in (proc_hits, penalty_hits, air_hits)
                    for h in group.get("hits", [])
                }
            )
            budget_notes = [*failover_notes]
            if requires_hitl:
                budget_notes.append(f"HITL gate triggered: projected PO ${est_cost:,.2f} > $5,000.")
            if requires_exec:
                budget_notes.append("Executive sign-off required under SOP-PROC-001 / SOP-LOG-003.")

            fallback_summary = (
                f"Verified {len(citations)} SOP clauses; mode={shipping_mode}, "
                f"supplier={selected_sup}, projected=${est_cost:,.2f}, hitl={requires_hitl}."
            )
            llm_res = await llm_router.generate(
                "You are a Supply Chain Compliance Officer. Summarize SOP constraints in 2 sentences.",
                f"Citations: {citations}\nNotes: {budget_notes}\nSummary: {fallback_summary}",
                deterministic_summary=fallback_summary,
                agent_name="compliance",
            )
            assessment = ComplianceAssessment(
                policy_citations=citations,
                allowed_shipping_mode=shipping_mode,
                selected_supplier_id=selected_sup,
                requires_hitl_approval=requires_hitl,
                requires_executive_signoff=requires_exec,
                budget_notes=budget_notes,
                compliance_summary=llm_res.content,
            )
        except Exception as exc:
            await record_agent_telemetry(
                db_path,
                trace_id=trace_id,
                thread_id=thread_id,
                agent_name="compliance",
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
            agent_name="compliance",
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
                    agent_name="compliance",
                    message=assessment.compliance_summary,
                    data={"citations": citations, "requires_hitl": requires_hitl},
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )
        return {
            "active_agent": "action",
            "compliance_assessment": assessment.model_dump(),
            "thoughts": [f"[Compliance] {assessment.compliance_summary}"],
        }

    return compliance_node
