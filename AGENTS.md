# AGENTS.md — Engineering Rules & Architectural Guardrails

This repository implements a **production-ready, local-first MCP-Powered Multi-Agent Supply Chain & Inventory Orchestrator**, engineered specifically for CPU-only execution (Intel Core i7 11th Gen, no discrete GPU) with an optional Gemini API fallback adapter.

All contributors and coding agents **must** adhere to every rule in this document without exception.

---

## 1. Layer Boundaries & Modular Single-Responsibility Files

The codebase is strictly partitioned into independent layers. Cross-layer imports outside the allowed dependency DAG are forbidden:

```text
/frontend  ──HTTP/SSE──▶  /api  ──▶  /agents  ──MCP (stdio / Streamable HTTP)──▶  /mcp_servers
                            │            │                                              │
                            └────────────┴──────────────▶  /shared  ◀───────────────────┘
```

### Layer Responsibilities & Import Rules

| Directory | Responsibility | Allowed Internal Imports | Forbidden Imports |
| :--- | :--- | :--- | :--- |
| `/shared` | Pydantic v2 DTOs, `pydantic-settings` config, `structlog` JSON logger, typed domain exceptions, SQLite connection & DDL migrations. | Standard library, `pydantic`, `aiosqlite`, `structlog` | `/mcp_servers`, `/agents`, `/api`, `fastapi`, `langgraph`, `mcp` |
| `/mcp_servers` | Standalone official `mcp` Python SDK (`MCPServer`) tool servers (`inventory_server`, `orders_sla_server`, `sop_rag_server`). | `/shared`, `mcp`, `pypdf`, `aiosqlite` | `/agents`, `/api`, `fastapi`, `langgraph`, `langchain*` |
| `/agents` | LangGraph `StateGraph`, supervisor & specialist nodes, CPU-tuned LLM adapters (Ollama primary, Gemini fallback), native `mcp.ClientSession` tool bridge. | `/shared`, `langgraph`, `langchain*`, `mcp` client, `ollama`, `google.genai` | `/api`, `/mcp_servers` internal business modules (must call tools over MCP protocol) |
| `/api` | Thin FastAPI gateway (REST read endpoints, SSE orchestration stream, HITL approval endpoint, lifespan & DI). Zero prompt engineering or SQL business logic. | `/shared`, `/agents`, `fastapi`, `uvicorn` | Direct calls to `/mcp_servers` internals |
| `/frontend` | Next.js App Router (TypeScript strict mode), Tailwind CSS v4, shadcn/ui, Lucide icons. Consumes `/api` via typed HTTP/SSE client only. | Frontend modules (`src/*`) | Python modules, direct SQLite access, embedded API keys |
| `/tests` | Offline `pytest` unit & integration suites mirroring backend packages. | Any backend package under test | Live network/Ollama dependencies in unit tests |

### Single-Responsibility File Discipline

1. **One concern per file**: Never mix FastAPI routes, LangGraph node logic, SQLite DDL, and MCP tool handlers in the same module.
2. **Target file size**: Keep Python modules **<= 250 lines** (hard ceiling 300 lines excluding purely declarative schema definitions). Split growing modules into cohesive sub-modules.
3. **Small focused functions**: Keep functions **<= 50 lines** with shallow nesting (`<= 3` levels) and explicit early returns. Extract shared helpers rather than duplicating validation or query patterns.
4. **No wildcard imports**: `from module import *` is banned (`ruff` `F403`/`F405`). Use explicit absolute imports anchored at repository root (`from shared.logging import get_logger`).
5. **No circular imports**: Keep shared models and exceptions inside `/shared` so `/mcp_servers`, `/agents`, and `/api` form a strict DAG.

---

## 2. Strict Pydantic v2 Type Validation & Static Typing

