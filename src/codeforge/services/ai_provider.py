"""Provider-agnostic AI interface and shared telemetry/exception types."""

from typing import Generic, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class AIProviderError(Exception):
    """Base exception for AI provider failures."""


class AIConfigurationError(AIProviderError):
    """Raised when required AI provider configuration (e.g. API key) is missing."""


class AIRateLimitError(AIProviderError):
    """Raised when an AI provider rejects a request due to rate limiting / quota."""


class AITimeoutError(AIProviderError):
    """Raised when an AI provider request exceeds the configured timeout."""


class TokenUsage(BaseModel):
    """Normalized token accounting across AI providers."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    thoughts_tokens: int = 0

    def add(self, other: "TokenUsage") -> "TokenUsage":
        """Return a new TokenUsage summing self and other."""
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            cached_tokens=self.cached_tokens + other.cached_tokens,
            thoughts_tokens=self.thoughts_tokens + other.thoughts_tokens,
        )


class AIRequestOptions(BaseModel):
    """Per-request inference controls."""

    model: str | None = None
    system_instruction: str | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    timeout_sec: float | None = Field(default=None, gt=0)


class AIResponse(BaseModel, Generic[SchemaT]):
    """Normalized AI response payload with token and latency telemetry."""

    text: str
    parsed: SchemaT | None = None
    model: str
    provider: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = 0.0


@runtime_checkable
class AIProvider(Protocol):
    """Interface that all LLM providers must implement.

    Keeping AI generation behind this interface ensures CodeForge remains decoupled
    from any single model vendor and strictly separated from benchmark evaluation.
    """

    provider_name: str

    async def generate_text(
        self,
        prompt: str,
        *,
        options: AIRequestOptions | None = None,
    ) -> AIResponse[None]:
        """Generate an unstructured text response."""
        ...

    async def generate_structured(
        self,
        prompt: str,
        response_schema: type[SchemaT],
        *,
        options: AIRequestOptions | None = None,
    ) -> AIResponse[SchemaT]:
        """Generate a JSON response validated against a Pydantic schema."""
        ...

    def get_usage_totals(self) -> TokenUsage:
        """Return cumulative token usage tracked by this client instance."""
        ...
