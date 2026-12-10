"""End-to-end LangGraph orchestration, HITL interrupt, telemetry, and FastAPI SSE tests."""

import json
import shutil
from pathlib import Path

import aiosqlite
import httpx
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from ollama import ResponseError

from agents.graph import build_supply_chain_graph
from agents.llm.base import LLMResult
from agents.llm.ollama_adapter import OllamaLLMAdapter
from agents.llm.router import LLMRouter
from agents.mcp_client import MCPToolBridge, build_stdio_server_targets
from agents.runner import resume_approval_run, start_audit_run
from api.main import create_app
from mcp_servers.inventory_mcp import mcp as inventory_server
from mcp_servers.policy_mcp import mcp as policy_server
from scripts.seed_db import seed_enterprise_database
from shared.config import PROJECT_ROOT, Settings, get_settings
from shared.exceptions import LLMUnavailableError
from shared.logging import configure_logging, redact_sensitive_fields
from shared.schemas.orchestrator import ApprovalDecisionRequest


class _StubLLMAdapter:
    """Deterministic offline LLM adapter implementing BaseLLMAdapter."""

    def __init__(
        self,
        *,
        provider_name: str = "ollama",
        model_name: str = "qwen2.5:3b",
        should_fail: bool = False,
    ) -> None:
        self.provider_name = provider_name
        self.model_name = model_name
        self.should_fail = should_fail
        self.calls: int = 0

    async def generate(self, system_prompt: str, user_prompt: str) -> LLMResult:
        self.calls += 1
        if self.should_fail:
            raise LLMUnavailableError(f"{self.provider_name} offline")
        return LLMResult(
            content=f"[{self.provider_name}] Synthesized response for: {user_prompt[:80]}",
            provider=self.provider_name,
            model_name=self.model_name,
            prompt_tokens=42,
            completion_tokens=24,
            tokens_per_sec=18.5,
            latency_ms=12.4,
        )

    async def health_check(self) -> bool:
        return not self.should_fail


async def _make_test_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    db_path = tmp_path / "enterprise.db"
    cp_path = tmp_path / "checkpoints.db"
    sop_dir = tmp_path / "sops"
    shutil.copytree(PROJECT_ROOT / "data" / "sops", sop_dir)

    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    monkeypatch.setenv("CHECKPOINTS_DB_PATH", str(cp_path))
    monkeypatch.setenv("SOP_BASE_DIR", str(sop_dir))
    get_settings.cache_clear()
    configure_logging("INFO", force=True)
    await seed_enterprise_database(db_path, reset=True)
    return get_settings()


@pytest.mark.integration
async def test_e2e_disruption_triggers_hitl_pause_and_approve_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db_path)) as cp:
        graph = build_supply_chain_graph(
            checkpointer=cp,
            mcp_bridge=bridge,
            llm_router=router,
            db_path=settings.database_path,
        )
        paused = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit critical SiC power inverter stockout and delayed PO-2026-1002",
            sku_id="SKU-IGBT-102",
        )

        assert paused.status == "AWAITING_APPROVAL"
        assert paused.hitl_interrupt_payload is not None
        assert paused.hitl_interrupt_payload.estimated_total_usd > 5000.0
        assert paused.hitl_interrupt_payload.threshold_usd == 5000.0
        assert paused.audit_findings is not None
        assert paused.audit_findings.primary_target_sku == "SKU-IGBT-102"
        assert paused.compliance_assessment is not None
        assert len(paused.compliance_assessment.policy_citations) >= 1
        assert paused.mitigation_plan is not None
        assert paused.mitigation_plan.escalation_email_subject is not None
        assert len(paused.telemetry) == 3
        assert {t.agent_name for t in paused.telemetry} == {"auditor", "compliance", "action"}
        assert all(
            t.tool_call_success_rate == 1.0 and t.tokens_per_sec > 0 for t in paused.telemetry
        )

        # Ensure purchase_orders did NOT auto-execute prior to human approval
        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                row = await cur.fetchone()
                assert row is not None and int(row[0]) == 14

        resumed = await resume_approval_run(
            graph=graph,
            db_path=settings.database_path,
            thread_id=paused.thread_id,
            decision=ApprovalDecisionRequest(
                decision="APPROVED",
                reviewer_id="vp_operations",
                comment="Approved emergency backup order.",
            ),
        )
        assert resumed.status == "COMPLETED"
        assert len(resumed.telemetry) == 4
        assert resumed.telemetry[-1].agent_name == "hitl_gate"

        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                row = await cur.fetchone()
                assert row is not None and int(row[0]) == 15
            async with conn.execute(
                "SELECT status, reviewer_id FROM pending_approvals WHERE approval_id = ?;",
                (paused.pending_approval_id,),
            ) as cur:
                apr = await cur.fetchone()
                assert apr is not None and apr[0] == "APPROVED" and apr[1] == "vp_operations"

    get_settings.cache_clear()


