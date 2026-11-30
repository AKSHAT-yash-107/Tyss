"""Generic TaskSpec loading, AST rule-to-test validation, and instruction rendering."""

from __future__ import annotations

import ast
import math
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from codeforge.patching import PatchError, compute_patch_sha256, validate_patch
from codeforge.schemas import Rule, TaskSpec, ValidationResult

_TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_RESERVED_TASK_IDS = frozenset({"all", "batch", "null", "none"})


def format_toml_scalar(value: str | bool | int | float) -> str:
    """Serialize a TOML scalar (basic string, bool, int, finite float) per TOML 1.0."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float cannot be serialized to TOML: {value!r}")
        return repr(value)
    out: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\r":
            out.append("\\r")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def format_toml_list(values: list[str] | tuple[str, ...]) -> str:
    """Serialize a list of strings as a TOML array with properly escaped elements."""
    return "[" + ", ".join(format_toml_scalar(str(item)) for item in values) + "]"


def dumps_toml(document: dict[str, Any]) -> str:
    """Serialize a nested dict/array-of-tables structure to valid TOML and verify round-trip."""
    lines: list[str] = []

    def _emit_table(tbl: dict[str, Any], prefix: list[str]) -> None:
        scalars: list[tuple[str, Any]] = []
        subtables: list[tuple[str, dict[str, Any]]] = []
        table_arrays: list[tuple[str, list[dict[str, Any]]]] = []

        for key, val in tbl.items():
            if val is None:
                continue
            if isinstance(val, dict):
                subtables.append((key, val))
            elif isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                table_arrays.append((key, val))
            else:
                scalars.append((key, val))

        if prefix and (scalars or not (subtables or table_arrays)):
            if lines and lines[-1] != "":
                lines.append("")
            lines.append(f"[{'.'.join(prefix)}]")

        for key, val in scalars:
            if isinstance(val, list):
                lines.append(f"{key} = {format_toml_list([str(x) for x in val])}")
            else:
                lines.append(f"{key} = {format_toml_scalar(val)}")

        for key, sub in subtables:
            _emit_table(sub, [*prefix, key])

        for key, items in table_arrays:
            for item in items:
                if lines and lines[-1] != "":
                    lines.append("")
                lines.append(f"[[{'.'.join([*prefix, key])}]]")
                _emit_table(item, [])

    _emit_table(document, [])
    rendered = "\n".join(lines).rstrip() + "\n"
    tomllib.loads(rendered)
    return rendered


def validate_task_id(task_id: str) -> str:
    """Validate a task directory identifier against traversal, separators, and unsafe names."""
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("Task identifier must be a non-empty string.")
    if "\x00" in task_id or "/" in task_id or "\\" in task_id or ".." in task_id or ":" in task_id:
        raise ValueError(f"Unsafe task identifier: {task_id!r}")
    if not _TASK_ID_RE.fullmatch(task_id) or task_id in _RESERVED_TASK_IDS:
        raise ValueError(
            f"Invalid task identifier {task_id!r}; expected lowercase slug matching "
            f"{_TASK_ID_RE.pattern!r}."
        )
    return task_id


def safe_resolve_within(root: Path, rel_path: str, *, allow_dot: bool = False) -> Path:
    """Resolve a relative path inside root, rejecting traversal, symlinks, and escapes."""
    if "\x00" in str(root):
        raise ValueError("Root path must not contain NUL bytes.")
    if root.is_symlink():
        raise ValueError(f"Root directory must not be a symlink: {root}")
    if not isinstance(rel_path, str) or not rel_path.strip() or "\x00" in rel_path:
        raise ValueError(f"Unsafe or empty relative path: {rel_path!r}")
    if rel_path.startswith(("/", "\\")):
        raise ValueError(f"Absolute path not permitted: {rel_path!r}")
    win_path = PureWindowsPath(rel_path)
    posix_path = PurePosixPath(rel_path)
    if win_path.drive or win_path.is_absolute() or posix_path.is_absolute():
        raise ValueError(f"Absolute path not permitted: {rel_path!r}")
    segments = re.split(r"[/\\]", rel_path)
    if ".." in segments:
        raise ValueError(f"Path traversal ('..') not permitted: {rel_path!r}")
    if not allow_dot and rel_path in (".", "./", ".\\"):
        raise ValueError("Relative path must reference a child path, not '.'.")

    root_resolved = root.resolve()
    current = root_resolved
    for part in (p for p in segments if p and p != "."):
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Symlink not permitted inside directory: {current}")
    resolved = current.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"Path escapes intended directory: {rel_path!r}")
    return resolved


def safe_resolve_child_dir(parent_dir: Path, child_name: str) -> Path:
    """Resolve a direct child directory under parent_dir with strict ID and symlink checks."""
    validated_id = validate_task_id(child_name)
    if "\x00" in str(parent_dir):
        raise ValueError("Parent directory path must not contain NUL bytes.")
    if parent_dir.is_symlink():
        raise ValueError(f"Parent directory must not be a symlink: {parent_dir}")
    parent_resolved = parent_dir.resolve()
    candidate = parent_dir / validated_id
    if candidate.is_symlink():
        raise ValueError(f"Symlink directory not permitted: {candidate}")
    resolved = candidate.resolve()
    if resolved.parent != parent_resolved:
        raise ValueError(f"Child path escapes parent directory: {candidate}")
    return resolved


def safe_remove_tree(
    target_dir: Path,
    *,
    forbidden_dirs: tuple[Path, ...] = (),
    never_inside: tuple[Path, ...] = (),
) -> None:
    """Safely delete a generated directory tree after verifying path boundaries and symlinks."""
    if "\x00" in str(target_dir):
        raise ValueError("Target directory path must not contain NUL bytes.")
    if target_dir.is_symlink():
        raise ValueError(f"Refusing to delete symlink directory: {target_dir}")

    resolved = target_dir.resolve()
    if resolved == resolved.parent:
        raise ValueError(f"Refusing to delete filesystem root: {resolved}")

    cwd_resolved = Path.cwd().resolve()
    if resolved == cwd_resolved or cwd_resolved.is_relative_to(resolved):
        raise ValueError(f"Refusing to delete working directory or ancestor: {resolved}")

    for protected in forbidden_dirs:
        protected_res = protected.resolve()
        if resolved == protected_res or protected_res.is_relative_to(resolved):
            raise ValueError(
                f"Refusing to delete protected directory or ancestor {protected_res}: {resolved}"
            )

    for no_child in never_inside:
        no_child_res = no_child.resolve()
        if resolved == no_child_res or resolved.is_relative_to(no_child_res):
            raise ValueError(f"Refusing to delete inside protected tree {no_child_res}: {resolved}")

    if target_dir.exists():
        if not target_dir.is_dir():
            raise ValueError(f"Expected directory for deletion, found non-directory: {target_dir}")
        shutil.rmtree(target_dir)


@dataclass(frozen=True)
class FeatureTestAnalysis:
    """Static AST analysis of a spec's feature test suite."""

    expected_test_count: int
    func_case_counts: dict[str, int]
    test_to_rules: dict[str, tuple[str, ...]]
    rule_to_tests: dict[str, list[str]]
    unlinked_tests: list[str]
    errors: list[str]


