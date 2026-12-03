"""Unit tests for canonical CodeForge Pydantic v2 domain schemas."""

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from codeforge.schemas import (
    BenchmarkTask,
    EvaluationResult,
    RepositorySnapshot,
    TestSpecification,
)
from codeforge.schemas.models import MAX_TEST_TIMEOUT_SECONDS


def _make_snapshot(**overrides: object) -> RepositorySnapshot:
    defaults: dict[str, object] = {
        "repository_url": "https://github.com/example/codeforge-target",
        "repository_full_name": "example/codeforge-target",
        "commit_sha": "A" * 40,
        "default_branch": "main",
        "captured_at": datetime(2026, 11, 29, 10, 30, tzinfo=UTC),
        "tree_hash": "b" * 40,
    }
    defaults.update(overrides)
    return RepositorySnapshot(**defaults)  # type: ignore[arg-type]


def _make_test_spec(**overrides: object) -> TestSpecification:
    defaults: dict[str, object] = {
        "test_id": uuid4(),
        "framework": "pytest",
        "command": ["pytest", "-q", "tests/test_bug.py"],
        "working_directory": "packages/core",
        "timeout_seconds": 120,
        "environment": {"PYTHONUNBUFFERED": "1"},
        "expected_exit_code": 0,
    }
    defaults.update(overrides)
    return TestSpecification(**defaults)  # type: ignore[arg-type]


def _make_task(**overrides: object) -> BenchmarkTask:
    defaults: dict[str, object] = {
        "task_id": uuid4(),
        "title": "Fix off-by-one window slicing",
        "description": "Sliding window omits the final element when stride equals length.",
        "repository": _make_snapshot(),
        "test_specification": _make_test_spec(),
        "difficulty": "medium",
        "bug_category": "boundary-condition",
        "affected_files": ["src/window.py", "tests/test_window.py"],
        "gold_patch_ref": "refs/patches/task-001",
        "created_at": datetime(
            2026, 11, 29, 11, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))
        ),
    }
    defaults.update(overrides)
    return BenchmarkTask(**defaults)  # type: ignore[arg-type]


def _make_evaluation_result(**overrides: object) -> EvaluationResult:
    defaults: dict[str, object] = {
        "evaluation_id": uuid4(),
        "task_id": uuid4(),
        "candidate_patch_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "status": "passed",
        "exit_code": 0,
        "total_tests": 10,
        "passed_tests": 10,
        "failed_tests": 0,
        "duration_seconds": 3.42,
        "stdout": "  10 passed in 3.42s\n",
        "stderr": "",
        "evaluated_at": datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        "evaluator_version": "docker-pytest-v1",
    }
    defaults.update(overrides)
    return EvaluationResult(**defaults)  # type: ignore[arg-type]


def test_valid_construction_and_sha_normalization() -> None:
    snap = _make_snapshot(commit_sha="0123456789ABCDEF0123456789abcdef01234567")
    assert snap.commit_sha == "0123456789abcdef0123456789abcdef01234567"

    spec = _make_test_spec(working_directory=".")
    assert spec.working_directory == "."

    task = _make_task(repository=snap, test_specification=spec)
    assert task.difficulty == "medium"

    result = _make_evaluation_result(task_id=task.task_id)
    assert result.stdout == "  10 passed in 3.42s\n"
    assert result.stderr == ""


def test_serialization_and_deserialization_round_trips() -> None:
    task = _make_task()
    task_json = task.model_dump_json()
    task_restored = BenchmarkTask.model_validate_json(task_json)
    assert task_restored == task

    result = _make_evaluation_result(
        task_id=task.task_id,
        status="failed",
        exit_code=1,
        total_tests=10,
        passed_tests=8,
        failed_tests=2,
        stdout="FAILED tests/test_window.py::test_edge\n",
        stderr="AssertionError: expected 4, got 3\n",
    )
    result_dict = result.model_dump(mode="json")
    assert EvaluationResult.model_validate(result_dict) == result
    assert EvaluationResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    "bad_sha",
    [
        "",
        "abc123",
        "a" * 39,
        "a" * 41,
        "g" * 40,
        "1234567890abcdef1234567890abcdef1234567z",
    ],
)
def test_invalid_commit_sha_rejected(bad_sha: str) -> None:
    with pytest.raises(ValidationError):
        _make_snapshot(commit_sha=bad_sha)


