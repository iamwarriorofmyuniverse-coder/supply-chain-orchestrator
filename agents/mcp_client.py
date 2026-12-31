"""Stateless, concurrency-safe MCP client bridge connecting agents to MCP servers."""

import json
import os
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from mcp import Client, StdioServerParameters
from mcp.server import MCPServer

from shared.config import PROJECT_ROOT, Settings
from shared.exceptions import DuplicatePendingOrderError, MCPToolExecutionError
from shared.logging import get_logger
from shared.schemas.orchestrator import AgentStreamEvent

MCPServerTarget = MCPServer | StdioServerParameters
EventEmitter = Callable[[AgentStreamEvent], Awaitable[None]]


@dataclass
class StepToolMetrics:
    """Mutable per-step tool invocation counters for telemetry calculation."""

    total: int = 0
    succeeded: int = 0

    @property
    def success_rate(self) -> float:
        """Return ratio of succeeded tool calls in [0.0, 1.0]."""
        if self.total == 0:
            return 1.0
        return round(self.succeeded / self.total, 4)


def build_stdio_server_targets(
    settings: Settings,
    *,
    inventory_script: Path | None = None,
    policy_script: Path | None = None,
) -> dict[str, StdioServerParameters]:
    """Create StdioServerParameters for inventory_mcp and policy_mcp subprocesses."""
    env = {
        **os.environ,
        "DATABASE_PATH": str(settings.database_path),
        "SOP_BASE_DIR": str(settings.sop_base_dir),
        "LOG_LEVEL": settings.log_level,
    }
    inv_path = inventory_script or (PROJECT_ROOT / "mcp_servers" / "inventory_mcp.py")
    pol_path = policy_script or (PROJECT_ROOT / "mcp_servers" / "policy_mcp.py")
    return {
        "inventory": StdioServerParameters(command=sys.executable, args=[str(inv_path)], env=env),
        "policy": StdioServerParameters(command=sys.executable, args=[str(pol_path)], env=env),
    }


_DUPLICATE_PO_PATTERN = re.compile(
    r"\[DUPLICATE_PENDING_PO\]\s*(?P<msg>.+?)(?:\s*\|\s*DETAILS=(?P<details>\{.*\}))?$",
    re.DOTALL,
)


def _parse_duplicate_pending_tool_error(err_msg: str) -> tuple[str, dict[str, Any]] | None:
    """Extract clean message and structured JSON details from a DUPLICATE_PENDING_PO MCP error."""
    match = _DUPLICATE_PO_PATTERN.search(err_msg)
    if match is None:
        return None
    domain_msg = match.group("msg").strip()
    raw_details = match.group("details")
    parsed_details: dict[str, Any] = {}
    if raw_details:
        try:
            loaded = json.loads(raw_details)
            if isinstance(loaded, dict):
                parsed_details = loaded
        except json.JSONDecodeError:
            parsed_details = {}
    return domain_msg, parsed_details


def unwrap_duplicate_pending_error(exc: BaseException) -> DuplicatePendingOrderError | None:
    """Return a DuplicatePendingOrderError only when every leaf in exc is a DUPLICATE_PENDING_PO error."""
    leaves: list[BaseException] = []
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        else:
            leaves.append(current)

    if not leaves:
        return None

    matched: DuplicatePendingOrderError | None = None
    for leaf in leaves:
        if isinstance(leaf, DuplicatePendingOrderError):
            matched = matched or leaf
            continue
        if (
            isinstance(leaf, MCPToolExecutionError)
            and leaf.details.get("error_code") == "DUPLICATE_PENDING_PO"
        ):
            raw_details = leaf.details.get("error_details")
            details = dict(raw_details) if isinstance(raw_details, dict) else {}
            domain_msg = str(leaf.details.get("domain_message") or leaf.message)
            matched = matched or DuplicatePendingOrderError(domain_msg, details=details)
            continue
        return None
    return matched


