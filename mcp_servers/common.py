"""Shared MCPServer bootstrap, Pydantic error wrapping, and stderr telemetry helpers."""

import json
import time
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from shared.config import get_settings
from shared.exceptions import DuplicatePendingOrderError, OrchestratorError
from shared.logging import configure_logging, get_logger


def build_mcp_server(name: str, instructions: str) -> MCPServer:
    """Configure stderr JSON logging and construct a typed MCPServer instance."""
    settings = get_settings()
    configure_logging(settings.log_level)
    return MCPServer(name=name, instructions=instructions)


def raise_tool_error(
    exc: Exception,
    *,
    server_name: str,
    tool_name: str,
    started_at: float,
) -> ToolError:
    """Log structured failure details to stderr and return a protocol-safe ToolError."""
    logger = get_logger(f"mcp_servers.{server_name}")
    duration_ms = round((time.perf_counter() - started_at) * 1000.0, 2)

    if isinstance(exc, ValidationError):
        detail_msg = "; ".join(err["msg"] for err in exc.errors())
        logger.warning(
            "mcp_tool_validation_failed",
            mcp_server=server_name,
            tool_name=tool_name,
            error_code="VALIDATION_ERROR",
            duration_ms=duration_ms,
            error_detail=detail_msg,
        )
        return ToolError(f"Invalid parameters for {tool_name}: {detail_msg}")

    if isinstance(exc, OrchestratorError):
        logger.warning(
            "mcp_tool_domain_error",
            mcp_server=server_name,
            tool_name=tool_name,
            error_code=exc.code,
            duration_ms=duration_ms,
            error_detail=exc.message,
        )
        if isinstance(exc, DuplicatePendingOrderError) and exc.details:
            details_json = json.dumps(exc.details, sort_keys=True)
            return ToolError(f"[{exc.code}] {exc.message} | DETAILS={details_json}")
        return ToolError(f"[{exc.code}] {exc.message}")

    logger.error(
        "mcp_tool_unexpected_error",
        mcp_server=server_name,
        tool_name=tool_name,
        error_code="INTERNAL_ERROR",
        duration_ms=duration_ms,
        error_type=type(exc).__name__,
    )
    return ToolError(f"Internal error executing {tool_name}: {type(exc).__name__}")


def log_tool_success(
    *,
    server_name: str,
    tool_name: str,
    started_at: float,
    **extra: Any,
) -> None:
    """Emit structured JSON completion telemetry to stderr."""
    logger = get_logger(f"mcp_servers.{server_name}")
    duration_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
    logger.info(
        "mcp_tool_executed",
        mcp_server=server_name,
        tool_name=tool_name,
        duration_ms=duration_ms,
        **extra,
    )
