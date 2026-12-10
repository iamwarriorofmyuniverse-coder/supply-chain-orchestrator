"""CPU-tuned Ollama LLM adapter with bounded context and concurrency semaphore."""

import asyncio
import time
from typing import Any

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from ollama import ResponseError

from agents.llm.base import LLMResult
from shared.config import Settings
from shared.exceptions import LLMUnavailableError


def _extract_ollama_tokens(message: AIMessage, elapsed_sec: float) -> tuple[int, int, float]:
    meta: dict[str, Any] = getattr(message, "response_metadata", {}) or {}
    usage: dict[str, Any] = getattr(message, "usage_metadata", None) or {}
    prompt_tokens = int(meta.get("prompt_eval_count") or usage.get("input_tokens") or 0)
    completion_tokens = int(meta.get("eval_count") or usage.get("output_tokens") or 0)
    eval_ns = meta.get("eval_duration")
    if isinstance(eval_ns, int | float) and eval_ns > 0 and completion_tokens > 0:
        tok_per_sec = round(completion_tokens / (float(eval_ns) / 1e9), 2)
    elif elapsed_sec > 0 and completion_tokens > 0:
        tok_per_sec = round(completion_tokens / elapsed_sec, 2)
    else:
        tok_per_sec = 0.0
    return prompt_tokens, completion_tokens, tok_per_sec


class OllamaLLMAdapter:
    """Primary local CPU adapter targeting lightweight quantized Ollama models."""

    provider_name = "ollama"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.model_name = settings.ollama_model
        self._semaphore = asyncio.Semaphore(settings.ollama_max_concurrency)
        self._client = ChatOllama(
            model=settings.ollama_model,
            base_url=settings.ollama_base_url,
            temperature=0.0,
            num_ctx=settings.ollama_num_ctx,
            num_predict=settings.ollama_num_predict,
            keep_alive="15m",
            client_kwargs={"timeout": float(settings.ollama_timeout_seconds)},
        )

    async def generate(self, system_prompt: str, user_prompt: str) -> LLMResult:
        """Run CPU-bounded local inference under semaphore serialization."""
        started = time.perf_counter()
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        try:
            async with self._semaphore:
                response = await asyncio.wait_for(
                    self._client.ainvoke(messages),
                    timeout=float(self._settings.ollama_timeout_seconds),
                )
        except (
            TimeoutError,
            httpx.HTTPError,
            ResponseError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            raise LLMUnavailableError(
                f"Ollama inference failed for model '{self.model_name}': {exc}",
                details={"provider": self.provider_name, "error_type": type(exc).__name__},
            ) from exc

        elapsed = max(0.001, time.perf_counter() - started)
        if not isinstance(response, AIMessage):
            content = str(response)
            prompt_tokens, completion_tokens, tok_sec = 0, max(1, len(content.split())), 0.0
        else:
            content = str(response.content)
            prompt_tokens, completion_tokens, tok_sec = _extract_ollama_tokens(response, elapsed)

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
        """Check whether the local Ollama daemon is reachable and has the target model."""
        url = f"{self._settings.ollama_base_url.rstrip('/')}/api/tags"
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(url)
                if resp.status_code != 200:
                    return False
                data = resp.json()
                models = [str(m.get("name", "")) for m in data.get("models", [])]
                return any(
                    name == self.model_name or name.startswith(f"{self.model_name}:")
                    for name in models
                )
        except (httpx.HTTPError, ValueError):
            return False
