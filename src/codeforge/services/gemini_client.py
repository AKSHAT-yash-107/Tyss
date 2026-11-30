"""Dedicated Google Gemini AI service built on the official google-genai SDK."""

import asyncio
import time
from typing import Any

import httpx
import structlog

try:
    import httpx2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    httpx2 = None

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from codeforge.config import Settings, get_settings
from codeforge.services.ai_provider import (
    AIConfigurationError,
    AIProviderError,
    AIRateLimitError,
    AIRequestOptions,
    AIResponse,
    AITimeoutError,
    SchemaT,
    TokenUsage,
)

logger = structlog.get_logger(__name__)

_TIMEOUT_ERRORS: tuple[type[BaseException], ...] = (
    (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException, httpx2.TimeoutException)
    if httpx2 is not None
    else (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)
)
_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    (httpx.HTTPError, httpx2.HTTPError, OSError)
    if httpx2 is not None
    else (httpx.HTTPError, OSError)
)


class _TransientGeminiError(AIProviderError):
    """Internal retryable wrapper around transient Gemini API errors."""

    def __init__(self, cause: Exception, is_rate_limit: bool = False) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.is_rate_limit = is_rate_limit


def _extract_usage(response: Any) -> TokenUsage:
    """Extract normalized token counts from a google-genai response."""
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return TokenUsage()
    prompt_tokens = getattr(meta, "prompt_token_count", None) or 0
    completion_tokens = getattr(meta, "candidates_token_count", None) or 0
    thoughts_tokens = getattr(meta, "thoughts_token_count", None) or 0
    total_tokens = getattr(meta, "total_token_count", None) or (
        prompt_tokens + completion_tokens + thoughts_tokens
    )
    cached_tokens = getattr(meta, "cached_content_token_count", None) or 0
    return TokenUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cached_tokens=cached_tokens,
        thoughts_tokens=thoughts_tokens,
    )


def _is_rate_limit_error(exc: genai_errors.APIError) -> bool:
    """Return True if a Gemini APIError indicates quota/rate limiting (HTTP 429)."""
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    return code == 429 or "RESOURCE_EXHAUSTED" in status


def _is_retryable_api_error(exc: genai_errors.APIError) -> bool:
    """Return True if a Gemini APIError is transient (429 or 5xx)."""
    code = getattr(exc, "code", None)
    return _is_rate_limit_error(exc) or (isinstance(code, int) and 500 <= code < 600)


_UNSUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "additionalProperties",
        "additional_properties",
        "$defs",
        "$schema",
        "$id",
        "exclusiveMinimum",
        "exclusiveMaximum",
    }
)


