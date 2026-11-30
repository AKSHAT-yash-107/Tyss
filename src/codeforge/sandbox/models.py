"""Pydantic v2 models for sandbox validation gate results and reports."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class GateResult(BaseModel):
    """Structured outcome of a single validation gate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: str
    category: str
    status: Literal["passed", "failed", "error"]
    reward: float | None = None
    duration_seconds: float = Field(ge=0.0)
    log_path: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ValidationReport(BaseModel):
    """Complete redacted validation report written by `codeforge validate`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_name: str
    spec_dir: str
    output_dir: str
    git_commit: str | None = None
    git_dirty: bool | None = None
    timestamp_utc: str
    tool_versions: dict[str, str]
    total_duration_seconds: float = Field(ge=0.0)
    overall_status: Literal["passed", "failed", "error"]
    failed_gates: list[str]
    errored_gates: list[str] = Field(default_factory=list)
    gates: list[GateResult]


class BatchTaskOutcome(BaseModel):
    """Per-task summary inside a `codeforge validate --all` batch run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task: str
    task_name: str
    status: Literal["passed", "failed", "error"]
    failed_gates: list[str] = Field(default_factory=list)
    errored_gates: list[str] = Field(default_factory=list)
    report_path: str | None = None
    error: str | None = None
    duration_seconds: float = Field(ge=0.0)


class BatchValidationSummary(BaseModel):
    """Summary JSON written by `codeforge validate --all`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    specs_dir: str
    output_dir: str
    timestamp_utc: str
    tool_versions: dict[str, str]
    total_duration_seconds: float = Field(ge=0.0)
    overall_status: Literal["passed", "failed", "error"]
    passed_tasks: list[str] = Field(default_factory=list)
    failed_tasks: list[str] = Field(default_factory=list)
    errored_tasks: list[str] = Field(default_factory=list)
    skipped_drafts: list[str] = Field(default_factory=list)
    error: str | None = None
    tasks: list[BatchTaskOutcome] = Field(default_factory=list)
