"""FastAPI runtime state container and dependency injection helpers."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from agents.llm.router import LLMRouter
from agents.mcp_client import MCPToolBridge
from agents.runner import ThreadLockRegistry
from api.event_bus import RunEventBus
from shared.config import Settings


@dataclass
class AppRuntime:
    """Shared application services managed by FastAPI lifespan."""

    settings: Settings
    mcp_bridge: MCPToolBridge
    llm_router: LLMRouter
    event_bus: RunEventBus
    graph: Any
    ollama_health_fn: Any
    gemini_configured: bool
    resume_locks: ThreadLockRegistry = field(default_factory=ThreadLockRegistry)
    background_tasks: set[asyncio.Task[Any]] = field(default_factory=set)


def get_runtime(request: Request) -> AppRuntime:
    """Extract AppRuntime from FastAPI app.state."""
    runtime: AppRuntime = request.app.state.runtime
    return runtime
