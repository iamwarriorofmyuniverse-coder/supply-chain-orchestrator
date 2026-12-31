"""End-to-end LangGraph orchestration, HITL interrupt, telemetry, and FastAPI SSE tests."""

import asyncio
import json
import shutil
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import aiosqlite
import httpx
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from ollama import ResponseError

import agents.nodes.hitl_gate as hitl_gate_module
from agents.graph import build_supply_chain_graph
from agents.llm.base import LLMResult
from agents.llm.ollama_adapter import OllamaLLMAdapter
from agents.llm.router import LLMRouter
from agents.mcp_client import (
    MCPToolBridge,
    build_stdio_server_targets,
    unwrap_duplicate_pending_error,
)
from agents.recovery import reconcile_workflows
from agents.runner import ThreadLockRegistry, resume_approval_run, start_audit_run
from api.event_bus import RunEventBus
from api.main import create_app
from mcp_servers.inventory_mcp import mcp as inventory_server
from mcp_servers.policy_mcp import mcp as policy_server
from scripts.seed_db import seed_enterprise_database
from shared.config import PROJECT_ROOT, Settings, get_settings
from shared.exceptions import (
    ApprovalConflictError,
    DuplicatePendingOrderError,
    LLMUnavailableError,
    MCPToolExecutionError,
    RecordNotFoundError,
)
from shared.logging import configure_logging, redact_sensitive_fields
from shared.schemas.orchestrator import AgentStreamEvent, ApprovalDecisionRequest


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


@pytest.mark.integration
async def test_hitl_concurrent_approve_and_reject_atomic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)

    barrier = asyncio.Barrier(2)

    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        real_acquire = runtime.resume_locks.acquire

        @asynccontextmanager
        async def _sync_acquire(tid: str) -> AsyncIterator[None]:
            # Guarantee both requests collide at the per-thread resume lock entry point
            await barrier.wait()
            async with real_acquire(tid):
                yield

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            paused = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit IGBT stockout", "sku_id": "SKU-IGBT-102"},
            )
            assert paused.status_code == 200
            thread_id = paused.json()["thread_id"]
            approval_id = paused.json()["pending_approval_id"]

            monkeypatch.setattr(runtime.resume_locks, "acquire", _sync_acquire)
            resp_approve, resp_reject = await asyncio.gather(
                client.post(
                    f"/api/v1/approvals/{thread_id}/decision",
                    json={"decision": "APPROVED", "reviewer_id": "approver_1"},
                ),
                client.post(
                    f"/api/v1/approvals/{thread_id}/decision",
                    json={"decision": "REJECTED", "reviewer_id": "rejector_1"},
                ),
            )
            monkeypatch.setattr(runtime.resume_locks, "acquire", real_acquire)

            responses = [resp_approve, resp_reject]
            statuses = sorted(r.status_code for r in responses)
            assert statuses == [200, 409]

            winner_resp = next(r for r in responses if r.status_code == 200)
            loser_resp = next(r for r in responses if r.status_code == 409)
            winner_is_approve = winner_resp is resp_approve
            expected_status = "APPROVED" if winner_is_approve else "REJECTED"
            expected_reviewer = "approver_1" if winner_is_approve else "rejector_1"
            expected_run_status = "COMPLETED" if winner_is_approve else "REJECTED"

            loser_body = loser_resp.json()
            assert loser_body["code"] == "APPROVAL_ALREADY_PROCESSED"
            assert loser_body["details"]["approval_id"] == approval_id
            assert loser_body["details"]["current_status"] == expected_status

            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute(
                    "SELECT status, reviewer_id, reviewed_at FROM pending_approvals WHERE approval_id = ?;",
                    (approval_id,),
                ) as cur:
                    apr = await cur.fetchone()
                    assert apr is not None
                    assert apr[0] == expected_status
                    assert apr[1] == expected_reviewer
                    first_reviewed_at = apr[2]
                    assert first_reviewed_at is not None
                async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                    po_row = await cur.fetchone()
                    assert po_row is not None
                    assert int(po_row[0]) == (15 if winner_is_approve else 14)
                async with conn.execute(
                    "SELECT status FROM workflow_runs WHERE thread_id = ?;", (thread_id,)
                ) as cur:
                    run_row = await cur.fetchone()
                    assert run_row is not None and run_row[0] == expected_run_status

            # Repeated decisions after completion return 409 and leave state untouched
            for repeat_decision, repeat_reviewer in (
                ("REJECTED", "late_rejector"),
                ("APPROVED", "late_approver"),
            ):
                repeat = await client.post(
                    f"/api/v1/approvals/{thread_id}/decision",
                    json={"decision": repeat_decision, "reviewer_id": repeat_reviewer},
                )
                assert repeat.status_code == 409
                repeat_body = repeat.json()
                assert repeat_body["code"] == "APPROVAL_ALREADY_PROCESSED"
                assert repeat_body["details"]["approval_id"] == approval_id
                assert repeat_body["details"]["current_status"] == expected_status

            # Unknown thread still returns 404 (unrelated errors preserve behavior)
            unknown = await client.post(
                "/api/v1/approvals/THR-DOESNOTEXIST/decision",
                json={"decision": "APPROVED", "reviewer_id": "approver_1"},
            )
            assert unknown.status_code == 404

            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute(
                    "SELECT status, reviewer_id, reviewed_at FROM pending_approvals WHERE approval_id = ?;",
                    (approval_id,),
                ) as cur:
                    apr_after = await cur.fetchone()
                    assert apr_after == (expected_status, expected_reviewer, first_reviewed_at)

    get_settings.cache_clear()


