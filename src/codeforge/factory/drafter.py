"""Safe AI task drafting (`codeforge draft <id> --area <area>`) for pallets/click 8.5.1."""

from __future__ import annotations

import ast
import asyncio
import difflib
import json
import re
import shlex
import shutil
import subprocess
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from codeforge.factory.spec_validator import (
    analyze_feature_tests,
    format_toml_scalar,
    render_instruction_md,
    validate_task_spec,
)
from codeforge.patching import PatchError, validate_patch
from codeforge.sandbox.redaction import redact_text, redact_value
from codeforge.schemas import (
    DraftAttemptRecord,
    DraftMutantSpec,
    DraftRepairPayload,
    DraftReport,
    DraftSpecPayload,
    Rule,
    SourceEditBlock,
    TaskContainerConfig,
)
from codeforge.schemas.models import DockerImageStr, ShellSafeRelFileStr
from codeforge.services.ai_provider import AIProvider, AIProviderError, AIRequestOptions, TokenUsage

CLICK_BASE_REPO = "pallets/click"
CLICK_BASE_REPO_URL = "https://github.com/pallets/click.git"
CLICK_BASE_VERSION = "8.5.1"
CLICK_BASE_COMMIT = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"
CLICK_BASE_IMAGE = (
    "python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7"
)
CLICK_PYTEST_VERSION = "9.2.0"
CLICK_FLIT_CORE_VERSION = "3.12.0"
CLICK_LICENSE = "BSD-3-Clause"
DEFAULT_CLICK_VERIFIER_IMAGE = "codeforge-click-draft-verifier:8.5.1"

_SHELL_SAFE_REL_FILE_ADAPTER = TypeAdapter(ShellSafeRelFileStr)
_DOCKER_IMAGE_ADAPTER = TypeAdapter(DockerImageStr)

DEFAULT_MAX_REPAIRS = 3
DEFAULT_MAX_OUTPUT_TOKENS = 8192
DEFAULT_MAX_TOTAL_TOKENS = 60_000
DEFAULT_DOCKER_TIMEOUT_SEC = 180.0
DEFAULT_MAX_SOURCE_CHARS = 55_000

_DRAFT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")
_AREA_RE = re.compile(r"^[A-Za-z0-9 _-]{1,80}$")
_RESERVED_DRAFT_IDS = frozenset({"all", "batch", "draft", "null", "none"})
_AREA_STOPWORDS = frozenset(
    {"and", "are", "for", "from", "into", "not", "that", "the", "this", "with"}
)