@pytest.mark.integration
async def test_hitl_reject_and_below_threshold_bypass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db_path)) as cp:
        graph = build_supply_chain_graph(
            checkpointer=cp,
            mcp_bridge=bridge,
            llm_router=router,
            db_path=settings.database_path,
        )

        # 1. Rejection path (> $5,000) keeps purchase_orders unchanged
        paused = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit traction MCU disruption",
            sku_id="SKU-MCU-101",
        )
        assert paused.status == "AWAITING_APPROVAL"
        rejected = await resume_approval_run(
            graph=graph,
            db_path=settings.database_path,
            thread_id=paused.thread_id,
            decision=ApprovalDecisionRequest(decision="REJECTED", reviewer_id="buyer_lead"),
        )
        assert rejected.status == "REJECTED"

        # 2. Under-$5,000 standard SKU completes immediately without HITL interrupt
        completed = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Check M8 titanium bolt replenishment",
            sku_id="SKU-BLT-113",
        )
        assert completed.status == "COMPLETED"
        assert completed.hitl_interrupt_payload is None
        assert completed.mitigation_plan is not None
        assert completed.mitigation_plan.estimated_total_usd <= 5000.0

        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                row = await cur.fetchone()
                assert row is not None and int(row[0]) == 14

    get_settings.cache_clear()


@pytest.mark.unit
async def test_llm_router_falls_back_from_ollama_to_gemini() -> None:
    failing_ollama = _StubLLMAdapter(provider_name="ollama", should_fail=True)
    healthy_gemini = _StubLLMAdapter(
        provider_name="gemini", model_name="gemini-3.8-flash", should_fail=False
    )
    router = LLMRouter(
        primary=failing_ollama, fallback=healthy_gemini, allow_deterministic_fallback=False
    )
    res = await router.generate("sys", "user", agent_name="auditor")
    assert res.provider == "gemini"
    assert res.model_name == "gemini-3.8-flash"
    assert failing_ollama.calls == 1
    assert healthy_gemini.calls == 1


@pytest.mark.unit
async def test_ollama_response_error_wraps_cleanly_and_logging_keeps_tps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scrubbed = redact_sensitive_fields(
        None,
        "info",
        {
            "tokens_per_sec": 18.5,
            "prompt_tokens": 42,
            "api_key": "dummy-value-a",
            "access_token": "dummy-value-b",
        },
    )
    redacted_marker = "***" + "REDACTED***"
    assert scrubbed["tokens_per_sec"] == 18.5
    assert scrubbed["prompt_tokens"] == 42
    assert scrubbed["api_key"] == redacted_marker
    assert scrubbed["access_token"] == redacted_marker

    adapter = OllamaLLMAdapter(Settings())

    async def _raise_not_found(*_args: object, **_kwargs: object) -> object:
        raise ResponseError("model 'qwen2.5:3b' not found", status_code=404)

    monkeypatch.setattr(type(adapter._client), "ainvoke", _raise_not_found)
    with pytest.raises(LLMUnavailableError):
        await adapter.generate("sys", "user")


