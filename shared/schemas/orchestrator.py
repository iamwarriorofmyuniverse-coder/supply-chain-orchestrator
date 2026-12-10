"""Strict Pydantic v2 schemas for LangGraph orchestration, telemetry, and HITL APIs."""

from typing import Any, Literal

from pydantic import Field, field_validator

from shared.schemas.inventory import PriorityTier, StrictModel, validate_safe_identifier
from shared.schemas.orders import ShippingMode

WorkflowStatus = Literal["RUNNING", "AWAITING_APPROVAL", "COMPLETED", "REJECTED", "FAILED"]
ActionType = Literal["DRAFT_PO", "SUPPLIER_ESCALATION", "NO_ACTION"]
TelemetryStatus = Literal["SUCCESS", "FAILED", "INTERRUPTED"]
ApprovalAction = Literal["APPROVED", "REJECTED"]
StreamEventType = Literal[
    "run_started",
    "agent_thought",
    "tool_call",
    "hitl_interrupt",
    "run_resumed",
    "run_completed",
    "run_error",
]


class SLABreachFlag(StrictModel):
    """Single inventory or shipment SLA breach identified by the Auditor Agent."""

    sku_id: str
    part_name: str
    priority_tier: PriorityTier
    po_id: str | None = None
    supplier_id: str
    days_delayed: int = Field(ge=0)
    available_qty: int = Field(ge=0)
    reorder_point: int = Field(ge=0)
    days_of_supply: float = Field(ge=0.0)
    severity: Literal["CRITICAL", "HIGH", "MEDIUM"]
    reason: str


class AuditFindings(StrictModel):
    """Structured diagnostic report produced by the Auditor Agent."""

    flagged_skus: list[SLABreachFlag]
    primary_target_sku: str | None = None
    recommended_order_qty: int = Field(default=0, ge=0)
    total_at_risk_usd: float = Field(default=0.0, ge=0.0)
    auditor_summary: str


class ComplianceAssessment(StrictModel):
    """SOP verification and budget threshold report produced by the Compliance Agent."""

    policy_citations: list[str]
    allowed_shipping_mode: ShippingMode
    selected_supplier_id: str
    requires_hitl_approval: bool
    requires_executive_signoff: bool
    budget_notes: list[str]
    compliance_summary: str


class MitigationActionPlan(StrictModel):
    """Structured mitigation plan and draft PO or escalation produced by the Action Agent."""

    action_type: ActionType
    approval_id: str | None = None
    po_reference: str | None = None
    estimated_total_usd: float = Field(default=0.0, ge=0.0)
    escalation_email_subject: str | None = None
    escalation_email_body: str | None = None
    mitigation_steps: list[str]
    action_summary: str


class TelemetryRecord(StrictModel):
    """Per-agent execution latency, throughput, and tool success rate persisted in SQLite."""

    telemetry_id: str
    trace_id: str
    thread_id: str
    agent_name: str
    llm_provider: str
    model_name: str
    latency_ms: float = Field(ge=0.0)
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    tokens_per_sec: float = Field(ge=0.0)
    tool_calls_total: int = Field(ge=0)
    tool_calls_succeeded: int = Field(ge=0)
    tool_call_success_rate: float = Field(ge=0.0, le=1.0)
    status: TelemetryStatus
    error_message: str | None = None
    created_at: str


class HITLInterruptPayload(StrictModel):
    """Structured payload surfaced when a drafted PO exceeds $5,000."""

    approval_id: str
    po_reference: str
    sku_id: str
    supplier_id: str
    quantity: int = Field(gt=0)
    estimated_total_usd: float = Field(gt=0.0)
    shipping_mode: ShippingMode
    threshold_usd: float = 5000.0
    reason: str


class AuditTriggerRequest(StrictModel):
    """FastAPI payload to start a supply chain audit workflow."""

    prompt: str = Field(min_length=5, max_length=1000)
    sku_id: str | None = Field(default=None)

    @field_validator("prompt", mode="after")
    @classmethod
    def _clean_prompt(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 5:
            raise ValueError("prompt must be at least 5 non-whitespace characters")
        return cleaned

    @field_validator("sku_id", mode="after")
    @classmethod
    def _check_sku_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_safe_identifier(value, "sku_id")


class ApprovalDecisionRequest(StrictModel):
    """Human decision payload to approve or reject a paused HITL purchase order."""

    decision: ApprovalAction
    reviewer_id: str = Field(min_length=2, max_length=64)
    comment: str | None = Field(default=None, max_length=500)

    @field_validator("reviewer_id", mode="after")
    @classmethod
    def _clean_reviewer(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("reviewer_id must contain at least 2 characters")
        return cleaned


class AgentStreamEvent(StrictModel):
    """Real-time SSE event payload streamed to dashboard clients."""

    event_type: StreamEventType
    thread_id: str
    trace_id: str
    agent_name: str
    message: str
    data: dict[str, Any] = Field(default_factory=dict)
    timestamp: str


class RunStatusResponse(StrictModel):
    """Full status snapshot for a workflow thread including HITL and telemetry."""

    thread_id: str
    trace_id: str
    status: WorkflowStatus
    active_agent: str
    trigger_prompt: str
    audit_findings: AuditFindings | None = None
    compliance_assessment: ComplianceAssessment | None = None
    mitigation_plan: MitigationActionPlan | None = None
    pending_approval_id: str | None = None
    hitl_interrupt_payload: HITLInterruptPayload | None = None
    telemetry: list[TelemetryRecord] = Field(default_factory=list)
    created_at: str
    updated_at: str
