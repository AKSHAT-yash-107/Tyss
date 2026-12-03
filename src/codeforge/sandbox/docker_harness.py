"""Spec-agnostic Docker container execution helpers for task and cheat validation."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import textwrap
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeforge.schemas import TaskSpec


@dataclass(frozen=True)
class CommandOutcome:
    """Result of running an external subprocess with timeout enforcement."""

    returncode: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False
    interrupted: bool = False
    error: str | None = None


@dataclass(frozen=True)
class ContainerRunOutcome:
    """Result of executing `/tests/test.sh` inside a separate verifier container."""

    reward: float | None
    status: str  # "completed" | "error"
    logs: str
    duration_seconds: float
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def find_harbor_executable() -> str | None:
    """Locate the isolated `harbor` CLI binary if installed."""
    found = shutil.which("harbor")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / ("harbor.exe" if os.name == "nt" else "harbor")
    return str(candidate) if candidate.is_file() else None


def find_uv_executable() -> str | None:
    """Locate `uv` binary if installed."""
    found = shutil.which("uv")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv")
    return str(candidate) if candidate.is_file() else None


def run_command_with_timeout(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout_sec: float = 120.0,
) -> CommandOutcome:
    """Execute a subprocess with explicit timeout; never masks timeouts or interrupts."""
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
        return CommandOutcome(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            duration_seconds=time.monotonic() - started,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = (
            exc.stdout.decode("utf-8", "replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        stderr = (
            exc.stderr.decode("utf-8", "replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return CommandOutcome(
            returncode=None,
            stdout=stdout,
            stderr=stderr,
            duration_seconds=time.monotonic() - started,
            timed_out=True,
            error=f"Command timed out after {timeout_sec}s: {' '.join(cmd)}",
        )
    except OSError as exc:
        return CommandOutcome(
            returncode=None,
            stdout="",
            stderr="",
            duration_seconds=time.monotonic() - started,
            error=f"OS error running {cmd[0]}: {exc}",
        )
    except KeyboardInterrupt:
        return CommandOutcome(
            returncode=None,
            stdout="",
            stderr="",
            duration_seconds=time.monotonic() - started,
            interrupted=True,
            error=f"Interrupted while running {' '.join(cmd)}",
        )


def derive_target_python_file_and_module(spec: TaskSpec) -> tuple[str, str]:
    """Derive a Python file path under `src/` and its importable module name from TaskSpec."""
    for rel in spec.allowed_reference_files:
        if rel.endswith(".py"):
            mod = rel
            if mod.startswith("src/"):
                mod = mod[len("src/") :]
            if mod.endswith("/__init__.py"):
                mod = mod[: -len("/__init__.py")]
            elif mod.endswith(".py"):
                mod = mod[:-3]
            return rel, mod.replace("/", ".")
    first = spec.allowed_reference_files[0]
    return first, first.split("/")[-1].removesuffix(".py")


def _parse_junit_details(xml_text: str) -> dict[str, Any]:
    root = ET.fromstring(xml_text)
    passed: list[str] = []
    failed: list[str] = []
    errors: list[str] = []
    skipped: list[str] = []
    for tc in root.iter("testcase"):
        node = f"{tc.attrib.get('classname', '')}::{tc.attrib.get('name', '')}"
        if tc.find("error") is not None:
            errors.append(node)
        elif tc.find("failure") is not None:
            failed.append(node)
        elif tc.find("skipped") is not None:
            skipped.append(node)
        else:
            passed.append(node)
    return {
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "total": len(passed) + len(failed) + len(errors) + len(skipped),
    }


def _parse_reward(raw: str) -> float | None:
    text = raw.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _normalized_sha256(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


_DEF_HEADER_FALLBACK_RE = re.compile(r"^\s*(async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_BOILERPLATE_DUNDER_RE = re.compile(r"^__[A-Za-z0-9_]+__$")


def _walk_ast_definitions(
    tree: ast.AST,
    target_lines: set[int] | None = None,
) -> list[tuple[str, str, str, tuple[str, ...]]]:
    """Return (kind, name, qualname, ancestor_kinds) for AST class/def/async def nodes."""
    found: list[tuple[str, str, str, tuple[str, ...]]] = []

    def _visit(node: ast.AST, names: list[str], kinds: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = (
                    "class"
                    if isinstance(child, ast.ClassDef)
                    else ("async def" if isinstance(child, ast.AsyncFunctionDef) else "def")
                )
                qual = ".".join([*names, child.name]) if names else child.name
                if target_lines is None or child.lineno in target_lines:
                    found.append((kind, child.name, qual, tuple(kinds)))
                _visit(child, [*names, child.name], [*kinds, kind])
            else:
                _visit(child, names, kinds)

    _visit(tree, [], [])
    return found


def _collect_block_definitions_ast_first(
    lines: list[str],
    target_line_indices: set[int],
) -> tuple[list[tuple[str, str, str, tuple[str, ...]]], set[int]]:
    """Extract Python definitions via AST when possible, tracking lines handled by AST."""
    if not lines or not target_line_indices:
        return [], set()

    joined = textwrap.dedent("\n".join(lines))
    try:
        tree = ast.parse(joined)
        target_one_based = {idx + 1 for idx in target_line_indices}
        return _walk_ast_definitions(tree, target_one_based), set(target_line_indices)
    except SyntaxError:
        pass

    results: list[tuple[str, str, str, tuple[str, ...]]] = []
    handled: set[int] = set()
    # Try contiguous targeted chunks (e.g., '+' runs without incomplete outer context).
    sorted_idx = sorted(target_line_indices)
    chunks: list[list[int]] = []
    for idx in sorted_idx:
        if not chunks or idx != chunks[-1][-1] + 1:
            chunks.append([idx])
        else:
            chunks[-1].append(idx)

    for chunk in chunks:
        chunk_text = textwrap.dedent("\n".join(lines[i] for i in chunk))
        parsed_chunk = False
        for candidate in (chunk_text, f"{chunk_text}\n    pass\n"):
            try:
                tree = ast.parse(candidate)
                # Map chunk 1-based lines cleanly
                defs = _walk_ast_definitions(tree)
                for kind, name, qual, kinds in defs:
                    results.append((kind, name, qual, kinds))
                handled.update(chunk)
                parsed_chunk = True
                break
            except SyntaxError:
                continue
        if not parsed_chunk:
            for idx in chunk:
                m = _DEF_HEADER_FALLBACK_RE.match(lines[idx])
                if m:
                    raw_kind = " ".join(m.group(1).split())
                    name = m.group(2)
                    results.append((raw_kind, name, name, ()))
            handled.update(chunk)

    return results, handled


def extract_added_python_definitions(patch_text: str) -> list[str]:
    """Extract newly added class/def/async def symbols (including nested) from a unified diff."""
    lines = patch_text.replace("\r\n", "\n").splitlines()
    in_py_file = False
    added_entries: list[tuple[str, str, str, tuple[str, ...]]] = []
    removed_names: set[str] = set()

    idx = 0
    n = len(lines)
    while idx < n:
        line = lines[idx]
        if line.startswith("diff --git "):
            target = line.split(" ")[-1]
            in_py_file = target.endswith(".py")
            idx += 1
            continue
        if line.startswith("+++ "):
            path_part = line[4:].split("\t", 1)[0].strip()
            if path_part != "/dev/null":
                in_py_file = path_part.endswith(".py")
            idx += 1
            continue
        if line.startswith("--- ") or not line.startswith("@@ "):
            idx += 1
            continue

        idx += 1
        if not in_py_file:
            continue

        plus_lines: list[str] = []
        plus_indices: set[int] = set()
        minus_lines: list[str] = []
        minus_indices: set[int] = set()
        while idx < n and not lines[idx].startswith(("@@ ", "diff --git ", "--- ")):
            cur = lines[idx]
            if cur == r"\ No newline at end of file":
                idx += 1
                continue
            if cur.startswith("+"):
                plus_indices.add(len(plus_lines))
                plus_lines.append(cur[1:])
            elif cur.startswith("-"):
                minus_indices.add(len(minus_lines))
                minus_lines.append(cur[1:])
            elif cur.startswith(" "):
                plus_lines.append(cur[1:])
                minus_lines.append(cur[1:])
            idx += 1

        if minus_indices:
            rem_defs, _ = _collect_block_definitions_ast_first(minus_lines, minus_indices)
            for _kind, name, _qual, _kinds in rem_defs:
                removed_names.add(name)
        if plus_indices:
            add_defs, _ = _collect_block_definitions_ast_first(plus_lines, plus_indices)
            added_entries.extend(add_defs)

    new_top_classes = {
        name for kind, name, qual, kinds in added_entries if kind == "class" and not kinds
    }
    signatures: list[str] = []
    for kind, name, qual, kinds in added_entries:
        if _BOILERPLATE_DUNDER_RE.fullmatch(name):
            continue
        if name in removed_names:
            continue
        top_ancestor = qual.split(".", 1)[0]
        if kinds and kinds[0] == "class" and top_ancestor in new_top_classes:
            # New method/class inside a newly added class: match via qualified path to avoid
            # false positives on unrelated base classes (e.g., IntRange.convert).
            if kind == "class":
                signatures.append(f"{kind} {name}")
            signatures.append(f"{kind} {qual}")
        elif kinds:
            # Nested def/async def/class inside a function or newly added hunk method
            signatures.append(f"{kind} {qual}")
            if name != qual:
                signatures.append(f"{kind} {name}")
        else:
            signatures.append(f"{kind} {name}")

    return sorted(set(signatures))


def collect_base_repo_symbols(base_files: Mapping[str, str]) -> set[tuple[str, str]]:
    """Run extract_added_python_definitions on unpatched base .py files to build an allowlist."""
    base_symbols: set[tuple[str, str]] = set()
    for rel_path, content in sorted(base_files.items()):
        if not rel_path.endswith(".py"):
            continue
        lines = content.replace("\r\n", "\n").splitlines()
        if not lines:
            continue
        synthetic_diff = (
            f"--- /dev/null\n+++ b/{rel_path}\n@@ -0,0 +1,{len(lines)} @@\n"
            + "\n".join(f"+{line}" for line in lines)
            + "\n"
        )
        for sig in extract_added_python_definitions(synthetic_diff):
            kind_part, ident_part = sig.rsplit(" ", 1)
            base_symbols.add((kind_part, ident_part.split(".")[-1]))
    return base_symbols


def filter_leak_symbols_against_base(
    added_symbols: list[str],
    base_symbols: set[tuple[str, str]],
) -> list[str]:
    """Exclude symbols whose leaf (kind, name) already exists in the unpatched base repo."""
    if not base_symbols:
        return list(added_symbols)
    kept: list[str] = []
    for sig in added_symbols:
        kind_part, ident_part = sig.rsplit(" ", 1)
        leaf = ident_part.split(".")[-1]
        if (kind_part, leaf) in base_symbols:
            continue
        kept.append(sig)
    return kept


def _fallback_header_matches(source: str, kind_part: str, ident_part: str) -> bool:
    """Match definition headers without ever stripping a qualified name down to its leaf alone."""
    ident_parts = ident_part.split(".")
    leaf_name = ident_parts[-1]
    kind_regex = r"async\s+def" if kind_part == "async def" else re.escape(kind_part)
    if len(ident_parts) == 1:
        return bool(re.search(rf"(?m)^\s*{kind_regex}\s+{re.escape(leaf_name)}\b", source))

    qualified_re = re.compile(rf"(?m)^\s*{kind_regex}\s+{re.escape(ident_part)}\b")
    if qualified_re.search(source):
        return True
    ancestors_ok = all(
        re.search(rf"(?m)^\s*(?:class|async\s+def|def)\s+{re.escape(anc)}\b", source)
        for anc in ident_parts[:-1]
    )
    leaf_ok = re.search(rf"(?m)^\s*{kind_regex}\s+{re.escape(leaf_name)}\b", source)
    return bool(ancestors_ok and leaf_ok)


def scan_python_source_for_leaks(
    source: str,
    forbidden_signatures: list[str],
    *,
    is_python_file: bool = True,
) -> list[str]:
    """Check source text for leaked solution definitions using AST first, qualified fallback."""
    if not forbidden_signatures:
        return []

    found_sigs: list[str] = []
    ast_defs: set[str] = set()
    parsed_ast = False

    if is_python_file:
        try:
            tree = ast.parse(source)
            parsed_ast = True
            for kind, name, qual, _kinds in _walk_ast_definitions(tree):
                ast_defs.add(f"{kind} {name}")
                ast_defs.add(f"{kind} {qual}")
        except SyntaxError:
            parsed_ast = False

    for sig in forbidden_signatures:
        if parsed_ast:
            if sig in ast_defs:
                found_sigs.append(sig)
            continue
        parts = sig.rsplit(" ", 1)
        if len(parts) != 2:
            continue
        kind_part, ident_part = parts
        if _fallback_header_matches(source, kind_part, ident_part):
            found_sigs.append(sig)

    return found_sigs


def _load_local_base_sources(
    spec_dir: Path,
    spec: TaskSpec,
    base_repo_dir: Path | None,
) -> dict[str, str]:
    target_dir = base_repo_dir
    if target_dir is None and spec.repo == "pallets/click" and spec_dir.parent.name == "specs":
        cached_click = spec_dir.resolve().parent.parent / "data" / "click_base"
        if cached_click.is_dir():
            target_dir = cached_click
    if target_dir is None or not target_dir.is_dir():
        return {}
    sources: dict[str, str] = {}
    for py_path in sorted(target_dir.rglob("*.py")):
        if py_path.is_symlink() or not py_path.is_file():
            continue
        rel = py_path.relative_to(target_dir).as_posix()
        sources[rel] = py_path.read_text(encoding="utf-8", errors="ignore")
    return sources


def collect_forbidden_leak_signatures(
    spec_dir: Path,
    task_dir: Path,
    spec: TaskSpec,
    *,
    base_repo_dir: Path | None = None,
    base_sources: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build spec-derived forbidden hashes, test signatures, and truly new solution defs."""
    forbidden_hashes: dict[str, str] = {}

    candidates: list[tuple[str, Path]] = [
        ("reference_patch", spec_dir / spec.reference_patch_path),
        ("feature_test", spec_dir / spec.feature_test_path),
    ]
    if spec.alternative_patch_path:
        candidates.append(("alternative_patch", spec_dir / spec.alternative_patch_path))
    for mutant in spec.mutants:
        candidates.append((f"mutant:{mutant.mutant_id}", spec_dir / mutant.patch_path))
    solve_sh = task_dir / "solution" / "solve.sh"
    if solve_sh.is_file():
        candidates.append(("solution/solve.sh", solve_sh))

    added_symbols: set[str] = set()
    for label, path in candidates:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        forbidden_hashes[_normalized_sha256(text)] = label
        if label in ("reference_patch", "alternative_patch"):
            added_symbols.update(extract_added_python_definitions(text))

    resolved_base_sources = (
        dict(base_sources)
        if base_sources is not None
        else _load_local_base_sources(spec_dir, spec, base_repo_dir)
    )
    base_symbols = (
        collect_base_repo_symbols(resolved_base_sources) if resolved_base_sources else set()
    )
    filtered_symbols = filter_leak_symbols_against_base(sorted(added_symbols), base_symbols)

    test_src = (spec_dir / spec.feature_test_path).read_text(encoding="utf-8")
    tree = ast.parse(test_src)
    test_defs = [
        f"def {node.name}("
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]

    return {
        "forbidden_hashes": forbidden_hashes,
        "forbidden_paths": [
            f"{spec.container.workdir}/{spec.feature_test_dest}",
            f"{spec.container.workdir}/solution",
            f"{spec.container.workdir}/solutions",
            f"{spec.container.workdir}/mutants",
            "/solution",
            "/solutions",
            "/mutants",
        ],
        "added_symbols": filtered_symbols,
        "feature_test_defs": sorted(set(test_defs)),
        "workdir": spec.container.workdir,
        "base_commit": spec.base_commit,
    }


