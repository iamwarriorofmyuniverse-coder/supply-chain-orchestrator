"""Idempotent SQLite DDL migrations for enterprise supply chain and SOP search tables."""

from pathlib import Path

from shared.db.connection import open_sqlite_connection
from shared.exceptions import DatabaseOperationError

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS suppliers (
        supplier_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        region TEXT NOT NULL,
        contact_email TEXT NOT NULL,
        tier TEXT NOT NULL CHECK (tier IN ('PRIMARY', 'BACKUP', 'SPOT')),
        lead_time_days INTEGER NOT NULL CHECK (lead_time_days >= 1),
        min_order_qty INTEGER NOT NULL CHECK (min_order_qty >= 1),
        on_time_rate REAL NOT NULL CHECK (on_time_rate >= 0.0 AND on_time_rate <= 1.0),
        sla_penalty_pct REAL NOT NULL CHECK (sla_penalty_pct >= 0.0 AND sla_penalty_pct <= 100.0),
        status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'PROBATION', 'BLOCKED'))
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory (
        sku_id TEXT PRIMARY KEY,
        part_name TEXT NOT NULL,
        category TEXT NOT NULL,
        warehouse_id TEXT NOT NULL,
        priority_tier TEXT NOT NULL CHECK (priority_tier IN ('CRITICAL', 'HIGH', 'STANDARD')),
        quantity_on_hand INTEGER NOT NULL CHECK (quantity_on_hand >= 0),
        reserved_qty INTEGER NOT NULL CHECK (reserved_qty >= 0),
        reorder_point INTEGER NOT NULL CHECK (reorder_point >= 0),
        safety_stock INTEGER NOT NULL CHECK (safety_stock >= 0),
        avg_daily_demand REAL NOT NULL CHECK (avg_daily_demand >= 0.0),
        unit_cost_usd REAL NOT NULL CHECK (unit_cost_usd > 0.0),
        primary_supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS purchase_orders (
        po_id TEXT PRIMARY KEY,
        sku_id TEXT NOT NULL REFERENCES inventory(sku_id),
        supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_usd REAL NOT NULL CHECK (unit_price_usd > 0.0),
        total_cost_usd REAL NOT NULL CHECK (total_cost_usd > 0.0),
        shipping_mode TEXT NOT NULL CHECK (shipping_mode IN ('STANDARD_GROUND', 'EXPEDITED_TRUCK', 'EMERGENCY_AIR')),
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'IN_TRANSIT', 'DELAYED', 'DELIVERED', 'CANCELLED')),
        ordered_at TEXT NOT NULL,
        expected_delivery_at TEXT NOT NULL,
        actual_delivery_at TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS incident_logs (
        incident_id TEXT PRIMARY KEY,
        sku_id TEXT REFERENCES inventory(sku_id),
        supplier_id TEXT REFERENCES suppliers(supplier_id),
        po_id TEXT REFERENCES purchase_orders(po_id),
        severity TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW')),
        incident_type TEXT NOT NULL,
        description TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'MITIGATING', 'RESOLVED')),
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_approvals (
        approval_id TEXT PRIMARY KEY,
        po_reference TEXT NOT NULL UNIQUE,
        sku_id TEXT NOT NULL REFERENCES inventory(sku_id),
        supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_usd REAL NOT NULL CHECK (unit_price_usd > 0.0),
        estimated_total_usd REAL NOT NULL CHECK (estimated_total_usd > 0.0),
        shipping_mode TEXT NOT NULL CHECK (shipping_mode IN ('STANDARD_GROUND', 'EXPEDITED_TRUCK', 'EMERGENCY_AIR')),
        urgency_level TEXT NOT NULL CHECK (urgency_level IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW')),
        requires_executive_signoff INTEGER NOT NULL CHECK (requires_executive_signoff IN (0, 1)),
        justification TEXT NOT NULL,
        policy_notes_json TEXT NOT NULL,
        requested_by TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('PENDING_APPROVAL', 'APPROVED', 'REJECTED')),
        created_at TEXT NOT NULL,
        reviewed_at TEXT,
        reviewer_id TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_telemetry (
        telemetry_id TEXT PRIMARY KEY,
        trace_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        agent_name TEXT NOT NULL,
        llm_provider TEXT NOT NULL,
        model_name TEXT NOT NULL,
        latency_ms REAL NOT NULL CHECK (latency_ms >= 0.0),
        prompt_tokens INTEGER NOT NULL CHECK (prompt_tokens >= 0),
        completion_tokens INTEGER NOT NULL CHECK (completion_tokens >= 0),
        tokens_per_sec REAL NOT NULL CHECK (tokens_per_sec >= 0.0),
        tool_calls_total INTEGER NOT NULL CHECK (tool_calls_total >= 0),
        tool_calls_succeeded INTEGER NOT NULL CHECK (tool_calls_succeeded >= 0),
        tool_call_success_rate REAL NOT NULL CHECK (
            tool_call_success_rate >= 0.0 AND tool_call_success_rate <= 1.0
        ),
        status TEXT NOT NULL CHECK (status IN ('SUCCESS', 'FAILED', 'INTERRUPTED')),
        error_message TEXT,
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_runs (
        thread_id TEXT PRIMARY KEY,
        trace_id TEXT NOT NULL,
        trigger_prompt TEXT NOT NULL,
        target_sku_id TEXT,
        status TEXT NOT NULL CHECK (
            status IN ('RUNNING', 'AWAITING_APPROVAL', 'COMPLETED', 'REJECTED', 'FAILED')
        ),
        active_agent TEXT NOT NULL,
        approval_id TEXT REFERENCES pending_approvals(approval_id),
        summary_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_inventory_warehouse ON inventory(warehouse_id);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_po_status_expected ON purchase_orders(status, expected_delivery_at);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pending_approvals_status ON pending_approvals(status);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_telemetry_thread ON agent_telemetry(thread_id, created_at);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_runs_status ON workflow_runs(status, updated_at);
    """,
)


_ACTIVE_PENDING_SKU_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_approvals_active_sku
ON pending_approvals(sku_id)
WHERE status = 'PENDING_APPROVAL';
"""


async def initialize_database(db_path: Path) -> None:
    """Create all enterprise tables and indexes idempotently without deleting existing data."""
    async with open_sqlite_connection(db_path) as conn:
        for statement in SCHEMA_STATEMENTS:
            await conn.execute(statement)

        # Safely detect pre-existing duplicate pending drafts before enforcing partial unique index.
        async with conn.execute(
            """
            SELECT sku_id, GROUP_CONCAT(approval_id, ',') AS approval_ids, COUNT(*) AS cnt
            FROM pending_approvals
            WHERE status = 'PENDING_APPROVAL'
            GROUP BY sku_id
            HAVING COUNT(*) > 1;
            """
        ) as cur:
            duplicates = await cur.fetchall()

        if duplicates:
            summary = [
                {
                    "sku_id": str(row["sku_id"]),
                    "approval_ids": str(row["approval_ids"]).split(","),
                    "count": int(row["cnt"]),
                }
                for row in duplicates
            ]
            raise DatabaseOperationError(
                "Cannot enforce unique active pending PO index: duplicate PENDING_APPROVAL rows exist. "
                "Resolve or reject duplicates manually before retrying migration.",
                details={"duplicate_pending_skus": summary},
            )

        await conn.execute(_ACTIVE_PENDING_SKU_INDEX_SQL)
        await conn.commit()