@pytest.mark.integration
async def test_hitl_concurrent_double_approve_creates_single_po(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)

    barrier = asyncio.Barrier(2)

    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        real_acquire = runtime.resume_locks.acquire

        @asynccontextmanager
        async def _sync_acquire(tid: str) -> AsyncIterator[None]:
            await barrier.wait()
            async with real_acquire(tid):
                yield

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            paused = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit traction MCU stockout", "sku_id": "SKU-MCU-101"},
            )
            assert paused.status_code == 200
            thread_id = paused.json()["thread_id"]
            approval_id = paused.json()["pending_approval_id"]

            monkeypatch.setattr(runtime.resume_locks, "acquire", _sync_acquire)
            resp_a, resp_b = await asyncio.gather(
                client.post(
                    f"/api/v1/approvals/{thread_id}/decision",
                    json={"decision": "APPROVED", "reviewer_id": "manager_alpha"},
                ),
                client.post(
                    f"/api/v1/approvals/{thread_id}/decision",
                    json={"decision": "APPROVED", "reviewer_id": "manager_beta"},
                ),
            )
            monkeypatch.setattr(runtime.resume_locks, "acquire", real_acquire)

            responses = [resp_a, resp_b]
            assert sorted(r.status_code for r in responses) == [200, 409]
            loser = next(r for r in responses if r.status_code == 409).json()
            assert loser["code"] == "APPROVAL_ALREADY_PROCESSED"
            assert loser["details"]["approval_id"] == approval_id
            assert loser["details"]["current_status"] == "APPROVED"
            expected_reviewer = "manager_alpha" if resp_a.status_code == 200 else "manager_beta"

            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                    po_row = await cur.fetchone()
                    assert po_row is not None and int(po_row[0]) == 15
                async with conn.execute(
                    "SELECT status, reviewer_id FROM pending_approvals WHERE approval_id = ?;",
                    (approval_id,),
                ) as cur:
                    apr = await cur.fetchone()
                    assert apr == ("APPROVED", expected_reviewer)

    get_settings.cache_clear()


@pytest.mark.unit
async def test_apply_hitl_decision_rejects_stale_and_rolls_back_on_db_failure(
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
        # Draft 1: Reject, then attempt to approve directly -> ApprovalConflictError, no PO created
        paused_rej = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit IGBT for rejection conflict test",
            sku_id="SKU-IGBT-102",
        )
        assert paused_rej.pending_approval_id is not None
        await hitl_gate_module._apply_hitl_decision(
            settings.database_path,
            approval_id=paused_rej.pending_approval_id,
            decision=ApprovalDecisionRequest(decision="REJECTED", reviewer_id="buyer_lead"),
        )
        with pytest.raises(ApprovalConflictError) as conflict_exc:
            await hitl_gate_module._apply_hitl_decision(
                settings.database_path,
                approval_id=paused_rej.pending_approval_id,
                decision=ApprovalDecisionRequest(decision="APPROVED", reviewer_id="vp_ops"),
            )
        assert conflict_exc.value.code == "APPROVAL_ALREADY_PROCESSED"
        assert conflict_exc.value.details["approval_id"] == paused_rej.pending_approval_id
        assert conflict_exc.value.details["current_status"] == "REJECTED"

        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                row = await cur.fetchone()
                assert row is not None and int(row[0]) == 14
            async with conn.execute(
                "SELECT status, reviewer_id FROM pending_approvals WHERE approval_id = ?;",
                (paused_rej.pending_approval_id,),
            ) as cur:
                apr = await cur.fetchone()
                assert apr == ("REJECTED", "buyer_lead")

        # Unknown approval_id raises RecordNotFoundError
        with pytest.raises(RecordNotFoundError):
            await hitl_gate_module._apply_hitl_decision(
                settings.database_path,
                approval_id="APR-MISSING",
                decision=ApprovalDecisionRequest(decision="APPROVED", reviewer_id="vp_ops"),
            )

        # Draft 2: Force PO INSERT IntegrityError -> full rollback leaves approval PENDING_APPROVAL
        paused_fail = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit MCU for rollback test",
            sku_id="SKU-MCU-101",
        )
        assert paused_fail.pending_approval_id is not None
        assert paused_fail.mitigation_plan is not None
        assert paused_fail.mitigation_plan.po_reference is not None
        colliding_po_id = paused_fail.mitigation_plan.po_reference.replace("DRAFT-", "")

        async with aiosqlite.connect(str(settings.database_path)) as conn:
            await conn.execute(
                """
                INSERT INTO purchase_orders (
                    po_id, sku_id, supplier_id, quantity, unit_price_usd,
                    total_cost_usd, shipping_mode, status, ordered_at,
                    expected_delivery_at, actual_delivery_at
                ) VALUES (?, 'SKU-MCU-101', 'SUP-001', 10, 50.0, 500.0,
                          'STANDARD_GROUND', 'OPEN', '2026-01-01T00:00:00Z',
                          '2026-01-05T00:00:00Z', NULL);
                """,
                (colliding_po_id,),
            )
            await conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            await hitl_gate_module._apply_hitl_decision(
                settings.database_path,
                approval_id=paused_fail.pending_approval_id,
                decision=ApprovalDecisionRequest(decision="APPROVED", reviewer_id="vp_ops"),
            )

        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute(
                "SELECT status, reviewer_id, reviewed_at FROM pending_approvals WHERE approval_id = ?;",
                (paused_fail.pending_approval_id,),
            ) as cur:
                rolled_back = await cur.fetchone()
                assert rolled_back == ("PENDING_APPROVAL", None, None)
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                row = await cur.fetchone()
                assert row is not None and int(row[0]) == 15

    get_settings.cache_clear()


