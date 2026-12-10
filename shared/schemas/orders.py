"""Strict Pydantic v2 DTOs for shipment delays and pending purchase order drafts."""

from typing import Literal

from pydantic import Field, field_validator

from shared.schemas.inventory import (
    PriorityTier,
    StrictModel,
    UrgencyLevel,
    validate_safe_identifier,
)

ShippingMode = Literal["STANDARD_GROUND", "EXPEDITED_TRUCK", "EMERGENCY_AIR"]
PurchaseOrderStatus = Literal["OPEN", "IN_TRANSIT", "DELAYED", "DELIVERED", "CANCELLED"]
SupplierTier = Literal["PRIMARY", "BACKUP", "SPOT"]


class DelayedShipmentsInput(StrictModel):
    """Validated input schema for get_delayed_shipments."""

    min_delay_days: int = Field(default=1, ge=1, le=365)
    supplier_id: str | None = Field(default=None)
    priority_only: bool = Field(
        default=False,
        description="If true, filter to CRITICAL or HIGH priority parts.",
    )

    @field_validator("supplier_id", mode="after")
    @classmethod
    def _check_supplier_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_safe_identifier(value, "supplier_id")


class DelayedShipmentRecord(StrictModel):
    """Single delayed purchase order joined with supplier SLA exposure."""

    po_id: str
    sku_id: str
    part_name: str
    supplier_id: str
    supplier_name: str
    supplier_tier: SupplierTier
    quantity: int = Field(gt=0)
    total_cost_usd: float = Field(gt=0.0)
    shipping_mode: ShippingMode
    status: PurchaseOrderStatus
    expected_delivery_at: str
    days_delayed: int = Field(ge=0)
    priority_tier: PriorityTier
    sla_penalty_pct: float = Field(ge=0.0)
    estimated_penalty_usd: float = Field(ge=0.0)


class DelayedShipmentsResult(StrictModel):
    """Output payload returned by get_delayed_shipments."""

    shipments: list[DelayedShipmentRecord]
    total_delayed: int = Field(ge=0)
    total_at_risk_usd: float = Field(ge=0.0)


class DraftPurchaseOrderInput(StrictModel):
    """Validated input schema for draft_purchase_order (writes to pending_approvals)."""

    sku_id: str
    supplier_id: str
    quantity: int = Field(gt=0, le=1_000_000)
    urgency_level: UrgencyLevel = "HIGH"
    shipping_mode: ShippingMode = "STANDARD_GROUND"
    justification: str = Field(min_length=10, max_length=1000)
    requested_by: str = Field(default="inventory_agent", min_length=2, max_length=64)

    @field_validator("sku_id", mode="after")
    @classmethod
    def _check_sku_id(cls, value: str) -> str:
        return validate_safe_identifier(value, "sku_id")

    @field_validator("supplier_id", mode="after")
    @classmethod
    def _check_supplier_id(cls, value: str) -> str:
        return validate_safe_identifier(value, "supplier_id")

    @field_validator("justification", "requested_by", mode="after")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Text field cannot be whitespace only")
        return cleaned


class DraftPurchaseOrderResult(StrictModel):
    """Output payload persisted in pending_approvals awaiting human review."""

    approval_id: str
    po_reference: str
    sku_id: str
    supplier_id: str
    supplier_name: str
    quantity: int = Field(gt=0)
    unit_price_usd: float = Field(gt=0.0)
    estimated_total_usd: float = Field(gt=0.0)
    shipping_mode: ShippingMode
    requires_executive_signoff: bool
    policy_notes: list[str]
    status: Literal["PENDING_APPROVAL"]
    created_at: str