def _write_lf_utf8(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(normalized)
    return path


def validate_draft_id(draft_id: str) -> str:
    """Validate draft task ID as a safe directory/feature identifier."""
    if not _DRAFT_ID_RE.fullmatch(draft_id) or draft_id in _RESERVED_DRAFT_IDS:
        raise ValueError(
            f"Unsafe or invalid draft ID {draft_id!r}; expected lowercase [a-z0-9_-] "
            "length 2..41 starting with alphanumeric."
        )
    return draft_id


def validate_draft_area(area: str) -> str:
    """Validate --area strictly (1..80 chars of letters, digits, spaces, '-', '_')."""
    stripped = area.strip()
    if not stripped or len(area) > 80 or not _AREA_RE.fullmatch(area):
        raise ValueError(
            f"Invalid --area {area!r}; must be 1..80 characters matching [A-Za-z0-9 _-]."
        )
    return stripped


def _escape_toml_string(value: str) -> str:
    """Escape arbitrary model text into a safe single-line TOML basic string."""
    return format_toml_scalar(value)


def _sanitize_markdown_text(value: str) -> str:
    """Strip NUL and unsafe control characters from model text placed in markdown."""
    cleaned = value.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return "".join(ch for ch in cleaned if ch in ("\n", "\t") or ord(ch) >= 0x20)


def _validate_docker_image_ref(image: str) -> str:
    try:
        return _DOCKER_IMAGE_ADAPTER.validate_python(image)
    except ValidationError as exc:
        raise ValueError(f"Unsafe or invalid Docker verifier image: {image!r}") from exc


def _validate_feature_test_rel_path(feature_test_rel: str) -> str:
    try:
        validated = _SHELL_SAFE_REL_FILE_ADAPTER.validate_python(feature_test_rel)
    except ValidationError as exc:
        raise ValueError(f"Unsafe or invalid feature_test_rel {feature_test_rel!r}: {exc}") from exc
    if not validated.endswith(".py"):
        raise ValueError(f"feature_test_rel must be a .py path: {feature_test_rel!r}")
    return validated


def _is_missing_docker_image_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return "no such image" in lowered or "unable to find image" in lowered


def _build_default_click_verifier_image(
    tmp_dir: Path,
    *,
    verifier_image: str = DEFAULT_CLICK_VERIFIER_IMAGE,
    timeout_sec: float = 300.0,
) -> None:
    """Build the generic Click 8.5.1 draft-verifier image on demand."""
    build_dir = tmp_dir / "_click_verifier_image"
    build_dir.mkdir(parents=True, exist_ok=True)
    dockerfile = (
        f"FROM {CLICK_BASE_IMAGE}\n"
        "RUN apt-get update \\\n"
        "    && apt-get install -y --no-install-recommends git ca-certificates less \\\n"
        "    && rm -rf /var/lib/apt/lists/* \\\n"
        "    && useradd -m -u 1001 -s /bin/sh verifier\n"
        "RUN PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \\\n"
        f"    flit-core=={CLICK_FLIT_CORE_VERSION} pytest=={CLICK_PYTEST_VERSION}\n"
        f"RUN git clone --depth 1 --branch {shlex.quote(CLICK_BASE_VERSION)} "
        f"{shlex.quote(CLICK_BASE_REPO_URL)} /opt/click-clean \\\n"
        f"    && git -C /opt/click-clean rev-parse HEAD | grep -qx {CLICK_BASE_COMMIT} \\\n"
        "    && PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \\\n"
        "        --no-deps --no-build-isolation -e /opt/click-clean \\\n"
        "    && chown -R root:root /opt/click-clean && chmod -R a+rX,go-w /opt/click-clean\n"
    )
    _write_lf_utf8(build_dir / "Dockerfile", dockerfile)
    try:
        build_proc = subprocess.run(
            ["docker", "build", "-t", verifier_image, str(build_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)
    if build_proc.returncode != 0:
        raise RuntimeError(
            f"Failed to build generic draft verifier image {verifier_image}:\n"
            f"{build_proc.stdout}\n{build_proc.stderr}"
        )


def _run_draft_docker(
    cmd: list[str],
    *,
    verifier_image: str,
    build_dir: Path,
    timeout_sec: float,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )
    if (
        proc.returncode != 0
        and verifier_image == DEFAULT_CLICK_VERIFIER_IMAGE
        and _is_missing_docker_image_error(proc.stderr or "")
    ):
        _build_default_click_verifier_image(
            build_dir,
            verifier_image=verifier_image,
            timeout_sec=max(timeout_sec, 300.0),
        )
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    return proc


def load_base_click_sources(
    root_path: Path,
    click_source_dir: Path | None = None,
    *,
    verifier_image: str = DEFAULT_CLICK_VERIFIER_IMAGE,
    timeout_sec: float = 60.0,
) -> dict[str, str]:
    """Load existing `src/click/*.py` files as plain text without executing any Click code."""
    verifier_image = _validate_docker_image_ref(verifier_image)
    sources: dict[str, str] = {}
    candidate_dir = click_source_dir or (root_path / "data" / "click_base")
    pkg_dir = candidate_dir / "src" / "click"
    if pkg_dir.is_dir():
        for file_path in sorted(pkg_dir.rglob("*.py")):
            if file_path.is_symlink() or not file_path.is_file():
                continue
            rel = file_path.relative_to(candidate_dir).as_posix()
            sources[rel] = file_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if sources:
            return sources

    probe_py = (
        "import json, pathlib, subprocess\n"
        "repo = pathlib.Path('/opt/click-clean')\n"
        "head = subprocess.check_output(\n"
        "    ['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True\n"
        ").strip()\n"
        f"assert head == {CLICK_BASE_COMMIT!r}, f'Unexpected commit {{head}}'\n"
        "files = {}\n"
        "for p in sorted((repo / 'src' / 'click').rglob('*.py')):\n"
        "    if not p.is_symlink() and p.is_file():\n"
        "        files[p.relative_to(repo).as_posix()] = p.read_text(encoding='utf-8')\n"
        "print(json.dumps(files))\n"
    )
    proc = _run_draft_docker(
        ["docker", "run", "--rm", "--network=none", verifier_image, "python", "-c", probe_py],
        verifier_image=verifier_image,
        build_dir=root_path / "data" / "draft_tmp",
        timeout_sec=timeout_sec,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "Unable to load clean Click 8.5.1 source files from cache or verifier container: "
            f"{proc.stderr.strip()}"
        )
    loaded: dict[str, str] = json.loads(proc.stdout)
    cache_root = root_path / "data" / "click_base"
    for rel, content in loaded.items():
        target = (cache_root / rel).resolve()
        if target.is_relative_to(cache_root.resolve()):
            _write_lf_utf8(target, content)
    return {k: v.replace("\r\n", "\n") for k, v in sorted(loaded.items())}


@dataclass(frozen=True)
class _SectionCandidate:
    score: int
    tie_len: int
    path: str
    label: str
    start_line: int
    end_line: int
    spans: tuple[tuple[int, int], ...]


def _extract_area_keywords(area: str) -> list[str]:
    raw_tokens = [tok for tok in re.findall(r"[a-z0-9]+", area.lower()) if len(tok) >= 2]
    filtered = [tok for tok in raw_tokens if tok not in _AREA_STOPWORDS]
    base_tokens = filtered or raw_tokens
    keywords: list[str] = []
    for tok in base_tokens:
        if tok not in keywords:
            keywords.append(tok)
        if tok.endswith("s") and len(tok) >= 5 and tok[:-1] not in keywords:
            keywords.append(tok[:-1])
    return keywords


def _score_keyword_hits(
    *,
    keywords: list[str],
    name: str,
    docstring: str,
    body_text: str,
    path_lower: str,
    module_header_lower: str,
) -> int:
    if not keywords:
        return 0
    name_lower = name.lower()
    name_parts = set(re.findall(r"[a-z0-9]+", name_lower))
    doc_lower = docstring.lower()
    body_lower = body_text.lower()
    score = 0
    for kw in keywords:
        if kw in name_parts:
            score += 120
        elif kw in name_lower:
            score += 80
        if kw in doc_lower:
            score += 35 + min(doc_lower.count(kw), 10)
        if kw in path_lower:
            score += 30
        if kw in module_header_lower:
            score += 15
        hits = body_lower.count(kw)
        if hits:
            score += min(hits, 10)
    return score


def _node_span(node: ast.AST, total_lines: int) -> tuple[int, int]:
    decs = getattr(node, "decorator_list", ())
    lineno = int(getattr(node, "lineno", 1))
    start = min([lineno, *(int(getattr(d, "lineno", lineno)) for d in decs)])
    end = min(total_lines, int(getattr(node, "end_lineno", lineno) or lineno))
    return max(1, start), max(start, end)


def _class_header_span(cls_node: ast.ClassDef, cls_start: int, total_lines: int) -> tuple[int, int]:
    header_end = cls_node.lineno
    for stmt in cls_node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            break
        header_end = max(header_end, int(getattr(stmt, "end_lineno", stmt.lineno) or stmt.lineno))
    return cls_start, min(total_lines, max(cls_start, header_end))


def _merge_line_spans(
    spans: list[tuple[int, int]], *, bridge_gap: int = 3
) -> list[tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + bridge_gap + 1:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _render_file_spans(lines: list[str], spans: list[tuple[int, int]]) -> str:
    merged = _merge_line_spans(spans)
    if not merged:
        return ""
    if merged == [(1, len(lines))]:
        return "".join(lines)
    chunks: list[str] = []
    for idx, (start, end) in enumerate(merged):
        if idx > 0:
            prev_end = merged[idx - 1][1]
            chunks.append(f"\n# ... [lines {prev_end + 1}-{start - 1} omitted] ...\n\n")
        chunks.append("".join(lines[start - 1 : end]))
    return "".join(chunks)


def _collect_file_candidates(
    path: str,
    content: str,
    keywords: list[str],
    *,
    max_chars: int,
) -> tuple[list[str], tuple[int, int] | None, list[_SectionCandidate]]:
    lines = content.splitlines(keepends=True)
    total_lines = len(lines)
    if total_lines == 0:
        return [], None, []

    path_lower = path.lower()
    if len(content) <= max_chars and len(content) <= 4_000:
        # Compact file that easily fits whole: offer whole-file span first.
        whole_score = _score_keyword_hits(
            keywords=keywords,
            name="",
            docstring="",
            body_text=content,
            path_lower=path_lower,
            module_header_lower=content[:400].lower(),
        )
        # Continue AST inspection too so section labels are still recorded.
        compact_whole_score = whole_score
    else:
        compact_whole_score = -1

    try:
        tree = ast.parse(content)
    except SyntaxError:
        preamble_end = min(total_lines, 80)
        score = _score_keyword_hits(
            keywords=keywords,
            name=Path(path).stem,
            docstring="",
            body_text=content,
            path_lower=path_lower,
            module_header_lower=content[:1000].lower(),
        )
        return (
            lines,
            (1, preamble_end),
            [
                _SectionCandidate(
                    score=score,
                    tie_len=-len(content),
                    path=path,
                    label=f"module {Path(path).stem}",
                    start_line=1,
                    end_line=total_lines,
                    spans=((1, total_lines),),
                )
            ],
        )

    first_def_line = total_lines + 1
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first_def_line = min(first_def_line, _node_span(node, total_lines)[0])
            break
    preamble_end = min(max(0, first_def_line - 1), 80)
    preamble_span = (1, preamble_end) if preamble_end >= 1 else None
    preamble_text = "".join(lines[:preamble_end]).lower() if preamble_span else ""

    candidates: list[_SectionCandidate] = []
    if compact_whole_score > 0:
        candidates.append(
            _SectionCandidate(
                score=compact_whole_score,
                tie_len=-len(content),
                path=path,
                label="module",
                start_line=1,
                end_line=total_lines,
                spans=((1, total_lines),),
            )
        )

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start, end = _node_span(node, total_lines)
            ctx_start = max(1, start - 2)
            ctx_end = min(total_lines, end + 2)
            seg = "".join(lines[start - 1 : end])
            doc = ast.get_docstring(node) or ""
            score = _score_keyword_hits(
                keywords=keywords,
                name=node.name,
                docstring=doc,
                body_text=seg,
                path_lower=path_lower,
                module_header_lower=preamble_text,
            )
            candidates.append(
                _SectionCandidate(
                    score=score,
                    tie_len=-len(seg),
                    path=path,
                    label=f"def {node.name}",
                    start_line=ctx_start,
                    end_line=ctx_end,
                    spans=((ctx_start, ctx_end),),
                )
            )
        elif isinstance(node, ast.ClassDef):
            cls_start, cls_end = _node_span(node, total_lines)
            cls_seg = "".join(lines[cls_start - 1 : cls_end])
            cls_doc = ast.get_docstring(node) or ""
            cls_score = _score_keyword_hits(
                keywords=keywords,
                name=node.name,
                docstring=cls_doc,
                body_text=cls_seg,
                path_lower=path_lower,
                module_header_lower=preamble_text,
            )
            cls_name_hit = any(kw in node.name.lower() for kw in keywords)
            if len(cls_seg) <= 38_000 and (cls_name_hit or len(cls_seg) <= 14_000):
                candidates.append(
                    _SectionCandidate(
                        score=cls_score + (25 if cls_name_hit else 0),
                        tie_len=-len(cls_seg),
                        path=path,
                        label=f"class {node.name}",
                        start_line=cls_start,
                        end_line=cls_end,
                        spans=((cls_start, cls_end),),
                    )
                )

            header_span = _class_header_span(node, cls_start, total_lines)
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                m_start, m_end = _node_span(item, total_lines)
                m_seg = "".join(lines[m_start - 1 : m_end])
                m_doc = ast.get_docstring(item) or ""
                m_score = _score_keyword_hits(
                    keywords=keywords,
                    name=f"{node.name} {item.name}",
                    docstring=m_doc,
                    body_text=m_seg,
                    path_lower=path_lower,
                    module_header_lower=preamble_text,
                )
                if item.name == "__init__" and cls_name_hit:
                    m_score += 40
                candidates.append(
                    _SectionCandidate(
                        score=m_score,
                        tie_len=-len(m_seg),
                        path=path,
                        label=f"{node.name}.{item.name}",
                        start_line=m_start,
                        end_line=m_end,
                        spans=(header_span, (m_start, m_end)),
                    )
                )
    return lines, preamble_span, candidates


def select_relevant_click_sections(
    click_files: dict[str, str],
    area: str,
    *,
    max_chars: int = DEFAULT_MAX_SOURCE_CHARS,
) -> tuple[dict[str, str], list[str]]:
    """Select relevant AST class/function sections plus context within a bounded char budget."""
    keywords = _extract_area_keywords(area)
    file_lines: dict[str, list[str]] = {}
    file_preambles: dict[str, tuple[int, int] | None] = {}
    all_candidates: list[_SectionCandidate] = []

    for path in sorted(click_files):
        lines, preamble, cands = _collect_file_candidates(
            path,
            click_files[path],
            keywords,
            max_chars=max_chars,
        )
        file_lines[path] = lines
        file_preambles[path] = preamble
        all_candidates.extend(cands)

    all_candidates.sort(
        key=lambda c: (c.score, c.tie_len, c.path, -c.start_line),
        reverse=True,
    )

    selected_spans: dict[str, list[tuple[int, int]]] = {}
    selected_labels: dict[str, list[str]] = {}

    def _current_total_chars(trial_path: str, trial_spans: list[tuple[int, int]]) -> int:
        total = 0
        for p, spans in selected_spans.items():
            if p != trial_path:
                total += len(_render_file_spans(file_lines[p], spans))
        total += len(_render_file_spans(file_lines[trial_path], trial_spans))
        return total

    def _is_covered(path: str, start: int, end: int) -> bool:
        for s, e in _merge_line_spans(selected_spans.get(path, [])):
            if s <= start and end <= e:
                return True
        return False

    has_positive = any(c.score > 0 for c in all_candidates)
    for cand in all_candidates:
        if has_positive and cand.score <= 0 and selected_spans:
            break
        if _is_covered(cand.path, cand.start_line, cand.end_line):
            continue

        cur_spans = list(selected_spans.get(cand.path, []))
        preamble = file_preambles.get(cand.path)
        if not cur_spans and preamble is not None:
            cur_spans.append(preamble)
        cur_spans.extend(cand.spans)

        if _current_total_chars(cand.path, cur_spans) <= max_chars:
            selected_spans[cand.path] = cur_spans
            lbls = selected_labels.setdefault(cand.path, [])
            if cand.label != "module" and cand.label not in lbls:
                lbls.append(cand.label)
        elif not selected_spans:
            # First candidate still exceeds budget: include preamble + leading lines up to budget.
            raw = click_files[cand.path]
            selected_spans[cand.path] = [(1, len(file_lines[cand.path]))]
            if cand.label != "module":
                selected_labels.setdefault(cand.path, []).append(f"{cand.label} (truncated)")
            return {cand.path: raw[:max_chars]}, [f"{cand.path}:{cand.label} (truncated)"]

    if not selected_spans and click_files:
        first = sorted(click_files)[0]
        return {first: click_files[first][:max_chars]}, [f"{first}:prefix"]

    rendered_files: dict[str, str] = {}
    logged_sections: list[str] = []
    for path in sorted(selected_spans):
        rendered_files[path] = _render_file_spans(file_lines[path], selected_spans[path])
        labels = selected_labels.get(path, [])
        if labels:
            for lbl in labels:
                logged_sections.append(f"{path}:{lbl}")
        else:
            logged_sections.append(f"{path}:module")
    return rendered_files, logged_sections


def select_relevant_click_sources(
    click_files: dict[str, str],
    area: str,
    *,
    max_chars: int = DEFAULT_MAX_SOURCE_CHARS,
) -> dict[str, str]:
    """Select only the Click source sections relevant to `--area` within a character budget."""
    selected, _ = select_relevant_click_sections(click_files, area, max_chars=max_chars)
    return selected


def apply_search_replace_blocks(
    base_files: dict[str, str],
    edits: list[SourceEditBlock],
    *,
    allowed_files: tuple[str, ...] | None = None,
) -> tuple[dict[str, str], str]:
    """Apply exact single-occurrence search/replace blocks and compute a local unified diff."""
    if not edits:
        raise ValueError("At least one source edit block is required.")

    working = dict(base_files)
    touched: list[str] = []

    for block in edits:
        if block.path not in base_files:
            raise ValueError(f"Target file {block.path!r} does not exist under Click src/click/.")
        if allowed_files is not None and block.path not in allowed_files:
            raise ValueError(f"Edit path {block.path!r} is outside allowed files {allowed_files}.")

        base_text = base_files[block.path]
        if block.search.strip() == base_text.strip() or (
            len(base_text.splitlines()) > 10 and len(block.search) >= 0.9 * len(base_text)
        ):
            raise ValueError(
                f"Whole-file rewrite rejected for {block.path!r}; supply targeted search/replace."
            )

        current = working[block.path]
        matches = current.count(block.search)
        if matches != 1:
            raise ValueError(
                f"Search block for {block.path!r} matched {matches} times "
                "(must match exactly once)."
            )
        updated = current.replace(block.search, block.replace, 1)
        if updated == current:
            raise ValueError(f"Edit block for {block.path!r} produced no change.")
        working[block.path] = updated
        if block.path not in touched:
            touched.append(block.path)

    diff_chunks: list[str] = []
    for path in sorted(touched):
        orig_lines = base_files[path].splitlines(keepends=True)
        new_lines = working[path].splitlines(keepends=True)
        chunk = "".join(
            difflib.unified_diff(
                orig_lines,
                new_lines,
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                n=3,
            )
        )
        if chunk:
            if not chunk.endswith("\n"):
                chunk += "\n"
            diff_chunks.append(chunk)

    patch_text = "".join(diff_chunks)
    if not patch_text.strip():
        raise ValueError("Computed patch is empty.")
    validate_patch(patch_text, allowed_files=tuple(sorted(touched)), allow_empty=False)
    return working, patch_text


def _render_draft_spec_toml(
    *,
    draft_id: str,
    title: str,
    intro: str,
    rules: list[Rule],
    allowed_files: list[str],
    has_alternative: bool,
    alternative_author: str | None,
    mutants: list[DraftMutantSpec],
) -> str:
    default_container = TaskContainerConfig(
        base_image=CLICK_BASE_IMAGE,
        pytest_version=CLICK_PYTEST_VERSION,
        flit_core_version=CLICK_FLIT_CORE_VERSION,
        apt_packages=["less"],
        agent_apt_packages=["tmux"],
        verifier_repo_dir="/opt/click-clean",
        timeout_sec=600.0,
        agent_timeout_sec=1800.0,
        verifier_network_mode="no-network",
        agent_network_mode="no-network",
        agent_allowed_hosts=[],
    )
    keywords = ["python", "click", "cli", draft_id]
    feature_test_rel = f"tests/test_{draft_id}.py"

    agent_apt_items = ", ".join(
        _escape_toml_string(p) for p in default_container.agent_apt_packages
    )
    lines: list[str] = [
        "[task]",
        f"name = {_escape_toml_string(f'codeforge/{draft_id}')}",
        'version = "0.1.0"',
        f"description = {_escape_toml_string(_sanitize_markdown_text(title))}",
        'status = "draft"',
        f"keywords = [{', '.join(_escape_toml_string(k) for k in keywords)}]",
        "",
        "[metadata]",
        f"repo = {_escape_toml_string(CLICK_BASE_REPO)}",
        f"repo_url = {_escape_toml_string(CLICK_BASE_REPO_URL)}",
        f"license = {_escape_toml_string(CLICK_LICENSE)}",
        f"base_version = {_escape_toml_string(CLICK_BASE_VERSION)}",
        f"base_commit = {_escape_toml_string(CLICK_BASE_COMMIT)}",
        f"feature = {_escape_toml_string(draft_id)}",
        f"allowed_reference_files = [{', '.join(_escape_toml_string(f) for f in allowed_files)}]",
        'reference_patch_path = "solution.patch"',
    ]
    if has_alternative:
        lines.append('alternative_patch_path = "solutions/alternative.patch"')
        if alternative_author:
            lines.append(f"alternative_author = {_escape_toml_string(alternative_author)}")
    lines.extend(
        [
            f"feature_test_path = {_escape_toml_string(feature_test_rel)}",
            f"feature_test_dest = {_escape_toml_string(feature_test_rel)}",
            'test_suite_path = "tests"',
            "",
            "[container]",
            f"base_image = {_escape_toml_string(default_container.base_image)}",
            f"pytest_version = {_escape_toml_string(default_container.pytest_version)}",
            f"flit_core_version = {_escape_toml_string(default_container.flit_core_version)}",
            (
                "apt_packages = "
                f"[{', '.join(_escape_toml_string(p) for p in default_container.apt_packages)}]"
            ),
            f"agent_apt_packages = [{agent_apt_items}]",
            f"agent_user = {_escape_toml_string(default_container.agent_user)}",
            f"verifier_runner_user = {_escape_toml_string(default_container.verifier_runner_user)}",
            f"workdir = {_escape_toml_string(default_container.workdir)}",
            f"verifier_repo_dir = {_escape_toml_string(default_container.verifier_repo_dir)}",
            f"timeout_sec = {default_container.timeout_sec}",
            f"agent_timeout_sec = {default_container.agent_timeout_sec}",
            f"cpus = {default_container.cpus}",
            f"memory_mb = {default_container.memory_mb}",
            f"storage_mb = {default_container.storage_mb}",
            f"verifier_network_mode = "
            f"{_escape_toml_string(default_container.verifier_network_mode)}",
            f"agent_network_mode = {_escape_toml_string(default_container.agent_network_mode)}",
            "agent_allowed_hosts = []",
            "",
            "[instruction]",
            f"title = {_escape_toml_string(_sanitize_markdown_text(title))}",
            f"intro = {_escape_toml_string(_sanitize_markdown_text(intro))}",
            "",
        ]
    )

    for rule in sorted(rules, key=lambda r: r.order):
        lines.extend(
            [
                "[[rules]]",
                f"rule_id = {_escape_toml_string(rule.rule_id)}",
                f"order = {rule.order}",
                f"title = {_escape_toml_string(_sanitize_markdown_text(rule.title))}",
                "details = [",
            ]
        )
        for detail in rule.details:
            lines.append(f"  {_escape_toml_string(_sanitize_markdown_text(detail))},")
        lines.extend(["]", ""])

    for mutant in mutants:
        patch_rel = f"mutants/{mutant.mutant_id.lower()}.patch"
        lines.extend(
            [
                "[[mutants]]",
                f"mutant_id = {_escape_toml_string(mutant.mutant_id)}",
                f"rule_id = {_escape_toml_string(mutant.rule_id)}",
                f"description = {_escape_toml_string(_sanitize_markdown_text(mutant.description))}",
                f"patch_path = {_escape_toml_string(patch_rel)}",
                "",
            ]
        )

    rendered = "\n".join(lines).rstrip() + "\n"
    import tomllib

    tomllib.loads(rendered)
    return rendered


@dataclass(frozen=True)
class DockerDraftCheckResult:
    """Outcome of validating a candidate draft strictly inside `--network=none` Docker."""

    passed: bool
    nop_passed_tests: list[str]
    test_broken: bool
    reasons: list[str]
    logs: str


def _parse_junit_passed_and_failed(xml_text: str) -> tuple[list[str], list[str], list[str]]:
    root = ET.fromstring(xml_text)
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    for tc in root.iter("testcase"):
        name = tc.attrib.get("name", "")
        cls = tc.attrib.get("classname", "")
        label = f"{cls}::{name}" if cls else name
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed.append(label)
        elif tc.find("skipped") is not None:
            skipped.append(label)
        else:
            passed.append(label)
    return passed, failed, skipped


def verify_draft_in_docker(
    *,
    tmp_work_dir: Path,
    feature_test_rel: str,
    feature_test_code: str,
    ref_patch_text: str,
    alt_patch_text: str | None,
    mutant_patches: list[tuple[str, str, str]],
    rule_to_tests: dict[str, list[str]],
    expected_feature_count: int,
    verifier_image: str = DEFAULT_CLICK_VERIFIER_IMAGE,
    timeout_sec: float = DEFAULT_DOCKER_TIMEOUT_SEC,
) -> DockerDraftCheckResult:
    """Validate draft patches and feature tests inside `--network=none` Docker only."""
    validated_rel = _validate_feature_test_rel_path(feature_test_rel)
    verifier_image = _validate_docker_image_ref(verifier_image)
    tmp_work_dir.mkdir(parents=True, exist_ok=True)
    _write_lf_utf8(tmp_work_dir / "feature_test.py", feature_test_code)

    import base64

    def _b64(text: str) -> str:
        return base64.b64encode(text.replace("\r\n", "\n").encode("utf-8")).decode("ascii")

    feat_b64 = _b64(feature_test_code)
    ref_b64 = _b64(ref_patch_text)
    dest_in_repo = f"/tmp/draft_repo/{validated_rel}"
    q_feat_rel = shlex.quote(validated_rel)

    write_test_snippet = (
        'mkdir -p "$(dirname "$CODEFORGE_FEATURE_DEST")"\n'
        "python -c 'import base64, os, pathlib; "
        'pathlib.Path(os.environ["CODEFORGE_FEATURE_DEST"]).write_bytes('
        'base64.b64decode(os.environ["CODEFORGE_FEATURE_B64"]))\'\n'
        "chown -R verifier:verifier /tmp/draft_repo /tmp/draft_work\n"
        'chmod 644 "$CODEFORGE_FEATURE_DEST"\n'
    )
    docker_env_flags = [
        "-e",
        f"CODEFORGE_FEATURE_DEST={dest_in_repo}",
        "-e",
        f"CODEFORGE_FEATURE_B64={feat_b64}",
    ]

    # 1. Nop check at base commit: ALL feature tests must fail/error as non-root user.
    nop_script = (
        "set -eu\n"
        "cp -a /opt/click-clean /tmp/draft_repo\n"
        "mkdir -p /tmp/draft_work\n"
        f"{write_test_snippet}"
        "set +e\n"
        "su -s /bin/sh verifier -c '"
        "cd /tmp/draft_repo && "
        "PYTHONPATH=/tmp/draft_repo/src PYTHONDONTWRITEBYTECODE=1 "
        "pytest -c /tmp/draft_repo/pyproject.toml --rootdir=/tmp/draft_repo "
        "-o cache_dir=/tmp/draft_work/nop_cache --junitxml=/tmp/draft_work/nop.xml "
        f"/tmp/draft_repo/{q_feat_rel} >/tmp/draft_work/nop.log 2>&1'\n"
        "RC=$?\n"
        "set -e\n"
        "echo __NOP_RC__=$RC\n"
        "if [ -f /tmp/draft_work/nop.xml ]; then "
        "echo __NOP_XML__; cat /tmp/draft_work/nop.xml; fi\n"
        "printf '\\n__NOP_LOG__\\n'\n"
        "if [ -f /tmp/draft_work/nop.log ]; then cat /tmp/draft_work/nop.log; fi\n"
    )
    try:
        nop_proc = _run_draft_docker(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                *docker_env_flags,
                verifier_image,
                "sh",
                "-c",
                nop_script,
            ],
            verifier_image=verifier_image,
            build_dir=tmp_work_dir,
            timeout_sec=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=[],
            test_broken=False,
            reasons=[f"Docker nop check timed out after {timeout_sec}s"],
            logs="",
        )

    nop_logs = f"{nop_proc.stdout}\n{nop_proc.stderr}".strip()
    if nop_proc.returncode != 0 or "__NOP_XML__\n" not in nop_proc.stdout:
        return DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=[],
            test_broken=True,
            reasons=["Feature tests failed collection/setup at base commit inside Docker."],
            logs=nop_logs,
        )
    nop_xml_part = nop_proc.stdout.split("__NOP_XML__\n", 1)[1].partition("\n__NOP_LOG__\n")[0]
    try:
        nop_passed, _nop_failed, nop_skipped = _parse_junit_passed_and_failed(nop_xml_part)
    except ET.ParseError as exc:
        return DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=[],
            test_broken=True,
            reasons=[f"Invalid nop JUnit XML inside Docker: {exc}"],
            logs=nop_logs,
        )
    if nop_skipped:
        return DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=[],
            test_broken=True,
            reasons=[f"Feature tests skipped at base commit: {nop_skipped}"],
            logs=nop_logs,
        )
    if nop_passed:
        return DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=nop_passed,
            test_broken=True,
            reasons=[
                f"nop check failed: {len(nop_passed)} feature test(s) already pass at base commit: "
                f"{nop_passed}"
            ],
            logs=nop_logs,
        )

    # 2. Reference patch check inside --network=none container executed as non-root user
    def _run_patch_suite(patch_b64: str, label: str) -> tuple[bool, list[str], str]:
        script = (
            "set -eu\n"
            "cp -a /opt/click-clean /tmp/draft_repo\n"
            "mkdir -p /tmp/draft_work\n"
            "python -c 'import base64, os, sys; "
            'sys.stdout.buffer.write(base64.b64decode(os.environ["CODEFORGE_PATCH_B64"]))\' '
            "| git -C /tmp/draft_repo apply --binary --whitespace=nowarn -\n"
            f"{write_test_snippet}"
            "set +e\n"
            "su -s /bin/sh verifier -c '"
            "cd /tmp/draft_repo && "
            "PYTHONPATH=/tmp/draft_repo/src PYTHONDONTWRITEBYTECODE=1 "
            "pytest -c /tmp/draft_repo/pyproject.toml --rootdir=/tmp/draft_repo "
            "-o cache_dir=/tmp/draft_work/p_cache --junitxml=/tmp/draft_work/ref_feat.xml -q "
            f"/tmp/draft_repo/{q_feat_rel} /tmp/draft_repo/tests/test_imports.py "
            ">/tmp/draft_work/p.log 2>&1'\n"
            "RC=$?\n"
            "set -e\n"
            "echo __RC__=$RC\n"
            "if [ -f /tmp/draft_work/ref_feat.xml ]; then echo __XML__; "
            "cat /tmp/draft_work/ref_feat.xml; fi\n"
            "printf '\\n__LOG__\\n'\n"
            "if [ -f /tmp/draft_work/p.log ]; then cat /tmp/draft_work/p.log; fi\n"
        )
        try:
            proc = _run_draft_docker(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network=none",
                    *docker_env_flags,
                    "-e",
                    f"CODEFORGE_PATCH_B64={patch_b64}",
                    verifier_image,
                    "sh",
                    "-c",
                    script,
                ],
                verifier_image=verifier_image,
                build_dir=tmp_work_dir,
                timeout_sec=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return False, [f"{label} Docker check timed out after {timeout_sec}s"], ""
        logs = f"{proc.stdout}\n{proc.stderr}".strip()
        if (
            proc.returncode != 0
            or "__RC__=0\n" not in proc.stdout
            or "__XML__\n" not in proc.stdout
        ):
            return False, [f"{label} patch failed tests inside Docker."], logs
        xml_txt = proc.stdout.split("__XML__\n", 1)[1].partition("\n__LOG__\n")[0]
        passed, failed, skipped = _parse_junit_passed_and_failed(xml_txt)
        if failed or skipped:
            return False, [f"{label} had failures={failed} skipped={skipped}"], logs
        if len(passed) < expected_feature_count:
            return (
                False,
                [f"{label} passed {len(passed)} tests, expected at least {expected_feature_count}"],
                logs,
            )
        return True, [], logs

    ref_ok, ref_reasons, ref_logs = _run_patch_suite(ref_b64, "Reference")
    if not ref_ok:
        return DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=[],
            test_broken=False,
            reasons=ref_reasons,
            logs=ref_logs,
        )

    if alt_patch_text is not None:
        alt_ok, alt_reasons, alt_logs = _run_patch_suite(_b64(alt_patch_text), "Alternative")
        if not alt_ok:
            return DockerDraftCheckResult(
                passed=False,
                nop_passed_tests=[],
                test_broken=False,
                reasons=alt_reasons,
                logs=f"{ref_logs}\n{alt_logs}",
            )

    # 3. Mutant checks inside --network=none container executed as non-root user
    all_logs = [ref_logs]
    for mutant_id, rule_id, m_patch in mutant_patches:
        m_b64 = _b64(m_patch)
        m_script = (
            "set -eu\n"
            "cp -a /opt/click-clean /tmp/draft_repo\n"
            "mkdir -p /tmp/draft_work\n"
            "python -c 'import base64, os, sys; "
            'sys.stdout.buffer.write(base64.b64decode(os.environ["CODEFORGE_PATCH_B64"]))\' '
            "| git -C /tmp/draft_repo apply --binary --whitespace=nowarn -\n"
            f"{write_test_snippet}"
            "su -s /bin/sh verifier -c '"
            "cd /tmp/draft_repo && "
            "PYTHONPATH=/tmp/draft_repo/src PYTHONDONTWRITEBYTECODE=1 "
            'python -c "import click"\'\n'
            "set +e\n"
            "su -s /bin/sh verifier -c '"
            "cd /tmp/draft_repo && "
            "PYTHONPATH=/tmp/draft_repo/src PYTHONDONTWRITEBYTECODE=1 "
            "pytest -c /tmp/draft_repo/pyproject.toml --rootdir=/tmp/draft_repo "
            "-o cache_dir=/tmp/draft_work/m_cache --junitxml=/tmp/draft_work/m.xml -q "
            f"/tmp/draft_repo/{q_feat_rel} >/tmp/draft_work/m.log 2>&1'\n"
            "set -e\n"
            "echo __XML__\n"
            "if [ -f /tmp/draft_work/m.xml ]; then cat /tmp/draft_work/m.xml; fi\n"
            "printf '\\n__LOG__\\n'\n"
            "if [ -f /tmp/draft_work/m.log ]; then cat /tmp/draft_work/m.log; fi\n"
        )
        try:
            m_proc = _run_draft_docker(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network=none",
                    *docker_env_flags,
                    "-e",
                    f"CODEFORGE_PATCH_B64={m_b64}",
                    verifier_image,
                    "sh",
                    "-c",
                    m_script,
                ],
                verifier_image=verifier_image,
                build_dir=tmp_work_dir,
                timeout_sec=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return DockerDraftCheckResult(
                passed=False,
                nop_passed_tests=[],
                test_broken=False,
                reasons=[f"Mutant {mutant_id} timed out after {timeout_sec}s"],
                logs="\n".join(all_logs),
            )
        m_log = f"{m_proc.stdout}\n{m_proc.stderr}".strip()
        all_logs.append(m_log)
        if m_proc.returncode != 0 or "__XML__\n" not in m_proc.stdout:
            return DockerDraftCheckResult(
                passed=False,
                nop_passed_tests=[],
                test_broken=False,
                reasons=[f"Mutant {mutant_id} failed setup/import inside Docker."],
                logs="\n".join(all_logs),
            )
        xml_txt = m_proc.stdout.split("__XML__\n", 1)[1].partition("\n__LOG__\n")[0]
        _, m_failed, _ = _parse_junit_passed_and_failed(xml_txt)
        failed_funcs = {item.split("::")[-1].split("[", 1)[0] for item in m_failed}
        linked = set(rule_to_tests.get(rule_id, []))
        if not (failed_funcs & linked):
            return DockerDraftCheckResult(
                passed=False,
                nop_passed_tests=[],
                test_broken=False,
                reasons=[
                    f"Mutant {mutant_id} ({rule_id}) survived: no test linked to {rule_id} failed."
                ],
                logs="\n".join(all_logs),
            )

    return DockerDraftCheckResult(
        passed=True,
        nop_passed_tests=[],
        test_broken=False,
        reasons=[],
        logs="\n".join(all_logs),
    )