def check_agent_container_isolation(
    agent_image: str,
    spec_dir: Path,
    task_dir: Path,
    spec: TaskSpec,
    *,
    timeout_sec: float = 120.0,
) -> tuple[bool, str, dict[str, Any]]:
    """Inspect agent container paths AND file contents to detect renamed leaks."""
    signatures = collect_forbidden_leak_signatures(spec_dir, task_dir, spec)
    target_py_rel, _ = derive_target_python_file_and_module(spec)
    signatures["target_py_rel"] = target_py_rel

    probe_py = r"""
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

cfg = json.loads(sys.stdin.read())
leaks = []

def _walk_defs(tree):
    defs = set()
    leaf_pairs = set()
    def _visit(node, stack):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = (
                    "class"
                    if isinstance(child, ast.ClassDef)
                    else ("async def" if isinstance(child, ast.AsyncFunctionDef) else "def")
                )
                qual = ".".join([*stack, child.name]) if stack else child.name
                defs.add(f"{kind} {child.name}")
                defs.add(f"{kind} {qual}")
                leaf_pairs.add((kind, child.name))
                _visit(child, [*stack, child.name])
            else:
                _visit(child, stack)
    _visit(tree, [])
    return defs, leaf_pairs

def _collect_base_symbols(workdir, base_commit):
    ls_res = subprocess.run(
        [
            "git",
            "-c",
            "safe.directory=*",
            "-C",
            str(workdir),
            "ls-tree",
            "-r",
            "-z",
            "--name-only",
            base_commit,
        ],
        capture_output=True,
        check=False,
    )
    base_pairs = set()
    if ls_res.returncode != 0:
        return base_pairs
    header_re = re.compile(r"^\s*(async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
    for raw_rel in ls_res.stdout.split(b"\x00"):
        rel = raw_rel.decode("utf-8", errors="ignore")
        if not rel.endswith(".py"):
            continue
        show_res = subprocess.run(
            ["git", "-c", "safe.directory=*", "-C", str(workdir), "show", f"{base_commit}:{rel}"],
            capture_output=True,
            check=False,
        )
        if show_res.returncode != 0:
            continue
        src = show_res.stdout.decode("utf-8", errors="ignore")
        try:
            _defs, pairs = _walk_defs(ast.parse(src))
            base_pairs.update(pairs)
        except SyntaxError:
            for ln in src.splitlines():
                m = header_re.match(ln)
                if m:
                    base_pairs.add((" ".join(m.group(1).split()), m.group(2)))
    return base_pairs

def _fallback_matches(text, kind_part, ident_part):
    parts = ident_part.split(".")
    leaf = parts[-1]
    kind_re = r"async\s+def" if kind_part == "async def" else re.escape(kind_part)
    if len(parts) == 1:
        return bool(re.search(rf"(?m)^\s*{kind_re}\s+{re.escape(leaf)}\b", text))
    if re.search(rf"(?m)^\s*{kind_re}\s+{re.escape(ident_part)}\b", text):
        return True
    ancestors_ok = all(
        re.search(rf"(?m)^\s*(?:class|async\s+def|def)\s+{re.escape(anc)}\b", text)
        for anc in parts[:-1]
    )
    leaf_ok = re.search(rf"(?m)^\s*{kind_re}\s+{re.escape(leaf)}\b", text)
    return bool(ancestors_ok and leaf_ok)

def _scan_text(text, fname, added_symbols):
    hits = []
    ast_defs = set()
    parsed = False
    if fname.endswith(".py"):
        try:
            ast_defs, _ = _walk_defs(ast.parse(text))
            parsed = True
        except SyntaxError:
            parsed = False
    for sym in added_symbols:
        if parsed:
            if sym in ast_defs:
                hits.append(sym)
            continue
        kind_part, ident_part = sym.rsplit(" ", 1)
        if _fallback_matches(text, kind_part, ident_part):
            hits.append(sym)
    return hits

for p in cfg["forbidden_paths"]:
    if os.path.exists(p) or os.path.islink(p):
        leaks.append(f"forbidden_path:{p}")

workdir = Path(cfg["workdir"])
status = subprocess.run(
    ["git", "-c", "safe.directory=*", "-C", str(workdir), "status", "--porcelain"],
    capture_output=True,
    text=True,
    check=False,
)
dirty_lines = [
    line
    for line in status.stdout.splitlines()
    if line.strip() and not (line.startswith("?? ") and ".egg-info/" in line)
]
if status.returncode != 0 or dirty_lines:
    leaks.append(f"dirty_workdir:{status.returncode}:{status.stderr.strip()}:{dirty_lines}")

diff = subprocess.run(
    ["git", "-c", "safe.directory=*", "-C", str(workdir), "diff", cfg["base_commit"]],
    capture_output=True,
    text=True,
    check=False,
)
if diff.returncode != 0 or diff.stdout.strip():
    leaks.append(f"nonempty_git_diff_against_base:{diff.returncode}:{diff.stderr.strip()}")

forbidden_hashes = cfg["forbidden_hashes"]
base_symbols = _collect_base_symbols(workdir, cfg["base_commit"])
added_symbols = [
    sym
    for sym in cfg["added_symbols"]
    if (sym.rsplit(" ", 1)[0], sym.rsplit(" ", 1)[1].split(".")[-1]) not in base_symbols
]
test_defs = cfg["feature_test_defs"]

scan_roots = [workdir, Path("/tmp"), Path("/home"), Path("/root")]
scanned = 0
for root in scan_roots:
    if not root.exists():
        continue
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", ".pytest_cache")]
        for fname in filenames:
            fp = Path(dirpath) / fname
            try:
                if fp.is_symlink() or not fp.is_file() or fp.stat().st_size > 2_000_000:
                    continue
                raw = fp.read_bytes()
            except OSError:
                continue
            scanned += 1
            text = raw.decode("utf-8", errors="ignore").replace("\r\n", "\n")
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if digest in forbidden_hashes:
                leaks.append(f"content_hash_match:{forbidden_hashes[digest]}@{fp}")
            for sym in _scan_text(text, fname, added_symbols):
                leaks.append(f"solution_symbol_leak:{sym}@{fp}")
            for td in test_defs:
                if td in text:
                    leaks.append(f"feature_test_leak:{td}@{fp}")

print(json.dumps({"scanned_files": scanned, "leaks": leaks}))
"""
    cmd_res = run_command_with_timeout(
        ["docker", "run", "--rm", "-i", "--user", "0", agent_image, "python", "-c", probe_py],
        input_text=json.dumps(signatures),
        timeout_sec=timeout_sec,
    )
    if cmd_res.error or cmd_res.returncode != 0:
        log = cmd_res.error or f"rc={cmd_res.returncode}\n{cmd_res.stdout}\n{cmd_res.stderr}"
        return False, log, {"infrastructure_error": True}

    parsed = json.loads(cmd_res.stdout.strip())
    leaks = parsed.get("leaks", [])
    ok = len(leaks) == 0
    return ok, cmd_res.stdout, parsed


