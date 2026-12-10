"""Base LLM protocol and typed generation metrics result."""

from typing import Protocol

from pydantic import Field

from shared.schemas.inventory import StrictModel


class LLMResult(StrictModel):
    """Normalized LLM output with token throughput telemetry."""

    content: str
    provider: str
    model_name: str
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    tokens_per_sec: float = Field(default=0.0, ge=0.0)
    latency_ms: float = Field(default=0.0, ge=0.0)


class BaseLLMAdapter(Protocol):
    """Protocol implemented by Ollama, Gemini fallback, and offline test stub adapters."""

    provider_name: str
    model_name: str

    async def generate(self, system_prompt: str, user_prompt: str) -> LLMResult:
        """Execute a single bounded generation turn."""
        ...

    async def health_check(self) -> bool:
        """Return True if the runtime endpoint or credential is available."""
        ...
