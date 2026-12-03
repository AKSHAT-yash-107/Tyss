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
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_ORG_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_DOCKER_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")
_APT_PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]{0,127}(?:=[A-Za-z0-9.+:~-]+)?$")
_POSIX_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_CONTAINER_ABS_DIR_RE = re.compile(r"^/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?$")
_SHELL_UNSAFE_CHARS_RE = re.compile(r"[\r\n\x00\"'`$;|&<>(){}*?\s]")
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


def _validate_identifier(value: str) -> str:
    """Validate short alphanumeric identifiers like rule_id and mutant_id."""
    if not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"Identifier {value!r} must match {_IDENTIFIER_RE.pattern}.")
    return value


def _validate_org_name(value: str) -> str:
    """Validate task_name in org/name format without path traversal."""
    if not _ORG_NAME_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"Task name {value!r} must be in 'org/name' format.")
    return value


def _validate_docker_image(value: str) -> str:
    if not _DOCKER_IMAGE_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"Unsafe or invalid Docker base image reference: {value!r}")
    return value


def _validate_apt_package(value: str) -> str:
    if not _APT_PACKAGE_RE.fullmatch(value):
        raise ValueError(f"Unsafe or invalid apt package name: {value!r}")
    return value


def _validate_posix_username(value: str) -> str:
    if not _POSIX_USER_RE.fullmatch(value):
        raise ValueError(f"Unsafe or invalid container username: {value!r}")
    return value


def _validate_container_abs_dir(value: str) -> str:
    if not _CONTAINER_ABS_DIR_RE.fullmatch(value) or ".." in value.split("/"):
        raise ValueError(f"Unsafe or invalid container absolute directory: {value!r}")
    return value


def _validate_package_version(value: str) -> str:
    if not _SAFE_VERSION_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"Unsafe or invalid package version: {value!r}")
    return value


def _validate_git_ref(value: str) -> str:
    if not _SAFE_GIT_REF_RE.fullmatch(value) or ".." in value or value.endswith("/"):
        raise ValueError(f"Unsafe or invalid git branch/tag reference: {value!r}")
    return value


def _validate_allowed_host(value: str) -> str:
    if not _SAFE_HOST_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"Unsafe or invalid allowlist host: {value!r}")
    return value


def _validate_shell_safe_rel_path(value: str, *, allow_dot: bool) -> str:
    cleaned = _validate_relative_path(value, allow_dot=allow_dot)
    if "\\" in cleaned or _SHELL_UNSAFE_CHARS_RE.search(cleaned):
        raise ValueError(f"Unsafe characters or backslash in container/repo path: {value!r}")
    return cleaned


def _validate_shell_safe_rel_file(value: str) -> str:
    return _validate_shell_safe_rel_path(value, allow_dot=False)


def _validate_shell_safe_rel_dir(value: str) -> str:
    return _validate_shell_safe_rel_path(value, allow_dot=True)


NonEmptyStr = Annotated[str, AfterValidator(_require_non_empty)]
IdentifierStr = Annotated[str, AfterValidator(_validate_identifier)]
OrgNameStr = Annotated[str, AfterValidator(_validate_org_name)]
Sha1HexStr = Annotated[str, AfterValidator(_validate_sha1_hex)]
RelativeDirStr = Annotated[str, AfterValidator(_validate_working_directory)]
RelativeFileStr = Annotated[str, AfterValidator(_validate_affected_file)]
ShellSafeRelDirStr = Annotated[str, AfterValidator(_validate_shell_safe_rel_dir)]
ShellSafeRelFileStr = Annotated[str, AfterValidator(_validate_shell_safe_rel_file)]
DockerImageStr = Annotated[str, AfterValidator(_validate_docker_image)]
AptPackageStr = Annotated[str, AfterValidator(_validate_apt_package)]
PosixUsernameStr = Annotated[str, AfterValidator(_validate_posix_username)]
ContainerAbsDirStr = Annotated[str, AfterValidator(_validate_container_abs_dir)]
PackageVersionStr = Annotated[str, AfterValidator(_validate_package_version)]
GitRefStr = Annotated[str, AfterValidator(_validate_git_ref)]
AllowedHostStr = Annotated[str, AfterValidator(_validate_allowed_host)]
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


class Rule(BaseModel):
    """A single numbered specification requirement linked to tests and mutants."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: IdentifierStr
    order: int = Field(ge=1)
    title: NonEmptyStr
    details: list[NonEmptyStr] = Field(min_length=1)


class Mutant(BaseModel):
    """A targeted single-rule regression patch used to verify test sensitivity."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mutant_id: IdentifierStr
    rule_id: IdentifierStr
    description: NonEmptyStr
    patch_path: RelativeFileStr