@pytest.mark.integration
async def test_priority3_same_thread_concurrent_resumes_and_idempotent_sse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)
    barrier = asyncio.Barrier(2)
    resume_ainvoke_calls = 0

    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        real_acquire = runtime.resume_locks.acquire
        real_ainvoke = runtime.graph.ainvoke

        @asynccontextmanager
        async def _sync_acquire(tid: str) -> AsyncIterator[None]:
            await barrier.wait()
            async with real_acquire(tid):
                yield

        async def _counting_ainvoke(*args: object, **kwargs: object) -> object:
            nonlocal resume_ainvoke_calls
            resume_ainvoke_calls += 1
            return await real_ainvoke(*args, **kwargs)

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            paused = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit IGBT for lock test", "sku_id": "SKU-IGBT-102"},
            )
            assert paused.status_code == 200
            thread_id = paused.json()["thread_id"]
            approval_id = paused.json()["pending_approval_id"]

            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute(
                    "SELECT summary_json FROM workflow_runs WHERE thread_id = ?;", (thread_id,)
                ) as cur:
                    summary_before = await cur.fetchone()
                    assert summary_before is not None and summary_before[0] is not None

            monkeypatch.setattr(runtime.resume_locks, "acquire", _sync_acquire)
            monkeypatch.setattr(runtime.graph, "ainvoke", _counting_ainvoke)
            r1, r2 = await asyncio.gather(
                client.post(
                    f"/api/v1/approvals/{thread_id}/decision",
                    json={"decision": "APPROVED", "reviewer_id": "reviewer_one"},
                ),
                client.post(
                    f"/api/v1/approvals/{thread_id}/decision",
                    json={"decision": "REJECTED", "reviewer_id": "reviewer_two"},
                ),
            )
            monkeypatch.setattr(runtime.resume_locks, "acquire", real_acquire)
            monkeypatch.setattr(runtime.graph, "ainvoke", real_ainvoke)

            assert sorted(r.status_code for r in (r1, r2)) == [200, 409]
            assert resume_ainvoke_calls == 1
            assert runtime.resume_locks._locks == {}

            # Verify summary_json was preserved intact across atomic workflow_runs transition
            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute(
                    "SELECT summary_json FROM workflow_runs WHERE thread_id = ?;", (thread_id,)
                ) as cur:
                    summary_after = await cur.fetchone()
                    assert summary_after == summary_before

            # Idempotent run_completed: duplicate publish is dropped cleanly
            dup_event = AgentStreamEvent(
                event_type="run_completed",
                thread_id=thread_id,
                trace_id="TRC-DUP",
                agent_name="orchestrator",
                message="Duplicate completion",
                timestamp="2026-12-31T00:00:00Z",
            )
            await runtime.event_bus.publish(dup_event)
            await runtime.event_bus.publish(dup_event)
            completed_events = [
                ev
                for ev in runtime.event_bus._history[thread_id]
                if ev.event_type == "run_completed"
            ]
            assert len(completed_events) == 1

            # Standalone RunEventBus also deduplicates run_completed for subscribers
            bus = RunEventBus()
            await bus.publish(dup_event)
            await bus.publish(dup_event)
            assert len(bus._history[thread_id]) == 1

            # FAILED workflow reports current_status='FAILED' even if draft is still PENDING_APPROVAL
            failed_thread = "THR-FAILED-TEST"
            async with aiosqlite.connect(str(settings.database_path)) as conn:
                await conn.execute(
                    """
                    UPDATE pending_approvals
                    SET status = 'PENDING_APPROVAL', reviewed_at = NULL, reviewer_id = NULL
                    WHERE approval_id = ?;
                    """,
                    (approval_id,),
                )
                await conn.execute(
                    """
                    INSERT INTO workflow_runs (
                        thread_id, trace_id, trigger_prompt, target_sku_id, status,
                        active_agent, approval_id, summary_json, created_at, updated_at
                    ) VALUES (?, 'TRC-F', 'Failed run', 'SKU-IGBT-102', 'FAILED',
                              'error', ?, NULL, '2026-12-31T00:00:00Z', '2026-12-31T00:00:00Z');
                    """,
                    (failed_thread, approval_id),
                )
                await conn.commit()

            failed_resp = await client.post(
                f"/api/v1/approvals/{failed_thread}/decision",
                json={"decision": "APPROVED", "reviewer_id": "reviewer_one"},
            )
            assert failed_resp.status_code == 409
            failed_body = failed_resp.json()
            assert failed_body["code"] == "APPROVAL_ALREADY_PROCESSED"
            assert failed_body["details"]["current_status"] == "FAILED"

    get_settings.cache_clear()


@pytest.mark.unit
async def test_priority3_post_commit_failures_non_fatal_and_db_consistent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)

    async def _boom_telemetry(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("telemetry disk failure")

    async def _boom_emitter(_event: AgentStreamEvent) -> None:
        raise RuntimeError("sse broker down")

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            paused = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit IGBT for post-commit test", "sku_id": "SKU-IGBT-102"},
            )
            assert paused.status_code == 200
            thread_id = paused.json()["thread_id"]
            approval_id = paused.json()["pending_approval_id"]

            monkeypatch.setattr(hitl_gate_module, "record_agent_telemetry", _boom_telemetry)
            monkeypatch.setattr(app.state.runtime.event_bus, "publish", _boom_emitter)

            resp = await client.post(
                f"/api/v1/approvals/{thread_id}/decision",
                json={"decision": "APPROVED", "reviewer_id": "ops_lead"},
            )
            assert resp.status_code == 200
            assert resp.json()["status"] == "COMPLETED"

            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute(
                    "SELECT status, reviewer_id FROM pending_approvals WHERE approval_id = ?;",
                    (approval_id,),
                ) as cur:
                    assert await cur.fetchone() == ("APPROVED", "ops_lead")
                async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                    row = await cur.fetchone()
                    assert row is not None and int(row[0]) == 15
                async with conn.execute(
                    "SELECT status FROM workflow_runs WHERE thread_id = ?;", (thread_id,)
                ) as cur:
                    assert await cur.fetchone() == ("COMPLETED",)

    get_settings.cache_clear()


