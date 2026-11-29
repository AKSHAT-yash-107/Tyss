"""P0 bootstrap smoke tests verifying config, CLI, GeminiClient, and FastAPI health."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors
from pydantic import BaseModel
from typer.testing import CliRunner

import codeforge.services.gemini_client as gemini_client_module
from codeforge.api import create_app
from codeforge.cli import app as cli_app
from codeforge.config import Settings, get_settings
from codeforge.services.ai_provider import (
    AIConfigurationError,
    AIProvider,
    AIProviderError,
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


def test_settings_ignores_blank_env_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GEMINI_MODEL", "")
    settings = Settings(_env_file=None)
    assert settings.gemini_api_key is None
    assert settings.gemini_model == "gemini-3.5-flash-lite"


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
            thoughts_token_count=5,
        ),
    )
    fake_sdk_client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=AsyncMock(return_value=fake_response))
        )
    )
    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="dummy",
        GEMINI_MODEL="gemini-3.5-flash-lite",
    )
    client = GeminiClient(settings=settings, client=fake_sdk_client)

    res = await client.generate_structured("Analyze bug", _SampleBugReport)

    assert res.parsed == _SampleBugReport(summary="Null check missing", severity="high")
    assert res.model == "gemini-3.5-flash-lite"
    assert res.usage.prompt_tokens == 12
    assert res.usage.completion_tokens == 8
    assert res.usage.total_tokens == 20
    assert res.usage.cached_tokens == 2
    assert res.usage.thoughts_tokens == 5
    assert client.get_usage_totals().total_tokens == 20
    assert client.get_usage_totals().thoughts_tokens == 5


async def test_gemini_client_records_usage_before_structured_parse_error() -> None:
    fake_response = SimpleNamespace(
        text="{not valid json",
        parsed=None,
        usage_metadata=SimpleNamespace(
            prompt_token_count=10,
            candidates_token_count=5,
            thoughts_token_count=4,
            total_token_count=19,
            cached_content_token_count=0,
        ),
    )
    fake_sdk_client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=AsyncMock(return_value=fake_response))
        )
    )
    settings = Settings(_env_file=None, GEMINI_API_KEY="dummy")
    client = GeminiClient(settings=settings, client=fake_sdk_client)

    with pytest.raises(AIProviderError, match="validation"):
        await client.generate_structured("Analyze bug", _SampleBugReport)

    totals = client.get_usage_totals()
    assert totals.prompt_tokens == 10
    assert totals.completion_tokens == 5
    assert totals.thoughts_tokens == 4
    assert totals.total_tokens == 19


async def test_gemini_client_generate_text_raises_on_empty_reply() -> None:
    fake_response = SimpleNamespace(
        text="   \n",
        usage_metadata=SimpleNamespace(
            prompt_token_count=7,
            candidates_token_count=0,
            thoughts_token_count=3,
            total_token_count=10,
            cached_content_token_count=0,
        ),
    )
    fake_sdk_client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=AsyncMock(return_value=fake_response))
        )
    )
    settings = Settings(_env_file=None, GEMINI_API_KEY="dummy")
    client = GeminiClient(settings=settings, client=fake_sdk_client)

    with pytest.raises(AIProviderError, match="empty response"):
        await client.generate_text("hello")

    assert client.get_usage_totals().total_tokens == 10
    assert client.get_usage_totals().thoughts_tokens == 3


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


def test_gemini_client_has_no_utf8_bom() -> None:
    raw = Path(gemini_client_module.__file__).read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")


def test_cli_info_subcommand(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    get_settings.cache_clear()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    try:
        result = CliRunner().invoke(cli_app, ["info"])
    finally:
        get_settings.cache_clear()

    assert result.exit_code == 0
    assert "CodeForge" in result.stdout
    assert "Gemini Model: gemini-3.5-flash-lite" in result.stdout


def test_fastapi_health_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    get_settings.cache_clear()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    try:
        app = create_app()
        with TestClient(app) as http:
            resp = http.get("/health")
    finally:
        get_settings.cache_clear()

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ok"
    assert payload["gemini_configured"] is False
    assert "gemini_model" in payload


@pytest.mark.integration
async def test_live_gemini_structured_call() -> None:
    if os.environ.get("CODEFORGE_RUN_LIVE_GEMINI") != "1":
        pytest.skip("Live Gemini test requires CODEFORGE_RUN_LIVE_GEMINI=1 opt-in.")

    get_settings.cache_clear()
    try:
        settings = get_settings()
        if settings.gemini_api_key is None:
            pytest.skip("GEMINI_API_KEY must be set when CODEFORGE_RUN_LIVE_GEMINI=1.")
        client = GeminiClient(settings=settings)
        res = await client.generate_structured(
            "Return a short bug summary and severity for: division by zero when count is 0.",
            _SampleBugReport,
            options=AIRequestOptions(temperature=0.0),
        )
    finally:
        get_settings.cache_clear()

    assert res.parsed is not None
    assert res.usage.total_tokens > 0