class TaskContainerConfig(BaseModel):
    """Container and environment configuration for building a Harbor task bundle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_image: DockerImageStr
    pytest_version: PackageVersionStr
    flit_core_version: PackageVersionStr
    apt_packages: list[AptPackageStr] = Field(default_factory=list)
    agent_apt_packages: list[AptPackageStr] = Field(default_factory=list)
    agent_user: PosixUsernameStr = "agent"
    verifier_runner_user: PosixUsernameStr = "verifier"
    workdir: ContainerAbsDirStr = "/workspace"
    verifier_repo_dir: ContainerAbsDirStr = "/opt/repo-clean"
    timeout_sec: float = Field(default=600.0, gt=0)
    agent_timeout_sec: float = Field(default=1800.0, gt=0)
    cpus: int = Field(default=2, ge=1)
    memory_mb: int = Field(default=2048, ge=256)
    storage_mb: int = Field(default=4096, ge=512)
    verifier_network_mode: Literal["no-network", "public", "allowlist"] = "no-network"
    agent_network_mode: Literal["no-network", "public", "allowlist"] = "no-network"
    agent_allowed_hosts: list[AllowedHostStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_network_policies(self) -> TaskContainerConfig:
        if self.agent_network_mode != "allowlist" and self.agent_allowed_hosts:
            raise ValueError(
                "agent_allowed_hosts is only valid when agent_network_mode == 'allowlist'."
            )
        if self.agent_network_mode == "allowlist" and not self.agent_allowed_hosts:
            raise ValueError(
                "agent_allowed_hosts must not be empty when agent_network_mode == 'allowlist'."
            )
        return self


class TaskSpec(BaseModel):
    """Canonical specification for a deterministic Harbor feature-development task."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_name: OrgNameStr
    version: NonEmptyStr
    description: NonEmptyStr
    license: NonEmptyStr | None = None
    status: Literal["draft", "accepted"] = "accepted"
    keywords: list[NonEmptyStr] = Field(default_factory=list)
    repo: OrgNameStr
    repo_url: HttpUrl
    base_version: GitRefStr
    base_commit: Sha1HexStr
    feature: IdentifierStr
    title: NonEmptyStr
    intro: NonEmptyStr
    allowed_reference_files: list[ShellSafeRelFileStr] = Field(min_length=1)
    reference_patch_path: ShellSafeRelFileStr = "solution.patch"
    alternative_patch_path: ShellSafeRelFileStr | None = None
    alternative_author: NonEmptyStr | None = None
    feature_test_path: ShellSafeRelFileStr
    feature_test_dest: ShellSafeRelFileStr
    test_suite_path: ShellSafeRelDirStr = "tests"
    rules: list[Rule] = Field(min_length=1)
    mutants: list[Mutant] = Field(default_factory=list)
    container: TaskContainerConfig

    @model_validator(mode="after")
    def _validate_rules_and_mutants(self) -> TaskSpec:
        repo_url_str = str(self.repo_url)
        if _SHELL_UNSAFE_CHARS_RE.search(repo_url_str):
            raise ValueError(f"Unsafe characters in repo_url: {repo_url_str!r}")
        rule_ids = [rule.rule_id for rule in self.rules]
        if len(set(rule_ids)) != len(rule_ids):
            raise ValueError("Rule IDs within a TaskSpec must be unique.")

        orders = sorted(rule.order for rule in self.rules)
        if orders != list(range(1, len(self.rules) + 1)):
            raise ValueError("Rule order values must be contiguous starting at 1.")

        mutant_ids = [mutant.mutant_id for mutant in self.mutants]
        if len(set(mutant_ids)) != len(mutant_ids):
            raise ValueError("Mutant IDs within a TaskSpec must be unique.")

        known_rules = set(rule_ids)
        for mutant in self.mutants:
            if mutant.rule_id not in known_rules:
                raise ValueError(
                    f"Mutant {mutant.mutant_id!r} references unknown rule {mutant.rule_id!r}."
                )
        return self