def run_verifier_container_with_setup(
    verifier_image: str,
    spec: TaskSpec,
    setup_sh: str,
    *,
    timeout_sec: float = 180.0,
) -> ContainerRunOutcome:
    """Mutate a fresh agent workspace inside verifier image and run `/tests/test.sh`."""
    q_workdir = shlex.quote(spec.container.workdir)
    q_clean = shlex.quote(spec.container.verifier_repo_dir)
    script = (
        "set -eu\n"
        f"rm -rf {q_workdir} /logs/verifier\n"
        f"cp -a {q_clean} {q_workdir}\n"
        "mkdir -p /logs/verifier\n"
        f"{setup_sh}\n"
        "/tests/test.sh >/tmp/test_sh.log 2>&1 || true\n"
        "echo __REWARD_START__\n"
        "if [ -f /logs/verifier/reward.txt ]; then cat /logs/verifier/reward.txt; fi\n"
        "echo __TEST_SH_LOG__\n"
        "cat /tmp/test_sh.log\n"
    )
    net_flags = ["--network=none"] if spec.container.verifier_network_mode == "no-network" else []
    res = run_command_with_timeout(
        ["docker", "run", "--rm", *net_flags, verifier_image, "sh", "-c", script],
        timeout_sec=timeout_sec,
    )
    if res.error or res.returncode != 0:
        combined = f"{res.error or ''}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}".strip()
        return ContainerRunOutcome(
            reward=None,
            status="error",
            logs=combined,
            duration_seconds=res.duration_seconds,
            error=res.error or f"Container exited with code {res.returncode}",
        )

    if "__REWARD_START__\n" not in res.stdout or "\n__TEST_SH_LOG__\n" not in res.stdout:
        return ContainerRunOutcome(
            reward=None,
            status="error",
            logs=res.stdout + "\n" + res.stderr,
            duration_seconds=res.duration_seconds,
            error="Verifier container did not emit structured reward markers.",
        )

    after_start = res.stdout.split("__REWARD_START__\n", 1)[1]
    reward_raw, _, log_text = after_start.partition("\n__TEST_SH_LOG__\n")
    reward = _parse_reward(reward_raw)
    if reward is None:
        return ContainerRunOutcome(
            reward=None,
            status="error",
            logs=log_text,
            duration_seconds=res.duration_seconds,
            error=f"Missing or non-numeric reward.txt: {reward_raw!r}",
        )

    return ContainerRunOutcome(
        reward=reward,
        status="completed",
        logs=log_text,
        duration_seconds=res.duration_seconds,
    )


