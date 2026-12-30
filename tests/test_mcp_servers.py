"""Unit and MCP protocol tests for inventory_mcp, policy_mcp, and database seeding."""

import asyncio
import os
import sqlite3
import sys
from pathlib import Path

import aiosqlite
import pytest
from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_servers.inventory_mcp import mcp as inventory_server
from mcp_servers.orders_service import create_pending_po_draft
from mcp_servers.policy_mcp import mcp as policy_server
from mcp_servers.policy_service import resolve_safe_sop_files
from scripts.seed_db import seed_enterprise_database
from shared.config import PROJECT_ROOT
from shared.db.migrations import SCHEMA_STATEMENTS, initialize_database
from shared.exceptions import (
    DatabaseOperationError,
    DuplicatePendingOrderError,
    PathTraversalError,
)
from shared.schemas.orders import DraftPurchaseOrderInput


@pytest.mark.unit
async def test_seeder_populates_50_records_with_edge_cases(
    seeded_env: tuple[Path, Path],
) -> None:
    db_path, _ = seeded_env
    async with aiosqlite.connect(str(db_path)) as conn:
        counts: dict[str, int] = {}
        for table, sql in (
            ("suppliers", "SELECT COUNT(*) FROM suppliers;"),
            ("inventory", "SELECT COUNT(*) FROM inventory;"),
            ("purchase_orders", "SELECT COUNT(*) FROM purchase_orders;"),
            ("incident_logs", "SELECT COUNT(*) FROM incident_logs;"),
        ):
            async with conn.execute(sql) as cur:
                row = await cur.fetchone()
                assert row is not None
                counts[table] = int(row[0])

        assert sum(counts.values()) == 50
        assert counts == {
            "suppliers": 8,
            "inventory": 20,
            "purchase_orders": 14,
            "incident_logs": 8,
        }


@pytest.mark.unit
async def test_seeder_reset_clears_fk_dependent_rows(
    seeded_env: tuple[Path, Path],
) -> None:
    db_path, _ = seeded_env
    async with aiosqlite.connect(str(db_path)) as conn:
        await conn.execute("PRAGMA foreign_keys = ON;")
        await conn.execute(
            """
            INSERT INTO pending_approvals (
                approval_id, po_reference, sku_id, supplier_id, quantity,
                unit_price_usd, estimated_total_usd, shipping_mode, urgency_level,
                requires_executive_signoff, justification, policy_notes_json,
                requested_by, status, created_at
            ) VALUES (
                'APR-TEST-1', 'DRAFT-PO-TEST1', 'SKU-MCU-101', 'SUP-001', 100,
                50.0, 5000.0, 'STANDARD_GROUND', 'HIGH', 0,
                'Test FK reset', '[]', 'action', 'PENDING_APPROVAL', '2026-01-01T00:00:00Z'
            );
            """
        )
        await conn.execute(
            """
            INSERT INTO workflow_runs (
                thread_id, trace_id, trigger_prompt, target_sku_id, status,
                active_agent, approval_id, created_at, updated_at
            ) VALUES (
                'THR-TEST-1', 'TRC-TEST-1', 'Test audit', 'SKU-MCU-101', 'AWAITING_APPROVAL',
                'hitl_gate', 'APR-TEST-1', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            );
            """
        )
        await conn.commit()

    counts = await seed_enterprise_database(db_path, reset=True)
    assert sum(counts.values()) == 50


