"""Strict Pydantic v2 DTOs for inventory queries and reorder urgency calculations."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,31}$")

PriorityTier = Literal["CRITICAL", "HIGH", "STANDARD"]
UrgencyLevel = Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]


def validate_safe_identifier(value: str, field_name: str) -> str:
    """Validate and normalize domain identifiers (SKUs, warehouses, suppliers)."""
    if not _SAFE_ID_PATTERN.fullmatch(value):
        raise ValueError(
            f"{field_name} must match ^[A-Za-z0-9][A-Za-z0-9_-]{{1,31}}$ without spaces or SQL symbols"
        )
    return value.upper()


class StrictModel(BaseModel):
    """Base model enforcing strict types and rejecting undeclared fields."""

    model_config = ConfigDict(strict=True, extra="forbid")


class StockCheckInput(StrictModel):
    """Validated input schema for the check_stock_levels MCP tool."""

    sku_id: str | None = Field(
        default=None,
        description="Optional exact SKU identifier (e.g., SKU-MCU-101).",
    )
    warehouse_id: str | None = Field(
        default=None,
        description="Optional warehouse code filter (e.g., WH-WEST-01).",
    )
    low_stock_only: bool = Field(
        default=False,
        description="If true, return only items at or below reorder_point.",
    )
    limit: int = Field(default=50, ge=1, le=200)

    @field_validator("sku_id", mode="after")
    @classmethod
    def _check_sku_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_safe_identifier(value, "sku_id")

    @field_validator("warehouse_id", mode="after")
    @classmethod
    def _check_warehouse_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_safe_identifier(value, "warehouse_id")


class StockItemRecord(StrictModel):
    """Validated inventory record projected from SQLite."""

    sku_id: str
    part_name: str
    category: str
    warehouse_id: str
    priority_tier: PriorityTier
    quantity_on_hand: int = Field(ge=0)
    reserved_qty: int = Field(ge=0)
    available_qty: int = Field(ge=0)
    reorder_point: int = Field(ge=0)
    safety_stock: int = Field(ge=0)
    avg_daily_demand: float = Field(ge=0.0)
    unit_cost_usd: float = Field(gt=0.0)
    primary_supplier_id: str
    lead_time_days: int = Field(ge=1)
    below_reorder_point: bool
    updated_at: str


class StockCheckResult(StrictModel):
    """Output payload returned by check_stock_levels."""

    items: list[StockItemRecord]
    total_count: int = Field(ge=0)
    low_stock_count: int = Field(ge=0)


class ReorderUrgencyInput(StrictModel):
    """Validated input schema for calculate_reorder_urgency."""

    sku_id: str = Field(description="Exact SKU identifier to evaluate.")
    forecast_daily_demand: float | None = Field(
        default=None,
        gt=0.0,
        le=100_000.0,
        description="Optional override for daily consumption rate.",
    )

    @field_validator("sku_id", mode="after")
    @classmethod
    def _check_sku_id(cls, value: str) -> str:
        return validate_safe_identifier(value, "sku_id")


class ReorderUrgencyResult(StrictModel):
    """Deterministic reorder recommendation and risk score."""

    sku_id: str
    part_name: str
    priority_tier: PriorityTier
    available_qty: int = Field(ge=0)
    reorder_point: int = Field(ge=0)
    safety_stock: int = Field(ge=0)
    daily_demand_used: float = Field(ge=0.0)
    days_of_supply: float = Field(ge=0.0)
    lead_time_days: int = Field(ge=1)
    recommended_order_qty: int = Field(ge=0)
    urgency_level: UrgencyLevel
    urgency_score: float = Field(ge=0.0, le=100.0)
    rationale: str