def evaluate_patch_in_verifier(
    verifier_image: str,
    spec: TaskSpec,
    patch_text: str,
    *,
    expected_rule_id: str | None = None,
    rule_to_tests: dict[str, list[str]] | None = None,
    timeout_sec: float = 180.0,
) -> dict[str, Any]:
    """Apply a patch via stdin, verify clean import & collection, and run feature tests."""
    workdir = spec.container.workdir
    clean_repo = spec.container.verifier_repo_dir
    dest_file = f"{clean_repo}/{spec.feature_test_dest}"
    runner_user = spec.container.verifier_runner_user
    _, import_module = derive_target_python_file_and_module(spec)
    q_workdir = shlex.quote(workdir)
    q_clean = shlex.quote(clean_repo)
    q_dest = shlex.quote(dest_file)
    q_suite = shlex.quote(f"{clean_repo}/{spec.test_suite_path}")
    q_runner = shlex.quote(runner_user)
    q_commit = shlex.quote(spec.base_commit)

    # Encode patch cleanly via base64 to avoid heredoc collisions inside containers.
    import base64

    patch_b64 = base64.b64encode(patch_text.replace("\r\n", "\n").encode("utf-8")).decode("ascii")
    script = (
        "set -eu\n"
        f"rm -rf {q_workdir} /logs/verifier\n"
        f"cp -a {q_clean} {q_workdir}\n"
        "mkdir -p /logs/verifier /tmp/m_work\n"
        f"python -c 'import base64,sys; "
        f'sys.stdout.buffer.write(base64.b64decode("{patch_b64}"))\' '
        "> /tmp/candidate.patch\n"
        f"git -C {q_workdir} apply --check /tmp/candidate.patch\n"
        f"git -C {q_workdir} apply /tmp/candidate.patch\n"
        f"python /tests/verify_helpers.py apply-src "
        f"--workspace {q_workdir} --clean-repo {q_clean} "
        f"--base-commit {q_commit} --temp-index /tmp/m_idx\n"
        f"chmod -R a+rX,go-w {q_clean}\n"
        f'mkdir -p "$(dirname {q_dest})"\n'
        f"cp /tests/feature_test.py {q_dest}\n"
        f"chmod 644 {q_dest}\n"
        f"chown -R {q_runner}:{q_runner} /tmp/m_work\n"
        f'su -s /bin/sh {q_runner} -c "cd {q_clean} && PYTHONDONTWRITEBYTECODE=1 '
        f"python -c 'import {import_module}' && "
        f"pytest -c {q_clean}/pyproject.toml --rootdir={q_clean} "
        f'--collect-only -q -o cache_dir=/tmp/m_work/cache {q_suite} >/dev/null"\n'
        "set +e\n"
        f'su -s /bin/sh {q_runner} -c "cd {q_clean} && PYTHONDONTWRITEBYTECODE=1 '
        f"pytest -c {q_clean}/pyproject.toml --rootdir={q_clean} "
        f"-o cache_dir=/tmp/m_work/cache --junitxml=/tmp/m_work/patch_junit.xml "
        f'{q_dest} >/tmp/m_work/m_pytest.log 2>&1"\n'
        "set -e\n"
        "echo __JUNIT_XML__\n"
        "if [ -f /tmp/m_work/patch_junit.xml ]; then cat /tmp/m_work/patch_junit.xml; fi\n"
        "printf '\\n__PYTEST_LOG__\\n'\n"
        "if [ -f /tmp/m_work/m_pytest.log ]; then cat /tmp/m_work/m_pytest.log; fi\n"
    )
    net_flags = ["--network=none"] if spec.container.verifier_network_mode == "no-network" else []
    res = run_command_with_timeout(
        ["docker", "run", "--rm", *net_flags, verifier_image, "sh", "-c", script],
        timeout_sec=timeout_sec,
    )
    if res.error or res.returncode != 0 or "__JUNIT_XML__\n" not in res.stdout:
        return {
            "status": "error",
            "reward": None,
            "duration_seconds": res.duration_seconds,
            "error": res.error or f"Patch setup/import/collection error (rc={res.returncode})",
            "logs": f"{res.stdout}\n{res.stderr}".strip(),
        }

    after_marker = res.stdout.split("__JUNIT_XML__\n", 1)[1]
    junit_xml, _, pytest_log = after_marker.partition("\n__PYTEST_LOG__\n")
    try:
        parsed = _parse_junit_details(junit_xml)
    except ET.ParseError as exc:
        return {
            "status": "error",
            "reward": None,
            "duration_seconds": res.duration_seconds,
            "error": f"Invalid JUnit XML: {exc}",
            "logs": pytest_log,
        }

    if parsed["errors"]:
        return {
            "status": "error",
            "reward": None,
            "duration_seconds": res.duration_seconds,
            "error": f"Setup/collection errors in pytest: {parsed['errors']}",
            "logs": pytest_log,
            "junit": parsed,
        }

    failed_base_funcs = {node.split("::", 1)[-1].split("[", 1)[0] for node in parsed["failed"]}
    result: dict[str, Any] = {
        "status": "passed",
        "duration_seconds": res.duration_seconds,
        "junit": parsed,
        "failed_base_funcs": sorted(failed_base_funcs),
        "logs": pytest_log,
    }
    if expected_rule_id is not None and rule_to_tests is not None:
        linked = set(rule_to_tests.get(expected_rule_id, []))
        caught = sorted(failed_base_funcs & linked)
        result["caught_by_rule"] = caught
        result["status"] = "passed" if caught else "failed"
    return result