@pytest.mark.unit
async def test_check_stock_levels_valid_and_missing(
    seeded_env: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with Client(inventory_server) as client:
        single = await client.call_tool("check_stock_levels", {"sku_id": "sku-mcu-101"})
        assert not single.is_error
        payload = single.structured_content
        assert payload is not None
        assert payload["total_count"] == 1
        assert payload["low_stock_count"] == 1
        item = payload["items"][0]
        assert item["sku_id"] == "SKU-MCU-101"
        assert item["available_qty"] == 15
        assert item["below_reorder_point"] is True

        filtered = await client.call_tool(
            "check_stock_levels",
            {"warehouse_id": "WH-WEST-01", "low_stock_only": True},
        )
        assert not filtered.is_error
        assert filtered.structured_content is not None
        assert filtered.structured_content["total_count"] >= 3
        assert all(i["warehouse_id"] == "WH-WEST-01" for i in filtered.structured_content["items"])

        missing = await client.call_tool("check_stock_levels", {"sku_id": "SKU-NOPE-999"})
        assert missing.is_error
        assert "not found" in str(missing.content[0]).lower()

    assert capsys.readouterr().out == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    "malicious_sku",
    [
        "SKU-MCU-101' OR '1'='1",
        "SKU-MCU-101; DROP TABLE inventory;--",
        "SKU' UNION SELECT * FROM suppliers--",
    ],
)
async def test_check_stock_levels_blocks_sql_injection(
    seeded_env: tuple[Path, Path],
    malicious_sku: str,
) -> None:
    db_path, _ = seeded_env
    async with Client(inventory_server) as client:
        res = await client.call_tool("check_stock_levels", {"sku_id": malicious_sku})
        assert res.is_error

    async with aiosqlite.connect(str(db_path)) as conn:
        async with conn.execute("SELECT COUNT(*) FROM inventory;") as cur:
            row = await cur.fetchone()
            assert row is not None and int(row[0]) == 20


@pytest.mark.unit
async def test_get_delayed_shipments_valid_missing_and_sqli(
    seeded_env: tuple[Path, Path],
) -> None:
    async with Client(inventory_server) as client:
        all_delayed = await client.call_tool("get_delayed_shipments", {"min_delay_days": 1})
        assert not all_delayed.is_error
        data = all_delayed.structured_content
        assert data is not None
        assert data["total_delayed"] == 6
        assert data["total_at_risk_usd"] > 0.0
        delays = [s["days_delayed"] for s in data["shipments"]]
        assert delays == sorted(delays, reverse=True)

        critical_only = await client.call_tool(
            "get_delayed_shipments", {"min_delay_days": 5, "priority_only": True}
        )
        assert not critical_only.is_error
        assert critical_only.structured_content is not None
        assert all(
            s["priority_tier"] in ("CRITICAL", "HIGH") and s["days_delayed"] >= 5
            for s in critical_only.structured_content["shipments"]
        )

        missing_sup = await client.call_tool("get_delayed_shipments", {"supplier_id": "SUP-999"})
        assert missing_sup.is_error

        sqli_sup = await client.call_tool(
            "get_delayed_shipments", {"supplier_id": "SUP-001' OR 1=1--"}
        )
        assert sqli_sup.is_error


@pytest.mark.unit
async def test_calculate_reorder_urgency_scenarios(seeded_env: tuple[Path, Path]) -> None:
    async with Client(inventory_server) as client:
        critical = await client.call_tool("calculate_reorder_urgency", {"sku_id": "SKU-IGBT-102"})
        assert not critical.is_error
        c_data = critical.structured_content
        assert c_data is not None
        assert c_data["urgency_level"] == "CRITICAL"
        assert c_data["recommended_order_qty"] >= 100

        healthy = await client.call_tool("calculate_reorder_urgency", {"sku_id": "SKU-LBL-120"})
        assert not healthy.is_error
        h_data = healthy.structured_content
        assert h_data is not None
        assert h_data["urgency_level"] == "LOW"
        assert h_data["recommended_order_qty"] == 0

        missing = await client.call_tool("calculate_reorder_urgency", {"sku_id": "SKU-UNKNOWN-1"})
        assert missing.is_error

        bad_demand = await client.call_tool(
            "calculate_reorder_urgency",
            {"sku_id": "SKU-MCU-101", "forecast_daily_demand": -10.0},
        )
        assert bad_demand.is_error