def _extract_result_payload(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return dict(structured)
    content = getattr(result, "content", []) or []
    if content:
        text = getattr(content[0], "text", str(content[0]))
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {"raw_text": text}
    return {}


class MCPToolBridge:
    """Executes typed tool calls against inventory_mcp and policy_mcp over MCP."""

    def __init__(self, targets: Mapping[str, MCPServerTarget]) -> None:
        self._targets = dict(targets)
        self._active_clients: ContextVar[dict[str, Client] | None] = ContextVar(
            f"mcp_active_clients_{uuid4().hex}",
            default=None,
        )
        self._logger = get_logger("agents.mcp_client")

    @asynccontextmanager
    async def open_sessions(self) -> AsyncIterator[None]:
        """Keep task-scoped MCP client sessions open for the duration of an orchestrator task."""
        async with AsyncExitStack() as stack:
            opened: dict[str, Client] = {}
            for key, target in self._targets.items():
                client = await stack.enter_async_context(Client(target))
                opened[key] = client
            token = self._active_clients.set(opened)
            try:
                yield
            finally:
                self._active_clients.reset(token)

    async def call_tool(
        self,
        server_key: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        metrics: StepToolMetrics,
        thread_id: str,
        trace_id: str,
        agent_name: str,
        emitter: EventEmitter | None = None,
    ) -> dict[str, Any]:
        """Invoke a single MCP tool, track success rate, and emit live SSE telemetry."""
        if server_key not in self._targets:
            raise MCPToolExecutionError(
                f"Unknown MCP server target '{server_key}'.",
                details={"server_key": server_key, "tool_name": tool_name},
            )

        metrics.total += 1
        try:
            active_clients = self._active_clients.get()
            active_client = active_clients.get(server_key) if active_clients is not None else None
            if active_client is not None:
                result = await active_client.call_tool(tool_name, arguments)
            else:
                async with Client(self._targets[server_key]) as client:
                    result = await client.call_tool(tool_name, arguments)
        except Exception as exc:
            self._logger.error(
                "mcp_bridge_transport_error",
                trace_id=trace_id,
                thread_id=thread_id,
                agent_name=agent_name,
                mcp_server=server_key,
                tool_name=tool_name,
                error=str(exc),
            )
            await _safe_emit(
                emitter,
                AgentStreamEvent(
                    event_type="tool_call",
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name=agent_name,
                    message=f"MCP tool '{tool_name}' failed: {exc}",
                    data={"server": server_key, "tool": tool_name, "success": False},
                    timestamp=datetime.now(UTC).isoformat(),
                ),
            )
            raise MCPToolExecutionError(
                f"MCP tool '{tool_name}' transport error: {exc}",
                details={"server_key": server_key, "tool_name": tool_name},
            ) from exc

        if getattr(result, "is_error", False):
            err_blocks = getattr(result, "content", []) or []
            err_msg = str(getattr(err_blocks[0], "text", err_blocks[0])) if err_blocks else "error"
            self._logger.warning(
                "mcp_bridge_tool_rejected",
                trace_id=trace_id,
                thread_id=thread_id,
                agent_name=agent_name,
                mcp_server=server_key,
                tool_name=tool_name,
                error=err_msg,
            )
            await _safe_emit(
                emitter,
                AgentStreamEvent(
                    event_type="tool_call",
                    thread_id=thread_id,
                    trace_id=trace_id,
                    agent_name=agent_name,
                    message=f"MCP tool '{tool_name}' returned error: {err_msg}",
                    data={"server": server_key, "tool": tool_name, "success": False},
                    timestamp=datetime.now(UTC).isoformat(),
                ),
            )
            err_details: dict[str, Any] = {"server_key": server_key, "tool_name": tool_name}
            parsed_dup = _parse_duplicate_pending_tool_error(err_msg)
            if parsed_dup is not None:
                domain_msg, dup_details = parsed_dup
                err_details["error_code"] = "DUPLICATE_PENDING_PO"
                err_details["domain_message"] = domain_msg
                err_details["error_details"] = dup_details
            raise MCPToolExecutionError(err_msg, details=err_details)

        metrics.succeeded += 1
        payload = _extract_result_payload(result)
        await _safe_emit(
            emitter,
            AgentStreamEvent(
                event_type="tool_call",
                thread_id=thread_id,
                trace_id=trace_id,
                agent_name=agent_name,
                message=f"Executed {server_key}.{tool_name}",
                data={"server": server_key, "tool": tool_name, "success": True},
                timestamp=datetime.now(UTC).isoformat(),
            ),
        )
        return payload


async def _safe_emit(emitter: EventEmitter | None, event: AgentStreamEvent) -> None:
    if emitter is not None:
        await emitter(event)