def _sanitize_schema_node(
    node: Any,
    defs: dict[str, Any],
    seen_refs: frozenset[str],
) -> Any:
    """Recursively resolve $ref entries and strip keys rejected by the Gemini API."""
    if isinstance(node, list):
        return [_sanitize_schema_node(item, defs, seen_refs) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
            raise ValueError(f"Unsupported or unresolved JSON schema $ref: {ref!r}")
        ref_name = ref[len("#/$defs/") :]
        if ref_name in seen_refs:
            raise ValueError(f"Cyclic JSON schema $ref detected: {ref!r}")
        if ref_name not in defs:
            raise ValueError(f"Unresolved JSON schema $ref target: {ref!r}")
        resolved = _sanitize_schema_node(defs[ref_name], defs, seen_refs | {ref_name})
        if not isinstance(resolved, dict):
            return resolved
        merged = dict(resolved)
        for key, value in node.items():
            if key == "$ref" or key in _UNSUPPORTED_SCHEMA_KEYS:
                continue
            merged[key] = _sanitize_schema_node(value, defs, seen_refs)
        return merged

    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key in _UNSUPPORTED_SCHEMA_KEYS:
            continue
        if key == "const":
            cleaned["enum"] = [value]
            continue
        if key == "properties" and isinstance(value, dict):
            cleaned[key] = {
                prop_name: _sanitize_schema_node(prop_schema, defs, seen_refs)
                for prop_name, prop_schema in value.items()
            }
        else:
            cleaned[key] = _sanitize_schema_node(value, defs, seen_refs)
    return cleaned


def build_gemini_response_schema(model_cls: type[BaseModel]) -> dict[str, Any]:
    """Build a Gemini-compatible JSON schema by resolving $defs and stripping extra guards."""
    raw_schema = model_cls.model_json_schema()
    defs = raw_schema.get("$defs")
    defs_map = defs if isinstance(defs, dict) else {}
    sanitized = _sanitize_schema_node(raw_schema, defs_map, frozenset())
    if not isinstance(sanitized, dict):
        raise ValueError(f"Expected dict schema for {model_cls.__name__}")
    return sanitized


class GeminiClient:
    """Google Gemini AI client implementing the provider-agnostic AIProvider interface."""

    provider_name: str = "gemini"

    def __init__(
        self,
        settings: Settings | None = None,
        client: genai.Client | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._injected_client = client
        self._usage_totals = TokenUsage()

    @property
    def default_model(self) -> str:
        """Return the configured default Gemini model name."""
        return self._settings.gemini_model

    def get_usage_totals(self) -> TokenUsage:
        """Return cumulative token usage across all calls on this client."""
        return self._usage_totals.model_copy()

    def _build_client(self, timeout_sec: float) -> genai.Client:
        """Construct or return a google.genai.Client with configured credentials and timeout."""
        if self._injected_client is not None:
            return self._injected_client

        api_key = (
            self._settings.gemini_api_key.get_secret_value()
            if self._settings.gemini_api_key is not None
            else ""
        ).strip()
        if not api_key:
            raise AIConfigurationError(
                "GEMINI_API_KEY is not configured. Set it in the environment or .env file."
            )

        timeout_ms = max(1, int(timeout_sec * 1000))
        return genai.Client(
            api_key=api_key,
            http_options=genai_types.HttpOptions(timeout=timeout_ms),
        )

    async def generate_text(
        self,
        prompt: str,
        *,
        options: AIRequestOptions | None = None,
    ) -> AIResponse[None]:
        """Generate an unstructured text response from Gemini."""
        opts = options or AIRequestOptions()
        raw_response, model_name, latency_ms = await self._call_with_retries(
            prompt=prompt,
            options=opts,
            response_schema=None,
        )
        text = getattr(raw_response, "text", None) or ""
        usage = _extract_usage(raw_response)
        self._usage_totals = self._usage_totals.add(usage)
        if not text.strip():
            raise AIProviderError("Gemini returned an empty response for text output.")
        return AIResponse[None](
            text=text,
            parsed=None,
            model=model_name,
            provider=self.provider_name,
            usage=usage,
            latency_ms=latency_ms,
        )

    async def generate_structured(
        self,
        prompt: str,
        response_schema: type[SchemaT],
        *,
        options: AIRequestOptions | None = None,
    ) -> AIResponse[SchemaT]:
        """Generate a structured JSON response validated against a Pydantic schema."""
        opts = options or AIRequestOptions()
        raw_response, model_name, latency_ms = await self._call_with_retries(
            prompt=prompt,
            options=opts,
            response_schema=response_schema,
        )
        text = getattr(raw_response, "text", None) or ""
        usage = _extract_usage(raw_response)
        self._usage_totals = self._usage_totals.add(usage)
        parsed = self._parse_structured_output(raw_response, text, response_schema)
        return AIResponse[SchemaT](
            text=text,
            parsed=parsed,
            model=model_name,
            provider=self.provider_name,
            usage=usage,
            latency_ms=latency_ms,
        )

    def _parse_structured_output(
        self,
        raw_response: Any,
        text: str,
        response_schema: type[SchemaT],
    ) -> SchemaT:
        """Validate structured output against response_schema."""
        sdk_parsed = getattr(raw_response, "parsed", None)
        if isinstance(sdk_parsed, response_schema):
            return sdk_parsed
        if sdk_parsed is not None:
            try:
                return response_schema.model_validate(sdk_parsed)
            except ValidationError as exc:
                raise AIProviderError(
                    f"Gemini structured response failed schema validation: {exc}"
                ) from exc

        if not text.strip():
            raise AIProviderError("Gemini returned an empty response for structured output.")
        try:
            return response_schema.model_validate_json(text)
        except ValidationError as exc:
            raise AIProviderError(
                f"Gemini JSON output failed {response_schema.__name__} validation: {exc}"
            ) from exc

    async def _call_with_retries(
        self,
        *,
        prompt: str,
        options: AIRequestOptions,
        response_schema: type[Any] | None,
    ) -> tuple[Any, str, float]:
        """Execute a Gemini generate_content call with timeout and retry handling."""
        model_name = options.model or self._settings.gemini_model
        timeout_sec = options.timeout_sec or self._settings.gemini_timeout_sec
        max_attempts = self._settings.gemini_max_retries + 1
        client = self._build_client(timeout_sec)

        config_kwargs: dict[str, Any] = {"temperature": options.temperature}
        if options.system_instruction is not None:
            config_kwargs["system_instruction"] = options.system_instruction
        if options.max_output_tokens is not None:
            config_kwargs["max_output_tokens"] = options.max_output_tokens
        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            if isinstance(response_schema, type) and issubclass(response_schema, BaseModel):
                config_kwargs["response_schema"] = build_gemini_response_schema(response_schema)
            else:
                config_kwargs["response_schema"] = response_schema
        config = genai_types.GenerateContentConfig(**config_kwargs)

        started = time.perf_counter()
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(max_attempts),
                wait=wait_exponential_jitter(initial=0.5, max=10.0),
                retry=retry_if_exception_type(_TransientGeminiError),
                reraise=True,
            ):
                with attempt:
                    raw_response = await self._invoke_once(
                        client=client,
                        model_name=model_name,
                        prompt=prompt,
                        config=config,
                        timeout_sec=timeout_sec,
                    )
                    latency_ms = round((time.perf_counter() - started) * 1000, 2)
                    return raw_response, model_name, latency_ms
        except _TransientGeminiError as exc:
            cause = exc.cause
            if exc.is_rate_limit:
                raise AIRateLimitError(f"Gemini rate limit exceeded: {cause}") from cause
            if isinstance(cause, _TIMEOUT_ERRORS):
                raise AITimeoutError(
                    f"Gemini request timed out after {timeout_sec}s: {cause}"
                ) from cause
            raise AIProviderError(f"Gemini request failed after retries: {cause}") from cause

        raise AIProviderError("Unexpected retry termination in GeminiClient.")

    async def _invoke_once(
        self,
        *,
        client: genai.Client,
        model_name: str,
        prompt: str,
        config: genai_types.GenerateContentConfig,
        timeout_sec: float,
    ) -> Any:
        """Perform a single async generate_content request and classify errors."""
        try:
            return await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=config,
                ),
                timeout=timeout_sec,
            )
        except genai_errors.APIError as exc:
            if _is_retryable_api_error(exc):
                logger.warning(
                    "gemini_retryable_api_error",
                    code=getattr(exc, "code", None),
                    status=getattr(exc, "status", None),
                )
                raise _TransientGeminiError(exc, is_rate_limit=_is_rate_limit_error(exc)) from exc
            raise AIProviderError(
                f"Gemini API error ({getattr(exc, 'code', 'unknown')}): {exc}"
            ) from exc
        except _TIMEOUT_ERRORS as exc:
            logger.warning("gemini_timeout", timeout_sec=timeout_sec)
            raise _TransientGeminiError(exc) from exc
        except _TRANSPORT_ERRORS as exc:
            logger.warning("gemini_transport_error", error=str(exc))
            raise _TransientGeminiError(exc) from exc
