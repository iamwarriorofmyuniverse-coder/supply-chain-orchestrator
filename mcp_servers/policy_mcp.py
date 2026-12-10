"""Standalone MCP server exposing CPU-native SOP policy search over Markdown docs."""

import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from pydantic import ValidationError  # noqa: E402

from mcp_servers.common import (  # noqa: E402
    build_mcp_server,
    log_tool_success,
    raise_tool_error,
)
from mcp_servers.policy_service import search_sop_policies  # noqa: E402
from shared.config import get_settings  # noqa: E402
from shared.exceptions import OrchestratorError  # noqa: E402
from shared.schemas.policy import (  # noqa: E402
    PolicyCategory,
    PolicySearchInput,
    PolicySearchResult,
)

_SERVER_NAME = "policy_mcp"

mcp = build_mcp_server(
    _SERVER_NAME,
    instructions=(
        "Search local supply chain Standard Operating Procedures (procurement limits, "
        "supplier SLA penalty clauses, and emergency air-freight rules)."
    ),
)


@mcp.tool()
async def search_company_policies(
    query: str,
    category: PolicyCategory = "ALL",
    top_k: int = 5,
) -> PolicySearchResult:
    """Search local Markdown SOP policy documents using SQLite FTS5 BM25 ranking."""
    started = time.perf_counter()
    try:
        params = PolicySearchInput(query=query, category=category, top_k=top_k)
        settings = get_settings()
        result = search_sop_policies(
            settings.sop_base_dir,
            params,
            max_file_bytes=settings.sop_max_file_bytes,
        )
    except (ValidationError, OrchestratorError) as exc:
        raise raise_tool_error(
            exc,
            server_name=_SERVER_NAME,
            tool_name="search_company_policies",
            started_at=started,
        ) from exc
    except Exception as exc:
        raise raise_tool_error(
            exc,
            server_name=_SERVER_NAME,
            tool_name="search_company_policies",
            started_at=started,
        ) from exc

    log_tool_success(
        server_name=_SERVER_NAME,
        tool_name="search_company_policies",
        started_at=started,
        category=params.category,
        total_hits=result.total_hits,
    )
    return result


if __name__ == "__main__":
    mcp.run()