@pytest.mark.unit
async def test_draft_purchase_order_writes_pending_approvals_and_enforces_sops(
    seeded_env: tuple[Path, Path],
) -> None:
    db_path, _ = seeded_env
    async with Client(inventory_server) as client:
        # Tier 2 ground PO under $15k -> no exec sign-off
        draft_ok = await client.call_tool(
            "draft_purchase_order",
            {
                "sku_id": "SKU-MCU-101",
                "supplier_id": "SUP-001",
                "quantity": 200,
                "urgency_level": "HIGH",
                "shipping_mode": "STANDARD_GROUND",
                "justification": "Replenish traction MCU below reorder point; '; DROP TABLE pending_approvals;--",
            },
        )
        assert not draft_ok.is_error
        ok_data = draft_ok.structured_content
        assert ok_data is not None
        assert ok_data["status"] == "PENDING_APPROVAL"
        assert ok_data["requires_executive_signoff"] is False

        # Emergency air freight > $5k on CRITICAL SKU -> exec sign-off required
        air_exec = await client.call_tool(
            "draft_purchase_order",
            {
                "sku_id": "SKU-IGBT-102",
                "supplier_id": "SUP-003",
                "quantity": 40,
                "urgency_level": "CRITICAL",
                "shipping_mode": "EMERGENCY_AIR",
                "justification": "Avoid EV inverter assembly line stop within 24 hours.",
            },
        )
        assert not air_exec.is_error
        assert air_exec.structured_content is not None
        assert air_exec.structured_content["requires_executive_signoff"] is True

        # Policy rejections: blocked supplier, below MOQ, air freight on STANDARD part, missing FK
        assert (
            await client.call_tool(
                "draft_purchase_order",
                {
                    "sku_id": "SKU-HSG-115",
                    "supplier_id": "SUP-008",
                    "quantity": 100,
                    "justification": "Attempt order against blocked supplier.",
                },
            )
        ).is_error
        assert (
            await client.call_tool(
                "draft_purchase_order",
                {
                    "sku_id": "SKU-MCU-101",
                    "supplier_id": "SUP-001",
                    "quantity": 5,
                    "justification": "Quantity below supplier minimum order quantity.",
                },
            )
        ).is_error
        assert (
            await client.call_tool(
                "draft_purchase_order",
                {
                    "sku_id": "SKU-BLT-113",
                    "supplier_id": "SUP-005",
                    "quantity": 200,
                    "shipping_mode": "EMERGENCY_AIR",
                    "justification": "Air freight on standard fastener should fail policy.",
                },
            )
        ).is_error
        assert (
            await client.call_tool(
                "draft_purchase_order",
                {
                    "sku_id": "SKU-MISSING-99",
                    "supplier_id": "SUP-001",
                    "quantity": 100,
                    "justification": "Missing SKU validation test.",
                },
            )
        ).is_error

    # Verify drafts wrote ONLY to pending_approvals and never auto-executed purchase_orders
    async with aiosqlite.connect(str(db_path)) as conn:
        async with conn.execute("SELECT COUNT(*) FROM pending_approvals;") as cur:
            row = await cur.fetchone()
            assert row is not None and int(row[0]) == 2
        async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
            row = await cur.fetchone()
            assert row is not None and int(row[0]) == 14


