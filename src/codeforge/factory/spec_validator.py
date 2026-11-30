"""Generic TaskSpec loading, AST rule-to-test validation, and instruction rendering."""

from __future__ import annotations

import ast
import math
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codeforge.patching import PatchError, compute_patch_sha256, validate_patch
from codeforge.schemas import Rule, TaskSpec, ValidationResult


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
    spec_path = spec_dir / "spec.toml"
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

    ref_patch_file = spec_dir / spec.reference_patch_path
    ref_sha: str | None = None
    try:
        ref_text = ref_patch_file.read_text(encoding="utf-8")
        validate_patch(ref_text, allowed_files=allowed_files, allow_empty=False)
        ref_sha = compute_patch_sha256(ref_text)
    except (OSError, PatchError) as exc:
        errors.append(f"Reference patch validation failed: {exc}")

    alt_sha: str | None = None
    if spec.alternative_patch_path is not None:
        alt_patch_file = spec_dir / spec.alternative_patch_path
        try:
            alt_text = alt_patch_file.read_text(encoding="utf-8")
            validate_patch(alt_text, allowed_files=allowed_files, allow_empty=False)
            alt_sha = compute_patch_sha256(alt_text)
        except (OSError, PatchError) as exc:
            errors.append(f"Alternative patch validation failed: {exc}")

    for mutant in spec.mutants:
        mutant_file = spec_dir / mutant.patch_path
        try:
            mutant_text = mutant_file.read_text(encoding="utf-8")
            validate_patch(mutant_text, allowed_files=allowed_files, allow_empty=False)
        except (OSError, PatchError) as exc:
            errors.append(f"Mutant {mutant.mutant_id!r} patch invalid: {exc}")

    test_path = spec_dir / spec.feature_test_path
    analysis = analyze_feature_tests(test_path, {r.rule_id for r in spec.rules})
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
