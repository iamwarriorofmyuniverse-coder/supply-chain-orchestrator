"""CLI utility to initialize and seed data/enterprise.db with 50 realistic records."""

import argparse
import asyncio
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from scripts.seed_data import (  # noqa: E402
    INCIDENT_LOGS_DATA,
    INVENTORY_DATA,
    PURCHASE_ORDERS_DATA,
    SUPPLIERS_DATA,
)
from shared.config import get_settings  # noqa: E402
from shared.db import initialize_database, open_sqlite_connection  # noqa: E402
from shared.logging import configure_logging, get_logger  # noqa: E402


async def seed_enterprise_database(db_path: Path, *, reset: bool = True) -> dict[str, int]:
    """Create schema and populate suppliers, inventory, purchase_orders, and incident_logs."""
    logger = get_logger(__name__)
    await initialize_database(db_path)

    async with open_sqlite_connection(db_path) as conn:
        if reset:
            await conn.execute("DELETE FROM agent_telemetry;")
            await conn.execute("DELETE FROM workflow_runs;")
            await conn.execute("DELETE FROM pending_approvals;")
            await conn.execute("DELETE FROM incident_logs;")
            await conn.execute("DELETE FROM purchase_orders;")
            await conn.execute("DELETE FROM inventory;")
            await conn.execute("DELETE FROM suppliers;")

        await conn.executemany(
            """
            INSERT OR REPLACE INTO suppliers (
                supplier_id, name, region, contact_email, tier,
                lead_time_days, min_order_qty, on_time_rate, sla_penalty_pct, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            SUPPLIERS_DATA,
        )
        await conn.executemany(
            """
            INSERT OR REPLACE INTO inventory (
                sku_id, part_name, category, warehouse_id, priority_tier,
                quantity_on_hand, reserved_qty, reorder_point, safety_stock,
                avg_daily_demand, unit_cost_usd, primary_supplier_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            INVENTORY_DATA,
        )
        await conn.executemany(
            """
            INSERT OR REPLACE INTO purchase_orders (
                po_id, sku_id, supplier_id, quantity, unit_price_usd,
                total_cost_usd, shipping_mode, status, ordered_at,
                expected_delivery_at, actual_delivery_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            PURCHASE_ORDERS_DATA,
        )
        await conn.executemany(
            """
            INSERT OR REPLACE INTO incident_logs (
                incident_id, sku_id, supplier_id, po_id, severity,
                incident_type, description, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            INCIDENT_LOGS_DATA,
        )
        await conn.commit()

        count_queries: dict[str, str] = {
            "suppliers": "SELECT COUNT(*) AS cnt FROM suppliers;",
            "inventory": "SELECT COUNT(*) AS cnt FROM inventory;",
            "purchase_orders": "SELECT COUNT(*) AS cnt FROM purchase_orders;",
            "incident_logs": "SELECT COUNT(*) AS cnt FROM incident_logs;",
        }
        counts: dict[str, int] = {}
        for table, sql in count_queries.items():
            async with conn.execute(sql) as cur:
                row = await cur.fetchone()
                counts[table] = int(row["cnt"]) if row is not None else 0

    total_records = sum(counts.values())
    logger.info(
        "enterprise_database_seeded",
        database_path=str(db_path),
        total_records=total_records,
        table_counts=counts,
    )
    return counts


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Seed data/enterprise.db with sample supply chain data."
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Optional override path for SQLite database (defaults to Settings.database_path).",
    )
    parser.add_argument(
        "--no-reset",
        action="store_true",
        help="Upsert records without clearing existing rows first.",
    )
    return parser.parse_args()


def main() -> None:
    """Entrypoint for seeding the local SQLite database."""
    settings = get_settings()
    configure_logging(settings.log_level)
    args = _parse_args()
    target_path = args.db_path.resolve() if args.db_path else settings.database_path
    asyncio.run(seed_enterprise_database(target_path, reset=not args.no_reset))


if __name__ == "__main__":
    main()