def load_task_spec(spec_dir: Path) -> TaskSpec:
    """Load and validate specs/<task>/spec.toml into a canonical TaskSpec."""
    if "\x00" in str(spec_dir) or spec_dir.is_symlink():
        raise ValueError(f"Unsafe or symlinked spec directory: {spec_dir}")
    if not spec_dir.is_dir():
        raise ValueError(f"Spec directory does not exist: {spec_dir}")
    spec_path = safe_resolve_within(spec_dir, "spec.toml")
    if not spec_path.is_file():
        raise ValueError(f"Missing spec.toml in {spec_dir}")
    raw = tomllib.loads(spec_path.read_text(encoding="utf-8"))

    task_tbl = raw["task"]
    meta_tbl = raw["metadata"]
    instr_tbl = raw.get("instruction", {})
    container_tbl = raw["container"]
    rules_raw = raw.get("rules", [])
    mutants_raw = raw.get("mutants", [])

    rules = [
        Rule(
            rule_id=item["rule_id"],
            order=int(item.get("order", idx)),
            title=item["title"],
            details=list(item["details"]),
        )
        for idx, item in enumerate(rules_raw, start=1)
    ]

    payload: dict[str, Any] = {
        "task_name": task_tbl["name"],
        "version": task_tbl["version"],
        "description": task_tbl["description"],
        "license": meta_tbl.get("license"),
        "status": task_tbl.get("status", "accepted"),
        "keywords": list(task_tbl.get("keywords", [])),
        "repo": meta_tbl["repo"],
        "repo_url": meta_tbl["repo_url"],
        "base_version": meta_tbl["base_version"],
        "base_commit": meta_tbl["base_commit"],
        "feature": meta_tbl["feature"],
        "title": instr_tbl.get("title", task_tbl["description"]),
        "intro": instr_tbl["intro"],
        "allowed_reference_files": list(meta_tbl["allowed_reference_files"]),
        "reference_patch_path": meta_tbl.get("reference_patch_path", "solution.patch"),
        "alternative_patch_path": meta_tbl.get("alternative_patch_path"),
        "alternative_author": meta_tbl.get("alternative_author"),
        "feature_test_path": meta_tbl["feature_test_path"],
        "feature_test_dest": meta_tbl["feature_test_dest"],
        "test_suite_path": meta_tbl.get("test_suite_path", "tests"),
        "rules": rules,
        "mutants": mutants_raw,
        "container": container_tbl,
    }
    return TaskSpec.model_validate(payload)


