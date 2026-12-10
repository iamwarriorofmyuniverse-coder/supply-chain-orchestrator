"""SQLite telemetry persistence and structured stderr logging for every agent step."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from agents.llm.base import LLMResult
from agents.mcp_client import StepToolMetrics
from shared.db import open_sqlite_connection
from shared.logging import get_logger
from shared.schemas.orchestrator import TelemetryRecord, TelemetryStatus


async def record_agent_telemetry(
    db_path: Path,
    *,
    trace_id: str,
    thread_id: str,
    agent_name: str,
    latency_ms: float,
    llm_result: LLMResult | None,
    tool_metrics: StepToolMetrics,
    status: TelemetryStatus = "SUCCESS",
    error_message: str | None = None,
) -> TelemetryRecord:
    """Persist per-step latency, token throughput, and tool success rate to SQLite."""
    telemetry_id = f"TEL-{uuid4().hex[:10].upper()}"
    created_at = datetime.now(UTC).isoformat()
    provider = llm_result.provider if llm_result is not None else "none"
    model_name = llm_result.model_name if llm_result is not None else "none"
    prompt_tokens = llm_result.prompt_tokens if llm_result is not None else 0
    completion_tokens = llm_result.completion_tokens if llm_result is not None else 0
    tokens_per_sec = llm_result.tokens_per_sec if llm_result is not None else 0.0
    rounded_latency = round(max(0.0, latency_ms), 2)
    success_rate = tool_metrics.success_rate

    async with open_sqlite_connection(db_path) as conn:
        await conn.execute(
            """
            INSERT INTO agent_telemetry (
                telemetry_id, trace_id, thread_id, agent_name, llm_provider, model_name,
                latency_ms, prompt_tokens, completion_tokens, tokens_per_sec,
                tool_calls_total, tool_calls_succeeded, tool_call_success_rate,
                status, error_message, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                telemetry_id,
                trace_id,
                thread_id,
                agent_name,
                provider,
                model_name,
                rounded_latency,
                prompt_tokens,
                completion_tokens,
                tokens_per_sec,
                tool_metrics.total,
                tool_metrics.succeeded,
                success_rate,
                status,
                error_message,
                created_at,
            ),
        )
        await conn.commit()

    logger = get_logger("agents.telemetry")
    logger.info(
        "agent_step_telemetry",
        telemetry_id=telemetry_id,
        trace_id=trace_id,
        thread_id=thread_id,
        agent_name=agent_name,
        llm_provider=provider,
        model_name=model_name,
        latency_ms=rounded_latency,
        tokens_per_sec=tokens_per_sec,
        tool_calls_total=tool_metrics.total,
        tool_call_success_rate=success_rate,
        status=status,
    )

    return TelemetryRecord(
        telemetry_id=telemetry_id,
        trace_id=trace_id,
        thread_id=thread_id,
        agent_name=agent_name,
        llm_provider=provider,
        model_name=model_name,
        latency_ms=rounded_latency,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        tokens_per_sec=tokens_per_sec,
        tool_calls_total=tool_metrics.total,
        tool_calls_succeeded=tool_metrics.succeeded,
        tool_call_success_rate=success_rate,
        status=status,
        error_message=error_message,
        created_at=created_at,
    )
