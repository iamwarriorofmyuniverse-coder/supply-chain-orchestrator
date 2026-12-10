"""Health probe endpoint checking SQLite, Ollama, and Gemini configuration."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from api.dependencies import AppRuntime, get_runtime
from shared.db import open_sqlite_connection

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check(
    runtime: Annotated[AppRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Return service health for SQLite, local Ollama, and Gemini fallback readiness."""
    db_ok = False
    async with open_sqlite_connection(runtime.settings.database_path) as conn:
        async with conn.execute("SELECT 1;") as cur:
            row = await cur.fetchone()
            db_ok = row is not None

    ollama_ok = bool(await runtime.ollama_health_fn())
    return {
        "status": "ok" if db_ok else "degraded",
        "sqlite_connected": db_ok,
        "ollama_reachable": ollama_ok,
        "ollama_model": runtime.settings.ollama_model,
        "gemini_fallback_configured": runtime.gemini_configured,
        "gemini_model": runtime.settings.gemini_model,
    }