def render_instruction_md(spec: TaskSpec) -> str:
    """Render deterministic instruction.md markdown from numbered TaskSpec rules."""
    lines: list[str] = [
        f"# {spec.title}",
        "",
        spec.intro.strip(),
        "",
        "## Requirements",
        "",
        "Follow every numbered rule below strictly:",
        "",
    ]
    for rule in sorted(spec.rules, key=lambda item: item.order):
        lines.append(f"{rule.order}. **{rule.title}**")
        for detail in rule.details:
            detail_lines = detail.splitlines()
            lines.append(f"   - {detail_lines[0]}")
            for cont in detail_lines[1:]:
                lines.append(f"   {cont}" if cont else "")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _extract_rule_ids_from_decorator(dec: ast.expr) -> list[str] | None:
    """Return list of rule ID strings if *dec* is `@rule(...)`, else None."""
    if not isinstance(dec, ast.Call):
        return None
    func = dec.func
    is_rule_name = isinstance(func, ast.Name) and func.id == "rule"
    is_rule_attr = isinstance(func, ast.Attribute) and func.attr == "rule"
    if not (is_rule_name or is_rule_attr):
        return None
    rule_ids: list[str] = []
    for arg in dec.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            rule_ids.append(arg.value)
        else:
            raise ValueError("@rule(...) arguments must be string literals.")
    return rule_ids


def _extract_parametrize_count(dec: ast.expr) -> int | None:
    """Return literal element count if *dec* is `@pytest.mark.parametrize(...)`, else None."""
    if not isinstance(dec, ast.Call):
        return None
    func = dec.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "parametrize"
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "mark"
        and isinstance(func.value.value, ast.Name)
        and func.value.value.id == "pytest"
    ):
        return None
    argvalues: ast.expr | None = None
    if len(dec.args) >= 2:
        argvalues = dec.args[1]
    else:
        for kw in dec.keywords:
            if kw.arg == "argvalues":
                argvalues = kw.value
                break
    if not isinstance(argvalues, (ast.List, ast.Tuple)):
        raise ValueError(
            "@pytest.mark.parametrize argvalues must be a literal list or tuple "
            "so AST count verification matches pytest collection."
        )
    return len(argvalues.elts)


def analyze_feature_tests(test_path: Path, valid_rule_ids: set[str]) -> FeatureTestAnalysis:
    """Parse feature tests via AST to validate rule links and derive case counts."""
    source = test_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(test_path))

    func_case_counts: dict[str, int] = {}
    test_to_rules: dict[str, tuple[str, ...]] = {}
    rule_to_tests: dict[str, list[str]] = {rid: [] for rid in sorted(valid_rule_ids)}
    unlinked_tests: list[str] = []
    errors: list[str] = []

    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_"):
            continue

        linked_rules: list[str] = []
        param_multipliers: list[int] = []
        for dec in node.decorator_list:
            try:
                dec_rules = _extract_rule_ids_from_decorator(dec)
                if dec_rules is not None:
                    linked_rules.extend(dec_rules)
                    continue
                p_count = _extract_parametrize_count(dec)
                if p_count is not None:
                    param_multipliers.append(p_count)
            except ValueError as exc:
                errors.append(f"{node.name}: {exc}")

        case_count = math.prod(param_multipliers) if param_multipliers else 1
        func_case_counts[node.name] = case_count

        if not linked_rules:
            unlinked_tests.append(node.name)
            continue

        unique_rules = tuple(dict.fromkeys(linked_rules))
        test_to_rules[node.name] = unique_rules
        for rid in unique_rules:
            if rid not in valid_rule_ids:
                errors.append(f"{node.name}: references unknown rule_id {rid!r}.")
            else:
                rule_to_tests[rid].append(node.name)

    return FeatureTestAnalysis(
        expected_test_count=sum(func_case_counts.values()),
        func_case_counts=func_case_counts,
        test_to_rules=test_to_rules,
        rule_to_tests=rule_to_tests,
        unlinked_tests=unlinked_tests,
        errors=errors,
    )


