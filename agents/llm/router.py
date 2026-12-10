"""Primary-to-fallback LLM router with structured stderr logging."""

from agents.llm.base import BaseLLMAdapter, LLMResult
from shared.exceptions import LLMUnavailableError
from shared.logging import get_logger


class LLMRouter:
    """Routes inference to local Ollama first and falls back cleanly to Gemini API."""

    def __init__(
        self,
        primary: BaseLLMAdapter,
        fallback: BaseLLMAdapter | None = None,
        *,
        allow_deterministic_fallback: bool = True,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._allow_deterministic = allow_deterministic_fallback
        self._logger = get_logger("agents.llm.router")

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        deterministic_summary: str | None = None,
        agent_name: str = "agent",
    ) -> LLMResult:
        """Attempt primary adapter, falling back to Gemini or deterministic summary if permitted."""
        try:
            return await self._primary.generate(system_prompt, user_prompt)
        except LLMUnavailableError as primary_exc:
            self._logger.warning(
                "llm_primary_failed",
                agent_name=agent_name,
                primary_provider=self._primary.provider_name,
                reason=primary_exc.message,
            )

        if self._fallback is not None and await self._fallback.health_check():
            try:
                self._logger.info(
                    "llm_fallback_triggered",
                    agent_name=agent_name,
                    fallback_provider=self._fallback.provider_name,
                    fallback_model=self._fallback.model_name,
                )
                return await self._fallback.generate(system_prompt, user_prompt)
            except LLMUnavailableError as fallback_exc:
                self._logger.warning(
                    "llm_fallback_failed",
                    agent_name=agent_name,
                    fallback_provider=self._fallback.provider_name,
                    reason=fallback_exc.message,
                )

        if self._allow_deterministic and deterministic_summary is not None:
            self._logger.info(
                "llm_deterministic_fallback_used",
                agent_name=agent_name,
            )
            word_count = max(1, len(deterministic_summary.split()))
            return LLMResult(
                content=deterministic_summary,
                provider="deterministic_guardrail",
                model_name="rule_engine_v1",
                prompt_tokens=max(1, len(user_prompt.split())),
                completion_tokens=word_count,
                tokens_per_sec=float(word_count * 100),
                latency_ms=1.0,
            )

        raise LLMUnavailableError(
            "Both primary Ollama runtime and Gemini fallback adapter are unavailable.",
            details={"agent_name": agent_name},
        )
