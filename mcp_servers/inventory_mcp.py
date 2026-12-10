"""Standalone MCP server exposing safe SQLite inventory and draft-PO tools."""

import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from pydantic import ValidationError  # noqa: E402

from mcp_servers.common import (  # noqa: E402
    build_mcp_server,
    log_tool_success,
    raise_tool_error,
)
from mcp_servers.inventory_service import (  # noqa: E402
    compute_reorder_urgency,
    query_stock_levels,
)
from mcp_servers.orders_service import (  # noqa: E402
    create_pending_po_draft,
    query_delayed_shipments,
)
from shared.config import get_settings  # noqa: E402
from shared.exceptions import OrchestratorError  # noqa: E402
from shared.schemas.inventory import (  # noqa: E402
    ReorderUrgencyInput,
    ReorderUrgencyResult,
    StockCheckInput,
    StockCheckResult,
    UrgencyLevel,
)
from shared.schemas.orders import (  # noqa: E402
    DelayedShipmentsInput,
    DelayedShipmentsResult,
    DraftPurchaseOrderInput,
    DraftPurchaseOrderResult,
    ShippingMode,
)

_SERVER_NAME = "inventory_mcp"

mcp = build_mcp_server(
    _SERVER_NAME,
    instructions=(
        "Enterprise supply chain inventory, shipment delay, reorder urgency, and "
        "human-gated purchase order drafting tools backed by SQLite."
    ),
)


@mcp.tool()
async def check_stock_levels(
    sku_id: str | None = None,
    warehouse_id: str | None = None,
    low_stock_only: bool = False,
    limit: int = 50,
) -> StockCheckResult:
    """Check current inventory, reserved stock, and reorder threshold breaches."""
    started = time.perf_counter()
    try:
        params = StockCheckInput(
            sku_id=sku_id,
            warehouse_id=warehouse_id,
            low_stock_only=low_stock_only,
            limit=limit,
        )
        result = await query_stock_levels(get_settings().database_path, params)
    except (ValidationError, OrchestratorError) as exc:
        raise raise_tool_error(
            exc, server_name=_SERVER_NAME, tool_name="check_stock_levels", started_at=started
        ) from exc
    except Exception as exc:
        raise raise_tool_error(
            exc, server_name=_SERVER_NAME, tool_name="check_stock_levels", started_at=started
        ) from exc

    log_tool_success(
        server_name=_SERVER_NAME,
        tool_name="check_stock_levels",
        started_at=started,
        total_count=result.total_count,
        low_stock_count=result.low_stock_count,
    )
    return result


@mcp.tool()
async def get_delayed_shipments(
    min_delay_days: int = 1,
    supplier_id: str | None = None,
    priority_only: bool = False,
) -> DelayedShipmentsResult:
    """List overdue supplier purchase orders with SLA penalty exposure."""
    started = time.perf_counter()
    try:
        params = DelayedShipmentsInput(
            min_delay_days=min_delay_days,
            supplier_id=supplier_id,
            priority_only=priority_only,
        )
        result = await query_delayed_shipments(get_settings().database_path, params)
    except (ValidationError, OrchestratorError) as exc:
        raise raise_tool_error(
            exc, server_name=_SERVER_NAME, tool_name="get_delayed_shipments", started_at=started
        ) from exc
    except Exception as exc:
        raise raise_tool_error(
            exc, server_name=_SERVER_NAME, tool_name="get_delayed_shipments", started_at=started
        ) from exc

    log_tool_success(
        server_name=_SERVER_NAME,
        tool_name="get_delayed_shipments",
        started_at=started,
        total_delayed=result.total_delayed,
        total_at_risk_usd=result.total_at_risk_usd,
    )
    return result


@mcp.tool()
async def calculate_reorder_urgency(
    sku_id: str,
    forecast_daily_demand: float | None = None,
) -> ReorderUrgencyResult:
    """Calculate days of supply, urgency score (0-100), and MOQ-compliant order quantity."""
    started = time.perf_counter()
    try:
        params = ReorderUrgencyInput(
            sku_id=sku_id,
            forecast_daily_demand=forecast_daily_demand,
        )
        result = await compute_reorder_urgency(get_settings().database_path, params)
    except (ValidationError, OrchestratorError) as exc:
        raise raise_tool_error(
            exc,
            server_name=_SERVER_NAME,
            tool_name="calculate_reorder_urgency",
            started_at=started,
        ) from exc
    except Exception as exc:
        raise raise_tool_error(
            exc,
            server_name=_SERVER_NAME,
            tool_name="calculate_reorder_urgency",
            started_at=started,
        ) from exc

    log_tool_success(
        server_name=_SERVER_NAME,
        tool_name="calculate_reorder_urgency",
        started_at=started,
        sku_id=result.sku_id,
        urgency_level=result.urgency_level,
        recommended_order_qty=result.recommended_order_qty,
    )
    return result


@mcp.tool()
async def draft_purchase_order(
    sku_id: str,
    supplier_id: str,
    quantity: int,
    justification: str,
    urgency_level: UrgencyLevel = "HIGH",
    shipping_mode: ShippingMode = "STANDARD_GROUND",
    requested_by: str = "inventory_agent",
) -> DraftPurchaseOrderResult:
    """Create a pending purchase order draft in pending_approvals for human review."""
    started = time.perf_counter()
    try:
        params = DraftPurchaseOrderInput(
            sku_id=sku_id,
            supplier_id=supplier_id,
            quantity=quantity,
            urgency_level=urgency_level,
            shipping_mode=shipping_mode,
            justification=justification,
            requested_by=requested_by,
        )
        result = await create_pending_po_draft(get_settings().database_path, params)
    except (ValidationError, OrchestratorError) as exc:
        raise raise_tool_error(
            exc, server_name=_SERVER_NAME, tool_name="draft_purchase_order", started_at=started
        ) from exc
    except Exception as exc:
        raise raise_tool_error(
            exc, server_name=_SERVER_NAME, tool_name="draft_purchase_order", started_at=started
        ) from exc

    log_tool_success(
        server_name=_SERVER_NAME,
        tool_name="draft_purchase_order",
        started_at=started,
        approval_id=result.approval_id,
        sku_id=result.sku_id,
        estimated_total_usd=result.estimated_total_usd,
        requires_executive_signoff=result.requires_executive_signoff,
    )
    return result


if __name__ == "__main__":
    mcp.run()
