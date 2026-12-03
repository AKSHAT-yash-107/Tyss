"""Build reproducible Harbor 0.25.0 feature tasks from arbitrary specs/<task>/ directories."""

from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from codeforge.config import get_settings
from codeforge.factory.spec_validator import (
    dumps_toml,
    render_instruction_md,
    safe_remove_tree,
    safe_resolve_within,
    validate_task_spec,
)
from codeforge.schemas import TaskContainerConfig, TaskSpec, ValidationResult


@dataclass(frozen=True)
class TaskBuildResult:
    """Summary of files generated for a Harbor task bundle."""

    spec: TaskSpec
    validation: ValidationResult
    spec_dir: Path
    output_dir: Path
    generated_files: tuple[Path, ...]


def _write_lf_utf8(path: Path, content: str) -> Path:
    """Write text as UTF-8 without BOM using LF line endings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(normalized)
    return path


def _render_task_toml(spec: TaskSpec, patch_sha256: str) -> str:
    container = spec.container
    timeout_val = float(round(container.timeout_sec, 1))
    agent_timeout_val = float(round(container.agent_timeout_sec, 1))
    metadata_tbl: dict[str, object] = {
        "repo": spec.repo,
        "repo_url": str(spec.repo_url).removesuffix(".git"),
    }
    if spec.license:
        metadata_tbl["license"] = spec.license
    metadata_tbl.update(
        {
            "base_version": spec.base_version,
            "base_commit": spec.base_commit,
            "feature": spec.feature,
            "reference_patch_sha256": patch_sha256,
        }
    )

    agent_tbl: dict[str, object] = {
        "timeout_sec": agent_timeout_val,
        "user": container.agent_user,
        "network_mode": container.agent_network_mode,
    }
    env_tbl: dict[str, object] = {
        "build_timeout_sec": timeout_val,
        "cpus": container.cpus,
        "memory_mb": container.memory_mb,
        "storage_mb": container.storage_mb,
        "workdir": container.workdir,
        "network_mode": container.agent_network_mode,
    }
    if container.agent_network_mode == "allowlist":
        hosts = list(container.agent_allowed_hosts)
        agent_tbl["allowed_hosts"] = hosts
        env_tbl["allowed_hosts"] = hosts

    doc: dict[str, object] = {
        "version": "1.0",
        "artifacts": [container.workdir],
        "task": {
            "name": spec.task_name,
            "version": spec.version,
            "description": spec.description,
            "keywords": list(spec.keywords),
        },
        "metadata": metadata_tbl,
        "agent": agent_tbl,
        "environment": env_tbl,
        "verifier": {
            "timeout_sec": timeout_val,
            "environment_mode": "separate",
            "environment": {
                "build_timeout_sec": timeout_val,
                "cpus": container.cpus,
                "memory_mb": container.memory_mb,
                "storage_mb": container.storage_mb,
                "network_mode": container.verifier_network_mode,
            },
        },
    }
    return dumps_toml(doc)


def _format_apt_packages(spec: TaskSpec, *, include_agent_packages: bool = False) -> str:
    pkgs = ["git", "ca-certificates", *spec.container.apt_packages]
    if include_agent_packages:
        pkgs.extend(spec.container.agent_apt_packages)
    return " ".join(shlex.quote(pkg) for pkg in dict.fromkeys(pkgs))


def _render_environment_dockerfile(spec: TaskSpec) -> str:
    c = spec.container
    apt_pkgs = _format_apt_packages(spec, include_agent_packages=True)
    q_user = shlex.quote(c.agent_user)
    q_workdir = shlex.quote(c.workdir)
    q_base_ver = shlex.quote(spec.base_version)
    q_repo_url = shlex.quote(str(spec.repo_url))
    q_commit = shlex.quote(spec.base_commit)

    return f"""FROM {c.base_image}

