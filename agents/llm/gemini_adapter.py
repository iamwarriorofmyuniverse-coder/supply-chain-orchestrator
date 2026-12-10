"""Clean Gemini API fallback adapter using official google-genai integration."""

import asyncio
import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI

from agents.llm.base import LLMResult
from shared.config import Settings
from shared.exceptions import LLMUnavailableError


class GeminiLLMAdapter:
    """Cloud fallback adapter activated only when local Ollama fails or times out."""

    provider_name = "gemini"

    def __init__(self, settings: Settings) -> None:
        self._api_key = settings.gemini_api_key
        self.model_name = settings.gemini_model
        self._timeout = float(settings.ollama_timeout_seconds)
        self._client: ChatGoogleGenerativeAI | None = None
        if self._api_key:
            self._client = ChatGoogleGenerativeAI(
                model=self.model_name,
                google_api_key=self._api_key,
                temperature=0.0,
                timeout=self._timeout,
            )

    async def generate(self, system_prompt: str, user_prompt: str) -> LLMResult:
        """Execute fallback generation via Gemini API when configured."""
        if self._client is None:
            raise LLMUnavailableError(
                "Gemini fallback requested but GEMINI_API_KEY is not configured.",
                details={"provider": self.provider_name},
            )

        started = time.perf_counter()
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        try:
            response = await asyncio.wait_for(
                self._client.ainvoke(messages),
                timeout=self._timeout,
            )
        except Exception as exc:
            raise LLMUnavailableError(
                f"Gemini fallback failed for model '{self.model_name}': {type(exc).__name__}",
                details={"provider": self.provider_name, "error_type": type(exc).__name__},
            ) from exc

        elapsed = max(0.001, time.perf_counter() - started)
        usage: dict[str, Any] = getattr(response, "usage_metadata", None) or {}
        prompt_tokens = int(usage.get("input_tokens") or 0)
        completion_tokens = int(usage.get("output_tokens") or 0)
        tok_sec = (
            round(completion_tokens / elapsed, 2) if completion_tokens > 0 and elapsed > 0 else 0.0
        )
        content = str(response.content if isinstance(response, AIMessage) else response)

        return LLMResult(
            content=content.strip(),
            provider=self.provider_name,
            model_name=self.model_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            tokens_per_sec=tok_sec,
            latency_ms=round(elapsed * 1000.0, 2),
        )

    async def health_check(self) -> bool:
        """Return True when GEMINI_API_KEY is configured."""
        return self._client is not None