def validate_task_spec(spec_dir: Path) -> tuple[TaskSpec, ValidationResult]:
    """Load spec, verify patches, verify rule-test coverage, and return ValidationResult."""
    spec = load_task_spec(spec_dir)
    errors: list[str] = []
    allowed_files = tuple(spec.allowed_reference_files)

    ref_sha: str | None = None
    try:
        ref_patch_file = safe_resolve_within(spec_dir, spec.reference_patch_path)
        ref_text = ref_patch_file.read_text(encoding="utf-8")
        validate_patch(ref_text, allowed_files=allowed_files, allow_empty=False)
        ref_sha = compute_patch_sha256(ref_text)
    except (OSError, ValueError, PatchError) as exc:
        errors.append(f"Reference patch validation failed: {exc}")

    alt_sha: str | None = None
    if spec.alternative_patch_path is not None:
        try:
            alt_patch_file = safe_resolve_within(spec_dir, spec.alternative_patch_path)
            alt_text = alt_patch_file.read_text(encoding="utf-8")
            validate_patch(alt_text, allowed_files=allowed_files, allow_empty=False)
            alt_sha = compute_patch_sha256(alt_text)
        except (OSError, ValueError, PatchError) as exc:
            errors.append(f"Alternative patch validation failed: {exc}")

    for mutant in spec.mutants:
        try:
            mutant_file = safe_resolve_within(spec_dir, mutant.patch_path)
            mutant_text = mutant_file.read_text(encoding="utf-8")
            validate_patch(mutant_text, allowed_files=allowed_files, allow_empty=False)
        except (OSError, ValueError, PatchError) as exc:
            errors.append(f"Mutant {mutant.mutant_id!r} patch invalid: {exc}")

    try:
        test_path = safe_resolve_within(spec_dir, spec.feature_test_path)
        analysis = analyze_feature_tests(test_path, {r.rule_id for r in spec.rules})
    except (OSError, ValueError, SyntaxError) as exc:
        errors.append(f"Feature test validation failed: {exc}")
        return spec, ValidationResult(
            task_name=spec.task_name,
            valid=False,
            expected_feature_test_count=0,
            rule_coverage={},
            missing_rule_tests=[r.rule_id for r in spec.rules],
            unlinked_tests=[],
            reference_patch_sha256=ref_sha,
            alternative_patch_sha256=alt_sha,
            mutant_ids=tuple(m.mutant_id for m in spec.mutants),
            errors=errors,
        )
    errors.extend(analysis.errors)

    missing_rule_tests = [
        rule.rule_id
        for rule in sorted(spec.rules, key=lambda r: r.order)
        if not analysis.rule_to_tests.get(rule.rule_id)
    ]
    if missing_rule_tests:
        errors.append(f"Rules without linked tests: {missing_rule_tests}")
    if analysis.unlinked_tests:
        errors.append(f"Tests missing @rule link: {analysis.unlinked_tests}")

    is_valid = not errors and not missing_rule_tests and not analysis.unlinked_tests
    result = ValidationResult(
        task_name=spec.task_name,
        valid=is_valid,
        expected_feature_test_count=analysis.expected_test_count,
        rule_coverage=analysis.rule_to_tests,
        missing_rule_tests=missing_rule_tests,
        unlinked_tests=analysis.unlinked_tests,
        reference_patch_sha256=ref_sha,
        alternative_patch_sha256=alt_sha,
        mutant_ids=tuple(m.mutant_id for m in spec.mutants),
        errors=errors,
    )
    return spec, result
