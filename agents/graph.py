"""LangGraph StateGraph assembly for Auditor -> Compliance -> Action -> HITL."""

from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from agents.llm.router import LLMRouter
from agents.mcp_client import EventEmitter, MCPToolBridge
from agents.nodes import (
    make_action_node,
    make_auditor_node,
    make_compliance_node,
    make_hitl_gate_node,
)
from agents.state import OrchestratorState


def _route_after_action(state: OrchestratorState) -> str:
    if state.get("requires_hitl", False):
        return "hitl_gate"
    return END


def build_supply_chain_graph(
    *,
    checkpointer: AsyncSqliteSaver,
    mcp_bridge: MCPToolBridge,
    llm_router: LLMRouter,
    db_path: Path,
    emitter: EventEmitter | None = None,
) -> Any:
    """Compile the Auditor -> Compliance -> Action -> HITL StateGraph."""
    builder = StateGraph(OrchestratorState)
    builder.add_node(
        "auditor",
        make_auditor_node(
            mcp_bridge=mcp_bridge, llm_router=llm_router, db_path=db_path, emitter=emitter
        ),
    )
    builder.add_node(
        "compliance",
        make_compliance_node(
            mcp_bridge=mcp_bridge, llm_router=llm_router, db_path=db_path, emitter=emitter
        ),
    )
    builder.add_node(
        "action",
        make_action_node(
            mcp_bridge=mcp_bridge, llm_router=llm_router, db_path=db_path, emitter=emitter
        ),
    )
    builder.add_node(
        "hitl_gate",
        make_hitl_gate_node(db_path=db_path, emitter=emitter),
    )

    builder.add_edge(START, "auditor")
    builder.add_edge("auditor", "compliance")
    builder.add_edge("compliance", "action")
    builder.add_conditional_edges(
        "action",
        _route_after_action,
        {"hitl_gate": "hitl_gate", END: END},
    )
    builder.add_edge("hitl_gate", END)
    return builder.compile(checkpointer=checkpointer)