@pytest.mark.integration
async def test_priority3_checkpoint_persistence_failure_prevents_double_po(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)

    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        checkpointer = runtime.graph.checkpointer
        real_aput = checkpointer.aput

        async def _fail_aput(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("checkpoint persistence failed")

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            paused = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit IGBT for checkpoint fault", "sku_id": "SKU-IGBT-102"},
            )
            assert paused.status_code == 200
            thread_id = paused.json()["thread_id"]
            approval_id = paused.json()["pending_approval_id"]

            monkeypatch.setattr(checkpointer, "aput", _fail_aput)
            failed = await client.post(
                f"/api/v1/approvals/{thread_id}/decision",
                json={"decision": "APPROVED", "reviewer_id": "ops_lead"},
            )
            assert failed.status_code == 500
            monkeypatch.setattr(checkpointer, "aput", real_aput)

            # enterprise.db stays mutually consistent even though checkpoint write failed
            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute(
                    "SELECT status FROM pending_approvals WHERE approval_id = ?;", (approval_id,)
                ) as cur:
                    assert await cur.fetchone() == ("APPROVED",)
                async with conn.execute(
                    "SELECT status FROM workflow_runs WHERE thread_id = ?;", (thread_id,)
                ) as cur:
                    assert await cur.fetchone() == ("COMPLETED",)
                async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                    row = await cur.fetchone()
                    assert row is not None and int(row[0]) == 15

            # Snapshot must not expose stale hitl_interrupt_payload after enterprise.db completion
            snapshot_resp = await client.get(f"/api/v1/audits/{thread_id}")
            assert snapshot_resp.status_code == 200
            snapshot_body = snapshot_resp.json()
            assert snapshot_body["status"] == "COMPLETED"
            assert snapshot_body["hitl_interrupt_payload"] is None

            # Retry is blocked with HTTP 409 — zero duplicate PO
            retry = await client.post(
                f"/api/v1/approvals/{thread_id}/decision",
                json={"decision": "APPROVED", "reviewer_id": "ops_retry"},
            )
            assert retry.status_code == 409
            assert retry.json()["code"] == "APPROVAL_ALREADY_PROCESSED"
            assert retry.json()["details"]["current_status"] == "APPROVED"

    get_settings.cache_clear()


@pytest.mark.unit
async def test_priority3_workflow_status_update_failure_rolls_back_all(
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
            prompt="Audit MCU for workflow_runs rollback",
            sku_id="SKU-MCU-101",
        )
        assert paused.pending_approval_id is not None

        # Force workflow_runs UPDATE to abort inside the transaction
        async with aiosqlite.connect(str(settings.database_path)) as conn:
            await conn.execute(
                """
                CREATE TRIGGER fail_workflow_update
                BEFORE UPDATE ON workflow_runs
                BEGIN
                    SELECT RAISE(ABORT, 'simulated workflow_runs failure');
                END;
                """
            )
            await conn.commit()

        with pytest.raises(sqlite3.IntegrityError, match="simulated workflow_runs failure"):
            await hitl_gate_module._apply_hitl_decision(
                settings.database_path,
                approval_id=paused.pending_approval_id,
                decision=ApprovalDecisionRequest(decision="APPROVED", reviewer_id="vp_ops"),
                thread_id=paused.thread_id,
            )

        # ALL THREE tables remain rolled back cleanly
        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute(
                "SELECT status, reviewer_id, reviewed_at FROM pending_approvals WHERE approval_id = ?;",
                (paused.pending_approval_id,),
            ) as cur:
                assert await cur.fetchone() == ("PENDING_APPROVAL", None, None)
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                row = await cur.fetchone()
                assert row is not None and int(row[0]) == 14
            async with conn.execute(
                "SELECT status FROM workflow_runs WHERE thread_id = ?;", (paused.thread_id,)
            ) as cur:
                assert await cur.fetchone() == ("AWAITING_APPROVAL",)

            # Also verify direct SQLite BEGIN IMMEDIATE race (bypassing resume lock)
            await conn.execute("DROP TRIGGER fail_workflow_update;")
            await conn.commit()

        barrier = asyncio.Barrier(2)

        async def _direct_race(dec: ApprovalDecisionRequest) -> str | None:
            await barrier.wait()
            return await hitl_gate_module._apply_hitl_decision(
                settings.database_path,
                approval_id=paused.pending_approval_id or "",
                decision=dec,
                thread_id=paused.thread_id,
            )

        outcomes = await asyncio.gather(
            _direct_race(ApprovalDecisionRequest(decision="APPROVED", reviewer_id="direct_a")),
            _direct_race(ApprovalDecisionRequest(decision="REJECTED", reviewer_id="direct_b")),
            return_exceptions=True,
        )
        assert sum(not isinstance(o, BaseException) for o in outcomes) == 1
        assert sum(isinstance(o, ApprovalConflictError) for o in outcomes) == 1

    get_settings.cache_clear()


