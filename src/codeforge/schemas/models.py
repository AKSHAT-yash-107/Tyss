"""Canonical Pydantic v2 domain schemas for CodeForge."""

from __future__ import annotations

import math
import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    model_validator,
)

_SHA1_HEX_RE = re.compile(r"^[0-9a-fA-F]{40}$")
MAX_TEST_TIMEOUT_SECONDS = 3600


def _require_non_empty(value: str) -> str:
    """Reject empty or whitespace-only strings."""
    if not value.strip():
        raise ValueError("Value must not be empty or whitespace-only.")
    return value


def _validate_sha1_hex(value: str) -> str:
    """Validate a 40-character hexadecimal SHA-1 digest and normalize to lowercase."""
    if not _SHA1_HEX_RE.fullmatch(value):
        raise ValueError("Commit SHA must be a 40-character hexadecimal string.")
    return value.lower()


def _validate_relative_path(value: str, *, allow_dot: bool) -> str:
    """Ensure a path is relative, non-empty, and free of traversal segments."""
    if not value.strip() or "\x00" in value:
        raise ValueError("Path must be non-empty and must not contain NUL bytes.")
    if value.startswith(("/", "\\")):
        raise ValueError("Path must be relative, not absolute.")
    win_path = PureWindowsPath(value)
    posix_path = PurePosixPath(value)
    if win_path.drive or win_path.is_absolute() or posix_path.is_absolute():
        raise ValueError("Path must be relative, not absolute.")
    segments = re.split(r"[/\\]", value)
    if ".." in segments:
        raise ValueError("Path traversal ('..') is not allowed.")
    if not allow_dot and (value in (".", "./", ".\\") or value.endswith(("/", "\\"))):
        raise ValueError("Affected file path must reference a file, not a directory.")
    return value


def _validate_working_directory(value: str) -> str:
    """Validate TestSpecification working_directory as a safe relative path."""
    return _validate_relative_path(value, allow_dot=True)


def _validate_affected_file(value: str) -> str:
    """Validate an affected file entry as a safe relative file path."""
    return _validate_relative_path(value, allow_dot=False)


def _validate_command(value: list[str]) -> list[str]:
    """Validate that a command list is non-empty and has no empty arguments."""
    if not value:
        raise ValueError("Command must contain at least one argument.")
    for arg in value:
        if not arg.strip():
            raise ValueError("Command arguments must not be empty strings.")
    return value


def _validate_environment(value: dict[str, str]) -> dict[str, str]:
    """Validate that all environment variable names are non-empty."""
    for key in value:
        if not key.strip():
            raise ValueError("Environment variable keys must not be empty.")
    return value


def _validate_non_negative_duration(value: float) -> float:
    """Ensure execution duration is finite and non-negative."""
    if not math.isfinite(value) or value < 0.0:
        raise ValueError("Execution duration must be a finite, non-negative number.")
    return value


NonEmptyStr = Annotated[str, AfterValidator(_require_non_empty)]
Sha1HexStr = Annotated[str, AfterValidator(_validate_sha1_hex)]
RelativeDirStr = Annotated[str, AfterValidator(_validate_working_directory)]
RelativeFileStr = Annotated[str, AfterValidator(_validate_affected_file)]
CommandList = Annotated[list[str], AfterValidator(_validate_command)]
EnvDict = Annotated[dict[str, str], AfterValidator(_validate_environment)]
NonNegativeDuration = Annotated[float, AfterValidator(_validate_non_negative_duration)]


class RepositorySnapshot(BaseModel):
    """Immutable snapshot of a Git repository state at task capture time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository_url: HttpUrl
    repository_full_name: NonEmptyStr
    commit_sha: Sha1HexStr
    default_branch: NonEmptyStr | None = None
    captured_at: AwareDatetime
    tree_hash: NonEmptyStr | None = None


class TestSpecification(BaseModel):
    """Immutable specification of how a benchmark task's test suite is executed."""

    __test__ = False

    model_config = ConfigDict(frozen=True, extra="forbid")

    test_id: UUID
    framework: NonEmptyStr
    command: CommandList
    working_directory: RelativeDirStr = "."
    timeout_seconds: int = Field(gt=0, le=MAX_TEST_TIMEOUT_SECONDS)
    environment: EnvDict = Field(default_factory=dict)
    expected_exit_code: int = 0


class BenchmarkTask(BaseModel):
    """Canonical benchmark task definition decoupled from candidate/gold patches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: UUID
    title: NonEmptyStr
    description: NonEmptyStr
    repository: RepositorySnapshot
    test_specification: TestSpecification
    difficulty: Literal["easy", "medium", "hard"]
    bug_category: NonEmptyStr
    affected_files: list[RelativeFileStr] = Field(min_length=1)
    gold_patch_ref: NonEmptyStr | None = None
    created_at: AwareDatetime


class EvaluationResult(BaseModel):
    """Deterministic Docker/Pytest evaluation outcome for a candidate patch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    evaluation_id: UUID
    task_id: UUID
    candidate_patch_hash: NonEmptyStr
    status: Literal["passed", "failed", "error", "timed_out"]
    exit_code: int | None = None
    total_tests: int = Field(ge=0)
    passed_tests: int = Field(ge=0)
    failed_tests: int = Field(ge=0)
    duration_seconds: NonNegativeDuration
    stdout: str
    stderr: str
    evaluated_at: AwareDatetime
    evaluator_version: NonEmptyStr

    @model_validator(mode="after")
    def _validate_test_outcome_consistency(self) -> EvaluationResult:
        """Enforce consistency between test counts, exit code, and evaluation status."""
        if self.passed_tests + self.failed_tests > self.total_tests:
            raise ValueError("passed_tests + failed_tests must not exceed total_tests.")
        if self.status == "passed":
            if self.failed_tests != 0:
                raise ValueError("Passed evaluations must have failed_tests == 0.")
            if self.exit_code != 0:
                raise ValueError("Passed evaluations must have exit_code == 0.")
        return self


__all__ = [
    "BenchmarkTask",
    "EvaluationResult",
    "MAX_TEST_TIMEOUT_SECONDS",
    "RepositorySnapshot",
    "TestSpecification",
]
