"""Async SQLite queries and deterministic reorder math for inventory_mcp."""

from pathlib import Path
from typing import Any

import aiosqlite

from shared.db import open_sqlite_connection
from shared.exceptions import RecordNotFoundError, ValidationDomainError
from shared.schemas.inventory import (
    PriorityTier,
    ReorderUrgencyInput,
    ReorderUrgencyResult,
    StockCheckInput,
    StockCheckResult,
    StockItemRecord,
    UrgencyLevel,
)


def parse_priority_tier(value: str) -> PriorityTier:
    """Validate SQLite priority_tier string against Literal domain values."""
    if value in ("CRITICAL", "HIGH", "STANDARD"):
        return value  # type: ignore[return-value]
    raise ValidationDomainError(f"Invalid priority_tier '{value}'")


def _row_to_stock_item(row: aiosqlite.Row) -> StockItemRecord:
    on_hand = int(row["quantity_on_hand"])
    reserved = int(row["reserved_qty"])
    available = max(0, on_hand - reserved)
    reorder_pt = int(row["reorder_point"])
    return StockItemRecord(
        sku_id=str(row["sku_id"]),
        part_name=str(row["part_name"]),
        category=str(row["category"]),
        warehouse_id=str(row["warehouse_id"]),
        priority_tier=parse_priority_tier(str(row["priority_tier"])),
        quantity_on_hand=on_hand,
        reserved_qty=reserved,
        available_qty=available,
        reorder_point=reorder_pt,
        safety_stock=int(row["safety_stock"]),
        avg_daily_demand=float(row["avg_daily_demand"]),
        unit_cost_usd=float(row["unit_cost_usd"]),
        primary_supplier_id=str(row["primary_supplier_id"]),
        lead_time_days=int(row["lead_time_days"]),
        below_reorder_point=available <= reorder_pt,
        updated_at=str(row["updated_at"]),
    )


async def query_stock_levels(db_path: Path, params: StockCheckInput) -> StockCheckResult:
    """Fetch filtered inventory rows joined with supplier lead times."""
    sql = (
        "SELECT i.sku_id, i.part_name, i.category, i.warehouse_id, i.priority_tier, "
        "i.quantity_on_hand, i.reserved_qty, i.reorder_point, i.safety_stock, "
        "i.avg_daily_demand, i.unit_cost_usd, i.primary_supplier_id, "
        "s.lead_time_days, i.updated_at "
        "FROM inventory AS i "
        "JOIN suppliers AS s ON i.primary_supplier_id = s.supplier_id "
        "WHERE (? IS NULL OR i.sku_id = ?) "
        "AND (? IS NULL OR i.warehouse_id = ?) "
        "AND (? = 0 OR (i.quantity_on_hand - i.reserved_qty) <= i.reorder_point) "
        "ORDER BY CASE i.priority_tier WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 ELSE 2 END, "
        "(i.quantity_on_hand - i.reserved_qty) ASC LIMIT ?;"
    )
    bind_values: tuple[Any, ...] = (
        params.sku_id,
        params.sku_id,
        params.warehouse_id,
        params.warehouse_id,
        1 if params.low_stock_only else 0,
        params.limit,
    )

    async with open_sqlite_connection(db_path) as conn:
        async with conn.execute(sql, bind_values) as cur:
            rows = await cur.fetchall()

    if params.sku_id is not None and not rows:
        raise RecordNotFoundError(
            f"SKU '{params.sku_id}' was not found in inventory.",
            details={"sku_id": params.sku_id},
        )

    items = [_row_to_stock_item(row) for row in rows]
    low_count = sum(1 for item in items if item.below_reorder_point)
    return StockCheckResult(items=items, total_count=len(items), low_stock_count=low_count)


def _score_urgency(
    *,
    priority: PriorityTier,
    available: int,
    reorder_pt: int,
    safety: int,
    days_of_supply: float,
    lead_time: int,
) -> tuple[float, UrgencyLevel]:
    score = {"CRITICAL": 25.0, "HIGH": 15.0, "STANDARD": 0.0}[priority]
    if available <= safety:
        score += 45.0
    elif available <= reorder_pt:
        score += 25.0
    if days_of_supply < float(lead_time):
        gap_ratio = min(1.0, (float(lead_time) - days_of_supply) / float(lead_time))
        score += round(30.0 * gap_ratio, 1)

    bounded = min(100.0, round(score, 1))
    if bounded >= 75.0:
        return bounded, "CRITICAL"
    if bounded >= 50.0:
        return bounded, "HIGH"
    if bounded >= 25.0:
        return bounded, "MEDIUM"
    return bounded, "LOW"


async def compute_reorder_urgency(
    db_path: Path, params: ReorderUrgencyInput
) -> ReorderUrgencyResult:
    """Compute deterministic days-of-supply, urgency score, and MOQ-aware order quantity."""
    sql = (
        "SELECT i.sku_id, i.part_name, i.priority_tier, i.quantity_on_hand, "
        "i.reserved_qty, i.reorder_point, i.safety_stock, i.avg_daily_demand, "
        "s.lead_time_days, s.min_order_qty "
        "FROM inventory AS i "
        "JOIN suppliers AS s ON i.primary_supplier_id = s.supplier_id "
        "WHERE i.sku_id = ?;"
    )
    async with open_sqlite_connection(db_path) as conn:
        async with conn.execute(sql, (params.sku_id,)) as cur:
            row = await cur.fetchone()

    if row is None:
        raise RecordNotFoundError(
            f"SKU '{params.sku_id}' was not found in inventory.",
            details={"sku_id": params.sku_id},
        )

    available = max(0, int(row["quantity_on_hand"]) - int(row["reserved_qty"]))
    reorder_pt = int(row["reorder_point"])
    safety = int(row["safety_stock"])
    lead_time = int(row["lead_time_days"])
    moq = int(row["min_order_qty"])
    priority = parse_priority_tier(str(row["priority_tier"]))
    daily_demand = (
        params.forecast_daily_demand
        if params.forecast_daily_demand is not None
        else float(row["avg_daily_demand"])
    )

    days_of_supply = round(available / daily_demand, 2) if daily_demand > 0 else 999.0
    score, urgency = _score_urgency(
        priority=priority,
        available=available,
        reorder_pt=reorder_pt,
        safety=safety,
        days_of_supply=days_of_supply,
        lead_time=lead_time,
    )
    target_stock = reorder_pt + safety + round(daily_demand * lead_time)
    raw_order = max(0, target_stock - available)
    recommended_qty = max(raw_order, moq) if raw_order > 0 else 0

    rationale = (
        f"{priority} SKU with {available} available units ({days_of_supply} days supply vs "
        f"{lead_time}d supplier lead time); safety stock={safety}, reorder point={reorder_pt}."
    )
    return ReorderUrgencyResult(
        sku_id=str(row["sku_id"]),
        part_name=str(row["part_name"]),
        priority_tier=priority,
        available_qty=available,
        reorder_point=reorder_pt,
        safety_stock=safety,
        daily_demand_used=daily_demand,
        days_of_supply=days_of_supply,
        lead_time_days=lead_time,
        recommended_order_qty=recommended_qty,
        urgency_level=urgency,
        urgency_score=score,
        rationale=rationale,
    )