@pytest.mark.integration
async def test_priority3_independent_threads_resume_concurrently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)

    real_apply = hitl_gate_module._apply_hitl_decision
    barrier = asyncio.Barrier(2)

    async def _sync_independent_threads(
        db_path: Path,
        *,
        approval_id: str,
        decision: ApprovalDecisionRequest,
        thread_id: str | None = None,
    ) -> str | None:
        # Both distinct threads must enter _apply_hitl_decision simultaneously without blocking each other
        await asyncio.wait_for(barrier.wait(), timeout=10.0)
        return await real_apply(
            db_path, approval_id=approval_id, decision=decision, thread_id=thread_id
        )

    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            paused_a = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit IGBT independent A", "sku_id": "SKU-IGBT-102"},
            )
            paused_b = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit MCU independent B", "sku_id": "SKU-MCU-101"},
            )
            assert paused_a.status_code == 200
            assert paused_b.status_code == 200
            thread_a = paused_a.json()["thread_id"]
            thread_b = paused_b.json()["thread_id"]
            assert thread_a != thread_b

            monkeypatch.setattr(hitl_gate_module, "_apply_hitl_decision", _sync_independent_threads)
            resp_a, resp_b = await asyncio.gather(
                client.post(
                    f"/api/v1/approvals/{thread_a}/decision",
                    json={"decision": "APPROVED", "reviewer_id": "mgr_a"},
                ),
                client.post(
                    f"/api/v1/approvals/{thread_b}/decision",
                    json={"decision": "APPROVED", "reviewer_id": "mgr_b"},
                ),
            )
            monkeypatch.setattr(hitl_gate_module, "_apply_hitl_decision", real_apply)

            assert resp_a.status_code == 200 and resp_a.json()["status"] == "COMPLETED"
            assert resp_b.status_code == 200 and resp_b.json()["status"] == "COMPLETED"
            assert runtime.resume_locks._locks == {}

            async with aiosqlite.connect(str(settings.database_path)) as conn:
                async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                    row = await cur.fetchone()
                    assert row is not None and int(row[0]) == 16

    # Sanity-check exported ThreadLockRegistry cleans up idle entries directly
    reg = ThreadLockRegistry()
    async with reg.acquire("THR-SOLO"):
        assert "THR-SOLO" in reg._locks
    assert reg._locks == {}

    get_settings.cache_clear()


@pytest.mark.unit
async def test_priority3_1_snapshot_hides_stale_interrupt_for_non_awaiting_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agents.run_store import get_run_snapshot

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
            prompt="Audit IGBT for stale snapshot regression",
            sku_id="SKU-IGBT-102",
        )
        assert paused.status == "AWAITING_APPROVAL"
        assert paused.hitl_interrupt_payload is not None
        expected_approval_id = paused.hitl_interrupt_payload.approval_id

        # While checkpoints.db still holds the interrupt, non-awaiting statuses must hide it
        for non_awaiting in ("COMPLETED", "REJECTED", "FAILED", "RUNNING"):
            async with aiosqlite.connect(str(settings.database_path)) as conn:
                await conn.execute(
                    "UPDATE workflow_runs SET status = ? WHERE thread_id = ?;",
                    (non_awaiting, paused.thread_id),
                )
                await conn.commit()
            snap = await get_run_snapshot(
                graph=graph, db_path=settings.database_path, thread_id=paused.thread_id
            )
            assert snap.status == non_awaiting
            assert snap.hitl_interrupt_payload is None

        # Restoring AWAITING_APPROVAL preserves the real interrupt payload intact
        async with aiosqlite.connect(str(settings.database_path)) as conn:
            await conn.execute(
                "UPDATE workflow_runs SET status = 'AWAITING_APPROVAL' WHERE thread_id = ?;",
                (paused.thread_id,),
            )
            await conn.commit()
        restored = await get_run_snapshot(
            graph=graph, db_path=settings.database_path, thread_id=paused.thread_id
        )
        assert restored.status == "AWAITING_APPROVAL"
        assert restored.hitl_interrupt_payload is not None
        assert restored.hitl_interrupt_payload.approval_id == expected_approval_id

    get_settings.cache_clear()