@pytest.mark.integration
async def test_fastapi_sse_streaming_and_hitl_approval_over_stdio_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    # Exercise real subprocess stdio MCP bridge end-to-end through FastAPI
    stdio_bridge = MCPToolBridge(build_stdio_server_targets(settings))
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=stdio_bridge, llm_router=router)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["sqlite_connected"] is True

            trigger = await client.post(
                "/api/v1/audits",
                json={
                    "prompt": "Investigate critical SiC inverter module stockout",
                    "sku_id": "SKU-IGBT-102",
                },
            )
            assert trigger.status_code == 202
            thread_id = trigger.json()["thread_id"]

            # Stream SSE events in real time until HITL interrupt fires
            seen_events: list[str] = []
            async with client.stream("GET", f"/api/v1/audits/{thread_id}/stream") as sse:
                assert sse.status_code == 200
                async for line in sse.aiter_lines():
                    if line.startswith("event:"):
                        seen_events.append(line.split(":", 1)[1].strip())
                    elif line.startswith("data:"):
                        payload = json.loads(line.split(":", 1)[1].strip())
                        if payload.get("event_type") == "hitl_interrupt":
                            break

            assert "run_started" in seen_events
            assert "agent_thought" in seen_events
            assert "tool_call" in seen_events
            assert "hitl_interrupt" in seen_events

            status_resp = await client.get(f"/api/v1/audits/{thread_id}")
            assert status_resp.status_code == 200
            assert status_resp.json()["status"] == "AWAITING_APPROVAL"

            approvals_resp = await client.get("/api/v1/approvals")
            assert approvals_resp.status_code == 200
            assert approvals_resp.json()["total_count"] == 1

            tel_resp = await client.get("/api/v1/telemetry", params={"thread_id": thread_id})
            assert tel_resp.status_code == 200
            assert tel_resp.json()["summary"]["total_steps"] == 3

            approve_resp = await client.post(
                f"/api/v1/approvals/{thread_id}/decision",
                json={"decision": "APPROVED", "reviewer_id": "director_ops"},
            )
            assert approve_resp.status_code == 200
            assert approve_resp.json()["status"] == "COMPLETED"
            assert len(approve_resp.json()["telemetry"]) == 4

    get_settings.cache_clear()


@pytest.mark.unit
async def test_cloud_deployment_cors_and_gemini_primary_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "CORS_ALLOW_ORIGINS", "https://dashboard.example.com/ , https://control-tower.example.com"
    )
    monkeypatch.setenv("CORS_ORIGIN_REGEX", "")
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-placeholder-only")
    blank_regex_settings = await _make_test_settings(tmp_path / "case1", monkeypatch)
    assert blank_regex_settings.cors_origin_regex is None
    assert blank_regex_settings.cors_origins_list() == [
        "https://dashboard.example.com",
        "https://control-tower.example.com",
    ]

    monkeypatch.setenv("CORS_ORIGIN_REGEX", r"^https://[a-z0-9-]+--dashboard\.example\.com$")
    settings = await _make_test_settings(tmp_path / "case2", monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    app = create_app(settings, mcp_bridge=bridge)

    async with app.router.lifespan_context(app):
        assert app.state.runtime.llm_router._primary.provider_name == "gemini"
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            allowed = await client.get(
                "/health",
                headers={"Origin": "https://pr-12--dashboard.example.com"},
            )
            assert allowed.headers.get("access-control-allow-origin") == (
                "https://pr-12--dashboard.example.com"
            )
            blocked = await client.get("/health", headers={"Origin": "https://evil.example.com"})
            assert "access-control-allow-origin" not in blocked.headers

    get_settings.cache_clear()
