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
_TRIVIAL_ENV_VALUES = frozenset({"true", "false", "none", "null", "yes", "no", "on", "off"})
_NUMERIC_ENV_VALUE_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_SECRET_VALUE_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        r"(?i)((?:api[-_ ]?key|gemini_api_key|github_token|secret|password|token)"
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


def redact_value(
    value: Any,
    *,
    project_root: Path | None = None,
    environ: dict[str, str] | None = None,
) -> Any:
    """Recursively redact strings inside nested dict/list structures."""
    if isinstance(value, str):
        return redact_text(value, project_root=project_root, environ=environ)
    if isinstance(value, list):
        return [redact_value(item, project_root=project_root, environ=environ) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, project_root=project_root, environ=environ) for item in value]
    if isinstance(value, dict):
        return {
            redact_text(str(k), project_root=project_root, environ=environ): redact_value(
                v, project_root=project_root, environ=environ
            )
            for k, v in value.items()
        }
    return value