@pytest.mark.integration
async def test_priority4_restart_recovery_b3_b4_b1_and_disconnected_approvals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)

    # Seed realistic pre-crash states before simulated FastAPI restart
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db_path)) as cp:
        graph = build_supply_chain_graph(
            checkpointer=cp,
            mcp_bridge=bridge,
            llm_router=router,
            db_path=settings.database_path,
        )
        # B3: HITL interrupt committed in checkpoints.db, workflow_runs stuck RUNNING with NULL approval_id
        b3 = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit IGBT B3 crash",
            sku_id="SKU-IGBT-102",
        )
        assert b3.pending_approval_id is not None

        # B4: Non-HITL completed in checkpoints.db, workflow_runs stuck RUNNING with NULL approval_id/summary
        b4 = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit BLT B4 crash",
            sku_id="SKU-BLT-113",
        )
        assert b4.pending_approval_id is not None
        assert b4.mitigation_plan is not None

        # Disconnected AWAITING_APPROVAL rows whose drafts are already APPROVED / REJECTED
        disc_app = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit MCU disconnected approved",
            sku_id="SKU-MCU-101",
        )
        disc_rej = await start_audit_run(
            graph=graph,
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit BRG disconnected rejected",
            sku_id="SKU-BRG-103",
        )
        assert disc_app.pending_approval_id is not None
        assert disc_rej.pending_approval_id is not None

    async with aiosqlite.connect(str(settings.database_path)) as conn:
        await conn.execute(
            """
            UPDATE workflow_runs
            SET status = 'RUNNING', active_agent = 'auditor', approval_id = NULL, summary_json = NULL
            WHERE thread_id IN (?, ?);
            """,
            (b3.thread_id, b4.thread_id),
        )
        # B1: RUNNING row with no interrupt and no completed checkpoint state
        await conn.execute(
            """
            INSERT INTO workflow_runs (
                thread_id, trace_id, trigger_prompt, target_sku_id, status,
                active_agent, approval_id, summary_json, created_at, updated_at
            ) VALUES ('THR-B1-CRASH', 'TRC-B1', 'Interrupted mid-node', NULL, 'RUNNING',
                      'auditor', NULL, NULL, '2026-12-31T00:00:00Z', '2026-12-31T00:00:00Z');
            """
        )
        await conn.execute(
            "UPDATE pending_approvals SET status = 'APPROVED' WHERE approval_id = ?;",
            (disc_app.pending_approval_id,),
        )
        await conn.execute(
            "UPDATE pending_approvals SET status = 'REJECTED' WHERE approval_id = ?;",
            (disc_rej.pending_approval_id,),
        )
        await conn.commit()

    # Simulated FastAPI restart runs reconcile_workflows() before yielding
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)
    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute(
                "SELECT status, approval_id, summary_json FROM workflow_runs WHERE thread_id = ?;",
                (b3.thread_id,),
            ) as cur:
                b3_row = await cur.fetchone()
                assert b3_row is not None
                assert b3_row[0] == "AWAITING_APPROVAL"
                assert b3_row[1] == b3.pending_approval_id
                assert b3_row[2] is not None

            async with conn.execute(
                "SELECT status, approval_id, summary_json FROM workflow_runs WHERE thread_id = ?;",
                (b4.thread_id,),
            ) as cur:
                b4_row = await cur.fetchone()
                assert b4_row is not None
                assert b4_row[0] == "COMPLETED"
                assert b4_row[1] == b4.pending_approval_id
                assert b4_row[2] is not None
                assert json.loads(str(b4_row[2]))["approval_id"] == b4.pending_approval_id

            async with conn.execute(
                "SELECT status FROM workflow_runs WHERE thread_id = 'THR-B1-CRASH';"
            ) as cur:
                assert await cur.fetchone() == ("FAILED",)

            async with conn.execute(
                "SELECT status FROM workflow_runs WHERE thread_id = ?;", (disc_app.thread_id,)
            ) as cur:
                assert await cur.fetchone() == ("COMPLETED",)
            async with conn.execute(
                "SELECT status FROM workflow_runs WHERE thread_id = ?;", (disc_rej.thread_id,)
            ) as cur:
                assert await cur.fetchone() == ("REJECTED",)

            # Reconciliation must NEVER create purchase orders
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                po_row = await cur.fetchone()
                assert po_row is not None and int(po_row[0]) == 14

        # Second reconciliation pass is strictly idempotent (zero changes, zero events)
        second_report = await reconcile_workflows(
            graph=runtime.graph, db_path=settings.database_path
        )
        assert second_report.running_to_awaiting == 0
        assert second_report.running_to_completed == 0
        assert second_report.running_to_rejected == 0
        assert second_report.running_to_failed == 0
        assert second_report.awaiting_to_completed == 0
        assert second_report.awaiting_to_rejected == 0
        assert runtime.event_bus._history == {}

        # Recovered B3 run can now be approved normally via HTTP
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            approve = await client.post(
                f"/api/v1/approvals/{b3.thread_id}/decision",
                json={"decision": "APPROVED", "reviewer_id": "ops_after_restart"},
            )
            assert approve.status_code == 200
            assert approve.json()["status"] == "COMPLETED"

        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
                po_row = await cur.fetchone()
                assert po_row is not None and int(po_row[0]) == 15

    get_settings.cache_clear()


