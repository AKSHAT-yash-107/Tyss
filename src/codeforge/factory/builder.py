"""Build reproducible Harbor 0.25.0 feature tasks from specs/<task>/ directories."""

from __future__ import annotations

import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codeforge.patching import compute_patch_sha256, validate_patch


@dataclass(frozen=True)
class TaskBuildResult:
    """Summary of files generated for a Harbor task bundle."""

    task_name: str
    spec_dir: Path
    output_dir: Path
    reference_patch_sha256: str
    generated_files: tuple[Path, ...]


def _write_lf_utf8(path: Path, content: str) -> Path:
    """Write text as UTF-8 without BOM using LF line endings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(normalized)
    return path


def _render_task_toml(spec: dict[str, Any], patch_sha256: str) -> str:
    task_cfg = spec["task"]
    meta_cfg = spec["metadata"]
    container_cfg = spec["container"]

    keywords = ", ".join(f'"{k}"' for k in task_cfg.get("keywords", []))
    workdir = container_cfg["workdir"]
    agent_user = container_cfg["agent_user"]
    timeout_sec = float(container_cfg["timeout_sec"])
    cpus = int(container_cfg["cpus"])
    memory_mb = int(container_cfg["memory_mb"])
    storage_mb = int(container_cfg["storage_mb"])

    return (
        'version = "1.0"\n'
        f'artifacts = ["{workdir}"]\n'
        "\n"
        "[task]\n"
        f'name = "{task_cfg["name"]}"\n'
        f'version = "{task_cfg["version"]}"\n'
        f'description = "{task_cfg["description"]}"\n'
        f"keywords = [{keywords}]\n"
        "\n"
        "[metadata]\n"
        f'repo = "{meta_cfg["repo"]}"\n'
        f'click_version = "{meta_cfg["click_version"]}"\n'
        f'base_commit = "{meta_cfg["base_commit"]}"\n'
        f'feature = "{meta_cfg["feature"]}"\n'
        f'reference_patch_sha256 = "{patch_sha256}"\n'
        "\n"
        "[agent]\n"
        f"timeout_sec = {timeout_sec:.1f}\n"
        f'user = "{agent_user}"\n'
        "\n"
        "[environment]\n"
        f"build_timeout_sec = {timeout_sec:.1f}\n"
        f"cpus = {cpus}\n"
        f"memory_mb = {memory_mb}\n"
        f"storage_mb = {storage_mb}\n"
        f'workdir = "{workdir}"\n'
        "\n"
        "[verifier]\n"
        f"timeout_sec = {timeout_sec:.1f}\n"
        'environment_mode = "separate"\n'
        "\n"
        "[verifier.environment]\n"
        f"build_timeout_sec = {timeout_sec:.1f}\n"
        f"cpus = {cpus}\n"
        f"memory_mb = {memory_mb}\n"
        f"storage_mb = {storage_mb}\n"
    )


def _render_environment_dockerfile(spec: dict[str, Any]) -> str:
    meta = spec["metadata"]
    container = spec["container"]
    base_image = container["base_image"]
    flit_core_version = container["flit_core_version"]
    pytest_version = container["pytest_version"]
    agent_user = container["agent_user"]
    workdir = container["workdir"]
    repo_url = meta["repo_url"]
    base_commit = meta["base_commit"]
    click_tag = meta["click_version"]

    return f"""FROM {base_image}

