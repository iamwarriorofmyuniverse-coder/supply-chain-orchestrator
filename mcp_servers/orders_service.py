"""Async SQLite queries and SOP-checked pending PO drafting for inventory_mcp."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiosqlite

from mcp_servers.inventory_service import parse_priority_tier
from shared.db import open_sqlite_connection
from shared.exceptions import (
    DuplicatePendingOrderError,
    RecordNotFoundError,
    SupplierUnavailableError,
    ValidationDomainError,
)
from shared.schemas.inventory import PriorityTier
from shared.schemas.orders import (
    DelayedShipmentRecord,
    DelayedShipmentsInput,
    DelayedShipmentsResult,
    DraftPurchaseOrderInput,
    DraftPurchaseOrderResult,
    PurchaseOrderStatus,
    ShippingMode,
    SupplierTier,
)


def _parse_supplier_tier(value: str) -> SupplierTier:
    if value in ("PRIMARY", "BACKUP", "SPOT"):
        return value  # type: ignore[return-value]
    raise ValidationDomainError(f"Invalid supplier_tier '{value}'")


def _parse_shipping_mode(value: str) -> ShippingMode:
    if value in ("STANDARD_GROUND", "EXPEDITED_TRUCK", "EMERGENCY_AIR"):
        return value  # type: ignore[return-value]
    raise ValidationDomainError(f"Invalid shipping_mode '{value}'")


def _parse_po_status(value: str) -> PurchaseOrderStatus:
    if value in ("OPEN", "IN_TRANSIT", "DELAYED", "DELIVERED", "CANCELLED"):
        return value  # type: ignore[return-value]
    raise ValidationDomainError(f"Invalid purchase order status '{value}'")


def _build_delayed_record(
    row: aiosqlite.Row, *, now: datetime, min_delay_days: int
) -> DelayedShipmentRecord | None:
    expected_str = str(row["expected_delivery_at"])
    expected_dt = datetime.fromisoformat(expected_str)
    if expected_dt.tzinfo is None:
        expected_dt = expected_dt.replace(tzinfo=UTC)
    delay_seconds = (now - expected_dt).total_seconds()
    days_delayed = int(delay_seconds // 86400) if delay_seconds > 0 else 0
    if days_delayed < min_delay_days:
        return None

    total_cost = float(row["total_cost_usd"])
    penalty_pct = float(row["sla_penalty_pct"])
    return DelayedShipmentRecord(
        po_id=str(row["po_id"]),
        sku_id=str(row["sku_id"]),
        part_name=str(row["part_name"]),
        supplier_id=str(row["supplier_id"]),
        supplier_name=str(row["supplier_name"]),
        supplier_tier=_parse_supplier_tier(str(row["supplier_tier"])),
        quantity=int(row["quantity"]),
        total_cost_usd=total_cost,
        shipping_mode=_parse_shipping_mode(str(row["shipping_mode"])),
        status=_parse_po_status(str(row["status"])),
        expected_delivery_at=expected_str,
        days_delayed=days_delayed,
        priority_tier=parse_priority_tier(str(row["priority_tier"])),
        sla_penalty_pct=penalty_pct,
        estimated_penalty_usd=round(total_cost * (penalty_pct / 100.0), 2),
    )


async def query_delayed_shipments(
    db_path: Path, params: DelayedShipmentsInput
) -> DelayedShipmentsResult:
    """Return overdue open/in-transit/delayed purchase orders with SLA penalty exposure."""
    sql = (
        "SELECT po.po_id, po.sku_id, i.part_name, po.supplier_id, s.name AS supplier_name, "
        "s.tier AS supplier_tier, po.quantity, po.total_cost_usd, po.shipping_mode, "
        "po.status, po.expected_delivery_at, i.priority_tier, s.sla_penalty_pct "
        "FROM purchase_orders AS po "
        "JOIN inventory AS i ON po.sku_id = i.sku_id "
        "JOIN suppliers AS s ON po.supplier_id = s.supplier_id "
        "WHERE po.status IN ('DELAYED', 'OPEN', 'IN_TRANSIT') "
        "AND (? IS NULL OR po.supplier_id = ?) "
        "AND (? = 0 OR i.priority_tier IN ('CRITICAL', 'HIGH'));"
    )
    bind_values: tuple[Any, ...] = (
        params.supplier_id,
        params.supplier_id,
        1 if params.priority_only else 0,
    )

    async with open_sqlite_connection(db_path) as conn:
        if params.supplier_id is not None:
            async with conn.execute(
                "SELECT 1 FROM suppliers WHERE supplier_id = ?;", (params.supplier_id,)
            ) as check_cur:
                if await check_cur.fetchone() is None:
                    raise RecordNotFoundError(
                        f"Supplier '{params.supplier_id}' was not found.",
                        details={"supplier_id": params.supplier_id},
                    )
        async with conn.execute(sql, bind_values) as cur:
            rows = await cur.fetchall()

    now = datetime.now(UTC)
    shipments = [
        rec
        for row in rows
        if (rec := _build_delayed_record(row, now=now, min_delay_days=params.min_delay_days))
        is not None
    ]
    shipments.sort(key=lambda s: s.days_delayed, reverse=True)
    return DelayedShipmentsResult(
        shipments=shipments,
        total_delayed=len(shipments),
        total_at_risk_usd=round(sum(s.total_cost_usd for s in shipments), 2),
    )


def _evaluate_po_policies(
    *,
    priority: PriorityTier,
    sup_status: str,
    moq: int,
    unit_price: float,
    params: DraftPurchaseOrderInput,
) -> tuple[float, bool, list[str]]:
    if sup_status == "BLOCKED":
        raise SupplierUnavailableError(
            f"Supplier '{params.supplier_id}' is BLOCKED per SOP-SLA-002 and cannot receive orders."
        )
    if params.quantity < moq:
        raise ValidationDomainError(
            f"Quantity {params.quantity} is below supplier minimum order quantity ({moq}) per SOP-PROC-001."
        )
    if params.shipping_mode == "EMERGENCY_AIR" and priority == "STANDARD":
        raise ValidationDomainError(
            "EMERGENCY_AIR shipping is restricted to CRITICAL or HIGH priority parts per SOP-LOG-003."
        )

    est_total = round(params.quantity * unit_price, 2)
    notes: list[str] = []
    requires_exec = est_total >= 15_000.0
    if requires_exec:
        notes.append("SOP-PROC-001: Estimated total >= $15,000 requires executive sign-off.")
    if params.shipping_mode == "EMERGENCY_AIR" and est_total > 5_000.0:
        requires_exec = True
        notes.append("SOP-LOG-003: Emergency air freight > $5,000 requires executive sign-off.")
    if sup_status == "PROBATION":
        notes.append("SOP-PROC-001: Supplier is on PROBATION; Procurement Manager review required.")
    if not notes:
        notes.append("Compliant with standard Tier 1/Tier 2 procurement thresholds.")
    return est_total, requires_exec, notes


async def _fetch_po_entities(
    conn: aiosqlite.Connection, sku_id: str, supplier_id: str
) -> tuple[aiosqlite.Row, aiosqlite.Row]:
    async with conn.execute(
        "SELECT sku_id, priority_tier, unit_cost_usd FROM inventory WHERE sku_id = ?;",
        (sku_id,),
    ) as sku_cur:
        sku_row = await sku_cur.fetchone()
    if sku_row is None:
        raise RecordNotFoundError(f"SKU '{sku_id}' was not found.", details={"sku_id": sku_id})

    async with conn.execute(
        "SELECT supplier_id, name, min_order_qty, status FROM suppliers WHERE supplier_id = ?;",
        (supplier_id,),
    ) as sup_cur:
        sup_row = await sup_cur.fetchone()
    if sup_row is None:
        raise RecordNotFoundError(
            f"Supplier '{supplier_id}' was not found.",
            details={"supplier_id": supplier_id},
        )
    return sku_row, sup_row


async def _find_active_pending_draft(
    conn: aiosqlite.Connection, sku_id: str
) -> aiosqlite.Row | None:
    async with conn.execute(
        """
        SELECT approval_id, po_reference, supplier_id
        FROM pending_approvals
        WHERE sku_id = ? AND status = 'PENDING_APPROVAL'
        LIMIT 1;
        """,
        (sku_id,),
    ) as cur:
        return await cur.fetchone()


def _build_duplicate_pending_error(
    sku_id: str, existing: aiosqlite.Row
) -> DuplicatePendingOrderError:
    approval_id = str(existing["approval_id"])
    po_ref = str(existing["po_reference"])
    supplier_id = str(existing["supplier_id"])
    return DuplicatePendingOrderError(
        f"Pending purchase order draft '{po_ref}' ({approval_id}) already exists for SKU '{sku_id}'. "
        "Approve or reject the existing draft before creating another.",
        details={
            "sku_id": sku_id,
            "existing_approval_id": approval_id,
            "existing_po_reference": po_ref,
            "existing_supplier_id": supplier_id,
        },
    )


async def create_pending_po_draft(
    db_path: Path, params: DraftPurchaseOrderInput
) -> DraftPurchaseOrderResult:
    """Validate SOP constraints and persist a single active draft PO per SKU in pending_approvals."""
    async with open_sqlite_connection(db_path) as conn:
        sku_row, sup_row = await _fetch_po_entities(conn, params.sku_id, params.supplier_id)
        unit_price = float(sku_row["unit_cost_usd"])
        est_total, requires_exec, policy_notes = _evaluate_po_policies(
            priority=parse_priority_tier(str(sku_row["priority_tier"])),
            sup_status=str(sup_row["status"]),
            moq=int(sup_row["min_order_qty"]),
            unit_price=unit_price,
            params=params,
        )

        existing = await _find_active_pending_draft(conn, params.sku_id)
        if existing is not None:
            raise _build_duplicate_pending_error(params.sku_id, existing)

        now_iso = datetime.now(UTC).isoformat()
        uid = uuid4().hex[:8].upper()
        approval_id = f"APR-{uid}"
        po_reference = f"DRAFT-PO-{uid}"

        try:
            await conn.execute(
                """
                INSERT INTO pending_approvals (
                    approval_id, po_reference, sku_id, supplier_id, quantity,
                    unit_price_usd, estimated_total_usd, shipping_mode, urgency_level,
                    requires_executive_signoff, justification, policy_notes_json,
                    requested_by, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_APPROVAL', ?);
                """,
                (
                    approval_id,
                    po_reference,
                    params.sku_id,
                    params.supplier_id,
                    params.quantity,
                    unit_price,
                    est_total,
                    params.shipping_mode,
                    params.urgency_level,
                    1 if requires_exec else 0,
                    params.justification,
                    json.dumps(policy_notes),
                    params.requested_by,
                    now_iso,
                ),
            )
            await conn.commit()
        except sqlite3.IntegrityError as exc:
            await conn.rollback()
            winner = await _find_active_pending_draft(conn, params.sku_id)
            if winner is not None:
                raise _build_duplicate_pending_error(params.sku_id, winner) from exc
            raise

    return DraftPurchaseOrderResult(
        approval_id=approval_id,
        po_reference=po_reference,
        sku_id=params.sku_id,
        supplier_id=params.supplier_id,
        supplier_name=str(sup_row["name"]),
        quantity=params.quantity,
        unit_price_usd=unit_price,
        estimated_total_usd=est_total,
        shipping_mode=params.shipping_mode,
        requires_executive_signoff=requires_exec,
        policy_notes=policy_notes,
        status="PENDING_APPROVAL",
        created_at=now_iso,
    )
