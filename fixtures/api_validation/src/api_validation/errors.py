"""Structured validation error types for order request validation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ValidationIssue:
    """Single field-level validation failure."""

    field: str
    code: str
    message: str


class PayloadValidationError(ValueError):
    """Raised when one or more request payload fields fail validation."""

    def __init__(self, issues: list[ValidationIssue]) -> None:
        self.issues = tuple(issues)
        summary = "; ".join(f"{issue.field}: {issue.message}" for issue in self.issues)
        super().__init__(f"Payload validation failed ({len(self.issues)} issue(s)): {summary}")
