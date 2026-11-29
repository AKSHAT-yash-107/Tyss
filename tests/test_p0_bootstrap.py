"""P0 bootstrap smoke tests verifying config, GeminiClient, and FastAPI health."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors
from pydantic import BaseModel

from codeforge.api import create_app
from codeforge.config import Settings, get_settings
from codeforge.services.ai_provider import (
    AIConfigurationError,
    AIProvider,
    AIRateLimitError,
    AIRequestOptions,
    AITimeoutError,
)
from codeforge.services.gemini_client import GeminiClient


class _SampleBugReport(BaseModel):
    summary: str
    severity: str


def test_settings_loads_gemini_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-pro")
    settings = Settings(_env_file=None)
    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "test-secret-key"
    assert settings.gemini_model == "gemini-2.5-pro"


def test_gemini_client_implements_ai_provider_protocol() -> None:
    settings = Settings(_env_file=None, GEMINI_API_KEY="dummy")
    client = GeminiClient(settings=settings)
    assert isinstance(client, AIProvider)
    assert client.provider_name == "gemini"


async def test_gemini_client_requires_api_key() -> None:
    settings = Settings(_env_file=None, GEMINI_API_KEY=None)
    client = GeminiClient(settings=settings)
    with pytest.raises(AIConfigurationError, match="GEMINI_API_KEY"):
        await client.generate_text("hello")


async def test_gemini_client_structured_output_and_usage_tracking() -> None:
    fake_response = SimpleNamespace(
        text='{"summary": "Null check missing", "severity": "high"}',
        parsed=_SampleBugReport(summary="Null check missing", severity="high"),
        usage_metadata=SimpleNamespace(
            prompt_token_count=12,
            candidates_token_count=8,
            total_token_count=20,
            cached_content_token_count=2,
        ),
    )
    fake_sdk_client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=AsyncMock(return_value=fake_response))
        )
    )
    settings = Settings(_env_file=None, GEMINI_API_KEY="dummy", GEMINI_MODEL="gemini-2.5-flash")
    client = GeminiClient(settings=settings, client=fake_sdk_client)

    res = await client.generate_structured("Analyze bug", _SampleBugReport)

    assert res.parsed == _SampleBugReport(summary="Null check missing", severity="high")
    assert res.model == "gemini-2.5-flash"
    assert res.usage.prompt_tokens == 12
    assert res.usage.completion_tokens == 8
    assert res.usage.total_tokens == 20
    assert res.usage.cached_tokens == 2
    assert client.get_usage_totals().total_tokens == 20


async def test_gemini_client_retries_and_raises_rate_limit() -> None:
    rate_limit_exc = genai_errors.APIError(
        429,
        {"error": {"message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}},
    )
    generate_mock = AsyncMock(side_effect=rate_limit_exc)
    fake_sdk_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_mock))
    )
    settings = Settings(_env_file=None, GEMINI_API_KEY="dummy", GEMINI_MAX_RETRIES=1)
    client = GeminiClient(settings=settings, client=fake_sdk_client)

    with pytest.raises(AIRateLimitError):
        await client.generate_text("hello")

    assert generate_mock.await_count == 2


async def test_gemini_client_timeout_handling() -> None:
    generate_mock = AsyncMock(side_effect=TimeoutError("deadline exceeded"))
    fake_sdk_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_mock))
    )
    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="dummy",
        GEMINI_MAX_RETRIES=0,
        GEMINI_TIMEOUT_SEC=1.0,
    )
    client = GeminiClient(settings=settings, client=fake_sdk_client)

    with pytest.raises(AITimeoutError):
        await client.generate_text("hello", options=AIRequestOptions(timeout_sec=0.5))


def test_fastapi_health_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    app = create_app()
    with TestClient(app) as http:
        resp = http.get("/health")
    get_settings.cache_clear()

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ok"
    assert payload["gemini_configured"] is False
    assert "gemini_model" in payload