1. **Validate every boundary**: All environment settings, SQLite row projections, MCP tool input/output payloads, LangGraph structured LLM outputs, and FastAPI request/response bodies **must** be defined as Pydantic v2 `BaseModel` classes.
2. **Strict schema configuration**:
   - Internal domain DTOs and MCP tool payloads must enforce `model_config = ConfigDict(strict=True, extra="forbid")` unless explicit coercion (e.g., ISO datetime parsing from JSON/SQLite strings) is required and documented on the field.
   - Untyped `dict[str, Any]` payloads must never cross module or MCP tool boundaries where a domain model exists.
3. **Full Python 3.11+ type annotations**:
   - Every function, method, fixture, and class attribute must carry explicit parameter and return type annotations (`-> None`, `-> list[StockAlert]`, etc.).
   - Prefer Python 3.11+ native union syntax (`str | None`, `list[str]`, `dict[str, float]`).
   - All Python packages (`/shared`, `/mcp_servers`, `/agents`, `/api`) must pass `mypy --strict` with zero errors.
4. **Explicit error handling**:
   - Bare `except:` and silent `except Exception: pass` blocks are forbidden.
   - Catch specific exceptions, wrap into typed domain errors from `/shared/exceptions.py`, attach `trace_id`, and emit a structured error log.
5. **TypeScript strictness (`/frontend`)**:
   - `tsconfig.json` must keep `"strict": true` and `"noUncheckedIndexedAccess": true`. Never use `any` for API responses; mirror backend Pydantic schemas in `/frontend/src/types/`.

---

## 3. Structured JSON Logging

1. **Centralized `structlog` configuration**: Configure `structlog` exactly once at process startup via `shared/logging.py`, outputting single-line JSON records.
2. **Log exclusively to `stderr`**:
   - **CRITICAL FOR MCP**: MCP servers running over `stdio` transport reserve `stdout` strictly for newline-delimited JSON-RPC protocol frames. Writing logs or `print()` output to `stdout` corrupts the MCP wire protocol.
   - `print()` is strictly banned outside one-off CLI seed scripts (`ruff` rule `T201` enabled across `/shared`, `/mcp_servers`, `/agents`, `/api`).
3. **Mandatory log fields**: Every structured JSON event must include:
   - `timestamp` (UTC ISO-8601)
   - `level` (`info`, `warning`, `error`, etc.)
   - `logger` (module name)
   - `event` (snake_case event identifier, e.g., `mcp_tool_executed`, `llm_fallback_triggered`)
   - Bound context where active: `trace_id`, `thread_id`, `agent_name`, `mcp_server`, `tool_name`, `duration_ms`, `llm_provider`.
4. **Log hygiene & secret redaction**: Register a `structlog` processor that automatically masks values for keys containing `api_key`, `token`, `secret`, `password`, `authorization`, or `credential` (`"***REDACTED***"`).

---

## 4. Security & Secrets Hygiene (No Hardcoded Secrets)

1. **Zero hardcoded credentials**: Never hardcode API keys, bearer tokens, passwords, signing secrets, or private endpoints anywhere in code, tests, docs, or frontend bundles.
2. **Environment-driven configuration**:
   - All secrets (`GEMINI_API_KEY`, optional `API_AUTH_TOKEN`) and runtime settings must load exclusively via `shared/config.py` (`pydantic_settings.BaseSettings`) from environment variables or an untracked `.env` file.
   - Only `.env.example` with empty/placeholder values may be committed. Never commit `.env`, `*.db`, `*.db-wal`, `*.db-shm`, or local logs.
   - Never expose `GEMINI_API_KEY` or backend secrets via `NEXT_PUBLIC_*` environment variables in `/frontend`.
3. **SQL injection prevention**: Every `aiosqlite` query must use parameterized SQL placeholders (`?` or `:param`). Never interpolate variables into SQL strings with f-strings or `.format()`.
4. **Filesystem & PDF safety**:
   - SOP ingestion in `mcp_servers/sop_rag_server.py` must canonicalize paths (`Path.resolve()`) and reject any path outside the configured `SOP_BASE_DIR` (`PathTraversalError`).
   - Enforce per-file size limits and page caps when parsing uploaded/local PDFs via `pypdf` to protect CPU/RAM on laptop hardware.

