"""Read-only REST endpoints exposing inventory, delays, approvals, telemetry, and SOPs."""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from api.dependencies import AppRuntime, get_runtime
from mcp_servers.inventory_service import query_stock_levels
from mcp_servers.orders_service import query_delayed_shipments
from mcp_servers.policy_service import resolve_safe_sop_files
from shared.db import open_sqlite_connection
from shared.schemas.inventory import StockCheckInput, StockCheckResult
from shared.schemas.orders import DelayedShipmentsInput, DelayedShipmentsResult

router = APIRouter(prefix="/api/v1", tags=["dashboard"])


@router.get("/inventory", response_model=StockCheckResult)
async def list_inventory(
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
    sku_id: Annotated[str | None, Query()] = None,
    warehouse_id: Annotated[str | None, Query()] = None,
    low_stock_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> StockCheckResult:
    """List warehouse inventory levels and reorder breaches."""
    params = StockCheckInput(
        sku_id=sku_id,
        warehouse_id=warehouse_id,
        low_stock_only=low_stock_only,
        limit=limit,
    )
    return await query_stock_levels(runtime.settings.database_path, params)


@router.get("/shipments/delayed", response_model=DelayedShipmentsResult)
async def list_delayed_shipments(
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
    min_delay_days: Annotated[int, Query(ge=1, le=365)] = 1,
    supplier_id: Annotated[str | None, Query()] = None,
    priority_only: Annotated[bool, Query()] = False,
) -> DelayedShipmentsResult:
    """List overdue supplier purchase orders with SLA penalty exposure."""
    params = DelayedShipmentsInput(
        min_delay_days=min_delay_days,
        supplier_id=supplier_id,
        priority_only=priority_only,
    )
    return await query_delayed_shipments(runtime.settings.database_path, params)


@router.get("/approvals")
async def list_pending_approvals(
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
    status: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """List human-in-the-loop purchase order approvals."""
    async with open_sqlite_connection(runtime.settings.database_path) as conn:
        sql = (
            "SELECT pa.*, i.part_name, s.name AS supplier_name, wr.thread_id "
            "FROM pending_approvals AS pa "
            "JOIN inventory AS i ON pa.sku_id = i.sku_id "
            "JOIN suppliers AS s ON pa.supplier_id = s.supplier_id "
            "LEFT JOIN workflow_runs AS wr ON wr.approval_id = pa.approval_id "
            "WHERE (? IS NULL OR pa.status = ?) "
            "ORDER BY pa.created_at DESC;"
        )
        async with conn.execute(sql, (status, status)) as cur:
            rows = await cur.fetchall()

    items = []
    for r in rows:
        item = dict(r)
        item["requires_executive_signoff"] = bool(item["requires_executive_signoff"])
        item["policy_notes"] = json.loads(str(item.pop("policy_notes_json", "[]")))
        items.append(item)
    return {"approvals": items, "total_count": len(items)}


@router.get("/telemetry")
async def list_agent_telemetry(
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
    thread_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    """Return persisted per-agent latency, throughput, and tool success metrics."""
    async with open_sqlite_connection(runtime.settings.database_path) as conn:
        sql = (
            "SELECT * FROM agent_telemetry "
            "WHERE (? IS NULL OR thread_id = ?) "
            "ORDER BY created_at DESC LIMIT ?;"
        )
        async with conn.execute(sql, (thread_id, thread_id, limit)) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

    avg_latency = round(sum(float(r["latency_ms"]) for r in rows) / len(rows), 2) if rows else 0.0
    avg_tps = round(sum(float(r["tokens_per_sec"]) for r in rows) / len(rows), 2) if rows else 0.0
    avg_tool_rate = (
        round(sum(float(r["tool_call_success_rate"]) for r in rows) / len(rows), 4) if rows else 1.0
    )
    return {
        "records": rows,
        "summary": {
            "total_steps": len(rows),
            "avg_latency_ms": avg_latency,
            "avg_tokens_per_sec": avg_tps,
            "avg_tool_call_success_rate": avg_tool_rate,
        },
    }


@router.get("/sops")
async def list_sop_documents(
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """List local SOP Markdown documents available to policy_mcp."""
    files = resolve_safe_sop_files(
        runtime.settings.sop_base_dir,
        runtime.settings.sop_max_file_bytes,
    )
    docs = [
        {
            "file_name": f.name,
            "size_bytes": f.stat().st_size,
            "content": f.read_text(encoding="utf-8"),
        }
        for f in files
    ]
    return {"documents": docs, "total_count": len(docs)}