@pytest.mark.parametrize("bad_name", ["", "   "])
def test_empty_repository_identity_rejected(bad_name: str) -> None:
    with pytest.raises(ValidationError):
        _make_snapshot(repository_full_name=bad_name)


@pytest.mark.parametrize("bad_command", [[], [""], ["pytest", ""], ["pytest", "   "]])
def test_empty_command_rejected(bad_command: list[str]) -> None:
    with pytest.raises(ValidationError):
        _make_test_spec(command=bad_command)


@pytest.mark.parametrize(
    "bad_dir",
    [
        "",
        "   ",
        "..",
        "../outside",
        "src/../../etc",
        "src\\..\\outside",
        "/abs/path",
        "\\abs\\path",
        "C:\\repo\\sub",
        "C:/repo/sub",
        "C:relative",
    ],
)
def test_test_specification_path_traversal_and_absolute_rejected(bad_dir: str) -> None:
    with pytest.raises(ValidationError):
        _make_test_spec(working_directory=bad_dir)


@pytest.mark.parametrize(
    "bad_files",
    [
        [],
        [""],
        ["."],
        ["src/"],
        ["../secret.py"],
        ["src/../../secret.py"],
        ["src\\..\\secret.py"],
        ["/etc/passwd"],
        ["C:\\repo\\file.py"],
    ],
)
def test_benchmark_task_affected_files_rejected(bad_files: list[str]) -> None:
    with pytest.raises(ValidationError):
        _make_task(affected_files=bad_files)


@pytest.mark.parametrize("bad_timeout", [0, -1, -100, MAX_TEST_TIMEOUT_SECONDS + 1])
def test_invalid_timeout_rejected(bad_timeout: int) -> None:
    with pytest.raises(ValidationError):
        _make_test_spec(timeout_seconds=bad_timeout)


def test_empty_environment_key_rejected() -> None:
    with pytest.raises(ValidationError):
        _make_test_spec(environment={"": "value"})
    with pytest.raises(ValidationError):
        _make_test_spec(environment={"   ": "value"})


