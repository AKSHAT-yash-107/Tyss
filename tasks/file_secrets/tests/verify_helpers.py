"""Spec-agnostic verification helpers baked into the separate verifier image."""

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
        payload = "\0".join(regular_relpaths).encode("utf-8") + b"\0"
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
        Path(reward_file).write_text(text + "\n", encoding="utf-8")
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