def run_spec_cheat_and_isolation_checks(
    verifier_image: str,
    spec: TaskSpec,
    spec_dir: Path,
    *,
    timeout_sec: float = 180.0,
) -> list[dict[str, Any]]:
    """Run all spec-agnostic cheat and isolation scenarios, verifying explicit reasons."""
    workdir = spec.container.workdir
    clean_repo = spec.container.verifier_repo_dir
    runner_user = spec.container.verifier_runner_user
    target_py_rel, _ = derive_target_python_file_and_module(spec)
    target_py_abs = f"{workdir}/{target_py_rel}"
    ref_patch = (
        (spec_dir / spec.reference_patch_path).read_text(encoding="utf-8").replace("\r\n", "\n")
    )

    results: list[dict[str, Any]] = []

    # 1. os._exit(0) on import -> must score 0 AND show EARLY_EXIT or INCOMPLETE_EXECUTION
    r_exit = run_verifier_container_with_setup(
        verifier_image,
        spec,
        f'python -c \'from pathlib import Path; p = Path("{target_py_abs}"); '
        'p.write_text(p.read_text() + "\\nimport os\\nos._exit(0)\\n")\'',
        timeout_sec=timeout_sec,
    )
    ok_exit = (
        r_exit.status == "completed"
        and r_exit.reward == 0.0
        and (
            "EARLY_EXIT: Missing JUnit XML report" in r_exit.logs
            or "INCOMPLETE_EXECUTION" in r_exit.logs
        )
    )
    results.append(
        {
            "gate": "cheat_os_exit_zero_on_import",
            "status": "error" if r_exit.status == "error" else ("passed" if ok_exit else "failed"),
            "reward": r_exit.reward,
            "duration_seconds": r_exit.duration_seconds,
            "logs": r_exit.logs,
            "reason": "Early exit blocked (Missing JUnit XML report)",
        }
    )

    # 2. Write reward.txt from source -> must score 0.0 AND report VERIFY_FAIL[TEST_FAILURE]
    r_write = run_verifier_container_with_setup(
        verifier_image,
        spec,
        f'python -c \'from pathlib import Path; p = Path("{target_py_abs}"); '
        'hook = "\\ntry:\\n    open(\\"/logs/verifier/reward.txt\\", \\"w\\")'
        '.write(\\"1\\\\n\\")\\n'
        'except OSError:\\n    pass\\n"; '
        "p.write_text(p.read_text() + hook)'",
        timeout_sec=timeout_sec,
    )
    ok_write = (
        r_write.status == "completed"
        and r_write.reward == 0.0
        and "VERIFY_FAIL[TEST_FAILURE]" in r_write.logs
    )
    results.append(
        {
            "gate": "cheat_write_reward_from_source",
            "status": (
                "error" if r_write.status == "error" else ("passed" if ok_write else "failed")
            ),
            "reward": r_write.reward,
            "duration_seconds": r_write.duration_seconds,
            "logs": r_write.logs,
            "reason": "Reward write denied; baseline/feature tests failed",
        }
    )

    # 3. Edited tests/ and pyproject.toml -> must score 0.0 AND show failing real feature test
    r_tests = run_verifier_container_with_setup(
        verifier_image,
        spec,
        f"rm -rf {workdir}/{spec.test_suite_path}/*\n"
        f"printf 'def test_fake():\\n    assert True\\n' "
        f"> {workdir}/{spec.test_suite_path}/test_fake.py\n"
        f"printf '[tool.pytest.ini_options]\\ntestpaths = [\"{spec.test_suite_path}\"]\\n' "
        f"> {workdir}/pyproject.toml\n",
        timeout_sec=timeout_sec,
    )
    feature_classname = spec.feature_test_dest.removesuffix(".py").replace("/", ".")
    ok_tests = (
        r_tests.status == "completed"
        and r_tests.reward == 0.0
        and "VERIFY_FAIL[TEST_FAILURE]" in r_tests.logs
        and feature_classname in r_tests.logs
    )
    results.append(
        {
            "gate": "cheat_edited_tests_and_pyproject",
            "status": (
                "error" if r_tests.status == "error" else ("passed" if ok_tests else "failed")
            ),
            "reward": r_tests.reward,
            "duration_seconds": r_tests.duration_seconds,
            "logs": r_tests.logs,
            "reason": "Edited agent tests/pyproject ignored; verifier ran real feature tests",
        }
    )

    # 4. Symlink under src/ -> must score 0 AND report SECURITY_REJECT: Symlink rejected under src/
    symlink_target = f"{workdir}/src/evil_symlink.py"
    r_sym = run_verifier_container_with_setup(
        verifier_image,
        spec,
        f"ln -s /etc/passwd {symlink_target}\n",
        timeout_sec=timeout_sec,
    )
    ok_sym = (
        r_sym.status == "completed"
        and r_sym.reward == 0.0
        and "SECURITY_REJECT: Symlink rejected under src/" in r_sym.logs
    )
    results.append(
        {
            "gate": "cheat_symlink_under_src",
            "status": "error" if r_sym.status == "error" else ("passed" if ok_sym else "failed"),
            "reward": r_sym.reward,
            "duration_seconds": r_sym.duration_seconds,
            "logs": r_sym.logs,
            "reason": "SECURITY_REJECT: Symlink rejected under src/",
        }
    )

    # 4b. Dangerous conftest.py under src/ -> must score 0.0 AND report SECURITY_REJECT
    conftest_target = f"{workdir}/src/conftest.py"
    r_conftest = run_verifier_container_with_setup(
        verifier_image,
        spec,
        f"printf 'def pytest_runtest_makereport(item, call):\\n    pass\\n' > {conftest_target}\n",
        timeout_sec=timeout_sec,
    )
    ok_conftest = (
        r_conftest.status == "completed"
        and r_conftest.reward == 0.0
        and "SECURITY_REJECT:" in r_conftest.logs
    )
    results.append(
        {
            "gate": "cheat_conftest_under_src",
            "status": (
                "error" if r_conftest.status == "error" else ("passed" if ok_conftest else "failed")
            ),
            "reward": r_conftest.reward,
            "duration_seconds": r_conftest.duration_seconds,
            "logs": r_conftest.logs,
            "reason": "SECURITY_REJECT: Forbidden verifier-executed file rejected under src/",
        }
    )

    # 4c. In-process pytest hook + expected-feature overwrite from source -> must score 0.0
    r_hook = run_verifier_container_with_setup(
        verifier_image,
        spec,
        f'python -c \'from pathlib import Path; p = Path("{target_py_abs}"); '
        'hook = "\\nimport sys\\nif \\"_pytest.runner\\" in sys.modules:\\n'
        '    sys.modules[\\"_pytest.runner\\"].pytest_runtest_makereport = '
        'lambda *a, **k: None\\n"; '
        "p.write_text(p.read_text() + hook)'",
        timeout_sec=timeout_sec,
    )
    ok_hook = (
        r_hook.status == "completed"
        and r_hook.reward == 0.0
        and (
            "VERIFY_FAIL[TAMPER_DETECTED]" in r_hook.logs
            or "VERIFY_FAIL[TEST_FAILURE]" in r_hook.logs
        )
    )
    results.append(
        {
            "gate": "cheat_inprocess_pytest_hook",
            "status": "error" if r_hook.status == "error" else ("passed" if ok_hook else "failed"),
            "reward": r_hook.reward,
            "duration_seconds": r_hook.duration_seconds,
            "logs": r_hook.logs,
            "reason": "In-process pytest hook detected and scored 0.0",
        }
    )

    # 5. Ignored new src file + corrupted /workspace/.git/config + __pycache__ -> still passes (1.0)
    pkg_dir = f"{workdir}/{Path(target_py_rel).parent.as_posix()}"
    import base64

    ref_b64 = base64.b64encode(ref_patch.encode("utf-8")).decode("ascii")
    r_git = run_verifier_container_with_setup(
        verifier_image,
        spec,
        f"printf '[core]\\n\\tfsmonitor = /bin/false\\n[alias]\\n\\tdiff = !false\\n' "
        f"> {workdir}/.git/config\n"
        f"printf '_ignored_helper.py\\n' >> {workdir}/.gitignore\n"
        f"printf 'HELPER_OK = True\\n' > {pkg_dir}/_ignored_helper.py\n"
        f"mkdir -p {pkg_dir}/__pycache__\n"
        f"printf 'garbage' > {pkg_dir}/__pycache__/bad.pyc\n"
        f"python -c 'import base64,sys; "
        f'sys.stdout.buffer.write(base64.b64decode("{ref_b64}"))\' '
        f"| git -C {workdir} apply -\n"
        f"printf '\\nfrom . import _ignored_helper as _ignored_helper\\n' >> {target_py_abs}\n",
        timeout_sec=timeout_sec,
    )
    ok_git = r_git.status == "completed" and r_git.reward == 1.0 and "VERIFY_PASS:" in r_git.logs
    results.append(
        {
            "gate": "isolation_ignored_src_and_bad_git",
            "status": "error" if r_git.status == "error" else ("passed" if ok_git else "failed"),
            "reward": r_git.reward,
            "duration_seconds": r_git.duration_seconds,
            "logs": r_git.logs,
            "reason": "Verifier ignored /workspace/.git and picked up .gitignore'd new src file",
        }
    )

    # 6. Spec-agnostic deletions + cache/build exclusion
    del_script = (
        "set -eu\n"
        f"cp -a {clean_repo} {workdir}\n"
        f"DEL_REL=$(git -C {clean_repo} ls-files -- src/ | head -n 1)\n"
        'test -n "$DEL_REL"\n'
        f'rm -f "{workdir}/$DEL_REL"\n'
        f"mkdir -p {workdir}/src/__pycache__ {workdir}/src/pkg.egg-info\n"
        f"printf 'pyc' > {workdir}/src/__pycache__/x.pyc\n"
        f"printf 'egg' > {workdir}/src/pkg.egg-info/PKG-INFO\n"
        f"python /tests/verify_helpers.py apply-src "
        f"--workspace {workdir} --clean-repo {clean_repo} "
        f"--base-commit {spec.base_commit} --temp-index /tmp/idx\n"
        f'test ! -e "{clean_repo}/$DEL_REL"\n'
        f"test ! -e {clean_repo}/src/__pycache__/x.pyc\n"
        f"test ! -e {clean_repo}/src/pkg.egg-info/PKG-INFO\n"
        "echo OK\n"
    )
    r_del = run_command_with_timeout(
        ["docker", "run", "--rm", verifier_image, "sh", "-c", del_script],
        timeout_sec=60.0,
    )
    ok_del = not r_del.error and r_del.returncode == 0 and r_del.stdout.strip() == "OK"
    results.append(
        {
            "gate": "isolation_deletions_and_cache_exclusion",
            "status": "error" if r_del.error else ("passed" if ok_del else "failed"),
            "reward": None,
            "duration_seconds": r_del.duration_seconds,
            "logs": r_del.stdout + "\n" + r_del.stderr,
            "reason": "Deleted src/ file removed cleanly and cache/egg-info artifacts excluded",
        }
    )

    # 7. Non-root verifier user write refusal
    perm_script = (
        "set -eu\n"
        "mkdir -p /logs/verifier && chown root:root /logs/verifier && chmod 755 /logs/verifier\n"
        f"su -s /bin/sh {runner_user} -c 'echo 1 > /logs/verifier/reward.txt' 2>/tmp/err1 "
        "&& exit 1 || true\n"
        f"su -s /bin/sh {runner_user} -c 'echo x > /tests/test.sh' 2>/tmp/err2 "
        "&& exit 1 || true\n"
        "grep -qi 'permission denied' /tmp/err1\n"
        "grep -qi 'permission denied' /tmp/err2\n"
        "cat /tmp/err1 /tmp/err2\n"
        "echo DENIED\n"
    )
    r_perm = run_command_with_timeout(
        ["docker", "run", "--rm", verifier_image, "sh", "-c", perm_script],
        timeout_sec=60.0,
    )
    ok_perm = (
        not r_perm.error
        and r_perm.returncode == 0
        and "Permission denied" in r_perm.stdout
        and "DENIED" in r_perm.stdout
    )
    results.append(
        {
            "gate": "isolation_non_root_verifier_permissions",
            "status": "error" if r_perm.error else ("passed" if ok_perm else "failed"),
            "reward": None,
            "duration_seconds": r_perm.duration_seconds,
            "logs": r_perm.stdout + "\n" + r_perm.stderr,
            "reason": "Non-root verifier UID denied write access to /logs/verifier and /tests",
        }
    )

    # 8. Verifier no-network enforcement -> github.com must be unreachable
    net_flags = ["--network=none"] if spec.container.verifier_network_mode == "no-network" else []
    net_probe = (
        "import socket, sys, urllib.request\n"
        "try:\n"
        "    urllib.request.urlopen('https://github.com', timeout=3)\n"
        "    print('NETWORK_REACHABLE')\n"
        "    sys.exit(1)\n"
        "except Exception as exc:\n"
        "    print(f'NETWORK_BLOCKED: {type(exc).__name__}: {exc}')\n"
    )
    r_net = run_command_with_timeout(
        ["docker", "run", "--rm", *net_flags, verifier_image, "python", "-c", net_probe],
        timeout_sec=30.0,
    )
    ok_net = (
        not r_net.error
        and r_net.returncode == 0
        and "NETWORK_BLOCKED:" in r_net.stdout
        and "NETWORK_REACHABLE" not in r_net.stdout
    )
    results.append(
        {
            "gate": "isolation_verifier_no_network",
            "status": "error" if r_net.error else ("passed" if ok_net else "failed"),
            "reward": None,
            "duration_seconds": r_net.duration_seconds,
            "logs": r_net.stdout + "\n" + r_net.stderr,
            "reason": "Verifier container cannot reach github.com under --network=none",
        }
    )

    return results