def _build_initial_prompt(draft_id: str, area: str, sources: dict[str, str]) -> str:
    source_sections = "\n\n".join(
        f"=== FILE: {path} ===\n{content}" for path, content in sources.items()
    )
    return (
        f"Draft a new Harbor feature-development benchmark task for pallets/click 8.5.1 "
        f"(commit {CLICK_BASE_COMMIT}).\n"
        f"Task ID: {draft_id}\n"
        f"Feature area: {area}\n\n"
        "Requirements:\n"
        "1. Supply ONLY title, intro, numbered rules (R1..Rn), exact search/replace source_edits "
        "on existing src/click/*.py files, optional alternative_edits, feature_test_code, and "
        "one targeted mutant per testable rule.\n"
        "2. Do NOT include unified diffs or whole-file rewrites; every search block must match "
        "exactly once.\n"
        "3. In feature_test_code, define `def rule(*rule_ids): ...` marking `fn._rule_ids` "
        "(without pytest.mark) and tag every test function with @rule('R...').\n"
        "4. All feature tests MUST fail at base commit and pass after source_edits.\n"
        "5. Each mutant's search block must match the file as it exists in the base commit, "
        "before any of your source_edits are applied. Do not write a mutant that assumes your "
        "own new code already exists.\n"
        "6. Only copy exact verbatim lines from a single contiguous section into search blocks; "
        "never include `# ... [lines X-Y omitted] ...` divider comments.\n\n"
        f"Relevant Click 8.5.1 sources:\n{source_sections}"
    )


