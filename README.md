# MCP-Powered Multi-Agent Supply Chain & Inventory Orchestrator

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/iamwarriorofmyuniverse-coder/supply-chain-orchestrator?quickstart=1)
[![CI](https://github.com/iamwarriorofmyuniverse-coder/supply-chain-orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/iamwarriorofmyuniverse-coder/supply-chain-orchestrator/actions/workflows/ci.yml)
[![Publish GHCR Containers](https://github.com/iamwarriorofmyuniverse-coder/supply-chain-orchestrator/actions/workflows/ghcr.yml/badge.svg)](https://github.com/iamwarriorofmyuniverse-coder/supply-chain-orchestrator/actions/workflows/ghcr.yml)

A production-ready, local-first multi-agent supply chain control tower engineered for **CPU-only laptops (Intel Core i7 11th Gen, no dedicated GPU)** and **zero-external-account GitHub execution**. It pairs isolated **Model Context Protocol (MCP)** tool servers with a **LangGraph** state machine, **SQLite WAL + FTS5**, **Ollama** (`qwen2.5:3b` / `llama3.2:3b`) with a **Gemini API** fallback adapter, a **FastAPI** SSE backend, and a **Next.js App Router** dashboard with same-origin REST + SSE proxying.

---

## Run Directly Through GitHub (Zero External Cloud Accounts)

1. **1-Click Live Cloud App in Browser (GitHub Codespaces):**
   - Click **[Open in GitHub Codespaces](https://codespaces.new/iamwarriorofmyuniverse-coder/supply-chain-orchestrator?quickstart=1)** (or **Code -> Codespaces -> Create codespace on main**).
   - GitHub Free personal accounts include **120 core-hours/month** and **15 GB storage**.
   - [.devcontainer/setup.sh](.devcontainer/setup.sh) installs Python + Node dependencies, seeds `data/enterprise.db`, and builds the frontend; [.devcontainer/start.sh](.devcontainer/start.sh) launches FastAPI (`:8000`) and Next.js (`:3000`) automatically and opens port `3000` preview.
   - All browser REST and SSE requests stream same-origin through Next.js (`/backend/*` -> `127.0.0.1:8000`), so **only port `3000` needs to be opened**—zero CORS issues on `*.app.github.dev`.
   - *(Why not GitHub Pages alone? GitHub Pages only serves static HTML/JS and cannot execute Python `FastAPI`, `stdio` MCP subprocesses, or `SQLite`; GitHub Codespaces runs the full stack natively inside GitHub.)*
2. **One-Command Local Clone (`git clone`):**
   ```bash
   git clone https://github.com/iamwarriorofmyuniverse-coder/supply-chain-orchestrator.git
   cd supply-chain-orchestrator
   ./scripts/run_local.sh        # macOS / Linux
   # .\scripts\run_local.ps1     # Windows PowerShell
   ```
3. **GitHub Container Registry (`ghcr.io`):**
   Pushing to `main` publishes multi-arch (`linux/amd64`, `linux/arm64`) public Docker images via [ghcr.yml](.github/workflows/ghcr.yml):
   - `ghcr.io/iamwarriorofmyuniverse-coder/supply-chain-orchestrator/backend:latest`
   - `ghcr.io/iamwarriorofmyuniverse-coder/supply-chain-orchestrator/frontend:latest`
4. **Permanent 24/7 Free Public URL (Oracle Cloud Always Free):**
   See [deploy/oci/README.md](deploy/oci/README.md) for the single-command `VM.Standard.A1.Flex` (`2 OCPUs`, `12 GB RAM`, persistent SQLite + automatic Caddy HTTPS + optional Ollama) deployment guide.

---

## Architecture

```mermaid
flowchart LR
    UI["Next.js 16 Control Tower (/frontend)\nApp Router · Tailwind v4 · shadcn/ui"] -->|REST + SSE| API["FastAPI Gateway (/api/main.py)\nLifespan · Trace Middleware · EventBus"]
    API -->|Audit / HITL Resume| LG["LangGraph Orchestrator (/agents)\nAuditor -> Compliance -> Action -> HITL Gate"]
    API -->|Dashboard Reads| DB[("SQLite WAL\ndata/enterprise.db")]
    LG -->|Primary CPU Runtime| OLL["Ollama Local Runtime\nqwen2.5:3b (Semaphore=1)"]
    LG -->|Clean Fallback| GEM["Gemini API Adapter\ngemini-3.8-flash"]
    LG -->|MCP stdio| MCP1["MCP: inventory_mcp.py\nStock · Delays · Urgency · Draft PO"]
    LG -->|MCP stdio| MCP2["MCP: policy_mcp.py\nSOP FTS5 BM25 Policy Search"]
    MCP1 --> DB
    MCP2 --> SOPS[("Markdown SOPs\ndata/sops/*.md")]
    LG --> CP[("SQLite Checkpointer\ndata/checkpoints.db")]
```

---

## Project Structure

- `shared/` — Strict Pydantic v2 DTOs (`schemas/`), `pydantic-settings` configuration (`config.py`), stderr-only `structlog` JSON logger with secret scrubbing (`logging.py`), typed domain exceptions (`exceptions.py`), and async SQLite WAL connection + DDL migrations (`db/`).
- `mcp_servers/` — Standalone official `mcp` v2 (`MCPServer`) servers:
  - `inventory_mcp.py`: `check_stock_levels`, `get_delayed_shipments`, `calculate_reorder_urgency`, and `draft_purchase_order` (writes exclusively to `pending_approvals`).
  - `policy_mcp.py`: `search_company_policies` backed by path-traversal-safe Markdown parsing and sanitized SQLite FTS5 BM25 search.
- `agents/` — LangGraph `StateGraph` (`auditor`, `compliance`, `action`, `hitl_gate`), `LLMRouter` (Ollama primary -> Gemini fallback -> deterministic guardrail), `MCPToolBridge`, and SQLite step telemetry (`agent_telemetry`).
- `api/` — Thin FastAPI REST + Server-Sent Events (SSE) server exposing `/health`, `/api/v1/inventory`, `/api/v1/shipments/delayed`, `/api/v1/approvals`, `/api/v1/telemetry`, `/api/v1/sops`, `/api/v1/audits`, `/api/v1/audits/{thread_id}/stream`, and `/api/v1/approvals/{thread_id}/decision`.
- `frontend/` — Next.js App Router dashboard with Live Agent Trace Panel, Human-in-the-Loop Approval Queue (`> $5,000` guardrail), AI FinOps & Telemetry Bar, and Operations Ledger.
- `scripts/` — `seed_db.py` populating 50 realistic supply-chain records into `data/enterprise.db`.
- `tests/` — Offline `pytest` suite (`test_mcp_servers.py`, `test_workflow.py`) verifying SQL injection safety, SOP compliance, HITL interrupts, SSE streaming, and MCP `stdio` roundtrips.

---

## Local Setup

### 1. Backend & MCP Servers (Python 3.11+)

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
python scripts/seed_db.py
```

Optional local LLM setup via [Ollama](https://ollama.com):

```bash
ollama pull qwen2.5:3b
```

Start the FastAPI backend:

```bash
uvicorn api.main:app --host 127.0.0.1 --port 8000
```

### 2. Frontend Control Tower (Node 20+)

```bash
cd frontend
npm install
npm run build
npm run start
```

Open `http://localhost:3000`.

### 3. Docker Compose (Full Stack)

```bash
docker compose up --build
```

- Frontend Dashboard: `http://localhost:3000`
- FastAPI Docs & Health: `http://localhost:8000/docs`, `http://localhost:8000/health`

### 4. GitHub Actions CI

Pushes and pull requests to `main` run [ci.yml](.github/workflows/ci.yml) automatically across both stacks:
- **Backend:** `ruff format --check .`, `ruff check .`, `mypy --strict`, `scripts/seed_db.py`, and `pytest -v`.
- **Frontend:** `npm ci`, `npm run lint`, `npm run typecheck`, and `npm run build`.

---

## Verification & Quality Gates

```bash
ruff check .
ruff format --check .
mypy shared mcp_servers agents api scripts tests
pytest -v

cd frontend
npm run lint
npm run typecheck
npm run build
```

---

## CPU-Only Hardware Benchmark & Optimization Notes (Intel i7 11th Gen)

- **Zero-GPU SOP Retrieval**: Instead of loading 1–2 GB PyTorch embedding models, `policy_mcp.py` chunks local Markdown SOPs into an ephemeral SQLite FTS5 virtual table (`porter unicode61`) for sub-10 ms BM25 retrieval.
- **Quantized Context Discipline**: Ollama runs `qwen2.5:3b` (`Q4_K_M`, ~1.9 GB RAM) with `num_ctx=4096`, `num_predict=512`, `temperature=0.0`, `keep_alive="15m"`, and an `asyncio.Semaphore(1)` concurrency lock to prevent multi-core CPU thread thrashing.
- **Persistent MCP Subprocess Sessions**: `MCPToolBridge.open_sessions()` keeps `inventory_mcp` and `policy_mcp` `stdio` pipes warm for the entire graph execution rather than respawning Python on every tool call.
- **SQLite WAL Isolation**: Operational state (`data/enterprise.db`) and LangGraph checkpoints (`data/checkpoints.db`) run in separate WAL-mode SQLite databases (`busy_timeout=5000`) to avoid write-lock contention.
- **Observed Offline Test Suite Timing**: The full 17-test offline suite (including `stdio` MCP subprocess handshakes and FastAPI SSE + HITL roundtrips) passes on CPU (`89.40%` statement coverage) with `$0.00` cloud API spend.
