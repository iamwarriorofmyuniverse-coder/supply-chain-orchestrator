"""LangGraph state schema and node callable protocol for the orchestrator."""

import operator
from typing import Annotated, Any, Protocol, TypedDict


class OrchestratorState(TypedDict, total=False):
    """Serializable LangGraph state persisted via AsyncSqliteSaver."""

    thread_id: str
    trace_id: str
    trigger_prompt: str
    target_sku_id: str | None
    active_agent: str
    audit_findings: dict[str, Any] | None
    compliance_assessment: dict[str, Any] | None
    mitigation_plan: dict[str, Any] | None
    pending_approval_id: str | None
    estimated_total_usd: float
    requires_hitl: bool
    hitl_decision: str | None
    reviewer_id: str | None
    final_status: str
    thoughts: Annotated[list[str], operator.add]


class AgentNodeFn(Protocol):
    """Typed async LangGraph node signature preserving the 'state' parameter name."""

    async def __call__(self, state: OrchestratorState) -> dict[str, Any]:
        """Execute one LangGraph state transition step."""
        ...