def _build_repair_prompt(
    *,
    draft_id: str,
    area: str,
    rules: list[Rule],
    feature_test_code: str,
    reasons: list[str],
    redacted_logs: str,
    sources: dict[str, str],
) -> str:
    rules_text = "\n".join(f"{r.rule_id} ({r.title}): {'; '.join(r.details)}" for r in rules)
    src_text = "\n\n".join(f"=== FILE: {p} ===\n{c}" for p, c in sources.items())
    return (
        f"Repair the patches ONLY for draft {draft_id!r} (area: {area!r}).\n"
        "Rules and feature tests are FROZEN and must not be changed or weakened.\n"
        "Your repair source_edits REPLACE the prior attempt completely from the base commit: "
        "include every edit needed across all files from base commit, and ensure source_edits "
        "touches every file modified by alternative_edits or mutants.\n"
        "Each mutant's search block must match the file as it exists in the base commit, "
        "before any of your source_edits are applied. Do not write a mutant that assumes your "
        "own new code already exists.\n"
        "Only copy exact verbatim lines from a single contiguous section into search blocks; "
        "never include `# ... [lines X-Y omitted] ...` divider comments.\n"
        "Rejection reasons:\n- " + "\n- ".join(reasons) + "\n\n"
        f"Docker verification logs (redacted):\n{redacted_logs[:4000]}\n\n"
        f"Frozen rules:\n{rules_text}\n\n"
        f"Frozen feature tests:\n{feature_test_code}\n\n"
        f"Click 8.5.1 sources:\n{src_text}"
    )


