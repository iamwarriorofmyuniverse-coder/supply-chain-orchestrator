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
from agents.mcp_client import (
    MCPToolBridge,
    build_stdio_server_targets,
    unwrap_duplicate_pending_error,
)
from agents.runner import resume_approval_run, start_audit_run
from api.main import create_app
from mcp_servers.inventory_mcp import mcp as inventory_server
from mcp_servers.policy_mcp import mcp as policy_server
from scripts.seed_db import seed_enterprise_database
from shared.config import PROJECT_ROOT, Settings, get_settings
from shared.exceptions import (
    DuplicatePendingOrderError,
    LLMUnavailableError,
    MCPToolExecutionError,
)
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


@pytest.mark.integration
async def test_repeated_workflow_audit_rejects_duplicate_pending_po(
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
        first = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit SKU-IGBT-102 first run",
            sku_id="SKU-IGBT-102",
        )
        assert first.status == "AWAITING_APPROVAL"
        assert first.pending_approval_id is not None

        with pytest.raises((MCPToolExecutionError, BaseExceptionGroup)) as exc_info:
            await start_audit_run(
                graph=graph,
                mcp_bridge=bridge,
                db_path=settings.database_path,
                prompt="Audit SKU-IGBT-102 repeated run",
                sku_id="SKU-IGBT-102",
            )
        exc_val = exc_info.value
        leaf_errors: list[BaseException] = []
        stack: list[BaseException] = [exc_val]
        while stack:
            current = stack.pop()
            if isinstance(current, BaseExceptionGroup):
                stack.extend(current.exceptions)
            else:
                leaf_errors.append(current)
        assert any(
            isinstance(err, MCPToolExecutionError) and "DUPLICATE_PENDING_PO" in str(err)
            for err in leaf_errors
        )

    async with aiosqlite.connect(str(settings.database_path)) as conn:
        async with conn.execute("SELECT COUNT(*) FROM pending_approvals;") as cur:
            row = await cur.fetchone()
            assert row is not None and int(row[0]) == 1
        async with conn.execute(
            "SELECT status, approval_id FROM workflow_runs WHERE thread_id != ?;",
            (first.thread_id,),
        ) as cur:
            second_run = await cur.fetchone()
            assert second_run is not None
            assert second_run[0] == "FAILED"
            assert second_run[1] is None

    get_settings.cache_clear()


@pytest.mark.unit
async def test_api_maps_duplicate_pending_order_error_to_409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    app = create_app(settings, mcp_bridge=bridge)

    @app.get("/_test_duplicate_409")
    async def _raise_dup() -> None:
        raise DuplicatePendingOrderError(
            "Duplicate pending draft",
            details={
                "sku_id": "SKU-IGBT-102",
                "existing_approval_id": "APR-WIN1",
                "existing_po_reference": "DRAFT-PO-WIN1",
                "existing_supplier_id": "SUP-003",
            },
        )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/_test_duplicate_409")
    assert resp.status_code == 409
    assert resp.json() == {
        "code": "DUPLICATE_PENDING_PO",
        "message": "Duplicate pending draft",
        "details": {
            "sku_id": "SKU-IGBT-102",
            "existing_approval_id": "APR-WIN1",
            "existing_po_reference": "DRAFT-PO-WIN1",
            "existing_supplier_id": "SUP-003",
        },
    }
    get_settings.cache_clear()


@pytest.mark.integration
async def test_sync_audit_duplicate_returns_409_and_preserves_other_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    stdio_bridge = MCPToolBridge(build_stdio_server_targets(settings))
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=stdio_bridge, llm_router=router)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. First sync audit creates the pending PO and pauses for approval
            first = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit critical IGBT module", "sku_id": "SKU-IGBT-102"},
            )
            assert first.status_code == 200
            first_body = first.json()
            assert first_body["status"] == "AWAITING_APPROVAL"
            approval_id = first_body["pending_approval_id"]
            po_ref = first_body["mitigation_plan"]["po_reference"]
            supplier_id = first_body["compliance_assessment"]["selected_supplier_id"]

            # 2. Second sync audit returns HTTP 409 with structured duplicate details
            dup = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Repeat audit for IGBT module", "sku_id": "SKU-IGBT-102"},
            )
            assert dup.status_code == 409
            dup_body = dup.json()
            assert dup_body["code"] == "DUPLICATE_PENDING_PO"
            assert po_ref in dup_body["message"]
            assert dup_body["details"] == {
                "sku_id": "SKU-IGBT-102",
                "existing_approval_id": approval_id,
                "existing_po_reference": po_ref,
                "existing_supplier_id": supplier_id,
            }

            # 3. Unrelated MCP error (missing SKU) is NOT misclassified as HTTP 409
            missing = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit missing SKU", "sku_id": "SKU-NOPE-999"},
            )
            assert missing.status_code != 409
            assert "DUPLICATE_PENDING_PO" not in missing.text

            # 4. Async SSE duplicate-error flow still emits run_error with DUPLICATE_PENDING_PO
            async_trigger = await client.post(
                "/api/v1/audits",
                json={"prompt": "Async repeat audit for IGBT", "sku_id": "SKU-IGBT-102"},
            )
            assert async_trigger.status_code == 202
            async_thread_id = async_trigger.json()["thread_id"]
            sse_events: list[tuple[str, dict[str, object]]] = []
            async with client.stream("GET", f"/api/v1/audits/{async_thread_id}/stream") as sse:
                assert sse.status_code == 200
                cur_event = ""
                async for line in sse.aiter_lines():
                    if line.startswith("event:"):
                        cur_event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"):
                        payload = json.loads(line.split(":", 1)[1].strip())
                        sse_events.append((cur_event, payload))
                        if cur_event == "run_error":
                            break
            run_errors = [p for ev, p in sse_events if ev == "run_error"]
            assert len(run_errors) == 1
            assert "DUPLICATE_PENDING_PO" in str(run_errors[0]["message"])

    # Only 1 pending approval exists across all attempts
    async with aiosqlite.connect(str(settings.database_path)) as conn:
        async with conn.execute("SELECT COUNT(*) FROM pending_approvals;") as cur:
            row = await cur.fetchone()
            assert row is not None and int(row[0]) == 1

    # Mixed/unrelated exception groups must not be misclassified as duplicate PO
    dup_leaf = MCPToolExecutionError(
        "duplicate",
        details={
            "server_key": "inventory",
            "tool_name": "draft_purchase_order",
            "error_code": "DUPLICATE_PENDING_PO",
            "domain_message": "dup msg",
            "error_details": {"sku_id": "SKU-IGBT-102"},
        },
    )
    mixed_group = BaseExceptionGroup("mixed", [dup_leaf, RuntimeError("boom")])
    assert unwrap_duplicate_pending_error(mixed_group) is None
    assert unwrap_duplicate_pending_error(MCPToolExecutionError("transport failure")) is None

    get_settings.cache_clear()