---

## 5. CPU-Only Hardware Optimization Rules (Intel i7 11th Gen, No GPU)

1. **Local LLM runtime (`Ollama`)**:
   - Primary model: `qwen2.5:3b` (Q4_K_M quantization); secondary supported model: `llama3.2:3b`.
   - Default inference options: `num_ctx <= 4096`, `temperature = 0.0` for routing/tool nodes, `num_predict <= 512`, `keep_alive = "15m"` to avoid repeated cold-loading latency on CPU.
   - Enforce bounded local LLM concurrency (`asyncio.Semaphore(1)` by default via `OLLAMA_MAX_CONCURRENCY`) so multi-agent turns do not thrash CPU cores or exhaust system RAM.
2. **Lean tool scoping per agent**:
   - Each specialist LangGraph node may bind at most **4 MCP tools**. Passing all system tools to a 3B quantized model degrades tool-selection accuracy and wastes CPU prompt-evaluation time.
   - Prefer deterministic SQLite/Python pre-checks over LLM calls whenever a calculation or threshold rule is deterministic.
3. **Gemini API fallback adapter**:
   - Encapsulated cleanly behind `agents/llm/base.py` and `agents/llm/router.py`.
   - Uses the official `google-genai` SDK (`gemini-3.8-flash` default, `gemini-3.5-flash-lite` optional) — **never** use deprecated `google-generativeai` or legacy `gemini-1.5-*` / `gemini-2.0-*` models.
   - Fallback activates only on Ollama connection failure, timeout, or exhausted structured-output validation retries, and only when `GEMINI_API_KEY` is present.
4. **Zero-GPU SQLite & SOP retrieval**:
   - Configure SQLite with `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=NORMAL;`, `PRAGMA foreign_keys=ON;`, and `PRAGMA busy_timeout=5000;`.
   - Keep operational domain tables (`data/supply_chain.db`) in a separate SQLite file from LangGraph checkpoints (`data/checkpoints.db`) to minimize write-lock contention.
   - Index Markdown and PDF SOP documents into **SQLite FTS5** (BM25 ranking) rather than loading PyTorch/CUDA or multi-GB local embedding models.

---

## 6. Mandatory Testing Rules (Every MCP Tool Tested)

1. **100% MCP Tool Test Coverage**:
   - Every function decorated with `@mcp.tool()` in `/mcp_servers` **must** have dedicated unit tests in `/tests/unit/mcp_servers/` before the tool can be considered complete.
   - Each MCP tool test suite must verify at minimum:
     1. **Happy path**: Valid Pydantic input produces a valid Pydantic output matching persisted SQLite/SOP state.
     2. **Validation error**: Invalid inputs (negative quantities, empty SKUs, malformed IDs, invalid enums) fail deterministically via Pydantic/MCP validation.
     3. **Domain constraint / failure edge case**: e.g., insufficient available inventory, unknown SKU/supplier, duplicate/invalid PO state transition, missing or malformed SOP PDF, path traversal rejection.
     4. **MCP wire safety**: Executing the tool produces **zero bytes on `stdout`** (all logs go cleanly to `stderr` as valid JSON).
2. **Offline, Deterministic CI Execution**:
   - Unit and integration tests must run completely offline on CPU using `tmp_path` SQLite databases and deterministic mock LLM adapters (`tests/conftest.py`).
   - `pytest` must never require a running Ollama daemon, internet access, or live `GEMINI_API_KEY` to pass.
3. **Minimum Coverage & Quality Gate**:
   - Maintain **>= 80% line coverage** globally (`--cov-fail-under=80`) and **100% tool coverage** across `/mcp_servers`.
   - All changes must pass before review/merge:
     ```bash
     ruff check .
     ruff format --check .
     mypy shared mcp_servers agents api
     pytest
     ```
   - Frontend changes must additionally pass inside `/frontend`:
     ```bash
     npm run lint
     npm run typecheck
     npm run build
     ```