@pytest.mark.unit
async def test_search_company_policies_valid_sqli_and_security(
    seeded_env: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, sop_dir = seeded_env
    async with Client(policy_server) as client:
        proc = await client.call_tool(
            "search_company_policies",
            {"query": "executive sign-off 15000", "category": "PROCUREMENT"},
        )
        assert not proc.is_error
        assert proc.structured_content is not None
        assert proc.structured_content["total_hits"] >= 1
        assert proc.structured_content["hits"][0]["file_name"] == "procurement_limits.md"

        air = await client.call_tool(
            "search_company_policies",
            {"query": "emergency air freight days of supply", "category": "AIR_FREIGHT"},
        )
        assert not air.is_error
        assert air.structured_content is not None
        assert air.structured_content["hits"][0]["file_name"] == "emergency_air_freight_rules.md"

        sqli = await client.call_tool(
            "search_company_policies",
            {"query": "'; DROP TABLE inventory; -- \" UNION SELECT *"},
        )
        assert not sqli.is_error
        assert sqli.structured_content is not None

        no_match = await client.call_tool(
            "search_company_policies", {"query": "orbital propellant catalyst"}
        )
        assert not no_match.is_error
        assert no_match.structured_content is not None
        assert no_match.structured_content["total_hits"] == 0

        too_short = await client.call_tool("search_company_policies", {"query": "x"})
        assert too_short.is_error

    # Verify path traversal protection reliably across all OSes
    outside_md = tmp_path / "secret_outside.md"
    outside_md.write_text("# Secret", encoding="utf-8")
    real_resolve = Path.resolve

    def _mock_resolve(self: Path, strict: bool = False) -> Path:
        if self.parent == sop_dir and self.suffix == ".md":
            return outside_md
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _mock_resolve)
    with pytest.raises(PathTraversalError):
        resolve_safe_sop_files(sop_dir, 5_242_880)

    assert capsys.readouterr().out == ""