async def _draft_task_async(
    draft_id: str,
    *,
    area: str,
    provider: AIProvider,
    root: Path = Path("."),
    model: str | None = None,
    max_repairs: int = DEFAULT_MAX_REPAIRS,
    max_output_tokens_per_call: int = DEFAULT_MAX_OUTPUT_TOKENS,
    max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
    docker_timeout_sec: float = DEFAULT_DOCKER_TIMEOUT_SEC,
    click_source_dir: Path | None = None,
    docker_verifier: Callable[..., DockerDraftCheckResult] = verify_draft_in_docker,
) -> tuple[DraftReport, Path]:
    validate_draft_id(draft_id)
    clean_area = validate_draft_area(area)
    if max_repairs < 0 or max_repairs > 3:
        raise ValueError("--max-repairs must be between 0 and 3.")

    root_path = root.resolve()
    specs_root = (root_path / "specs").resolve()
    spec_dir = (specs_root / draft_id).resolve()
    if spec_dir.parent != specs_root:
        raise ValueError(f"Unsafe draft path outside specs/: {spec_dir}")
    if spec_dir.exists():
        raise FileExistsError(f"Refusing to overwrite existing spec directory: {spec_dir}")

    base_files = load_base_click_sources(root_path, click_source_dir=click_source_dir)
    relevant_sources, selected_sections = select_relevant_click_sections(base_files, clean_area)

    usage_total = TokenUsage()
    attempts: list[DraftAttemptRecord] = []
    all_reasons: list[str] = []
    model_used = model or getattr(provider, "default_model", "unknown")

    frozen_rules: list[Rule] | None = None
    frozen_title: str = draft_id
    frozen_intro: str = f"Feature draft for {clean_area}"
    frozen_tests: str | None = None
    frozen_rules_hash: str | None = None
    frozen_tests_hash: str | None = None
    feature_rel = f"tests/test_{draft_id}.py"

    final_outcome = "rejected"
    has_model_output = False
    winning_payload: (
        tuple[
            str,
            str | None,
            list[tuple[DraftMutantSpec, str]],
            list[str],
        ]
        | None
    ) = None

    import hashlib

    def _ensure_spec_dir() -> None:
        if not spec_dir.exists():
            spec_dir.mkdir(parents=True, exist_ok=False)
        (spec_dir / "raw_replies").mkdir(parents=True, exist_ok=True)

    def _save_raw(attempt_idx: int, model_name: str, text: str, usage: TokenUsage) -> str:
        _ensure_spec_dir()
        rel = f"raw_replies/attempt_{attempt_idx}.json"
        payload = redact_value(
            {
                "attempt": attempt_idx,
                "provider": provider.provider_name,
                "model": model_name,
                "selected_sections": selected_sections,
                "usage": usage.model_dump(),
                "raw_text": text,
            },
            project_root=root_path,
        )
        _write_lf_utf8(spec_dir / rel, json.dumps(payload, indent=2) + "\n")
        return rel

    tmp_docker_dir = root_path / "data" / "draft_tmp" / f"{draft_id}_{uuid.uuid4().hex[:8]}"

    try:
        # Attempt 0: Initial full draft
        req_opts = AIRequestOptions(
            model=model,
            temperature=0.0,
            max_output_tokens=max_output_tokens_per_call,
        )
        try:
            resp0 = await provider.generate_structured(
                _build_initial_prompt(draft_id, clean_area, relevant_sources),
                DraftSpecPayload,
                options=req_opts,
            )
        except AIProviderError as exc:
            msg = redact_text(f"AI initial generation failed: {exc}", project_root=root_path)
            raise type(exc)(msg) from exc

        if resp0.parsed is None:
            raise AIProviderError("AI initial generation returned no structured payload.")

        has_model_output = True
        _ensure_spec_dir()

        if resp0 is not None and resp0.parsed is not None:
            model_used = resp0.model
            usage_total = usage_total.add(resp0.usage)
            raw_rel = _save_raw(0, resp0.model, resp0.text, resp0.usage)
            draft0 = resp0.parsed

            if usage_total.total_tokens > max_total_tokens:
                msg = (
                    f"Total token budget exceeded after attempt 0 "
                    f"(used={usage_total.total_tokens} > limit={max_total_tokens})"
                )
                all_reasons.append(msg)
                attempts.append(
                    DraftAttemptRecord(
                        attempt=0,
                        kind="initial",
                        model=resp0.model,
                        provider=provider.provider_name,
                        prompt_tokens=resp0.usage.prompt_tokens,
                        completion_tokens=resp0.usage.completion_tokens,
                        total_tokens=resp0.usage.total_tokens,
                        raw_reply_path=raw_rel,
                        selected_sections=selected_sections,
                        passed=False,
                        rejection_reasons=[msg],
                    )
                )
            else:
                # Static AST validation of tests ONLY on host (zero host execution)
                frozen_rules = list(draft0.rules)
                frozen_title = draft0.title
                frozen_intro = draft0.intro
                frozen_tests = draft0.feature_test_code.replace("\r\n", "\n")
                frozen_rules_hash = hashlib.sha256(
                    json.dumps([r.model_dump() for r in frozen_rules], sort_keys=True).encode(
                        "utf-8"
                    )
                ).hexdigest()
                frozen_tests_hash = hashlib.sha256(frozen_tests.encode("utf-8")).hexdigest()

                ast_test_file = tmp_docker_dir / "ast_check_test.py"
                _write_lf_utf8(ast_test_file, frozen_tests)
                try:
                    analysis = analyze_feature_tests(
                        ast_test_file, {r.rule_id for r in frozen_rules}
                    )
                except SyntaxError as exc:
                    analysis = None
                    attempt_reasons = [f"Feature test syntax error: {exc}"]
                else:
                    attempt_reasons = list(analysis.errors)
                    missing_rules = [
                        r.rule_id for r in frozen_rules if not analysis.rule_to_tests.get(r.rule_id)
                    ]
                    if missing_rules:
                        attempt_reasons.append(f"Rules without linked tests: {missing_rules}")
                    if analysis.unlinked_tests:
                        attempt_reasons.append(
                            f"Tests missing @rule link: {analysis.unlinked_tests}"
                        )

                if attempt_reasons or analysis is None:
                    # Frozen test/rule error cannot be repaired without weakening tests -> stop!
                    all_reasons.extend(attempt_reasons)
                    attempts.append(
                        DraftAttemptRecord(
                            attempt=0,
                            kind="initial",
                            model=resp0.model,
                            provider=provider.provider_name,
                            prompt_tokens=resp0.usage.prompt_tokens,
                            completion_tokens=resp0.usage.completion_tokens,
                            total_tokens=resp0.usage.total_tokens,
                            raw_reply_path=raw_rel,
                            selected_sections=selected_sections,
                            passed=False,
                            rejection_reasons=attempt_reasons,
                        )
                    )
                else:
                    # Validate & evaluate patches across attempts 0..max_repairs
                    current_edits: list[SourceEditBlock] = list(draft0.source_edits)
                    current_alt: list[SourceEditBlock] = list(draft0.alternative_edits)
                    current_mutants: list[DraftMutantSpec] = list(draft0.mutants)
                    cur_resp_model = resp0.model
                    cur_usage = resp0.usage
                    cur_raw_rel = raw_rel

                    for attempt_idx in range(0, max_repairs + 1):
                        patch_reasons: list[str] = []
                        docker_logs = ""
                        test_broken_stop = False

                        try:
                            _, ref_patch = apply_search_replace_blocks(base_files, current_edits)
                            allowed = tuple(sorted({e.path for e in current_edits}))
                            alt_patch: str | None = None
                            if current_alt:
                                _, alt_patch = apply_search_replace_blocks(
                                    base_files, current_alt, allowed_files=allowed
                                )
                            mutant_patches: list[tuple[DraftMutantSpec, str]] = []
                            for m in current_mutants:
                                _, m_patch = apply_search_replace_blocks(
                                    base_files, m.edits, allowed_files=allowed
                                )
                                mutant_patches.append((m, m_patch))
                        except (ValueError, PatchError) as exc:
                            patch_reasons.append(
                                redact_text(
                                    f"Patch validation error: {exc}", project_root=root_path
                                )
                            )
                            ref_patch = ""
                            alt_patch = None
                            mutant_patches = []

                        if not patch_reasons:
                            dres = docker_verifier(
                                tmp_work_dir=tmp_docker_dir / f"attempt_{attempt_idx}",
                                feature_test_rel=feature_rel,
                                feature_test_code=frozen_tests,
                                ref_patch_text=ref_patch,
                                alt_patch_text=alt_patch,
                                mutant_patches=[
                                    (m.mutant_id, m.rule_id, mp) for m, mp in mutant_patches
                                ],
                                rule_to_tests=analysis.rule_to_tests,
                                expected_feature_count=analysis.expected_test_count,
                                timeout_sec=docker_timeout_sec,
                            )
                            docker_logs = redact_text(dres.logs, project_root=root_path)
                            if dres.passed:
                                winning_payload = (
                                    ref_patch,
                                    alt_patch,
                                    mutant_patches,
                                    list(allowed),
                                )
                                attempts.append(
                                    DraftAttemptRecord(
                                        attempt=attempt_idx,
                                        kind="initial" if attempt_idx == 0 else "repair",
                                        model=cur_resp_model,
                                        provider=provider.provider_name,
                                        prompt_tokens=cur_usage.prompt_tokens,
                                        completion_tokens=cur_usage.completion_tokens,
                                        total_tokens=cur_usage.total_tokens,
                                        raw_reply_path=cur_raw_rel,
                                        selected_sections=selected_sections,
                                        passed=True,
                                        rejection_reasons=[],
                                    )
                                )
                                final_outcome = "draft_ready"
                                break
                            patch_reasons.extend(
                                redact_text(r, project_root=root_path) for r in dres.reasons
                            )
                            test_broken_stop = dres.test_broken

                        all_reasons.extend(patch_reasons)
                        attempts.append(
                            DraftAttemptRecord(
                                attempt=attempt_idx,
                                kind="initial" if attempt_idx == 0 else "repair",
                                model=cur_resp_model,
                                provider=provider.provider_name,
                                prompt_tokens=cur_usage.prompt_tokens,
                                completion_tokens=cur_usage.completion_tokens,
                                total_tokens=cur_usage.total_tokens,
                                raw_reply_path=cur_raw_rel,
                                selected_sections=selected_sections,
                                passed=False,
                                rejection_reasons=patch_reasons,
                            )
                        )

                        if test_broken_stop:
                            # Test is wrong (e.g. passes at base commit) -> stop and report!
                            break
                        if attempt_idx >= max_repairs:
                            break
                        if usage_total.total_tokens >= max_total_tokens:
                            budget_msg = (
                                f"Total token budget reached before repair {attempt_idx + 1} "
                                f"(used={usage_total.total_tokens} >= limit={max_total_tokens})"
                            )
                            all_reasons.append(budget_msg)
                            break

                        # Next repair attempt: rules & tests frozen; model outputs patches ONLY
                        try:
                            rep_resp = await provider.generate_structured(
                                _build_repair_prompt(
                                    draft_id=draft_id,
                                    area=clean_area,
                                    rules=frozen_rules,
                                    feature_test_code=frozen_tests,
                                    reasons=patch_reasons,
                                    redacted_logs=docker_logs,
                                    sources=relevant_sources,
                                ),
                                DraftRepairPayload,
                                options=req_opts,
                            )
                        except AIProviderError as exc:
                            err_msg = redact_text(
                                f"AI repair {attempt_idx + 1} failed: {exc}",
                                project_root=root_path,
                            )
                            all_reasons.append(err_msg)
                            _save_raw(
                                attempt_idx + 1, model_used, f"ERROR: {err_msg}", TokenUsage()
                            )
                            break

                        assert rep_resp.parsed is not None
                        cur_resp_model = rep_resp.model
                        model_used = rep_resp.model
                        cur_usage = rep_resp.usage
                        usage_total = usage_total.add(rep_resp.usage)
                        cur_raw_rel = _save_raw(
                            attempt_idx + 1, rep_resp.model, rep_resp.text, rep_resp.usage
                        )
                        if usage_total.total_tokens > max_total_tokens:
                            budget_msg = (
                                f"Total token budget exceeded on repair {attempt_idx + 1} "
                                f"(used={usage_total.total_tokens} > limit={max_total_tokens})"
                            )
                            all_reasons.append(budget_msg)
                            attempts.append(
                                DraftAttemptRecord(
                                    attempt=attempt_idx + 1,
                                    kind="repair",
                                    model=cur_resp_model,
                                    provider=provider.provider_name,
                                    prompt_tokens=cur_usage.prompt_tokens,
                                    completion_tokens=cur_usage.completion_tokens,
                                    total_tokens=cur_usage.total_tokens,
                                    raw_reply_path=cur_raw_rel,
                                    selected_sections=selected_sections,
                                    passed=False,
                                    rejection_reasons=[budget_msg],
                                )
                            )
                            break

                        current_edits = list(rep_resp.parsed.source_edits)
                        current_alt = list(rep_resp.parsed.alternative_edits)
                        current_mutants = list(rep_resp.parsed.mutants)

        if (
            final_outcome == "draft_ready"
            and winning_payload is not None
            and frozen_tests is not None
        ):
            ref_patch, alt_patch, mutant_patches, allowed_files = winning_payload
            alt_author = (
                f"CodeForge AI drafter ({model_used}; non-independent, generated in same workflow "
                "as solution.patch)"
                if alt_patch is not None
                else None
            )
            _write_lf_utf8(spec_dir / "solution.patch", ref_patch)
            if alt_patch is not None:
                _write_lf_utf8(spec_dir / "solutions" / "alternative.patch", alt_patch)
            for mutant, m_patch in mutant_patches:
                _write_lf_utf8(spec_dir / "mutants" / f"{mutant.mutant_id.lower()}.patch", m_patch)
            _write_lf_utf8(spec_dir / feature_rel, frozen_tests)

            mutants_only = [m for m, _ in mutant_patches]
            spec_toml_text = _render_draft_spec_toml(
                draft_id=draft_id,
                title=frozen_title,
                intro=frozen_intro,
                rules=frozen_rules or [],
                allowed_files=allowed_files,
                has_alternative=alt_patch is not None,
                alternative_author=alt_author,
                mutants=mutants_only,
            )
            _write_lf_utf8(spec_dir / "spec.toml", spec_toml_text)
            spec_obj, spec_val = validate_task_spec(spec_dir)
            if not spec_val.valid:
                final_outcome = "rejected"
                all_reasons.append(f"Final draft failed validate_task_spec: {spec_val.errors}")
                # Remove broken .py test file so ruff/pytest never fail on rejected draft
                shutil.rmtree(spec_dir / "tests", ignore_errors=True)
            else:
                _write_lf_utf8(
                    spec_dir / "README.md",
                    f"# Draft `{draft_id}`\n\n"
                    f"- **Status:** `{spec_obj.status}` (human review required before acceptance)\n"
                    f"- **Area:** `{clean_area}`\n"
                    f"- **Alternative:** {alt_author or 'None'}\n\n"
                    + render_instruction_md(spec_obj),
                )
        else:
            # Rejected draft: write valid status="draft" spec.toml without broken .py files
            fallback_rules = frozen_rules or [
                Rule(rule_id="R1", order=1, title="Draft placeholder", details=["Draft rejected."])
            ]
            spec_toml_text = _render_draft_spec_toml(
                draft_id=draft_id,
                title=frozen_title,
                intro=frozen_intro,
                rules=fallback_rules,
                allowed_files=["src/click/core.py"],
                has_alternative=False,
                alternative_author=None,
                mutants=[],
            )
            _write_lf_utf8(spec_dir / "spec.toml", spec_toml_text)
            _write_lf_utf8(
                spec_dir / "README.md",
                f"# Rejected Draft `{draft_id}`\n\n"
                "- **Status:** `draft` (rejected; see `draft_report.json`)\n",
            )

        report = DraftReport(
            draft_id=draft_id,
            area=clean_area,
            spec_status="draft",
            outcome=final_outcome,  # type: ignore[arg-type]
            provider=provider.provider_name,
            model=model_used,
            temperature=0.0,
            max_output_tokens_per_call=max_output_tokens_per_call,
            max_total_tokens=max_total_tokens,
            docker_timeout_sec=docker_timeout_sec,
            total_tokens_used=usage_total.total_tokens,
            frozen_rules_sha256=frozen_rules_hash,
            frozen_tests_sha256=frozen_tests_hash,
            rejection_reasons=all_reasons if final_outcome == "rejected" else [],
            attempts=attempts,
        )
        report_path = spec_dir / "draft_report.json"
        redacted_report = redact_value(report.model_dump(mode="json"), project_root=root_path)
        _write_lf_utf8(report_path, json.dumps(redacted_report, indent=2) + "\n")
        return report, report_path
    finally:
        shutil.rmtree(tmp_docker_dir, ignore_errors=True)
        if not has_model_output and spec_dir.exists():
            shutil.rmtree(spec_dir, ignore_errors=True)


def draft_task(
    draft_id: str,
    *,
    area: str,
    provider: AIProvider,
    root: Path = Path("."),
    model: str | None = None,
    max_repairs: int = DEFAULT_MAX_REPAIRS,
    max_output_tokens_per_call: int = DEFAULT_MAX_OUTPUT_TOKENS,
    max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
    docker_timeout_sec: float = DEFAULT_DOCKER_TIMEOUT_SEC,
    click_source_dir: Path | None = None,
    docker_verifier: Callable[..., DockerDraftCheckResult] = verify_draft_in_docker,
) -> tuple[DraftReport, Path]:
    """Synchronous wrapper for `codeforge draft <id> --area <area>`."""
    return asyncio.run(
        _draft_task_async(
            draft_id,
            area=area,
            provider=provider,
            root=root,
            model=model,
            max_repairs=max_repairs,
            max_output_tokens_per_call=max_output_tokens_per_call,
            max_total_tokens=max_total_tokens,
            docker_timeout_sec=docker_timeout_sec,
            click_source_dir=click_source_dir,
            docker_verifier=docker_verifier,
        )
    )