RUN apt-get update \\
    && apt-get install -y --no-install-recommends git ca-certificates less \\
    && rm -rf /var/lib/apt/lists/* \\
    && useradd -m -u 1000 -s /bin/bash {agent_user}

RUN pip install --no-cache-dir flit-core=={flit_core_version} pytest=={pytest_version}

RUN git clone --depth 1 --branch {click_tag} {repo_url} {workdir} \\
    && git -C {workdir} rev-parse HEAD | grep -qx "{base_commit}" \\
    && pip install --no-cache-dir --no-deps --no-build-isolation -e {workdir} \\
    && chown -R {agent_user}:{agent_user} {workdir}

USER {agent_user}
WORKDIR {workdir}
"""


def _render_solve_sh(workdir: str, patch_text: str) -> str:
    stripped_patch = patch_text.rstrip("\n")
    return f"""#!/usr/bin/env bash
set -euo pipefail

git -C "{workdir}" apply --whitespace=nowarn - <<'__CODEFORGE_REFERENCE_PATCH__'
{stripped_patch}
__CODEFORGE_REFERENCE_PATCH__
"""


def _render_verifier_dockerfile(spec: dict[str, Any]) -> str:
    meta = spec["metadata"]
    container = spec["container"]
    base_image = container["base_image"]
    flit_core_version = container["flit_core_version"]
    pytest_version = container["pytest_version"]
    verifier_user = container["verifier_runner_user"]
    verifier_repo = container["verifier_repo_dir"]
    repo_url = meta["repo_url"]
    base_commit = meta["base_commit"]
    click_tag = meta["click_version"]
    test_file_dest = meta["test_file_dest"]

    return f"""FROM {base_image}

RUN apt-get update \\
    && apt-get install -y --no-install-recommends git ca-certificates less \\
    && rm -rf /var/lib/apt/lists/* \\
    && useradd -m -u 1001 -s /bin/sh {verifier_user}

RUN pip install --no-cache-dir flit-core=={flit_core_version} pytest=={pytest_version}

RUN git clone --depth 1 --branch {click_tag} {repo_url} {verifier_repo} \\
    && git -C {verifier_repo} rev-parse HEAD | grep -qx "{base_commit}" \\
    && pip install --no-cache-dir --no-deps --no-build-isolation -e {verifier_repo}

COPY test_duration.py /tests/test_duration.py
COPY verify_helpers.py /tests/verify_helpers.py
COPY test.sh /tests/test.sh

RUN mkdir -p /tmp/baseline-cache /tmp/feature-cache \\
    && cd {verifier_repo} \\
    && PYTHONDONTWRITEBYTECODE=1 pytest \\
        -c {verifier_repo}/pyproject.toml \\
        --rootdir={verifier_repo} \\
        --junitxml=/opt/click-baseline-junit.xml \\
        -o cache_dir=/tmp/baseline-cache \\
        -q {verifier_repo}/tests \\
    && cp /tests/test_duration.py {verifier_repo}/{test_file_dest} \\
    && PYTHONDONTWRITEBYTECODE=1 python /tests/verify_helpers.py record-expected \\
        --repo {verifier_repo} \\
        --feature-test {verifier_repo}/{test_file_dest} \\
        --output /opt/expected-feature-tests.json \\
    && rm -f {verifier_repo}/{test_file_dest} \\
    && rm -rf /tmp/baseline-cache /tmp/feature-cache \\
    && chown -R root:root {verifier_repo} /tests \\
        /opt/click-baseline-junit.xml /opt/expected-feature-tests.json \\
    && chmod -R a+rX,go-w {verifier_repo} \\
    && chmod 755 /tests \\
    && chmod 755 /tests/test.sh \\
    && chmod 644 /tests/test_duration.py /tests/verify_helpers.py \\
        /opt/click-baseline-junit.xml /opt/expected-feature-tests.json

WORKDIR {verifier_repo}
"""


def _render_verify_helpers_py() -> str:
    return '''"""Verification helpers baked into the separate verifier image."""

from __future__ import annotations

import argparse
import json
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
    patch_bytes = _extract_src_diff(
        workspace_dir=Path(args.workspace),
        clean_repo_dir=Path(args.clean_repo),
        base_commit=args.base_commit,
        temp_index=Path(args.temp_index),
    )
    if patch_bytes:
        subprocess.run(
            ["git", "-C", args.clean_repo, "apply", "--binary", "--whitespace=nowarn", "-"],
            input=patch_bytes,
            check=True,
        )
    return 0


def cmd_record_expected(args: argparse.Namespace) -> int:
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
            "cache_dir=/tmp/feature-cache",
            args.feature_test,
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

    expected_cases: list[list[str]] = []
    for nodeid in nodeids:
        file_part, *rest = nodeid.split("::")
        module_name = file_part.removesuffix(".py").replace("/", ".")
        if len(rest) == 1:
            classname, testname = module_name, rest[0]
        else:
            classname = ".".join([module_name, *rest[:-1]])
            testname = rest[-1]
        expected_cases.append([classname, testname])

    Path(args.output).write_text(json.dumps(expected_cases, indent=2), encoding="utf-8")
    return 0


def cmd_verify_report(args: argparse.Namespace) -> int:
    if args.pytest_exit_code != 0:
        print(f"pytest failed with exit code {args.pytest_exit_code}", file=sys.stderr)
        return 1

    baseline_cases, baseline_failed, baseline_skipped, baseline_total = _parse_junit_cases(
        Path(args.baseline_junit)
    )
    if baseline_failed:
        print("Baseline junit fixture has failures", file=sys.stderr)
        return 1

    expected_feature = {
        (item[0], item[1])
        for item in json.loads(Path(args.expected_feature).read_text(encoding="utf-8"))
    }
    actual_cases, actual_failed, actual_skipped, actual_total = _parse_junit_cases(
        Path(args.actual_junit)
    )
    if actual_failed:
        print(f"Failing tests found: {sorted(actual_failed)[:5]}", file=sys.stderr)
        return 1

    actual_set = set(actual_cases)
    missing_feature = expected_feature - actual_set
    if missing_feature:
        print(f"Missing feature tests: {sorted(missing_feature)[:5]}", file=sys.stderr)
        return 1

    skipped_feature = expected_feature & actual_skipped
    if skipped_feature:
        print(f"Feature tests unexpectedly skipped: {sorted(skipped_feature)[:5]}", file=sys.stderr)
        return 1

    baseline_set = set(baseline_cases)
    missing_baseline = baseline_set - actual_set
    if missing_baseline:
        print(f"Missing baseline tests: {sorted(missing_baseline)[:5]}", file=sys.stderr)
        return 1

    extra_skips = actual_skipped - baseline_skipped
    if extra_skips:
        print(f"Unexpectedly skipped baseline tests: {sorted(extra_skips)[:5]}", file=sys.stderr)
        return 1

    expected_min_total = baseline_total + len(expected_feature)
    if actual_total < expected_min_total:
        print(
            f"Incomplete test execution: {actual_total} < {expected_min_total}",
            file=sys.stderr,
        )
        return 1

    return 0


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

    p_ver = sub.add_parser("verify-report")
    p_ver.add_argument("--pytest-exit-code", type=int, required=True)
    p_ver.add_argument("--baseline-junit", required=True)
    p_ver.add_argument("--expected-feature", required=True)
    p_ver.add_argument("--actual-junit", required=True)

    args = parser.parse_args()
    if args.command == "apply-src":
        return cmd_apply_src(args)
    if args.command == "record-expected":
        return cmd_record_expected(args)
    if args.command == "verify-report":
        return cmd_verify_report(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _render_test_sh(spec: dict[str, Any]) -> str:
    meta = spec["metadata"]
    container = spec["container"]
    workdir = container["workdir"]
    verifier_repo = container["verifier_repo_dir"]
    verifier_user = container["verifier_runner_user"]
    base_commit = meta["base_commit"]
    test_file_dest = meta["test_file_dest"]

    return f"""#!/usr/bin/env bash
set -uo pipefail

REWARD_FILE="/logs/verifier/reward.txt"
mkdir -p /logs/verifier
chown root:root /logs/verifier
chmod 755 /logs/verifier
echo "0" > "$REWARD_FILE"

TMP_RUN="$(mktemp -d)"
TMP_INDEX="$TMP_RUN/git-index"
PYTEST_WORK="$(mktemp -d)"
PYTEST_REPORT_DIR="$PYTEST_WORK/report"
PYTEST_CACHE_DIR="$PYTEST_WORK/cache"
PYTEST_BASETEMP="$PYTEST_WORK/basetemp"
PYTEST_TMPDIR="$PYTEST_WORK/tmp"

cleanup() {{
    rm -rf "$TMP_RUN" "$PYTEST_WORK"
}}
trap cleanup EXIT

if ! python /tests/verify_helpers.py apply-src \\
    --workspace "{workdir}" \\
    --clean-repo "{verifier_repo}" \\
    --base-commit "{base_commit}" \\
    --temp-index "$TMP_INDEX"; then
    echo "0" > "$REWARD_FILE"
    exit 0
fi

cp /tests/test_duration.py "{verifier_repo}/{test_file_dest}"
chmod 644 "{verifier_repo}/{test_file_dest}"

mkdir -p "$PYTEST_REPORT_DIR" "$PYTEST_CACHE_DIR" "$PYTEST_TMPDIR"
chown -R {verifier_user}:{verifier_user} "$PYTEST_WORK"
chmod 700 "$PYTEST_WORK"

set +e
su -s /bin/sh {verifier_user} -c "cd '{verifier_repo}' \\
    && PYTHONDONTWRITEBYTECODE=1 TMPDIR='$PYTEST_TMPDIR' \\
    pytest -c '{verifier_repo}/pyproject.toml' --rootdir='{verifier_repo}' \\
    -o 'cache_dir=$PYTEST_CACHE_DIR' --basetemp='$PYTEST_BASETEMP' \\
    --junitxml='$PYTEST_REPORT_DIR/junit.xml' '{verifier_repo}/tests'"
PYTEST_EC=$?
set -e

if python /tests/verify_helpers.py verify-report \\
    --pytest-exit-code "$PYTEST_EC" \\
    --baseline-junit /opt/click-baseline-junit.xml \\
    --expected-feature /opt/expected-feature-tests.json \\
    --actual-junit "$PYTEST_REPORT_DIR/junit.xml"; then
    echo "1" > "$REWARD_FILE"
else
    echo "0" > "$REWARD_FILE"
fi
"""


def build_task(spec_dir: Path, output_dir: Path) -> TaskBuildResult:
    """Validate specs/<task>/ and generate Harbor 0.25.0 bundle under tasks/<task>/."""
    spec_path = spec_dir / "spec.toml"
    instruction_path = spec_dir / "instruction.md"
    patch_path = spec_dir / "solution.patch"

    spec = tomllib.loads(spec_path.read_text(encoding="utf-8"))
    allowed_ref = tuple(spec["metadata"]["allowed_reference_files"])

    patch_text = patch_path.read_text(encoding="utf-8")
    validation = validate_patch(patch_text, allowed_files=allowed_ref, allow_empty=False)
    patch_sha256 = compute_patch_sha256(patch_text)
    if not validation.touched_files:
        raise ValueError("Reference patch touched zero files")

    test_files = sorted((spec_dir / "tests").glob("test_*.py"))
    if len(test_files) != 1:
        raise ValueError(f"Expected exactly 1 feature test file in {spec_dir / 'tests'}")
    feature_test_text = test_files[0].read_text(encoding="utf-8")

    if output_dir.exists():
        shutil.rmtree(output_dir)

    generated: list[Path] = []
    generated.append(
        _write_lf_utf8(
            output_dir / "instruction.md",
            instruction_path.read_text(encoding="utf-8"),
        )
    )
    generated.append(
        _write_lf_utf8(output_dir / "task.toml", _render_task_toml(spec, patch_sha256))
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "environment" / "Dockerfile",
            _render_environment_dockerfile(spec),
        )
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "solution" / "solve.sh",
            _render_solve_sh(spec["container"]["workdir"], patch_text),
        )
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "tests" / "Dockerfile",
            _render_verifier_dockerfile(spec),
        )
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "tests" / "test.sh",
            _render_test_sh(spec),
        )
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "tests" / "verify_helpers.py",
            _render_verify_helpers_py(),
        )
    )
    generated.append(
        _write_lf_utf8(
            output_dir / "tests" / "test_duration.py",
            feature_test_text,
        )
    )

    return TaskBuildResult(
        task_name=spec["task"]["name"],
        spec_dir=spec_dir,
        output_dir=output_dir,
        reference_patch_sha256=patch_sha256,
        generated_files=tuple(generated),
    )


def build_duration_task(project_root: Path) -> TaskBuildResult:
    """Build the Harbor duration task from specs/duration into tasks/duration."""
    return build_task(
        spec_dir=project_root / "specs" / "duration",
        output_dir=project_root / "tasks" / "duration",
    )