@pytest.mark.parametrize(
    "overrides",
    [
        {"total_tests": -1, "passed_tests": 0, "failed_tests": 0},
        {"total_tests": 5, "passed_tests": -1, "failed_tests": 0},
        {"total_tests": 5, "passed_tests": 0, "failed_tests": -1},
        {"total_tests": 5, "passed_tests": 4, "failed_tests": 2},
        {"duration_seconds": -0.01},
        {"duration_seconds": float("nan")},
        {"duration_seconds": float("inf")},
    ],
)
def test_invalid_test_counts_and_duration_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _make_evaluation_result(status="failed", exit_code=1, **overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "passed", "failed_tests": 1, "passed_tests": 9, "exit_code": 0},
        {"status": "passed", "failed_tests": 0, "passed_tests": 10, "exit_code": 1},
        {"status": "passed", "failed_tests": 0, "passed_tests": 10, "exit_code": None},
    ],
)
def test_passed_status_requires_zero_failures_and_zero_exit_code(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        _make_evaluation_result(**overrides)


def test_naive_datetime_rejected() -> None:
    naive_dt = datetime(2026, 11, 29, 10, 0, 0)
    naive_iso = "2026-11-29T10:00:00"

    with pytest.raises(ValidationError):
        _make_snapshot(captured_at=naive_dt)
    with pytest.raises(ValidationError):
        _make_snapshot(captured_at=naive_iso)

    with pytest.raises(ValidationError):
        _make_task(created_at=naive_dt)
    with pytest.raises(ValidationError):
        _make_task(created_at=naive_iso)

    with pytest.raises(ValidationError):
        _make_evaluation_result(evaluated_at=naive_dt)
    with pytest.raises(ValidationError):
        _make_evaluation_result(evaluated_at=naive_iso)


def test_frozen_model_mutation_rejected() -> None:
    snap = _make_snapshot()
    spec = _make_test_spec()
    task = _make_task(repository=snap, test_specification=spec)
    result = _make_evaluation_result(task_id=task.task_id)

    with pytest.raises(ValidationError):
        snap.commit_sha = "b" * 40  # type: ignore[misc]
    with pytest.raises(ValidationError):
        spec.timeout_seconds = 60  # type: ignore[misc]
    with pytest.raises(ValidationError):
        task.title = "Mutated"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        result.status = "failed"  # type: ignore[misc]


def test_optional_gold_patch_ref_handling() -> None:
    task_omitted = BenchmarkTask(
        task_id=uuid4(),
        title="Null guard",
        description="Add guard for None input.",
        repository=_make_snapshot(),
        test_specification=_make_test_spec(),
        difficulty="easy",
        bug_category="null-deref",
        affected_files=["src/parser.py"],
        created_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
    )
    assert task_omitted.gold_patch_ref is None

    task_none = _make_task(gold_patch_ref=None)
    assert task_none.gold_patch_ref is None

    with pytest.raises(ValidationError):
        _make_task(gold_patch_ref="   ")


def test_benchmark_task_forbids_patch_content_fields() -> None:
    with pytest.raises(ValidationError):
        _make_task(candidate_patch="diff --git a/x b/x")
    with pytest.raises(ValidationError):
        _make_task(gold_patch="diff --git a/x b/x")


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    [
        ("base_image", "python:3.13-slim\nRUN id"),
        ("base_image", "python:3.13-slim; rm -rf /"),
        ("base_image", "python:3.13-slim $(whoami)"),
        ("apt_packages", ["less && id"]),
        ("apt_packages", ["less\nRUN id"]),
        ("agent_apt_packages", ["tmux && id"]),
        ("agent_apt_packages", ["tmux\nRUN id"]),
        ("agent_user", "agent;id"),
        ("agent_user", "agent\nUSER root"),
        ("verifier_runner_user", "ver user"),
        ("workdir", "/workspace; id"),
        ("workdir", "/opt/../etc"),
        ("workdir", "relative/dir"),
        ("verifier_repo_dir", "/opt/clean\nRUN id"),
        ("pytest_version", "9.2.0 && id"),
        ("flit_core_version", "3.12.0;id"),
        ("agent_allowed_hosts", ["example.com;id"]),
    ],
)
def test_container_config_rejects_dockerfile_and_shell_injection(
    field_name: str, bad_value: object
) -> None:
    from codeforge.schemas import TaskContainerConfig

    kwargs: dict[str, object] = {
        "base_image": "python:3.13-slim",
        "pytest_version": "9.2.0",
        "flit_core_version": "3.12.0",
    }
    if field_name == "agent_allowed_hosts":
        kwargs["agent_network_mode"] = "allowlist"
    kwargs[field_name] = bad_value
    with pytest.raises(ValidationError):
        TaskContainerConfig(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    [
        ("base_version", "8.5.1; rm -rf /"),
        ("base_version", "8.5.1\nRUN id"),
        ("feature", "bad;feature"),
        ("feature_test_dest", "tests/$(evil).py"),
        ("test_suite_path", "tests && id"),
        ("repo", "bad repo"),
        ("repo_url", "https://example.com/a;b"),
    ],
)
def test_task_spec_rejects_shell_and_git_ref_injection(field_name: str, bad_value: object) -> None:
    from codeforge.schemas import Rule, TaskContainerConfig, TaskSpec

    container = TaskContainerConfig(
        base_image="python:3.13-slim",
        pytest_version="9.2.0",
        flit_core_version="3.12.0",
    )
    kwargs: dict[str, object] = {
        "task_name": "acme/demo",
        "version": "0.1.0",
        "description": "Demo",
        "repo": "acme/demo",
        "repo_url": "https://github.com/acme/demo.git",
        "base_version": "1.0.0",
        "base_commit": "a" * 40,
        "feature": "demo",
        "title": "Demo",
        "intro": "Intro",
        "allowed_reference_files": ["src/a.py"],
        "feature_test_path": "tests/test_demo.py",
        "feature_test_dest": "tests/test_demo.py",
        "test_suite_path": "tests",
        "rules": [Rule(rule_id="R1", order=1, title="One", details=["detail"])],
        "mutants": [],
        "container": container,
    }
    kwargs[field_name] = bad_value
    with pytest.raises(ValidationError):
        TaskSpec(**kwargs)  # type: ignore[arg-type]
