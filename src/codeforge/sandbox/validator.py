"""End-to-end Harbor/Docker validation pipeline for `codeforge validate <task>`."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from codeforge import __version__
from codeforge.factory.builder import build_task
from codeforge.factory.spec_validator import (
    analyze_feature_tests,
    load_task_spec,
    safe_remove_tree,
    safe_resolve_child_dir,
    validate_task_id,
    validate_task_spec,
)
from codeforge.sandbox.docker_harness import (
    _parse_junit_details,
    check_agent_container_isolation,
    check_harbor_network_enforcement,
    evaluate_patch_in_verifier,
    find_harbor_executable,
    find_uv_executable,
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
from codeforge.schemas import TaskSpec


def _sha256_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(p for p in root.rglob("*") if p.is_file())
    }


def _collect_git_metadata(
    root: Path, *, timeout_sec: float = 10.0
) -> tuple[str | None, bool | None]:
    sha_res = run_command_with_timeout(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        timeout_sec=timeout_sec,
    )
    commit = sha_res.stdout.strip() if sha_res.returncode == 0 and sha_res.stdout.strip() else None

    dirty_res = run_command_with_timeout(
        ["git", "-C", str(root), "status", "--porcelain"],
        timeout_sec=timeout_sec,
    )
    dirty = bool(dirty_res.stdout.strip()) if dirty_res.returncode == 0 else None
    return commit, dirty


def collect_tool_versions(*, timeout_sec: float = 10.0) -> dict[str, str]:
    """Collect redacted versions of CodeForge and external toolchain binaries."""
    versions: dict[str, str] = {
        "codeforge": __version__,
        "python": sys.version.split()[0],
    }

    uv_exe = find_uv_executable()
    harbor_exe = find_harbor_executable()

    probes: list[tuple[str, list[str]]] = [
        ("git", ["git", "--version"]),
        ("pytest", [sys.executable, "-m", "pytest", "--version"]),
        ("docker_client", ["docker", "version", "--format", "{{.Client.Version}}"]),
        ("docker_server", ["docker", "version", "--format", "{{.Server.Version}}"]),
    ]
    if uv_exe:
        probes.append(("uv", [uv_exe, "--version"]))
    if harbor_exe:
        probes.append(("harbor", [harbor_exe, "--version"]))

    for name, cmd in probes:
        res = run_command_with_timeout(cmd, timeout_sec=timeout_sec)
        if res.returncode == 0 and res.stdout.strip():
            versions[name] = res.stdout.strip().splitlines()[0]
        else:
            versions[name] = res.error or "unavailable"
    return versions


def _save_gate_log(
    logs_dir: Path,
    gate_name: str,
    content: str,
    *,
    project_root: Path,
) -> str:
    safe_name = gate_name.replace(":", "_").replace("/", "_")
    log_file = logs_dir / f"{safe_name}.log"
    redacted = redact_text(content, project_root=project_root)
    log_file.write_text(redacted, encoding="utf-8", errors="replace")
    return f"logs/{log_file.name}"


def _run_harbor_trial_once(
    *,
    harbor_exe: str,
    task_dir: Path,
    jobs_root: Path,
    job_name: str,
    agent_name: str,
    expected_reward: float,
    timeout_sec: float,
) -> tuple[GateResult, str, dict[str, Any]]:
    started = time.monotonic()
    res = run_command_with_timeout(
        [
            harbor_exe,
            "run",
            "-p",
            str(task_dir),
            "-a",
            agent_name,
            "--env",
            "docker",
            "-o",
            str(jobs_root),
            "--job-name",
            job_name,
        ],
        timeout_sec=timeout_sec,
    )
    combined_log = f"{res.error or ''}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}".strip()

    if res.error or res.returncode != 0:
        return (
            GateResult(
                gate=job_name,
                category="harbor",
                status="error",
                reward=None,
                duration_seconds=res.duration_seconds,
                details={"error": res.error or f"harbor exited {res.returncode}"},
            ),
            combined_log,
            {},
        )

    job_dir = jobs_root / job_name
    job_result_path = job_dir / "result.json"
    if not job_result_path.is_file():
        return (
            GateResult(
                gate=job_name,
                category="harbor",
                status="error",
                reward=None,
                duration_seconds=res.duration_seconds,
                details={"error": "Missing Harbor job result.json"},
            ),
            combined_log,
            {},
        )

    job_data = json.loads(job_result_path.read_text(encoding="utf-8"))
    stats = job_data.get("stats", {})
    n_errored = int(stats.get("n_errored_trials", 0))
    if n_errored > 0:
        return (
            GateResult(
                gate=job_name,
                category="harbor",
                status="error",
                reward=None,
                duration_seconds=res.duration_seconds,
                details={"error": f"Harbor reported {n_errored} errored trial(s)"},
            ),
            combined_log,
            {},
        )

    trial_results = sorted(p for p in job_dir.glob("*/result.json") if p.parent != job_dir)
    if len(trial_results) != 1:
        return (
            GateResult(
                gate=job_name,
                category="harbor",
                status="error",
                reward=None,
                duration_seconds=res.duration_seconds,
                details={"error": f"Expected 1 trial result.json, found {len(trial_results)}"},
            ),
            combined_log,
            {},
        )

    trial_dir = trial_results[0].parent
    trial_data = json.loads(trial_results[0].read_text(encoding="utf-8"))
    if trial_data.get("exception_info") is not None:
        return (
            GateResult(
                gate=job_name,
                category="harbor",
                status="error",
                reward=None,
                duration_seconds=res.duration_seconds,
                details={"exception_info": trial_data["exception_info"]},
            ),
            combined_log,
            {},
        )

    rewards = (trial_data.get("verifier_result") or {}).get("rewards") or {}
    reward_val = rewards.get("reward")
    if reward_val is None:
        return (
            GateResult(
                gate=job_name,
                category="harbor",
                status="error",
                reward=None,
                duration_seconds=res.duration_seconds,
                details={"error": "Missing verifier reward in Harbor trial result.json"},
            ),
            combined_log,
            {},
        )

    junit_path = trial_dir / "verifier" / "junit.xml"
    if not junit_path.is_file():
        return (
            GateResult(
                gate=job_name,
                category="harbor",
                status="error",
                reward=None,
                duration_seconds=res.duration_seconds,
                details={"error": "Missing verifier/junit.xml from Harbor trial"},
            ),
            combined_log,
            {},
        )

    junit_summary = _parse_junit_details(junit_path.read_text(encoding="utf-8"))
    reward = float(reward_val)
    passed = reward == expected_reward
    return (
        GateResult(
            gate=job_name,
            category="harbor",
            status="passed" if passed else "failed",
            reward=reward,
            duration_seconds=time.monotonic() - started,
            details={
                "expected_reward": expected_reward,
                "passed_count": len(junit_summary["passed"]),
                "failed_count": len(junit_summary["failed"]),
                "error_count": len(junit_summary["errors"]),
                "skipped_count": len(junit_summary["skipped"]),
            },
        ),
        combined_log,
        junit_summary,
    )


def _check_trial_set_consistency(
    gate_name: str,
    outcomes: list[dict[str, Any]],
) -> GateResult:
    started = time.monotonic()
    if not outcomes:
        return GateResult(
            gate=gate_name,
            category="harbor",
            status="error",
            reward=None,
            duration_seconds=0.0,
            details={"error": "No trial JUnit outcomes available to compare"},
        )
    ref = outcomes[0]
    ref_tuple = (
        set(ref["passed"]),
        set(ref["failed"]),
        set(ref["errors"]),
        set(ref["skipped"]),
    )
    mismatches: list[int] = []
    for idx, cur in enumerate(outcomes[1:], start=2):
        cur_tuple = (
            set(cur["passed"]),
            set(cur["failed"]),
            set(cur["errors"]),
            set(cur["skipped"]),
        )
        if cur_tuple != ref_tuple:
            mismatches.append(idx)

    return GateResult(
        gate=gate_name,
        category="harbor",
        status="passed" if not mismatches else "failed",
        reward=None,
        duration_seconds=time.monotonic() - started,
        details={
            "runs_compared": len(outcomes),
            "passed_count": len(ref_tuple[0]),
            "failed_count": len(ref_tuple[1]),
            "mismatch_runs": mismatches,
        },
    )


def _execute_all_gates(
    *,
    task: str,
    spec_dir: Path,
    task_dir: Path,
    run_dir: Path,
    repeat: int,
    record: Callable[[GateResult, str], GateResult],
) -> TaskSpec | None:
    t0 = time.monotonic()
    try:
        spec, spec_val = validate_task_spec(spec_dir)
    except Exception as exc:
        record(
            GateResult(
                gate="spec_validation",
                category="spec",
                status="failed",
                duration_seconds=time.monotonic() - t0,
                details={"error": str(exc)},
            ),
            str(exc),
        )
        return None

    if not spec_val.valid:
        record(
            GateResult(
                gate="spec_validation",
                category="spec",
                status="failed",
                duration_seconds=time.monotonic() - t0,
                details=spec_val.model_dump(),
            ),
            "\n".join(spec_val.errors),
        )
        return spec

    record(
        GateResult(
            gate="spec_validation",
            category="spec",
            status="passed",
            duration_seconds=time.monotonic() - t0,
            details={
                "rules": len(spec.rules),
                "expected_feature_tests": spec_val.expected_feature_test_count,
                "mutants": list(spec_val.mutant_ids),
            },
        ),
        json.dumps(spec_val.model_dump(), indent=2),
    )

    timeout_sec = spec.container.timeout_sec

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp_build_dir:
        dir_a = Path(tmp_build_dir) / "a"
        dir_b = Path(tmp_build_dir) / "b"
        build_a = build_task(spec_dir, dir_a)
        build_b = build_task(spec_dir, dir_b)
        hashes_a = _sha256_tree(dir_a)
        hashes_b = _sha256_tree(dir_b)
        det_ok = hashes_a == hashes_b and build_a.validation == build_b.validation
        repo_root = spec_dir.resolve().parent.parent
        safe_remove_tree(
            task_dir,
            forbidden_dirs=(
                repo_root,
                repo_root / "tasks",
                repo_root / "src",
                repo_root / "tests",
                repo_root / "fixtures",
            ),
            never_inside=(spec_dir, repo_root / "specs"),
        )
        build_task(spec_dir, task_dir)
        record(
            GateResult(
                gate="determinism",
                category="build",
                status="passed" if det_ok else "failed",
                duration_seconds=time.monotonic() - t0,
                details={"file_hashes": hashes_a, "identical": det_ok},
            ),
            json.dumps(hashes_a, indent=2),
        )
        if not det_ok:
            return spec

    harbor_exe = find_harbor_executable()
    if harbor_exe is None:
        record(
            GateResult(
                gate="harbor_lint",
                category="lint",
                status="error",
                duration_seconds=0.0,
                details={"error": "Harbor executable not found on PATH or ~/.local/bin"},
            ),
            "Harbor executable not found",
        )
        return spec

    t0 = time.monotonic()
    lint_std = run_command_with_timeout([harbor_exe, "lint", str(task_dir)], timeout_sec=60.0)
    lint_all = run_command_with_timeout(
        [harbor_exe, "lint", "--extend-select", "ALL", str(task_dir)], timeout_sec=60.0
    )
    lint_log = (
        f"=== harbor lint ===\n{lint_std.stdout}\n{lint_std.stderr}\n"
        f"=== harbor lint --extend-select ALL ===\n{lint_all.stdout}\n{lint_all.stderr}"
    )
    lint_err = lint_std.error or lint_all.error
    lint_ok = not lint_err and lint_std.returncode == 0 and lint_all.returncode == 0
    record(
        GateResult(
            gate="harbor_lint",
            category="lint",
            status="error" if lint_err else ("passed" if lint_ok else "failed"),
            duration_seconds=time.monotonic() - t0,
            details={"default_rc": lint_std.returncode, "all_rc": lint_all.returncode},
        ),
        lint_log,
    )

    safe_tag = re.sub(r"[^a-z0-9_.-]+", "-", task.lower()).strip("-") or "task"
    agent_image = f"codeforge-validate-{safe_tag}-agent:latest"
    verifier_image = f"codeforge-validate-{safe_tag}-verifier:latest"

    t0 = time.monotonic()
    ag_build = run_command_with_timeout(
        ["docker", "build", "-t", agent_image, str(task_dir / "environment")],
        timeout_sec=timeout_sec,
    )
    if ag_build.error or ag_build.returncode != 0:
        record(
            GateResult(
                gate="agent_isolation",
                category="docker",
                status="error",
                duration_seconds=time.monotonic() - t0,
                details={
                    "error": ag_build.error or f"docker build agent failed ({ag_build.returncode})"
                },
            ),
            ag_build.stdout + "\n" + ag_build.stderr,
        )
        return spec

    iso_ok, iso_log, iso_details = check_agent_container_isolation(
        agent_image, spec_dir, task_dir, spec, timeout_sec=timeout_sec
    )
    iso_err = bool(iso_details.get("infrastructure_error"))
    record(
        GateResult(
            gate="agent_isolation",
            category="security",
            status="error" if iso_err else ("passed" if iso_ok else "failed"),
            duration_seconds=time.monotonic() - t0,
            details=iso_details,
        ),
        ag_build.stdout + "\n" + ag_build.stderr + "\n" + iso_log,
    )

    t0 = time.monotonic()
    vf_build = run_command_with_timeout(
        ["docker", "build", "-t", verifier_image, str(task_dir / "tests")],
        timeout_sec=timeout_sec,
    )
    vf_ok = not vf_build.error and vf_build.returncode == 0
    record(
        GateResult(
            gate="verifier_build",
            category="docker",
            status="passed" if vf_ok else "error",
            duration_seconds=time.monotonic() - t0,
            details={"returncode": vf_build.returncode, "error": vf_build.error},
        ),
        vf_build.stdout + "\n" + vf_build.stderr,
    )
    if not vf_ok:
        return spec

    harbor_jobs_dir = run_dir / "harbor_jobs"
    harbor_jobs_dir.mkdir(parents=True, exist_ok=True)

    for agent_name, expected_reward in (("nop", 0.0), ("oracle", 1.0)):
        trial_outcomes: list[dict[str, Any]] = []
        any_error = False
        for idx in range(1, repeat + 1):
            gate_res, raw_log, junit_summary = _run_harbor_trial_once(
                harbor_exe=harbor_exe,
                task_dir=task_dir,
                jobs_root=harbor_jobs_dir,
                job_name=f"{agent_name}_{idx}",
                agent_name=agent_name,
                expected_reward=expected_reward,
                timeout_sec=timeout_sec,
            )
            record(gate_res, raw_log)
            if gate_res.status == "error":
                any_error = True
            elif junit_summary:
                trial_outcomes.append(junit_summary)

        if any_error or len(trial_outcomes) != repeat:
            record(
                GateResult(
                    gate=f"{agent_name}_consistency",
                    category="harbor",
                    status="error",
                    duration_seconds=0.0,
                    details={"error": f"Cannot compare {agent_name} test IDs after trial error"},
                ),
                f"Cannot compare {agent_name} test IDs after trial error",
            )
        else:
            cons = _check_trial_set_consistency(f"{agent_name}_consistency", trial_outcomes)
            record(cons, json.dumps(cons.details, indent=2))

    if spec.alternative_patch_path is not None:
        alt_text = (spec_dir / spec.alternative_patch_path).read_text(encoding="utf-8")
        alt_b64 = base64.b64encode(alt_text.replace("\r\n", "\n").encode("utf-8")).decode("ascii")
        alt_run = run_verifier_container_with_setup(
            verifier_image,
            spec,
            f"python -c 'import base64,sys; "
            f'sys.stdout.buffer.write(base64.b64decode("{alt_b64}"))\' '
            f"| git -C {spec.container.workdir} apply -\n",
            timeout_sec=timeout_sec,
        )
        alt_status = (
            "error"
            if alt_run.status == "error"
            else (
                "passed" if alt_run.reward == 1.0 and "VERIFY_PASS:" in alt_run.logs else "failed"
            )
        )
        record(
            GateResult(
                gate="alternative",
                category="solution",
                status=alt_status,
                reward=alt_run.reward,
                duration_seconds=alt_run.duration_seconds,
                details={"error": alt_run.error} if alt_run.error else {},
            ),
            alt_run.logs,
        )

    analysis = analyze_feature_tests(
        spec_dir / spec.feature_test_path,
        {r.rule_id for r in spec.rules},
    )
    for mutant in spec.mutants:
        m_text = (spec_dir / mutant.patch_path).read_text(encoding="utf-8")
        m_eval = evaluate_patch_in_verifier(
            verifier_image,
            spec,
            m_text,
            expected_rule_id=mutant.rule_id,
            rule_to_tests=analysis.rule_to_tests,
            timeout_sec=timeout_sec,
        )
        m_b64 = base64.b64encode(m_text.replace("\r\n", "\n").encode("utf-8")).decode("ascii")
        m_reward_run = run_verifier_container_with_setup(
            verifier_image,
            spec,
            f"python -c 'import base64,sys; "
            f'sys.stdout.buffer.write(base64.b64decode("{m_b64}"))\' '
            f"| git -C {spec.container.workdir} apply -\n",
            timeout_sec=timeout_sec,
        )
        if m_eval["status"] == "error" or m_reward_run.status == "error":
            m_status = "error"
        elif (
            m_eval["status"] == "passed"
            and m_reward_run.reward is not None
            and 0.0 <= m_reward_run.reward < 1.0
        ):
            m_status = "passed"
        else:
            m_status = "failed"

        record(
            GateResult(
                gate=f"mutant:{mutant.mutant_id}",
                category="mutant",
                status=m_status,
                reward=m_reward_run.reward,
                duration_seconds=m_eval["duration_seconds"] + m_reward_run.duration_seconds,
                details={
                    "rule_id": mutant.rule_id,
                    "caught_by_rule": m_eval.get("caught_by_rule", []),
                    "failed_base_funcs": m_eval.get("failed_base_funcs", []),
                    "error": m_eval.get("error") or m_reward_run.error,
                },
            ),
            str(m_eval.get("logs", "")) + "\n" + m_reward_run.logs,
        )

    for item in run_spec_cheat_and_isolation_checks(
        verifier_image, spec, spec_dir, timeout_sec=timeout_sec
    ):
        record(
            GateResult(
                gate=item["gate"],
                category="security",
                status=item["status"],
                reward=item["reward"],
                duration_seconds=item["duration_seconds"],
                details={"reason": item["reason"]},
            ),
            item["logs"],
        )

    net_item = check_harbor_network_enforcement(task_dir, timeout_sec=timeout_sec)
    record(
        GateResult(
            gate=net_item["gate"],
            category="security",
            status=net_item["status"],
            reward=net_item["reward"],
            duration_seconds=net_item["duration_seconds"],
            details={"reason": net_item["reason"]},
        ),
        net_item["logs"],
    )

    return spec


def validate_task(
    task: str,
    *,
    root: Path = Path("."),
    output_dir: Path | None = None,
    repeat: int = 3,
) -> tuple[ValidationReport, Path]:
    """Run all build, lint, Harbor, alternative, mutant, and cheat gates for a task."""
    if repeat < 1:
        raise ValueError("--repeat must be >= 1.")
    task = validate_task_id(task)
    if "\x00" in str(root) or root.is_symlink():
        raise ValueError(f"Unsafe or symlinked root directory: {root}")

    total_start = time.monotonic()
    root_path = root.resolve()
    spec_dir = safe_resolve_child_dir(root_path / "specs", task)
    task_dir = safe_resolve_child_dir(root_path / "tasks", task)

    timestamp_utc = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if output_dir is not None:
        if "\x00" in str(output_dir) or output_dir.is_symlink():
            raise ValueError(f"Unsafe or symlinked validation output_dir: {output_dir}")
        run_dir = output_dir.resolve()
        for protected in (
            root_path,
            root_path / "specs",
            root_path / "tasks",
            root_path / "src",
            root_path / "tests",
        ):
            p_res = protected.resolve()
            if run_dir == p_res or p_res.is_relative_to(run_dir):
                raise ValueError(f"Unsafe validation output_dir targeting {run_dir}")
    else:
        run_dir = root_path / "data" / "validations" / task / timestamp_utc
    logs_dir = run_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    git_commit, git_dirty = _collect_git_metadata(root_path)
    tool_versions = collect_tool_versions()
    gates: list[GateResult] = []
    spec: TaskSpec | None = None

    def record(gate_res: GateResult, raw_log: str = "") -> GateResult:
        log_rel = _save_gate_log(
            logs_dir,
            gate_res.gate,
            raw_log or json.dumps(gate_res.details),
            project_root=root_path,
        )
        cleaned = gate_res.model_copy(
            update={
                "log_path": log_rel,
                "details": redact_value(gate_res.details, project_root=root_path),
            }
        )
        gates.append(cleaned)
        return cleaned

    try:
        spec = _execute_all_gates(
            task=task,
            spec_dir=spec_dir,
            task_dir=task_dir,
            run_dir=run_dir,
            repeat=repeat,
            record=record,
        )
    except KeyboardInterrupt as exc:
        record(
            GateResult(
                gate="interrupted",
                category="runtime",
                status="error",
                reward=None,
                duration_seconds=time.monotonic() - total_start,
                details={"error": f"Validation interrupted: {exc!r}"},
            ),
            "Validation interrupted by signal",
        )

    failed_gates = [g.gate for g in gates if g.status != "passed"]
    errored_gates = [g.gate for g in gates if g.status == "error"]
    has_error = bool(errored_gates)
    has_fail = any(g.status == "failed" for g in gates)
    overall = "error" if has_error else ("failed" if has_fail else "passed")

    report = ValidationReport(
        task_name=spec.task_name if spec is not None else task,
        spec_dir=redact_text(str(spec_dir), project_root=root_path),
        output_dir=redact_text(str(task_dir), project_root=root_path),
        git_commit=git_commit,
        git_dirty=git_dirty,
        timestamp_utc=timestamp_utc,
        tool_versions=redact_value(tool_versions, project_root=root_path),
        total_duration_seconds=time.monotonic() - total_start,
        overall_status=overall,
        failed_gates=failed_gates,
        errored_gates=errored_gates,
        gates=gates,
    )
    report_path = run_dir / "validation_report.json"
    redacted_payload = redact_value(report.model_dump(mode="json"), project_root=root_path)
    report_path.write_text(json.dumps(redacted_payload, indent=2) + "\n", encoding="utf-8")
    return report, report_path


def validate_all_tasks(
    *,
    root: Path = Path("."),
    output_dir: Path | None = None,
    repeat: int = 3,
) -> tuple[BatchValidationSummary, Path]:
    """Validate every accepted spec under `specs/`, continuing past failures and errors."""
    if repeat < 1:
        raise ValueError("--repeat must be >= 1.")

    total_start = time.monotonic()
    root_path = root.resolve()
    specs_root = root_path / "specs"
    timestamp_utc = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = (
        output_dir.resolve()
        if output_dir is not None
        else (root_path / "data" / "validations" / "batch" / timestamp_utc)
    )
    run_dir.mkdir(parents=True, exist_ok=True)

    tool_versions = collect_tool_versions()
    outcomes: list[BatchTaskOutcome] = []
    passed_tasks: list[str] = []
    failed_tasks: list[str] = []
    errored_tasks: list[str] = []
    skipped_drafts: list[str] = []
    accepted_count = 0

    spec_dirs = (
        sorted(p for p in specs_root.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
        if specs_root.is_dir()
        else []
    )

    for entry in spec_dirs:
        task_id = entry.name
        task_started = time.monotonic()
        try:
            validate_task_id(task_id)
            safe_resolve_child_dir(specs_root, task_id)
            spec = load_task_spec(entry)
        except Exception as exc:
            err_msg = redact_text(f"Unreadable spec.toml: {exc}", project_root=root_path)
            outcomes.append(
                BatchTaskOutcome(
                    task=task_id,
                    task_name=task_id,
                    status="error",
                    errored_gates=["spec_load"],
                    error=err_msg,
                    duration_seconds=time.monotonic() - task_started,
                )
            )
            errored_tasks.append(task_id)
            continue

        if spec.status == "draft":
            skipped_drafts.append(task_id)
            continue

        accepted_count += 1
        try:
            report, report_path = validate_task(
                task_id,
                root=root_path,
                output_dir=run_dir / "tasks" / task_id,
                repeat=repeat,
            )
        except Exception as exc:
            err_msg = redact_text(
                f"Unhandled exception during validation: {exc!r}",
                project_root=root_path,
            )
            outcomes.append(
                BatchTaskOutcome(
                    task=task_id,
                    task_name=spec.task_name,
                    status="error",
                    errored_gates=["runner_exception"],
                    error=err_msg,
                    duration_seconds=time.monotonic() - task_started,
                )
            )
            errored_tasks.append(task_id)
            continue

        task_failed = [g.gate for g in report.gates if g.status == "failed"]
        task_errored = [g.gate for g in report.gates if g.status == "error"]
        outcomes.append(
            BatchTaskOutcome(
                task=task_id,
                task_name=report.task_name,
                status=report.overall_status,
                failed_gates=task_failed,
                errored_gates=task_errored,
                report_path=redact_text(str(report_path), project_root=root_path),
                duration_seconds=report.total_duration_seconds,
            )
        )
        if report.overall_status == "error":
            errored_tasks.append(task_id)
        elif report.overall_status == "failed":
            failed_tasks.append(task_id)
        else:
            passed_tasks.append(task_id)

    summary_error: str | None = None
    if accepted_count == 0 and not errored_tasks:
        overall: str = "error"
        summary_error = "No accepted task specs found under specs/."
    elif errored_tasks:
        overall = "error"
    elif failed_tasks:
        overall = "failed"
    else:
        overall = "passed"

    summary = BatchValidationSummary(
        specs_dir=redact_text(str(specs_root), project_root=root_path),
        output_dir=redact_text(str(run_dir), project_root=root_path),
        timestamp_utc=timestamp_utc,
        tool_versions=redact_value(tool_versions, project_root=root_path),
        total_duration_seconds=time.monotonic() - total_start,
        overall_status=overall,  # type: ignore[arg-type]
        passed_tasks=passed_tasks,
        failed_tasks=failed_tasks,
        errored_tasks=errored_tasks,
        skipped_drafts=skipped_drafts,
        error=summary_error,
        tasks=outcomes,
    )
    summary_path = run_dir / "validation_summary.json"
    redacted_payload = redact_value(summary.model_dump(mode="json"), project_root=root_path)
    summary_path.write_text(json.dumps(redacted_payload, indent=2) + "\n", encoding="utf-8")
    return summary, summary_path
