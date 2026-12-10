"""Auditor Agent node: scans inventory and delayed shipments via MCP tools."""

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from agents.llm.base import LLMResult
from agents.llm.router import LLMRouter
from agents.mcp_client import EventEmitter, MCPToolBridge, StepToolMetrics
from agents.state import AgentNodeFn, OrchestratorState
from agents.telemetry import record_agent_telemetry
from shared.schemas.orchestrator import AgentStreamEvent, AuditFindings, SLABreachFlag


def _collect_breach_flags(
    stock_items: list[dict[str, Any]],
    delayed_shipments: list[dict[str, Any]],
    urgency_map: dict[str, dict[str, Any]],
) -> list[SLABreachFlag]:
    delayed_by_sku = {str(s["sku_id"]): s for s in delayed_shipments}
    flags: list[SLABreachFlag] = []
    seen_skus: set[str] = set()

    for item in stock_items:
        sku_id = str(item["sku_id"])
        delay_info = delayed_by_sku.get(sku_id)
        if not item.get("below_reorder_point") and delay_info is None:
            continue
        seen_skus.add(sku_id)
        urg = urgency_map.get(sku_id, {})
        days_delayed = int(delay_info["days_delayed"]) if delay_info else 0
        priority = item["priority_tier"]
        severity: Literal["CRITICAL", "HIGH", "MEDIUM"] = (
            "CRITICAL"
            if priority == "CRITICAL" or days_delayed >= 4
            else ("HIGH" if priority == "HIGH" else "MEDIUM")
        )
        reason = f"Available={item['available_qty']} <= reorder={item['reorder_point']}" + (
            f"; PO {delay_info['po_id']} delayed {days_delayed}d" if delay_info else ""
        )
        flags.append(
            SLABreachFlag(
                sku_id=sku_id,
                part_name=str(item["part_name"]),
                priority_tier=priority,
                po_id=str(delay_info["po_id"]) if delay_info else None,
                supplier_id=str(item["primary_supplier_id"]),
                days_delayed=days_delayed,
                available_qty=int(item["available_qty"]),
                reorder_point=int(item["reorder_point"]),
                days_of_supply=float(urg.get("days_of_supply", 0.0)),
                severity=severity,
                reason=reason,
            )
        )

    for delay in delayed_shipments:
        sku_id = str(delay["sku_id"])
        if sku_id in seen_skus:
            continue
        flags.append(
            SLABreachFlag(
                sku_id=sku_id,
                part_name=str(delay["part_name"]),
                priority_tier=delay["priority_tier"],
                po_id=str(delay["po_id"]),
                supplier_id=str(delay["supplier_id"]),
                days_delayed=int(delay["days_delayed"]),
                available_qty=0,
                reorder_point=0,
                days_of_supply=0.0,
                severity="CRITICAL" if int(delay["days_delayed"]) >= 5 else "HIGH",
                reason=f"PO {delay['po_id']} delayed {delay['days_delayed']}d (SLA breach)",
            )
        )
    return flags


def make_auditor_node(
    *,
    mcp_bridge: MCPToolBridge,
    llm_router: LLMRouter,
    db_path: Path,
    emitter: EventEmitter | None = None,
) -> AgentNodeFn:
    """Create the LangGraph Auditor Agent node."""

    async def auditor_node(state: OrchestratorState) -> dict[str, Any]:
        started = time.perf_counter()
        thread_id = state["thread_id"]
        trace_id = state["trace_id"]
        target_sku = state.get("target_sku_id")
        metrics = StepToolMetrics()
        llm_res: LLMResult | None = None

        if emitter is not None:
            await emitter(
                AgentStreamEvent(
                    event_type="agent_thought",
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name="auditor",
                    message="Scanning SQLite inventory and delayed shipments via inventory_mcp.",
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )

        try:
            stock_args: dict[str, Any] = (
                {"sku_id": target_sku} if target_sku else {"low_stock_only": True, "limit": 20}
            )
            stock_data = await mcp_bridge.call_tool(
                "inventory",
                "check_stock_levels",
                stock_args,
                metrics=metrics,
                thread_id=thread_id,
                trace_id=trace_id,
                agent_name="auditor",
                emitter=emitter,
            )
            delayed_data = await mcp_bridge.call_tool(
                "inventory",
                "get_delayed_shipments",
                {"min_delay_days": 1, "priority_only": False},
                metrics=metrics,
                thread_id=thread_id,
                trace_id=trace_id,
                agent_name="auditor",
                emitter=emitter,
            )

            stock_items: list[dict[str, Any]] = list(stock_data.get("items", []))
            delayed_list: list[dict[str, Any]] = list(delayed_data.get("shipments", []))
            primary_sku = target_sku or (
                str(stock_items[0]["sku_id"])
                if stock_items
                else (str(delayed_list[0]["sku_id"]) if delayed_list else None)
            )

            urgency_map: dict[str, dict[str, Any]] = {}
            recommended_qty = 0
            if primary_sku is not None:
                urg = await mcp_bridge.call_tool(
                    "inventory",
                    "calculate_reorder_urgency",
                    {"sku_id": primary_sku},
                    metrics=metrics,
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name="auditor",
                    emitter=emitter,
                )
                urgency_map[primary_sku] = urg
                recommended_qty = int(urg.get("recommended_order_qty", 0))

            flags = _collect_breach_flags(stock_items, delayed_list, urgency_map)
            at_risk = float(delayed_data.get("total_at_risk_usd", 0.0))
            fallback_summary = (
                f"Flagged {len(flags)} SLA/stock risks; primary target={primary_sku}, "
                f"recommended_qty={recommended_qty}, at_risk=${at_risk:,.2f}."
            )
            llm_res = await llm_router.generate(
                "You are an enterprise Supply Chain Auditor. Summarize the top risks in 2 concise sentences.",
                f"Prompt: {state['trigger_prompt']}\nFindings: {fallback_summary}",
                deterministic_summary=fallback_summary,
                agent_name="auditor",
            )
            findings = AuditFindings(
                flagged_skus=flags,
                primary_target_sku=primary_sku,
                recommended_order_qty=recommended_qty,
                total_at_risk_usd=at_risk,
                auditor_summary=llm_res.content,
            )
        except Exception as exc:
            await record_agent_telemetry(
                db_path,
                trace_id=trace_id,
                thread_id=thread_id,
                agent_name="auditor",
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
            agent_name="auditor",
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
                    agent_name="auditor",
                    message=findings.auditor_summary,
                    data={"flagged_count": len(flags), "primary_target_sku": primary_sku},
                    timestamp=datetime.now(UTC).isoformat(),
                )
            )
        return {
            "active_agent": "compliance",
            "audit_findings": findings.model_dump(),
            "thoughts": [f"[Auditor] {findings.auditor_summary}"],
        }

    return auditor_node
