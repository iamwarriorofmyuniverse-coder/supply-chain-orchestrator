"""Shared pytest fixtures for isolated offline SQLite and SOP MCP testing."""

import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from scripts.seed_db import seed_enterprise_database
from shared.config import PROJECT_ROOT, get_settings
from shared.logging import configure_logging


@pytest.fixture
async def seeded_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Path, Path]]:
    """Provision an isolated seeded enterprise.db and copied SOP directory in tmp_path."""
    db_path = tmp_path / "enterprise.db"
    sop_dir = tmp_path / "sops"
    shutil.copytree(PROJECT_ROOT / "data" / "sops", sop_dir)

    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    monkeypatch.setenv("SOP_BASE_DIR", str(sop_dir))
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    get_settings.cache_clear()
    configure_logging("INFO", force=True)

    await seed_enterprise_database(db_path, reset=True)
    yield db_path, sop_dir
    get_settings.cache_clear()
