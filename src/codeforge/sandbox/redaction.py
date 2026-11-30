"""Redaction utilities keeping secrets, env values, and local user paths out of logs."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

_SENSITIVE_ENV_KEY_RE = re.compile(
    r"(?:KEY|TOKEN|SECRET|PASS|AUTH|CREDENTIAL|COOKIE|SESSION|CERT|PRIVATE)",
    re.IGNORECASE,
)
_EXPLICIT_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwords",
        "passwd",
        "passphrase",
        "pwd",
        "secret",
        "secrets",
        "client_secret",
        "client_secrets",
        "api_key",
        "api_keys",
        "apikey",
        "apikeys",
        "access_token",
        "access_tokens",
        "refresh_token",
        "refresh_tokens",
        "id_token",
        "auth_token",
        "bearer_token",
        "session_token",
        "csrf_token",
        "jwt",
        "token",
        "tokens",
        "authorization",
        "auth",
        "cookie",
        "cookies",
        "set_cookie",
        "private_key",
        "credential",
        "credentials",
        "secret_key",
        "signing_key",
        "encryption_key",
        "master_key",
        "gemini_api_key",
        "github_token",
        "x_api_key",
    }
)
_SENSITIVE_KEY_SUFFIXES = (
    "_password",
    "_passwords",
    "_passwd",
    "_passphrase",
    "_pwd",
    "_secret",
    "_secrets",
    "_api_key",
    "_apikey",
    "_access_token",
    "_refresh_token",
    "_id_token",
    "_auth_token",
    "_bearer_token",
    "_session_token",
    "_private_key",
    "_secret_key",
    "_signing_key",
    "_encryption_key",
    "_credential",
    "_credentials",
    "_cookie",
    "_cookies",
    "_authorization",
    "_token",
)
_NON_SECRET_DIAGNOSTIC_KEYS = frozenset(
    {
        "total_tokens",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "thoughts_tokens",
        "total_tokens_used",
        "max_output_tokens",
        "max_output_tokens_per_call",
        "max_total_tokens",
        "token_count",
    }
)
_NON_SECRET_SUFFIXES = (
    "_tokens",
    "_tokens_used",
    "_token_count",
    "_configured",
    "_enabled",
    "_limit",
    "_count",
)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TRIVIAL_ENV_VALUES = frozenset({"true", "false", "none", "null", "yes", "no", "on", "off"})
_NUMERIC_ENV_VALUE_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_SECRET_VALUE_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        r"(?i)((?:gemini_api_key|github_token|access[-_ ]?token|refresh[-_ ]?token|"
        r"client[-_ ]?secret|api[-_ ]?key|x-api-key|authorization|secret|password|passwd|token)"
        r"\s*[:=]\s*)([^\s\"']+)"
    ),
)


def _path_variants(path: Path) -> list[str]:
    raw = str(path)
    posix = path.as_posix()
    escaped = raw.replace("\\", "\\\\")
    variants = [raw, posix, escaped]
    return sorted({v for v in variants if len(v) >= 4}, key=len, reverse=True)


def _collect_secret_values(environ: dict[str, str] | None = None) -> list[str]:
    env = os.environ if environ is None else environ
    secrets: set[str] = set()
    for key, val in env.items():
        stripped = val.strip() if val else ""
        if len(stripped) < 4:
            continue
        if stripped.lower() in _TRIVIAL_ENV_VALUES or _NUMERIC_ENV_VALUE_RE.fullmatch(stripped):
            continue
        if _SENSITIVE_ENV_KEY_RE.search(key):
            secrets.add(stripped)
    return sorted(secrets, key=len, reverse=True)


def redact_text(
    text: str,
    *,
    project_root: Path | None = None,
    environ: dict[str, str] | None = None,
) -> str:
    """Redact API keys, sensitive env values, and local user/home paths from text."""
    if not text:
        return text

    redacted = text
    for secret in _collect_secret_values(environ):
        redacted = redacted.replace(secret, "<REDACTED>")

    redacted = _SECRET_VALUE_PATTERNS[0].sub("<REDACTED>", redacted)
    redacted = _SECRET_VALUE_PATTERNS[1].sub("<REDACTED>", redacted)
    redacted = _SECRET_VALUE_PATTERNS[2].sub("<REDACTED>", redacted)
    redacted = _SECRET_VALUE_PATTERNS[3].sub(r"\1<REDACTED>", redacted)
    redacted = _SECRET_VALUE_PATTERNS[4].sub(r"\1<REDACTED>", redacted)

    if project_root is not None:
        for variant in _path_variants(project_root.resolve()):
            redacted = redacted.replace(variant, "<REPO_ROOT>")
        for variant in _path_variants(project_root):
            redacted = redacted.replace(variant, "<REPO_ROOT>")

    env = os.environ if environ is None else environ
    home_candidates = [Path.home()]
    for env_key in ("USERPROFILE", "HOME"):
        val = env.get(env_key)
        if val:
            home_candidates.append(Path(val))

    for home in home_candidates:
        for variant in _path_variants(home):
            redacted = redacted.replace(variant, "<HOME>")

    username = env.get("USERNAME") or env.get("USER") or Path.home().name
    if username and len(username) >= 2:
        user_pattern = re.compile(
            rf"(?i)([/\\](?:Users|home)[/\\]){re.escape(username)}(?=[/\\]|$|\b)"
        )
        redacted = user_pattern.sub(r"\1<USER>", redacted)

    return redacted


def _normalize_key(raw_key: str) -> str:
    snake = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", raw_key)
    return _NON_ALNUM_RE.sub("_", snake.lower()).strip("_")


def _is_sensitive_key(raw_key: str) -> bool:
    norm = _normalize_key(raw_key)
    if not norm:
        return False
    if norm in _NON_SECRET_DIAGNOSTIC_KEYS or norm.endswith(_NON_SECRET_SUFFIXES):
        return False
    if norm in _EXPLICIT_SENSITIVE_KEYS:
        return True
    return norm.endswith(_SENSITIVE_KEY_SUFFIXES)


def redact_value(
    value: Any,
    *,
    project_root: Path | None = None,
    environ: dict[str, str] | None = None,
    _inside_sensitive: bool = False,
) -> Any:
    """Recursively redact secrets by key and value inside dict/list structures."""
    if isinstance(value, bool):
        return value
    if _inside_sensitive:
        if isinstance(value, (str, bytes, int, float)):
            return "<REDACTED>"
        if isinstance(value, (list, tuple)):
            return [
                redact_value(
                    item,
                    project_root=project_root,
                    environ=environ,
                    _inside_sensitive=True,
                )
                for item in value
            ]
        if isinstance(value, dict):
            return {
                redact_text(str(k), project_root=project_root, environ=environ): redact_value(
                    v,
                    project_root=project_root,
                    environ=environ,
                    _inside_sensitive=True,
                )
                for k, v in value.items()
            }
        return "<REDACTED>"
    if isinstance(value, str):
        return redact_text(value, project_root=project_root, environ=environ)
    if isinstance(value, (list, tuple)):
        return [redact_value(item, project_root=project_root, environ=environ) for item in value]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            clean_key = redact_text(key_str, project_root=project_root, environ=environ)
            sensitive = _is_sensitive_key(key_str)
            result[clean_key] = redact_value(
                v,
                project_root=project_root,
                environ=environ,
                _inside_sensitive=sensitive,
            )
        return result
    return value