@pytest.mark.integration
async def test_priority4_b7_divergence_b2_orphan_and_post_action_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})
    router = LLMRouter(primary=_StubLLMAdapter(), allow_deterministic_fallback=False)
    app = create_app(settings, mcp_bridge=bridge, llm_router=router)

    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        checkpointer = runtime.graph.checkpointer

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. B7 divergence: simulate SIGKILL right after _apply_hitl_decision commits enterprise.db
            #    and before LangGraph writes the post-resume checkpoint to checkpoints.db.
            paused = await client.post(
                "/api/v1/audits",
                params={"wait": "true"},
                json={"prompt": "Audit IGBT B7 divergence", "sku_id": "SKU-IGBT-102"},
            )
            assert paused.status_code == 200
            b7_thread = paused.json()["thread_id"]
            b7_approval = paused.json()["pending_approval_id"]

            await hitl_gate_module._apply_hitl_decision(
                settings.database_path,
                approval_id=b7_approval,
                decision=ApprovalDecisionRequest(decision="APPROVED", reviewer_id="ops_b7"),
                thread_id=b7_thread,
            )

        # Reconcile detects B7 divergence WITHOUT modifying checkpoints.db or enterprise.db
        b7_report = await reconcile_workflows(graph=runtime.graph, db_path=settings.database_path)
        assert b7_report.checkpoint_divergences == 1
        cp_after = await runtime.graph.aget_state({"configurable": {"thread_id": b7_thread}})
        assert len(cp_after.interrupts) == 1  # untouched
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            snap_resp = await client.get(f"/api/v1/audits/{b7_thread}")
            assert snap_resp.status_code == 200
            assert snap_resp.json()["status"] == "COMPLETED"
            assert snap_resp.json()["hitl_interrupt_payload"] is None
            retry_resp = await client.post(
                f"/api/v1/approvals/{b7_thread}/decision",
                json={"decision": "APPROVED", "reviewer_id": "ops_retry"},
            )
            assert retry_resp.status_code == 409

        # 2. B2 orphan: LLM fails inside action_node AFTER draft_purchase_order committed
        class _FailActionLLM:
            provider_name = "stub"
            model_name = "stub"

            async def health_check(self) -> bool:
                return True

            async def generate(self, system_prompt: str, user_prompt: str) -> LLMResult:
                if "escalation email" in system_prompt or "mitigation plan" in system_prompt:
                    raise RuntimeError("simulated action llm crash")
                return LLMResult(
                    content="ok",
                    provider="stub",
                    model_name="stub",
                    prompt_tokens=1,
                    completion_tokens=1,
                    tokens_per_sec=10.0,
                )

        fail_router = LLMRouter(primary=_FailActionLLM(), allow_deterministic_fallback=False)
        fail_graph = build_supply_chain_graph(
            checkpointer=checkpointer,
            mcp_bridge=bridge,
            llm_router=fail_router,
            db_path=settings.database_path,
        )
        with pytest.raises((LLMUnavailableError, BaseExceptionGroup)):
            await start_audit_run(
                graph=fail_graph,
                mcp_bridge=bridge,
                db_path=settings.database_path,
                prompt="Audit MCU B2 orphan crash",
                sku_id="SKU-MCU-101",
            )

        orphan_report = await reconcile_workflows(
            graph=runtime.graph, db_path=settings.database_path
        )
        assert orphan_report.orphaned_pending_approvals == 1

        # Orphan draft must remain intact in PENDING_APPROVAL (never auto-deleted/rejected)
        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute(
                "SELECT status FROM pending_approvals WHERE sku_id = 'SKU-MCU-101';"
            ) as cur:
                assert await cur.fetchone() == ("PENDING_APPROVAL",)
            async with conn.execute(
                "SELECT status FROM pending_approvals WHERE approval_id = ?;", (b7_approval,)
            ) as cur:
                assert await cur.fetchone() == ("APPROVED",)

        # 3. Post-action_node failure (inside hitl_gate_node) preserves recoverable approval_id on FAILED row
        def _boom_interrupt(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("hitl_gate boom")

        monkeypatch.setattr(hitl_gate_module, "interrupt", _boom_interrupt)
        with pytest.raises((RuntimeError, BaseExceptionGroup)):
            await start_audit_run(
                graph=runtime.graph,
                mcp_bridge=bridge,
                db_path=settings.database_path,
                prompt="Audit BRG post-action failure",
                sku_id="SKU-BRG-103",
            )

        async with aiosqlite.connect(str(settings.database_path)) as conn:
            async with conn.execute(
                """
                SELECT status, approval_id FROM workflow_runs
                WHERE target_sku_id = 'SKU-BRG-103';
                """
            ) as cur:
                brg_row = await cur.fetchone()
                assert brg_row is not None
                assert brg_row[0] == "FAILED"
                assert brg_row[1] is not None  # recovered cleanly!

        # Only the B2 MCU orphan remains unlinked (BRG is linked)
        final_report = await reconcile_workflows(
            graph=runtime.graph, db_path=settings.database_path
        )
        assert final_report.orphaned_pending_approvals == 1

    get_settings.cache_clear()


@pytest.mark.unit
async def test_priority4_unavailable_and_malformed_checkpoint_state_refuses_to_guess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    await seed_enterprise_database(settings.database_path, reset=True)

    async with aiosqlite.connect(str(settings.database_path)) as conn:
        for tid in ("THR-ERR", "THR-BAD-VALS", "THR-MISSING-PA"):
            await conn.execute(
                """
                INSERT INTO workflow_runs (
                    thread_id, trace_id, trigger_prompt, target_sku_id, status,
                    active_agent, approval_id, summary_json, created_at, updated_at
                ) VALUES (?, 'TRC-X', 'Fault test', NULL, 'RUNNING',
                          'auditor', NULL, NULL, '2026-12-31T00:00:00Z', '2026-12-31T00:00:00Z');
                """,
                (tid,),
            )
        await conn.commit()

    class _FaultyGraph:
        async def aget_state(self, config: dict[str, object]) -> object:
            tid = str(config["configurable"]["thread_id"])  # type: ignore[index]
            if tid == "THR-ERR":
                raise RuntimeError("checkpoint store unavailable")
            if tid == "THR-BAD-VALS":
                return SimpleNamespace(values="not-a-mapping", tasks=(), interrupts=(), next=())
            return SimpleNamespace(
                values={"pending_approval_id": "APR-VANISHED"},
                tasks=(
                    SimpleNamespace(
                        interrupts=(SimpleNamespace(value={"approval_id": "APR-VANISHED"}),)
                    ),
                ),
                interrupts=(),
                next=("hitl_gate",),
            )

    report = await reconcile_workflows(graph=_FaultyGraph(), db_path=settings.database_path)
    assert report.checkpoint_inspection_failures == 3
    assert set(report.unreconciled_runs) == {"THR-ERR", "THR-BAD-VALS", "THR-MISSING-PA"}
    assert report.running_to_failed == 0
    assert report.running_to_awaiting == 0

    # All three runs stay RUNNING (not guessed) and PO count is untouched
    async with aiosqlite.connect(str(settings.database_path)) as conn:
        async with conn.execute(
            "SELECT status FROM workflow_runs WHERE thread_id IN ('THR-ERR', 'THR-BAD-VALS', 'THR-MISSING-PA');"
        ) as cur:
            statuses = [str(r[0]) for r in await cur.fetchall()]
            assert statuses == ["RUNNING", "RUNNING", "RUNNING"]
        async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
            po_row = await cur.fetchone()
            assert po_row is not None and int(po_row[0]) == 14

    get_settings.cache_clear()


@pytest.mark.unit
async def test_priority4_running_workflow_with_processed_approval_reconciles_idempotently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = await _make_test_settings(tmp_path, monkeypatch)
    await seed_enterprise_database(settings.database_path, reset=True)

    async with aiosqlite.connect(str(settings.database_path)) as conn:
        for aid, po_ref, sku_id, status in (
            ("APR-PROC-APP", "DRAFT-PO-PAPP", "SKU-IGBT-102", "APPROVED"),
            ("APR-PROC-REJ", "DRAFT-PO-PREJ", "SKU-MCU-101", "REJECTED"),
        ):
            await conn.execute(
                """
                INSERT INTO pending_approvals (
                    approval_id, po_reference, sku_id, supplier_id, quantity,
                    unit_price_usd, estimated_total_usd, shipping_mode, urgency_level,
                    requires_executive_signoff, justification, policy_notes_json,
                    requested_by, status, created_at, reviewed_at, reviewer_id
                ) VALUES (?, ?, ?, 'SUP-001', 100, 100.0, 10000.0, 'STANDARD_GROUND',
                          'HIGH', 0, 'Processed approval fixture', '[]', 'action_agent',
                          ?, '2026-12-31T00:00:00Z', '2026-12-31T00:01:00Z', 'mgr_1');
                """,
                (aid, po_ref, sku_id, status),
            )
        await conn.execute(
            """
            INSERT INTO workflow_runs (
                thread_id, trace_id, trigger_prompt, target_sku_id, status,
                active_agent, approval_id, summary_json, created_at, updated_at
            ) VALUES
                ('THR-RUN-APP', 'TRC-APP', 'Processed approved', 'SKU-IGBT-102', 'RUNNING',
                 'auditor', 'APR-PROC-APP', NULL, '2026-12-31T00:00:00Z', '2026-12-31T00:00:00Z'),
                ('THR-RUN-REJ', 'TRC-REJ', 'Processed rejected', 'SKU-MCU-101', 'RUNNING',
                 'auditor', 'APR-PROC-REJ', NULL, '2026-12-31T00:00:00Z', '2026-12-31T00:00:00Z');
            """
        )
        await conn.commit()

    class _EmptyCheckpointGraph:
        async def aget_state(self, _config: dict[str, object]) -> object:
            return SimpleNamespace(values={}, tasks=(), interrupts=(), next=())

    first = await reconcile_workflows(graph=_EmptyCheckpointGraph(), db_path=settings.database_path)
    assert first.running_to_completed == 1
    assert first.running_to_rejected == 1
    assert first.running_to_awaiting == 0
    assert first.running_to_failed == 0

    async with aiosqlite.connect(str(settings.database_path)) as conn:
        async with conn.execute(
            "SELECT thread_id, status, active_agent FROM workflow_runs ORDER BY thread_id;"
        ) as cur:
            assert [(str(r[0]), str(r[1]), str(r[2])) for r in await cur.fetchall()] == [
                ("THR-RUN-APP", "COMPLETED", "hitl_gate"),
                ("THR-RUN-REJ", "REJECTED", "hitl_gate"),
            ]
        async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
            po_row = await cur.fetchone()
            assert po_row is not None and int(po_row[0]) == 14

    second = await reconcile_workflows(
        graph=_EmptyCheckpointGraph(), db_path=settings.database_path
    )
    assert second.running_to_completed == 0
    assert second.running_to_rejected == 0
    assert second.running_to_awaiting == 0
    assert second.running_to_failed == 0
    assert second.awaiting_to_completed == 0
    assert second.awaiting_to_rejected == 0

    async with aiosqlite.connect(str(settings.database_path)) as conn:
        async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
            po_row = await cur.fetchone()
            assert po_row is not None and int(po_row[0]) == 14

    get_settings.cache_clear()


@pytest.mark.unit
async def test_priority4_start_audit_failure_when_aget_state_raises_preserves_error_and_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agents.runner as runner_module

    settings = await _make_test_settings(tmp_path, monkeypatch)
    await seed_enterprise_database(settings.database_path, reset=True)
    bridge = MCPToolBridge({"inventory": inventory_server, "policy": policy_server})

    warnings: list[tuple[str, dict[str, object]]] = []

    def _capture_warning(event: str, **kwargs: object) -> None:
        warnings.append((event, dict(kwargs)))

    monkeypatch.setattr(runner_module._logger, "warning", _capture_warning)

    class _FailingAuditGraph:
        async def ainvoke(self, *_args: object, **_kwargs: object) -> object:
            raise RuntimeError("original audit failure")

        async def aget_state(self, *_args: object, **_kwargs: object) -> object:
            raise RuntimeError("checkpoint lookup failed")

    with pytest.raises((RuntimeError, BaseExceptionGroup)) as exc_info:
        await start_audit_run(
            graph=_FailingAuditGraph(),
            mcp_bridge=bridge,
            db_path=settings.database_path,
            prompt="Audit where aget_state also fails",
            sku_id="SKU-IGBT-102",
            thread_id="THR-AGET-FAIL",
        )

    leaves: list[BaseException] = []
    stack: list[BaseException] = [exc_info.value]
    while stack:
        current = stack.pop()
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        else:
            leaves.append(current)
    assert any(
        isinstance(err, RuntimeError) and str(err) == "original audit failure" for err in leaves
    )

    assert len(warnings) == 1
    assert warnings[0][0] == "start_audit_failure_state_inspection_failed"
    assert warnings[0][1]["thread_id"] == "THR-AGET-FAIL"
    assert "checkpoint lookup failed" in str(warnings[0][1]["error"])

    async with aiosqlite.connect(str(settings.database_path)) as conn:
        async with conn.execute(
            "SELECT status, approval_id, active_agent FROM workflow_runs WHERE thread_id = 'THR-AGET-FAIL';"
        ) as cur:
            assert await cur.fetchone() == ("FAILED", None, "error")
        async with conn.execute("SELECT COUNT(*) FROM purchase_orders;") as cur:
            po_row = await cur.fetchone()
            assert po_row is not None and int(po_row[0]) == 14

    get_settings.cache_clear()
