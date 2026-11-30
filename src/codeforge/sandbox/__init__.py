"""Isolated Docker + Harbor validation harness."""

from codeforge.sandbox.docker_harness import (
    ContainerRunOutcome,
    check_agent_container_isolation,
    check_harbor_network_enforcement,
    evaluate_patch_in_verifier,
    find_harbor_executable,
    run_command_with_timeout,
    run_spec_cheat_and_isolation_checks,
    run_verifier_container_with_setup,
)
from codeforge.sandbox.models import (
    BatchTaskOutcome,
    BatchValidationSummary,
    GateResult,
    ValidationReport,
)
from codeforge.sandbox.redaction import redact_text, redact_value
from codeforge.sandbox.validator import (
    collect_tool_versions,
    validate_all_tasks,
    validate_task,
)

__all__ = [
    "BatchTaskOutcome",
    "BatchValidationSummary",
    "ContainerRunOutcome",
    "GateResult",
    "ValidationReport",
    "check_agent_container_isolation",
    "check_harbor_network_enforcement",
    "collect_tool_versions",
    "evaluate_patch_in_verifier",
    "find_harbor_executable",
    "redact_text",
    "redact_value",
    "run_command_with_timeout",
    "run_spec_cheat_and_isolation_checks",
    "run_verifier_container_with_setup",
    "validate_all_tasks",
    "validate_task",
]