class ValidationResult(BaseModel):
    """Structured validation summary produced when checking and building a TaskSpec."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_name: NonEmptyStr
    valid: bool
    expected_feature_test_count: int = Field(ge=0)
    rule_coverage: dict[str, list[str]]
    missing_rule_tests: list[str] = Field(default_factory=list)
    unlinked_tests: list[str] = Field(default_factory=list)
    reference_patch_sha256: NonEmptyStr | None = None
    alternative_patch_sha256: NonEmptyStr | None = None
    mutant_ids: tuple[str, ...] = ()
    errors: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_outcome_consistency(self) -> ValidationResult:
        if self.valid and (self.errors or self.missing_rule_tests or self.unlinked_tests):
            raise ValueError(
                "Valid ValidationResult cannot have errors, missing_rule_tests, or unlinked_tests."
            )
        return self


def _validate_click_source_path(value: str) -> str:
    cleaned = _validate_relative_path(value, allow_dot=False)
    if "\\" in cleaned or not cleaned.startswith("src/click/") or not cleaned.endswith(".py"):
        raise ValueError(f"Source edit path {value!r} must be a POSIX path under 'src/click/*.py'.")
    return cleaned


ClickSourcePathStr = Annotated[str, AfterValidator(_validate_click_source_path)]


class SourceEditBlock(BaseModel):
    """Exact single-occurrence search/replace edit within an existing src/click/*.py file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: ClickSourcePathStr
    search: NonEmptyStr
    replace: str


class DraftMutantSpec(BaseModel):
    """Model-proposed mutant defined as exact search/replace edits on base Click files."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mutant_id: IdentifierStr
    rule_id: IdentifierStr
    description: NonEmptyStr
    edits: list[SourceEditBlock] = Field(min_length=1)


class DraftSpecPayload(BaseModel):
    """Structured initial AI draft containing only rules, intro, edits, tests, and mutants."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: NonEmptyStr
    intro: NonEmptyStr
    rules: list[Rule] = Field(min_length=1)
    source_edits: list[SourceEditBlock] = Field(min_length=1)
    alternative_edits: list[SourceEditBlock] = Field(default_factory=list)
    feature_test_code: NonEmptyStr
    mutants: list[DraftMutantSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_rule_links(self) -> DraftSpecPayload:
        rule_ids = [r.rule_id for r in self.rules]
        if len(set(rule_ids)) != len(rule_ids):
            raise ValueError("Rule IDs within DraftSpecPayload must be unique.")
        orders = sorted(r.order for r in self.rules)
        if orders != list(range(1, len(self.rules) + 1)):
            raise ValueError("Rule orders must be contiguous starting at 1.")
        mutant_ids = [m.mutant_id for m in self.mutants]
        if len(set(mutant_ids)) != len(mutant_ids):
            raise ValueError("Mutant IDs within DraftSpecPayload must be unique.")
        known = set(rule_ids)
        for mutant in self.mutants:
            if mutant.rule_id not in known:
                raise ValueError(
                    f"Mutant {mutant.mutant_id!r} references unknown rule {mutant.rule_id!r}."
                )
        return self


class DraftRepairPayload(BaseModel):
    """Structured AI repair containing ONLY patch edits; rules and tests are frozen."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_edits: list[SourceEditBlock] = Field(min_length=1)
    alternative_edits: list[SourceEditBlock] = Field(default_factory=list)
    mutants: list[DraftMutantSpec] = Field(min_length=1)


class DraftAttemptRecord(BaseModel):
    """Redacted telemetry and rejection reasons for one AI draft/repair attempt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    attempt: int = Field(ge=0)
    kind: Literal["initial", "repair"]
    model: str
    provider: str
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    raw_reply_path: str
    selected_sections: list[str] = Field(default_factory=list)
    passed: bool
    rejection_reasons: list[str] = Field(default_factory=list)


class DraftReport(BaseModel):
    """Persistent redacted audit record written to specs/<id>/draft_report.json."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    draft_id: str
    area: str
    spec_status: Literal["draft"] = "draft"
    outcome: Literal["draft_ready", "rejected"]
    provider: str
    model: str
    temperature: float = 0.0
    max_output_tokens_per_call: int = Field(gt=0)
    max_total_tokens: int = Field(gt=0)
    docker_timeout_sec: float = Field(gt=0)
    total_tokens_used: int = Field(default=0, ge=0)
    frozen_rules_sha256: str | None = None
    frozen_tests_sha256: str | None = None
    rejection_reasons: list[str] = Field(default_factory=list)
    attempts: list[DraftAttemptRecord] = Field(default_factory=list)


__all__ = [
    "BenchmarkTask",
    "ClickSourcePathStr",
    "DraftAttemptRecord",
    "DraftMutantSpec",
    "DraftRepairPayload",
    "DraftReport",
    "DraftSpecPayload",
    "EvaluationResult",
    "MAX_TEST_TIMEOUT_SECONDS",
    "Mutant",
    "RepositorySnapshot",
    "Rule",
    "SourceEditBlock",
    "TaskContainerConfig",
    "TaskSpec",
    "TestSpecification",
    "ValidationResult",
]