@pytest.mark.integration
async def test_stdio_subprocess_roundtrip(seeded_env: tuple[Path, Path]) -> None:
    db_path, sop_dir = seeded_env
    env = {
        **os.environ,
        "DATABASE_PATH": str(db_path),
        "SOP_BASE_DIR": str(sop_dir),
    }
    inv_params = StdioServerParameters(
        command=sys.executable,
        args=[str(PROJECT_ROOT / "mcp_servers" / "inventory_mcp.py")],
        env=env,
    )
    async with stdio_client(inv_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            tool_names = {t.name for t in tools.tools}
            assert {
                "check_stock_levels",
                "get_delayed_shipments",
                "calculate_reorder_urgency",
                "draft_purchase_order",
            }.issubset(tool_names)
            res = await session.call_tool("check_stock_levels", {"sku_id": "SKU-MCU-101"})
            assert not res.is_error
            assert res.structured_content is not None
            assert res.structured_content["items"][0]["sku_id"] == "SKU-MCU-101"

    pol_params = StdioServerParameters(
        command=sys.executable,
        args=[str(PROJECT_ROOT / "mcp_servers" / "policy_mcp.py")],
        env=env,
    )
    async with stdio_client(pol_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "search_company_policies" in {t.name for t in tools.tools}
            res = await session.call_tool(
                "search_company_policies", {"query": "sla penalty probation"}
            )
            assert not res.is_error
            assert res.structured_content is not None
            assert res.structured_content["total_hits"] >= 1


@pytest.mark.unit
async def test_duplicate_pending_po_blocked_and_allowed_after_resolution(
    seeded_env: tuple[Path, Path],
) -> None:
    db_path, _ = seeded_env
    async with Client(inventory_server) as client:
        first = await client.call_tool(
            "draft_purchase_order",
            {
                "sku_id": "SKU-MCU-101",
                "supplier_id": "SUP-001",
                "quantity": 100,
                "urgency_level": "HIGH",
                "shipping_mode": "STANDARD_GROUND",
                "justification": "Initial replenishment draft for low stock SKU.",
            },
        )
        assert not first.is_error
        first_data = first.structured_content
        assert first_data is not None

        # Sequential duplicate (same SKU, same supplier) rejected
        dup_same = await client.call_tool(
            "draft_purchase_order",
            {
                "sku_id": "SKU-MCU-101",
                "supplier_id": "SUP-001",
                "quantity": 120,
                "urgency_level": "HIGH",
                "shipping_mode": "STANDARD_GROUND",
                "justification": "Duplicate replenishment attempt for same supplier.",
            },
        )
        assert dup_same.is_error
        err_same = str(dup_same.content[0])
        assert "DUPLICATE_PENDING_PO" in err_same
        assert first_data["po_reference"] in err_same

        # Duplicate across different active supplier also rejected (per-SKU scope)
        dup_other_sup = await client.call_tool(
            "draft_purchase_order",
            {
                "sku_id": "SKU-MCU-101",
                "supplier_id": "SUP-002",
                "quantity": 60,
                "urgency_level": "HIGH",
                "shipping_mode": "STANDARD_GROUND",
                "justification": "Duplicate replenishment attempt via backup supplier.",
            },
        )
        assert dup_other_sup.is_error
        assert "DUPLICATE_PENDING_PO" in str(dup_other_sup.content[0])

        # Mark first draft APPROVED -> new draft for same SKU is now allowed
        async with aiosqlite.connect(str(db_path)) as conn:
            await conn.execute(
                "UPDATE pending_approvals SET status = 'APPROVED' WHERE approval_id = ?;",
                (first_data["approval_id"],),
            )
            await conn.commit()

        second = await client.call_tool(
            "draft_purchase_order",
            {
                "sku_id": "SKU-MCU-101",
                "supplier_id": "SUP-001",
                "quantity": 100,
                "urgency_level": "HIGH",
                "shipping_mode": "STANDARD_GROUND",
                "justification": "Fresh replenishment after prior draft was approved.",
            },
        )
        assert not second.is_error
        second_data = second.structured_content
        assert second_data is not None

        # Mark second draft REJECTED -> new draft for same SKU is again allowed
        async with aiosqlite.connect(str(db_path)) as conn:
            await conn.execute(
                "UPDATE pending_approvals SET status = 'REJECTED' WHERE approval_id = ?;",
                (second_data["approval_id"],),
            )
            await conn.commit()

        third = await client.call_tool(
            "draft_purchase_order",
            {
                "sku_id": "SKU-MCU-101",
                "supplier_id": "SUP-001",
                "quantity": 100,
                "urgency_level": "HIGH",
                "shipping_mode": "STANDARD_GROUND",
                "justification": "Fresh replenishment after prior draft was rejected.",
            },
        )
        assert not third.is_error

    async with aiosqlite.connect(str(db_path)) as conn:
        async with conn.execute(
            "SELECT status, COUNT(*) FROM pending_approvals GROUP BY status;"
        ) as cur:
            counts = {str(r[0]): int(r[1]) for r in await cur.fetchall()}
    assert counts == {"APPROVED": 1, "REJECTED": 1, "PENDING_APPROVAL": 1}


@pytest.mark.unit
async def test_concurrent_draft_po_race_allows_only_one(
    seeded_env: tuple[Path, Path],
) -> None:
    db_path, _ = seeded_env
    req_a = DraftPurchaseOrderInput(
        sku_id="SKU-MCU-101",
        supplier_id="SUP-001",
        quantity=100,
        urgency_level="HIGH",
        shipping_mode="STANDARD_GROUND",
        justification="Concurrent replenishment attempt A.",
    )
    req_b = DraftPurchaseOrderInput(
        sku_id="SKU-MCU-101",
        supplier_id="SUP-002",
        quantity=60,
        urgency_level="HIGH",
        shipping_mode="STANDARD_GROUND",
        justification="Concurrent replenishment attempt B.",
    )
    outcomes = await asyncio.gather(
        create_pending_po_draft(db_path, req_a),
        create_pending_po_draft(db_path, req_b),
        return_exceptions=True,
    )
    successes = [o for o in outcomes if not isinstance(o, BaseException)]
    failures = [o for o in outcomes if isinstance(o, DuplicatePendingOrderError)]
    assert len(successes) == 1
    assert len(failures) == 1
    winner = successes[0]
    assert failures[0].code == "DUPLICATE_PENDING_PO"
    assert failures[0].details["sku_id"] == "SKU-MCU-101"
    assert failures[0].details["existing_approval_id"] == winner.approval_id
    assert failures[0].details["existing_po_reference"] == winner.po_reference

    async with aiosqlite.connect(str(db_path)) as conn:
        async with conn.execute(
            "SELECT COUNT(*) FROM pending_approvals WHERE sku_id = 'SKU-MCU-101' AND status = 'PENDING_APPROVAL';"
        ) as cur:
            row = await cur.fetchone()
            assert row is not None and int(row[0]) == 1


@pytest.mark.unit
async def test_direct_sqlite_insert_blocked_by_partial_unique_index(
    seeded_env: tuple[Path, Path],
) -> None:
    db_path, _ = seeded_env
    insert_sql = """
        INSERT INTO pending_approvals (
            approval_id, po_reference, sku_id, supplier_id, quantity,
            unit_price_usd, estimated_total_usd, shipping_mode, urgency_level,
            requires_executive_signoff, justification, policy_notes_json,
            requested_by, status, created_at
        ) VALUES (?, ?, 'SKU-MCU-101', ?, 100, 50.0, 5000.0, 'STANDARD_GROUND', 'HIGH', 0,
                  'Direct SQL insert test', '[]', 'test', 'PENDING_APPROVAL', '2026-01-01T00:00:00Z');
    """
    async with aiosqlite.connect(str(db_path)) as conn:
        await conn.execute(insert_sql, ("APR-DIRECT-1", "DRAFT-PO-DIR1", "SUP-001"))
        await conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            await conn.execute(insert_sql, ("APR-DIRECT-2", "DRAFT-PO-DIR2", "SUP-002"))
            await conn.commit()


@pytest.mark.unit
async def test_migration_preserves_existing_duplicates_and_raises(
    tmp_path: Path,
) -> None:
    legacy_db = tmp_path / "legacy.db"
    async with aiosqlite.connect(str(legacy_db)) as conn:
        for stmt in SCHEMA_STATEMENTS:
            await conn.execute(stmt)
        await conn.execute(
            """
            INSERT INTO suppliers VALUES (
                'SUP-001', 'Legacy Supplier', 'US', 'a@b.example', 'PRIMARY',
                5, 10, 0.95, 2.0, 'ACTIVE'
            );
            """
        )
        await conn.execute(
            """
            INSERT INTO inventory VALUES (
                'SKU-MCU-101', 'Legacy MCU', 'MCU', 'WH-1', 'CRITICAL',
                5, 0, 20, 10, 2.0, 50.0, 'SUP-001', '2026-01-01T00:00:00Z'
            );
            """
        )
        for idx in (1, 2):
            await conn.execute(
                """
                INSERT INTO pending_approvals (
                    approval_id, po_reference, sku_id, supplier_id, quantity,
                    unit_price_usd, estimated_total_usd, shipping_mode, urgency_level,
                    requires_executive_signoff, justification, policy_notes_json,
                    requested_by, status, created_at
                ) VALUES (?, ?, 'SKU-MCU-101', 'SUP-001', 100, 50.0, 5000.0,
                          'STANDARD_GROUND', 'HIGH', 0, 'Pre-existing duplicate', '[]',
                          'legacy', 'PENDING_APPROVAL', '2026-01-01T00:00:00Z');
                """,
                (f"APR-LEG-{idx}", f"DRAFT-PO-LEG{idx}"),
            )
        await conn.commit()

    with pytest.raises(DatabaseOperationError) as exc_info:
        await initialize_database(legacy_db)
    assert "SKU-MCU-101" in str(exc_info.value.details)

    async with aiosqlite.connect(str(legacy_db)) as conn:
        async with conn.execute("SELECT COUNT(*) FROM pending_approvals;") as cur:
            row = await cur.fetchone()
            assert row is not None and int(row[0]) == 2