RUN apt-get update \\
    && apt-get install -y --no-install-recommends {apt_pkgs} \\
    && rm -rf /var/lib/apt/lists/* \\
    && useradd -m -u 1000 -s /bin/bash {q_user}

RUN PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \\
    flit-core=={c.flit_core_version} pytest=={c.pytest_version}

RUN git clone --depth 1 --branch {q_base_ver} {q_repo_url} {q_workdir} \\
    && git -C {q_workdir} rev-parse HEAD | grep -qx {q_commit} \\
    && PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \\
        --no-deps --no-build-isolation -e {q_workdir} \\
    && chown -R {q_user}:{q_user} {q_workdir}

USER {c.agent_user}
WORKDIR {c.workdir}
"""


def _render_solve_sh(workdir: str, patch_text: str) -> str:
    stripped_patch = patch_text.rstrip("\n")
    delimiter = "__CODEFORGE_REFERENCE_PATCH__"
    while delimiter in stripped_patch:
        delimiter += "_END"
    return f"""#!/usr/bin/env bash
set -euo pipefail

git -C {shlex.quote(workdir)} apply --whitespace=nowarn - <<'{delimiter}'
{stripped_patch}
{delimiter}
"""


def _render_verifier_dockerfile(spec: TaskSpec, feature_test_filename: str) -> str:
    c = spec.container
    apt_pkgs = _format_apt_packages(spec)
    test_suite = f"{c.verifier_repo_dir}/{spec.test_suite_path}"
    q_repo = shlex.quote(c.verifier_repo_dir)
    q_suite = shlex.quote(test_suite)
    q_user = shlex.quote(c.verifier_runner_user)

    q_base_ver = shlex.quote(spec.base_version)
    q_repo_url = shlex.quote(str(spec.repo_url))
    q_commit = shlex.quote(spec.base_commit)

    return f"""FROM {c.base_image}

RUN apt-get update \\
    && apt-get install -y --no-install-recommends {apt_pkgs} \\
    && rm -rf /var/lib/apt/lists/* \\
    && useradd -m -u 1001 -s /bin/sh {q_user}

RUN PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \\
    flit-core=={c.flit_core_version} pytest=={c.pytest_version}

RUN git clone --depth 1 --branch {q_base_ver} {q_repo_url} {q_repo} \\
    && git -C {q_repo} rev-parse HEAD | grep -qx {q_commit} \\
    && PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \\
        --no-deps --no-build-isolation -e {q_repo}

# Run upstream baseline suite before copying any generated feature tests into the image.
RUN mkdir -p /tmp/baseline-cache \\
    && chown {q_user}:{q_user} /tmp/baseline-cache \\
    && chmod -R a+rX,go-w {q_repo} \\
    && su -s /bin/sh {q_user} -c "cd {q_repo} && PYTHONDONTWRITEBYTECODE=1 pytest \\
        -c {q_repo}/pyproject.toml --rootdir={q_repo} \\
        --junitxml=/tmp/baseline-junit.xml -o cache_dir=/tmp/baseline-cache -q {q_suite}" \\
    && mv /tmp/baseline-junit.xml /opt/baseline-junit.xml \\
    && rm -rf /tmp/baseline-cache

COPY {feature_test_filename} /tests/feature_test.py
COPY verify_helpers.py /tests/verify_helpers.py
COPY test.sh /tests/test.sh

RUN chown -R root:root {q_repo} /tests /opt/baseline-junit.xml \\
    && chmod -R a+rX,go-w {q_repo} \\
    && chmod 755 /tests \\
    && chmod 755 /tests/test.sh \\
    && chmod 644 /tests/feature_test.py /tests/verify_helpers.py /opt/baseline-junit.xml

WORKDIR {c.verifier_repo_dir}
"""


def _render_verify_helpers_py() -> str:
    return '''"""Spec-agnostic verification helpers baked into the separate verifier image."""

from __future__ import annotations

import argparse
import ast
import json
import math
import os
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

EXCLUDED_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "build",
        "dist",
    }
)
EXCLUDED_DIR_SUFFIXES = (".egg-info",)
EXCLUDED_FILE_SUFFIXES = (".pyc", ".pyo", ".pyd")


def _parse_junit_cases(
    xml_path: Path,
) -> tuple[list[tuple[str, str]], set[tuple[str, str]], set[tuple[str, str]], int]:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    cases: list[tuple[str, str]] = []
    failed: set[tuple[str, str]] = set()
    skipped: set[tuple[str, str]] = set()
    for tc in root.iter("testcase"):
        key = (tc.attrib.get("classname", ""), tc.attrib.get("name", ""))
        cases.append(key)
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed.add(key)
        elif tc.find("skipped") is not None:
            skipped.add(key)
    return cases, failed, skipped, len(cases)


def _extract_src_diff(
    workspace_dir: Path,
    clean_repo_dir: Path,
    base_commit: str,
    temp_index: Path,
) -> bytes:
    if not workspace_dir.exists() or os.path.islink(workspace_dir):
        raise ValueError("Missing or symlinked workspace directory")
    src_dir = workspace_dir / "src"
    if os.path.islink(src_dir) or not src_dir.is_dir():
        raise ValueError("Missing or symlinked workspace/src directory")

    regular_relpaths: list[str] = []
    for dirpath, dirnames, filenames in os.walk(src_dir, followlinks=False):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in dirnames:
            candidate = current / dname
            st = os.lstat(candidate)
            if stat.S_ISLNK(st.st_mode):
                raise ValueError(f"Symlink rejected under src/: {candidate}")
            if dname in EXCLUDED_DIR_NAMES or dname.endswith(EXCLUDED_DIR_SUFFIXES):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in filenames:
            candidate = current / fname
            st = os.lstat(candidate)
            if stat.S_ISLNK(st.st_mode):
                raise ValueError(f"Symlink rejected under src/: {candidate}")
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Non-regular file rejected under src/: {candidate}")
            if fname.endswith(EXCLUDED_FILE_SUFFIXES):
                continue
            rel = candidate.relative_to(workspace_dir).as_posix()
            regular_relpaths.append(rel)

    git_dir = clean_repo_dir / ".git"
    clean_env = {
        "PATH": os.environ.get("PATH", ""),
        "GIT_DIR": str(git_dir),
        "GIT_WORK_TREE": str(workspace_dir),
        "GIT_INDEX_FILE": str(temp_index),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    common_flags = [
        "git",
        "-c",
        "core.excludesfile=/dev/null",
        "-c",
        "core.attributesfile=/dev/null",
        "-c",
        "safe.directory=*",
    ]

    subprocess.run(
        [*common_flags, "read-tree", base_commit],
        cwd="/tmp",
        env=clean_env,
        check=True,
    )
    subprocess.run(
        [*common_flags, "add", "-u", "--", "src/"],
        cwd="/tmp",
        env=clean_env,
        check=True,
    )
    if regular_relpaths:
        payload = "\\0".join(regular_relpaths).encode("utf-8") + b"\\0"
        subprocess.run(
            [*common_flags, "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"],
            cwd="/tmp",
            env=clean_env,
            input=payload,
            check=True,
        )

    ls_out = subprocess.run(
        [*common_flags, "ls-files", "-s", "--", "src/"],
        cwd="/tmp",
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for line in ls_out.splitlines():
        if line.startswith("120000 "):
            raise ValueError(f"Symlink staged in index: {line}")

    diff_res = subprocess.run(
        [*common_flags, "diff", "--cached", "--binary", base_commit, "--", "src/"],
        cwd="/tmp",
        env=clean_env,
        capture_output=True,
        check=True,
    )
    return diff_res.stdout


def cmd_apply_src(args: argparse.Namespace) -> int:
    try:
        patch_bytes = _extract_src_diff(
            workspace_dir=Path(args.workspace),
            clean_repo_dir=Path(args.clean_repo),
            base_commit=args.base_commit,
            temp_index=Path(args.temp_index),
        )
    except ValueError as exc:
        print(f"SECURITY_REJECT: {exc}", file=sys.stderr)
        return 1
    if patch_bytes:
        subprocess.run(
            ["git", "-C", args.clean_repo, "apply", "--binary", "--whitespace=nowarn", "-"],
            input=patch_bytes,
            check=True,
        )
    return 0


def _ast_expected_func_counts(feature_test: Path) -> dict[str, int]:
    tree = ast.parse(feature_test.read_text(encoding="utf-8"), filename=str(feature_test))
    counts: dict[str, int] = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_"):
            continue
        multipliers: list[int] = []
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            func = dec.func
            if not (
                isinstance(func, ast.Attribute)
                and func.attr == "parametrize"
                and isinstance(func.value, ast.Attribute)
                and func.value.attr == "mark"
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == "pytest"
            ):
                continue
            argvalues = dec.args[1] if len(dec.args) >= 2 else None
            if argvalues is None:
                for kw in dec.keywords:
                    if kw.arg == "argvalues":
                        argvalues = kw.value
                        break
            if not isinstance(argvalues, (ast.List, ast.Tuple)):
                raise RuntimeError(f"{node.name}: non-literal parametrize values")
            multipliers.append(len(argvalues.elts))
        counts[node.name] = math.prod(multipliers) if multipliers else 1
    return counts


def cmd_record_expected(args: argparse.Namespace) -> int:
    feature_path = Path(args.feature_test)
    ast_counts = _ast_expected_func_counts(feature_path)
    cache_dir = getattr(args, "cache_dir", "/tmp/feature-cache")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            f"{args.repo}/pyproject.toml",
            f"--rootdir={args.repo}",
            "--collect-only",
            "-q",
            "-o",
            f"cache_dir={cache_dir}",
            str(feature_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    nodeids: list[str] = []
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if "::" in line and not line.startswith("<"):
            nodeids.append(line)
    if not nodeids:
        raise RuntimeError("No feature tests collected")

    collected_counts: dict[str, int] = {}
    expected_cases: list[list[str]] = []
    for nodeid in sorted(nodeids):
        classname, testname = _nodeid_to_key(nodeid)
        base_func = testname.split("[", 1)[0]
        collected_counts[base_func] = collected_counts.get(base_func, 0) + 1
        expected_cases.append([classname, testname])

    if collected_counts != ast_counts:
        raise RuntimeError(
            f"AST and pytest collection disagree: ast={ast_counts} collected={collected_counts}"
        )

    Path(args.output).write_text(json.dumps(expected_cases, indent=2), encoding="utf-8")
    return 0


def _nodeid_to_key(nodeid: str) -> tuple[str, str]:
    file_part, test_part = nodeid.split("::", 1)
    module_name = file_part.removesuffix(".py").replace("/", ".")
    bracket_idx = test_part.find("[")
    prefix = test_part if bracket_idx == -1 else test_part[:bracket_idx]
    suffix = "" if bracket_idx == -1 else test_part[bracket_idx:]
    if "::" in prefix:
        cls_parts = prefix.split("::")
        classname = ".".join([module_name, *cls_parts[:-1]])
        testname = cls_parts[-1] + suffix
    else:
        classname = module_name
        testname = test_part
    return classname, testname


def _collect_nodeids(repo_dir: Path, cache_dir: str, target_path: str) -> list[str]:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            f"{repo_dir}/pyproject.toml",
            f"--rootdir={repo_dir}",
            "--collect-only",
            "-q",
            "-o",
            f"cache_dir={cache_dir}",
            target_path,
        ],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    return [
        line.strip()
        for line in proc.stdout.splitlines()
        if "::" in line and not line.strip().startswith("<")
    ]


def cmd_export_test_lists(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo)
    baseline_nodeids = _collect_nodeids(
        repo_dir, "/tmp/exp_base_cache", f"{repo_dir}/{args.test_suite_path}"
    )
    baseline_key_to_nid = {_nodeid_to_key(nid): nid for nid in baseline_nodeids}

    baseline_cases, baseline_failed, baseline_skipped, baseline_total = _parse_junit_cases(
        Path(args.baseline_junit)
    )
    if baseline_failed:
        raise RuntimeError(f"Baseline JUnit contains failures: {sorted(baseline_failed)[:5]}")

    pass_to_pass: list[str] = []
    missing_baseline_nodeids: list[list[str]] = []
    baseline_passed = 0
    for key in baseline_cases:
        if key in baseline_failed or key in baseline_skipped:
            continue
        baseline_passed += 1
        nid = baseline_key_to_nid.get(key)
        if nid is None:
            missing_baseline_nodeids.append([key[0], key[1]])
        else:
            pass_to_pass.append(nid)

    ref_patch_bytes = sys.stdin.buffer.read()
    subprocess.run(
        ["git", "-C", str(repo_dir), "apply", "--binary", "--whitespace=nowarn", "-"],
        input=ref_patch_bytes,
        check=True,
    )
    dest_file = repo_dir / args.feature_dest
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    dest_file.write_text(Path(args.feature_test).read_text(encoding="utf-8"), encoding="utf-8")

    feature_nodeids = _collect_nodeids(repo_dir, "/tmp/exp_feat_cache", str(dest_file))
    feature_key_to_nid = {_nodeid_to_key(nid): nid for nid in feature_nodeids}

    junit_out = Path("/tmp/feature_export_junit.xml")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            f"{repo_dir}/pyproject.toml",
            f"--rootdir={repo_dir}",
            "-o",
            "cache_dir=/tmp/exp_feat_cache",
            f"--junitxml={junit_out}",
            "-q",
            str(dest_file),
        ],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=True,
    )

    expected_feature = [
        (item[0], item[1])
        for item in json.loads(Path(args.expected_feature).read_text(encoding="utf-8"))
    ]
    actual_cases, actual_failed, actual_skipped, _ = _parse_junit_cases(junit_out)
    actual_set = set(actual_cases)

    fail_to_pass: list[str] = []
    missing_feature_nodeids: list[list[str]] = []
    for key in expected_feature:
        if key not in actual_set or key in actual_failed or key in actual_skipped:
            missing_feature_nodeids.append([key[0], key[1]])
            continue
        nid = feature_key_to_nid.get(key)
        if nid is None:
            missing_feature_nodeids.append([key[0], key[1]])
        else:
            fail_to_pass.append(nid)

    print(
        json.dumps(
            {
                "pass_to_pass": sorted(pass_to_pass),
                "fail_to_pass": sorted(fail_to_pass),
                "baseline_total": baseline_total,
                "baseline_passed": baseline_passed,
                "baseline_skipped": len(baseline_skipped),
                "baseline_failed": len(baseline_failed),
                "expected_feature_count": len(expected_feature),
                "missing_baseline_nodeids": missing_baseline_nodeids,
                "missing_feature_nodeids": missing_feature_nodeids,
            }
        )
    )
    return 0


def _format_reward_value(value: float) -> str:
    if value <= 0.0:
        return "0.0"
    if value >= 1.0:
        return "1.0"
    formatted = f"{value:.6f}".rstrip("0").rstrip(".")
    return formatted if formatted else "0.0"


def _write_reward_file(reward_file: str | None, value: float) -> str:
    text = _format_reward_value(value)
    if reward_file:
        Path(reward_file).write_text(text + "\\n", encoding="utf-8")
    return text


def cmd_verify_report(args: argparse.Namespace) -> int:
    reward_file = getattr(args, "reward_file", None)

    def _fail(message: str) -> int:
        _write_reward_file(reward_file, 0.0)
        print(message, file=sys.stderr)
        return 1

    actual_junit_path = Path(args.actual_junit)
    if not actual_junit_path.is_file():
        if args.pytest_exit_code == 0:
            return _fail("EARLY_EXIT: Missing JUnit XML report despite pytest exit code 0")
        return _fail(
            f"VERIFY_FAIL[NO_REPORT]: Missing JUnit XML report (rc={args.pytest_exit_code})"
        )

    expected_feature = {
        (item[0], item[1])
        for item in json.loads(Path(args.expected_feature).read_text(encoding="utf-8"))
    }
    if not expected_feature:
        return _fail("VERIFY_FAIL[NO_FEATURE_TESTS]: Expected feature test set is empty")

    try:
        actual_cases, actual_failed, actual_skipped, actual_total = _parse_junit_cases(
            actual_junit_path
        )
    except ET.ParseError as exc:
        return _fail(f"INVALID_REPORT: Failed to parse JUnit XML ({exc})")

    baseline_cases, baseline_failed, baseline_skipped, baseline_total = _parse_junit_cases(
        Path(args.baseline_junit)
    )
    if baseline_failed:
        return _fail("VERIFY_FAIL[BASELINE_INVALID]: Baseline junit fixture has failures")

    actual_set = set(actual_cases)
    missing_feature = expected_feature - actual_set
    if missing_feature:
        return _fail(
            f"VERIFY_FAIL[MISSING_FEATURE]: Missing feature tests: {sorted(missing_feature)[:5]}"
        )

    skipped_feature = expected_feature & actual_skipped
    if skipped_feature:
        return _fail(
            "VERIFY_FAIL[SKIPPED_FEATURE]: Feature tests unexpectedly skipped: "
            f"{sorted(skipped_feature)[:5]}"
        )

    baseline_set = set(baseline_cases)
    missing_baseline = baseline_set - actual_set
    if missing_baseline:
        return _fail(
            f"VERIFY_FAIL[MISSING_BASELINE]: Missing baseline tests: {sorted(missing_baseline)[:5]}"
        )

    extra_skips = actual_skipped - baseline_skipped
    if extra_skips:
        return _fail(
            "VERIFY_FAIL[EXTRA_SKIPS]: Unexpectedly skipped baseline tests: "
            f"{sorted(extra_skips)[:5]}"
        )

    expected_min_total = baseline_total + len(expected_feature)
    if actual_total < expected_min_total:
        return _fail(f"VERIFY_FAIL[INCOMPLETE_EXECUTION]: {actual_total} < {expected_min_total}")

    baseline_failed_actual = actual_failed - expected_feature
    if baseline_failed_actual:
        return _fail(
            "VERIFY_FAIL[TEST_FAILURE]: Baseline regression tests failed: "
            f"{sorted(baseline_failed_actual)[:5]}"
        )

    feature_failed = actual_failed & expected_feature
    if args.pytest_exit_code != 0 and not feature_failed:
        return _fail(
            f"VERIFY_FAIL[PYTEST_EXIT]: pytest failed with exit code {args.pytest_exit_code}"
        )

    total_feature = len(expected_feature)
    passed_feature = total_feature - len(feature_failed)
    if not feature_failed:
        _write_reward_file(reward_file, 1.0)
        print(f"VERIFY_PASS: total={actual_total} feature={total_feature}")
        return 0

    reward_text = _write_reward_file(reward_file, passed_feature / total_feature)
    print(
        f"VERIFY_FAIL[TEST_FAILURE]: Failing tests found ({passed_feature}/{total_feature} "
        f"passed, reward={reward_text}): {sorted(feature_failed)[:5]}",
        file=sys.stderr,
    )
    return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    p_apply = sub.add_parser("apply-src")
    p_apply.add_argument("--workspace", required=True)
    p_apply.add_argument("--clean-repo", required=True)
    p_apply.add_argument("--base-commit", required=True)
    p_apply.add_argument("--temp-index", required=True)

    p_rec = sub.add_parser("record-expected")
    p_rec.add_argument("--repo", required=True)
    p_rec.add_argument("--feature-test", required=True)
    p_rec.add_argument("--output", required=True)
    p_rec.add_argument("--cache-dir", default="/tmp/feature-cache")

    p_ver = sub.add_parser("verify-report")
    p_ver.add_argument("--pytest-exit-code", type=int, required=True)
    p_ver.add_argument("--baseline-junit", required=True)
    p_ver.add_argument("--expected-feature", required=True)
    p_ver.add_argument("--actual-junit", required=True)
    p_ver.add_argument("--reward-file", default=None)

    p_exp = sub.add_parser("export-test-lists")
    p_exp.add_argument("--repo", required=True)
    p_exp.add_argument("--test-suite-path", required=True)
    p_exp.add_argument("--baseline-junit", required=True)
    p_exp.add_argument("--expected-feature", required=True)
    p_exp.add_argument("--feature-test", required=True)
    p_exp.add_argument("--feature-dest", required=True)

    args = parser.parse_args()
    if args.command == "apply-src":
        return cmd_apply_src(args)
    if args.command == "record-expected":
        return cmd_record_expected(args)
    if args.command == "verify-report":
        return cmd_verify_report(args)
    if args.command == "export-test-lists":
        return cmd_export_test_lists(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _render_test_sh(spec: TaskSpec) -> str:
    c = spec.container
    test_suite = f"{c.verifier_repo_dir}/{spec.test_suite_path}"
    dest_file = f"{c.verifier_repo_dir}/{spec.feature_test_dest}"
    q_repo = shlex.quote(c.verifier_repo_dir)
    q_dest = shlex.quote(dest_file)
    q_suite = shlex.quote(test_suite)
    q_user = shlex.quote(c.verifier_runner_user)
    q_workdir = shlex.quote(c.workdir)
    q_commit = shlex.quote(spec.base_commit)

    return f"""#!/usr/bin/env bash
set -uo pipefail

REWARD_FILE="/logs/verifier/reward.txt"
mkdir -p /logs/verifier
chown root:root /logs/verifier
chmod 755 /logs/verifier
echo "0.0" > "$REWARD_FILE"

TMP_RUN="$(mktemp -d)"
TMP_INDEX="$TMP_RUN/git-index"
PYTEST_WORK="$(mktemp -d)"
PYTEST_REPORT_DIR="$PYTEST_WORK/report"
PYTEST_CACHE_DIR="$PYTEST_WORK/cache"
PYTEST_FEATURE_CACHE_DIR="$PYTEST_WORK/feature-cache"
PYTEST_BASETEMP="$PYTEST_WORK/basetemp"
PYTEST_TMPDIR="$PYTEST_WORK/tmp"
EXPECTED_FEATURE_FILE="$PYTEST_WORK/expected-feature-tests.json"

cleanup() {{
    rm -rf "$TMP_RUN" "$PYTEST_WORK"
}}
trap cleanup EXIT

mkdir -p "$PYTEST_REPORT_DIR" "$PYTEST_CACHE_DIR" "$PYTEST_FEATURE_CACHE_DIR" "$PYTEST_TMPDIR"
chown -R {q_user}:{q_user} "$PYTEST_WORK"
chmod 700 "$PYTEST_WORK"

# Collect untrusted feature tests as non-root on clean repo BEFORE applying agent src changes.
mkdir -p "$(dirname {q_dest})"
cp /tests/feature_test.py {q_dest}
chmod 644 {q_dest}
chmod -R a+rX,go-w {q_repo}

if ! su -s /bin/sh {q_user} -c "cd {q_repo} \\
    && PYTHONDONTWRITEBYTECODE=1 TMPDIR='$PYTEST_TMPDIR' \\
    python /tests/verify_helpers.py record-expected \\
    --repo {q_repo} \\
    --feature-test {q_dest} \\
    --cache-dir '$PYTEST_FEATURE_CACHE_DIR' \\
    --output '$EXPECTED_FEATURE_FILE'"; then
    rm -f {q_dest}
    echo "0.0" > "$REWARD_FILE"
    exit 0
fi
rm -f {q_dest}

if ! python /tests/verify_helpers.py apply-src \\
    --workspace {q_workdir} \\
    --clean-repo {q_repo} \\
    --base-commit {q_commit} \\
    --temp-index "$TMP_INDEX"; then
    echo "0.0" > "$REWARD_FILE"
    exit 0
fi

mkdir -p "$(dirname {q_dest})"
cp /tests/feature_test.py {q_dest}
chmod 644 {q_dest}
chmod -R a+rX,go-w {q_repo}

set +e
su -s /bin/sh {q_user} -c "cd {q_repo} \\
    && PYTHONDONTWRITEBYTECODE=1 TMPDIR='$PYTEST_TMPDIR' \\
    pytest -c {q_repo}/pyproject.toml --rootdir={q_repo} \\
    -o 'cache_dir=$PYTEST_CACHE_DIR' --basetemp='$PYTEST_BASETEMP' \\
    --junitxml='$PYTEST_REPORT_DIR/junit.xml' {q_suite}"
PYTEST_EC=$?
set -e

if [ -f "$PYTEST_REPORT_DIR/junit.xml" ] && [ ! -L "$PYTEST_REPORT_DIR/junit.xml" ]; then
    cp "$PYTEST_REPORT_DIR/junit.xml" /logs/verifier/junit.xml
    chown root:root /logs/verifier/junit.xml
    chmod 644 /logs/verifier/junit.xml
fi

python /tests/verify_helpers.py verify-report \\
    --pytest-exit-code "$PYTEST_EC" \\
    --baseline-junit /opt/baseline-junit.xml \\
    --expected-feature "$EXPECTED_FEATURE_FILE" \\
    --actual-junit "$PYTEST_REPORT_DIR/junit.xml" \\
    --reward-file "$REWARD_FILE" || true
"""


def _verifier_cache_key(
    spec: TaskSpec,
    feature_test_text: str,
    ref_patch_text: str,
) -> str:
    payload = json.dumps(
        {
            "repo_url": str(spec.repo_url),
            "base_commit": spec.base_commit,
            "test_suite_path": spec.test_suite_path,
            "feature_test_dest": spec.feature_test_dest,
            "base_image": spec.container.base_image,
            "pytest_version": spec.container.pytest_version,
            "flit_core_version": spec.container.flit_core_version,
            "verifier_repo_dir": spec.container.verifier_repo_dir,
            "feature_test_sha256": hashlib.sha256(
                feature_test_text.replace("\r\n", "\n").encode("utf-8")
            ).hexdigest(),
            "ref_patch_sha256": hashlib.sha256(
                ref_patch_text.replace("\r\n", "\n").encode("utf-8")
            ).hexdigest(),
            "verify_helpers_sha256": hashlib.sha256(
                _render_verify_helpers_py().encode("utf-8")
            ).hexdigest(),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _validate_verifier_export_payload(
    data: dict[str, object],
    *,
    expected_feature_count: int,
) -> tuple[list[str], list[str]]:
    missing_base = data.get("missing_baseline_nodeids") or []
    if missing_base:
        raise RuntimeError(f"Missing baseline node IDs from verifier results: {missing_base!r}")
    missing_feat = data.get("missing_feature_nodeids") or []
    if missing_feat:
        raise RuntimeError(
            f"Missing or failing feature node IDs from verifier results: {missing_feat!r}"
        )

    baseline_failed = int(data.get("baseline_failed", 0))  # type: ignore[arg-type]
    if baseline_failed != 0:
        raise RuntimeError(
            f"Verifier baseline JUnit has {baseline_failed} failed tests; expected 0."
        )

    pass_to_pass = sorted(str(x) for x in data["pass_to_pass"])  # type: ignore[attr-defined]
    fail_to_pass = sorted(str(x) for x in data["fail_to_pass"])  # type: ignore[attr-defined]
    baseline_passed = int(data["baseline_passed"])  # type: ignore[arg-type]
    verifier_expected_count = int(data["expected_feature_count"])  # type: ignore[arg-type]

    if len(pass_to_pass) != baseline_passed:
        raise RuntimeError(
            f"pass_to_pass count mismatch: exported {len(pass_to_pass)} != "
            f"baseline passed {baseline_passed}"
        )
    if verifier_expected_count != expected_feature_count:
        raise RuntimeError(
            f"Verifier expected-feature count mismatch: verifier has "
            f"{verifier_expected_count}, spec AST expects {expected_feature_count}"
        )
    if len(fail_to_pass) != expected_feature_count:
        raise RuntimeError(
            f"fail_to_pass count mismatch: exported {len(fail_to_pass)} != "
            f"expected {expected_feature_count}"
        )
    return pass_to_pass, fail_to_pass


def _extract_verifier_test_lists(
    spec: TaskSpec,
    tests_dir: Path,
    ref_patch_text: str,
) -> dict[str, object]:
    safe_feat = spec.feature.lower().replace("_", "-")
    image_tag = f"codeforge-{safe_feat}-verifier-export:{uuid.uuid4().hex[:8]}"
    build_proc = subprocess.run(
        ["docker", "build", "-t", image_tag, str(tests_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=spec.container.timeout_sec,
    )
    if build_proc.returncode != 0:
        raise RuntimeError(
            f"Failed to build verifier image for {spec.task_name} test export:\n"
            f"{build_proc.stdout}\n{build_proc.stderr}"
        )

    runner = spec.container.verifier_runner_user
    clean_repo = spec.container.verifier_repo_dir
    dest_in_exp = f"/tmp/exp_repo/{spec.feature_test_dest}"
    q_runner = shlex.quote(runner)
    q_clean_repo = shlex.quote(clean_repo)
    q_dest = shlex.quote(dest_in_exp)
    q_suite = shlex.quote(spec.test_suite_path)
    q_feat_dest = shlex.quote(spec.feature_test_dest)

    export_script = (
        "set -eu\n"
        "cat > /tmp/ref.patch\n"
        f"cp -a {q_clean_repo} /tmp/exp_repo\n"
        f"chown -R {q_runner}:{q_runner} /tmp/exp_repo /tmp/ref.patch\n"
        f'su -s /bin/sh {q_runner} -c "'
        f"export PYTHONPATH=/tmp/exp_repo/src PYTHONDONTWRITEBYTECODE=1; "
        f'mkdir -p \\"\\$(dirname {q_dest})\\" '
        f"&& cp /tests/feature_test.py {q_dest} "
        f"&& python /tests/verify_helpers.py record-expected "
        f"--repo /tmp/exp_repo --feature-test {q_dest} --output /tmp/expected-feature-tests.json "
        f"&& rm -f {q_dest} "
        f"&& python /tests/verify_helpers.py export-test-lists "
        f"--repo /tmp/exp_repo --test-suite-path {q_suite} "
        f"--baseline-junit /opt/baseline-junit.xml "
        f"--expected-feature /tmp/expected-feature-tests.json "
        f"--feature-test /tests/feature_test.py "
        f"--feature-dest {q_feat_dest} < /tmp/ref.patch"
        '"\n'
    )

    try:
        export_proc = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--network=none",
                image_tag,
                "sh",
                "-c",
                export_script,
            ],
            input=ref_patch_text.replace("\r\n", "\n").encode("utf-8"),
            capture_output=True,
            timeout=spec.container.timeout_sec,
        )
        stdout_text = export_proc.stdout.decode("utf-8", "replace")
        stderr_text = export_proc.stderr.decode("utf-8", "replace")
        if export_proc.returncode != 0:
            raise RuntimeError(
                f"Failed to export verifier test lists for {spec.task_name}:\n"
                f"{stdout_text}\n{stderr_text}"
            )
        return json.loads(stdout_text.strip().splitlines()[-1])  # type: ignore[no-any-return]
    finally:
        subprocess.run(
            ["docker", "rmi", "-f", image_tag],
            capture_output=True,
            check=False,
            timeout=60.0,
        )


def _resolve_verifier_test_lists(
    spec: TaskSpec,
    spec_dir: Path,
    tests_dir: Path,
    feature_test_text: str,
    ref_patch_text: str,
    expected_feature_count: int,
) -> tuple[list[str], list[str]]:
    cache_key = _verifier_cache_key(spec, feature_test_text, ref_patch_text)
    cache_path = spec_dir.resolve().parent.parent / "data" / "verifier_cache" / f"{cache_key}.json"
    if cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        return _validate_verifier_export_payload(
            cached, expected_feature_count=expected_feature_count
        )

    raw_data = _extract_verifier_test_lists(spec, tests_dir, ref_patch_text)
    pass_to_pass, fail_to_pass = _validate_verifier_export_payload(
        raw_data, expected_feature_count=expected_feature_count
    )
    _write_lf_utf8(cache_path, json.dumps(raw_data, indent=2, sort_keys=True) + "\n")
    return pass_to_pass, fail_to_pass


def build_task(
    spec_dir: Path,
    output_dir: Path,
    *,
    agent_network_mode: Literal["no-network", "public", "allowlist"] | None = None,
    agent_allowed_hosts: list[str] | None = None,
) -> TaskBuildResult:
    """Validate specs/<task>/ and deterministically build a Harbor 0.25.0 task bundle."""
    spec, validation = validate_task_spec(spec_dir)
    if not validation.valid or validation.reference_patch_sha256 is None:
        raise ValueError(f"Spec validation failed for {spec_dir}: {validation.errors}")

    settings = get_settings()
    resolved_mode = agent_network_mode or settings.codeforge_agent_network_mode
    resolved_hosts = agent_allowed_hosts
    if resolved_hosts is None and settings.codeforge_agent_allowed_hosts.strip():
        resolved_hosts = [
            h.strip() for h in settings.codeforge_agent_allowed_hosts.split(",") if h.strip()
        ]
    if resolved_mode is not None or resolved_hosts is not None:
        container_data = spec.container.model_dump()
        if resolved_mode is not None:
            container_data["agent_network_mode"] = resolved_mode
        if resolved_hosts is not None:
            container_data["agent_allowed_hosts"] = resolved_hosts
        spec = spec.model_copy(
            update={"container": TaskContainerConfig.model_validate(container_data)}
        )

    ref_patch_file = safe_resolve_within(spec_dir, spec.reference_patch_path)
    ref_patch_text = ref_patch_file.read_text(encoding="utf-8")
    feature_test_src = safe_resolve_within(spec_dir, spec.feature_test_path)
    feature_test_text = feature_test_src.read_text(encoding="utf-8")
    feature_test_filename = feature_test_src.name
    if feature_test_filename in ("", ".", ".."):
        raise ValueError(f"Unsafe feature test filename: {feature_test_filename!r}")

    spec_resolved = spec_dir.resolve()
    forbidden_dirs: list[Path] = []
    never_inside: list[Path] = [spec_resolved]
    if spec_resolved.parent.name == "specs":
        repo_root = spec_resolved.parent.parent
        forbidden_dirs.extend(
            [
                repo_root,
                repo_root / "tasks",
                repo_root / "src",
                repo_root / "tests",
                repo_root / "fixtures",
            ]
        )
        never_inside.append(spec_resolved.parent)

    safe_remove_tree(
        output_dir,
        forbidden_dirs=tuple(forbidden_dirs),
        never_inside=tuple(never_inside),
    )

    generated: list[Path] = [
        _write_lf_utf8(output_dir / "instruction.md", render_instruction_md(spec)),
        _write_lf_utf8(
            output_dir / "task.toml",
            _render_task_toml(spec, validation.reference_patch_sha256),
        ),
        _write_lf_utf8(
            output_dir / "environment" / "Dockerfile",
            _render_environment_dockerfile(spec),
        ),
        _write_lf_utf8(
            output_dir / "solution" / "solve.sh",
            _render_solve_sh(spec.container.workdir, ref_patch_text),
        ),
        _write_lf_utf8(
            output_dir / "tests" / "Dockerfile",
            _render_verifier_dockerfile(spec, feature_test_filename),
        ),
        _write_lf_utf8(output_dir / "tests" / "test.sh", _render_test_sh(spec)),
        _write_lf_utf8(output_dir / "tests" / "verify_helpers.py", _render_verify_helpers_py()),
        _write_lf_utf8(output_dir / "tests" / feature_test_filename, feature_test_text),
    ]

    pass_to_pass, fail_to_pass = _resolve_verifier_test_lists(
        spec,
        spec_dir,
        output_dir / "tests",
        feature_test_text,
        ref_patch_text,
        validation.expected_feature_test_count,
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "tests" / "pass_to_pass.json",
            json.dumps(pass_to_pass, indent=2) + "\n",
        )
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "tests" / "fail_to_pass.json",
            json.dumps(fail_to_pass, indent=2) + "\n",
        )
    )

    return TaskBuildResult(
        spec=spec,
        validation=validation,
        spec_dir=spec_dir,
        output_dir=output_dir,
        generated_files=tuple(generated),
    )