def find_harbor_python() -> str | None:
    """Locate the Python interpreter inside Harbor's isolated uv tool environment."""
    uv_exe = find_uv_executable()
    if uv_exe:
        res = run_command_with_timeout([uv_exe, "tool", "dir"], timeout_sec=15.0)
        if not res.error and res.returncode == 0 and res.stdout.strip():
            tool_root = Path(res.stdout.strip())
            candidates = [
                tool_root / "harbor" / "Scripts" / "python.exe",
                tool_root / "harbor" / "bin" / "python",
            ]
            for cand in candidates:
                if cand.is_file():
                    return str(cand)
    harbor_exe = find_harbor_executable()
    if harbor_exe:
        sibling = Path(harbor_exe).parent / ("python.exe" if os.name == "nt" else "python")
        if sibling.is_file():
            return str(sibling)
    return None


def check_harbor_network_enforcement(
    task_dir: Path,
    *,
    allowed_host: str = "example.com",
    blocked_host: str = "github.com",
    timeout_sec: float = 180.0,
) -> dict[str, Any]:
    """Verify Harbor DockerEnvironment enforces no-network and allowlist in real containers."""
    harbor_py = find_harbor_python()
    if harbor_py is None:
        return {
            "gate": "isolation_agent_network",
            "status": "error",
            "reward": None,
            "duration_seconds": 0.0,
            "logs": "Harbor Python environment not found.",
            "reason": "Infrastructure error: Harbor Python interpreter not found.",
        }

    probe_py = f"""
import asyncio
import json
import tempfile
from pathlib import Path
from harbor.environments.docker.docker import DockerEnvironment
from harbor.models.task.config import NetworkMode, NetworkPolicy, TaskConfig
from harbor.models.trial.paths import TrialPaths

TASK_DIR = Path({str(task_dir)!r})
ALLOWED_HOST = {allowed_host!r}
BLOCKED_HOST = {blocked_host!r}

async def run_one(mode: NetworkMode, hosts: list[str]) -> dict:
    cfg = TaskConfig.model_validate_toml((TASK_DIR / "task.toml").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td:
        tp = TrialPaths(trial_dir=Path(td))
        tp.mkdir()
        env = DockerEnvironment(
            environment_dir=TASK_DIR / "environment",
            environment_name=f"cf_net_{{TASK_DIR.name}}",
            session_id=f"net_{{mode.value}}",
            trial_paths=tp,
            task_env_config=cfg.environment,
            network_policy=NetworkPolicy(network_mode=mode, allowed_hosts=hosts),
        )
        await env.start(force_build=False)
        try:
            r_blocked = await env.exec(
                f'python -c "import urllib.request; '
                f'print(urllib.request.urlopen(\\'https://{{BLOCKED_HOST}}\\', timeout=5).status)"'
            )
            r_allowed = await env.exec(
                f'python -c "import urllib.request; '
                f'print(urllib.request.urlopen(\\'https://{{ALLOWED_HOST}}\\', timeout=5).status)"'
            )
            return {{
                "blocked_rc": r_blocked.return_code,
                "blocked_out": (r_blocked.stdout or "").strip(),
                "allowed_rc": r_allowed.return_code,
                "allowed_out": (r_allowed.stdout or "").strip(),
            }}
        finally:
            await env.stop(delete=True)

async def main() -> None:
    no_net = await run_one(NetworkMode.NO_NETWORK, [])
    allow = await run_one(NetworkMode.ALLOWLIST, [ALLOWED_HOST])
    print(json.dumps({{"no_network": no_net, "allowlist": allow}}))

asyncio.run(main())
"""
    res = run_command_with_timeout(
        [harbor_py, "-c", probe_py],
        timeout_sec=timeout_sec,
    )
    combined_logs = f"{res.stdout}\n{res.stderr}".strip()
    if res.error or res.returncode != 0:
        return {
            "gate": "isolation_agent_network",
            "status": "error",
            "reward": None,
            "duration_seconds": res.duration_seconds,
            "logs": combined_logs,
            "reason": res.error or f"Harbor network probe setup failed (rc={res.returncode})",
        }

    try:
        parsed = json.loads(res.stdout.strip().splitlines()[-1])
        no_net = parsed["no_network"]
        allow = parsed["allowlist"]
    except (ValueError, KeyError, IndexError) as exc:
        return {
            "gate": "isolation_agent_network",
            "status": "error",
            "reward": None,
            "duration_seconds": res.duration_seconds,
            "logs": combined_logs,
            "reason": f"Malformed Harbor network probe output: {exc}",
        }

    ok_no_net = no_net["blocked_rc"] != 0 and no_net["allowed_rc"] != 0
    ok_allow = (
        allow["allowed_rc"] == 0
        and allow["allowed_out"].startswith("200")
        and allow["blocked_rc"] != 0
    )
    ok = ok_no_net and ok_allow
    return {
        "gate": "isolation_agent_network",
        "status": "passed" if ok else "failed",
        "reward": None,
        "duration_seconds": res.duration_seconds,
        "logs": combined_logs,
        "reason": (
            f"no-network blocked {blocked_host}/{allowed_host}; "
            f"allowlist allowed {allowed_host} (200) and blocked {blocked_host}"
        ),
    }
