"""Deterministic discovery, validation, and safe workspace preparation for fixtures."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from pydantic import ValidationError

from codeforge.fixtures.exceptions import (
    FixtureNotFoundError,
    InvalidFixtureIDError,
    InvalidFixtureStructureError,
    InvalidManifestError,
    MissingFixtureFileError,
    UnsafeFixturePathError,
)
from codeforge.schemas import BenchmarkTask, RepositorySnapshot, TestSpecification

_FIXTURE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_IGNORED_CACHE_NAMES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache"})
_IGNORED_SUFFIXES = (".pyc", ".pyo")

# Explicit allowlist of public fixture entries copied into a candidate workspace.
# Oracle material (oracle/) and manifest.json (which references oracle paths) are excluded.
PUBLIC_WORKSPACE_ALLOWLIST: tuple[str, ...] = (
    "README.md",
    "pyproject.toml",
    "requirements.txt",
    "src",
    "tests",
)

_REQUIRED_MANIFEST_KEYS = frozenset(
    {
        "schema_version",
        "fixture_id",
        "task_id",
        "title",
        "description",
        "difficulty",
        "bug_category",
        "affected_files",
        "editable_files",
        "gold_patch_ref",
        "created_at",
        "repository",
        "test_specification",
    }
)


@dataclass(frozen=True)
class LoadedFixture:
    """Validated public metadata for a benchmark fixture without oracle exposure."""

    fixture_id: str
    task: BenchmarkTask
    editable_files: tuple[str, ...]
    public_files: tuple[str, ...]


def _default_fixtures_root() -> Path:
    """Return the repository's default fixtures/ directory."""
    return Path(__file__).resolve().parents[3] / "fixtures"


def _validate_fixture_id(fixture_id: str) -> str:
    """Validate a fixture identifier, rejecting traversal, paths, and unsafe characters."""
    if not isinstance(fixture_id, str) or not fixture_id.strip():
        raise InvalidFixtureIDError("Fixture ID must be a non-empty string.")
    if (
        "\x00" in fixture_id
        or "/" in fixture_id
        or "\\" in fixture_id
        or ".." in fixture_id
        or ":" in fixture_id
    ):
        raise UnsafeFixturePathError(f"Unsafe fixture identifier: {fixture_id!r}")
    if not _FIXTURE_ID_RE.fullmatch(fixture_id):
        raise InvalidFixtureIDError(
            f"Invalid fixture ID {fixture_id!r}; "
            "expected lowercase slug matching ^[a-z0-9][a-z0-9_-]*$."
        )
    return fixture_id


def _validate_relative_subpath(raw_path: str, *, allow_dot: bool = False) -> str:
    """Validate a relative POSIX-style subpath inside a fixture root."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise UnsafeFixturePathError(f"Unsafe or empty path: {raw_path!r}")
    if raw_path.startswith(("/", "\\")):
        raise UnsafeFixturePathError(f"Absolute path not permitted: {raw_path!r}")
    win_path = PureWindowsPath(raw_path)
    posix_path = PurePosixPath(raw_path)
    if win_path.drive or win_path.is_absolute() or posix_path.is_absolute():
        raise UnsafeFixturePathError(f"Absolute path not permitted: {raw_path!r}")
    segments = re.split(r"[/\\]", raw_path)
    if ".." in segments:
        raise UnsafeFixturePathError(f"Path traversal ('..') not permitted: {raw_path!r}")
    if not allow_dot and raw_path in (".", "./", ".\\"):
        raise UnsafeFixturePathError("Relative path must reference a child path, not '.'.")
    return raw_path


def _safe_resolve_within(root: Path, rel_path: str, *, allow_dot: bool = False) -> Path:
    """Resolve a relative path under root, rejecting symlinks and root escapes."""
    _validate_relative_subpath(rel_path, allow_dot=allow_dot)
    root_resolved = root.resolve()
    parts = [p for p in re.split(r"[/\\]", rel_path) if p and p != "."]
    current = root_resolved
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise UnsafeFixturePathError(f"Symlink not permitted inside fixture: {current}")
    resolved = current.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise UnsafeFixturePathError(f"Path escapes fixture root: {rel_path!r}")
    return resolved


def _ensure_no_symlinks_under(directory: Path, root_resolved: Path) -> None:
    """Verify no entry under directory is a symlink or resolves outside root_resolved."""
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink():
            raise UnsafeFixturePathError(f"Symlink not permitted inside fixture: {entry}")
        resolved = entry.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise UnsafeFixturePathError(f"Entry escapes fixture root: {entry}")
        if entry.is_dir():
            _ensure_no_symlinks_under(entry, root_resolved)


def _collect_public_files(fixture_dir: Path) -> tuple[str, ...]:
    """Collect allowlisted public files as sorted relative POSIX paths."""
    root_resolved = fixture_dir.resolve()
    collected: list[str] = []

    for entry_name in PUBLIC_WORKSPACE_ALLOWLIST:
        candidate = _safe_resolve_within(fixture_dir, entry_name)
        if not candidate.exists():
            continue
        if candidate.is_file():
            collected.append(entry_name)
        elif candidate.is_dir():
            for path in sorted(candidate.rglob("*")):
                if any(part in _IGNORED_CACHE_NAMES for part in path.parts):
                    continue
                if path.suffix in _IGNORED_SUFFIXES:
                    continue
                if path.is_symlink():
                    raise UnsafeFixturePathError(f"Symlink not permitted inside fixture: {path}")
                resolved = path.resolve()
                if not resolved.is_relative_to(root_resolved):
                    raise UnsafeFixturePathError(f"Path escapes fixture root: {path}")
                if path.is_file():
                    collected.append(path.relative_to(root_resolved).as_posix())

    return tuple(sorted(collected))


class FixtureLoader:
    """Discovers, validates, and loads reproducible CodeForge benchmark fixtures."""

    def __init__(self, fixtures_root: Path | None = None) -> None:
        root = fixtures_root if fixtures_root is not None else _default_fixtures_root()
        if not root.exists() or not root.is_dir():
            raise FixtureNotFoundError(f"Fixtures root directory does not exist: {root}")
        self._fixtures_root = root.resolve()

    @property
    def fixtures_root(self) -> Path:
        """Return the resolved fixtures root directory."""
        return self._fixtures_root

    def list_fixtures(self) -> list[str]:
        """Return sorted fixture IDs discovered under fixtures_root."""
        if not self._fixtures_root.exists() or not self._fixtures_root.is_dir():
            raise FixtureNotFoundError(
                f"Fixtures root directory does not exist: {self._fixtures_root}"
            )

        fixture_ids: list[str] = []
        for entry in sorted(self._fixtures_root.iterdir(), key=lambda p: p.name):
            if entry.name.startswith(".") or entry.name in _IGNORED_CACHE_NAMES:
                continue
            if not entry.is_dir():
                continue
            if entry.is_symlink() or not entry.resolve().is_relative_to(self._fixtures_root):
                continue
            if _FIXTURE_ID_RE.fullmatch(entry.name):
                fixture_ids.append(entry.name)
        return fixture_ids

    def load_fixture(self, fixture_id: str) -> LoadedFixture:
        """Load and validate a fixture by ID, returning public metadata only."""
        fixture_dir = self._resolve_fixture_dir(fixture_id)
        _ensure_no_symlinks_under(fixture_dir, fixture_dir.resolve())

        manifest_data = self._read_and_validate_manifest(fixture_id, fixture_dir)
        task, editable_files = self._build_validated_task(fixture_dir, manifest_data)
        self._validate_required_structure(fixture_dir, manifest_data, task, editable_files)
        public_files = _collect_public_files(fixture_dir)

        return LoadedFixture(
            fixture_id=fixture_id,
            task=task,
            editable_files=tuple(editable_files),
            public_files=public_files,
        )

    def prepare_candidate_workspace(self, fixture_id: str, destination: Path) -> Path:
        """Copy only allowlisted public fixture material into a clean workspace."""
        loaded = self.load_fixture(fixture_id)
        fixture_dir = self._resolve_fixture_dir(fixture_id)

        if "\x00" in str(destination):
            raise UnsafeFixturePathError("Destination path must not contain NUL bytes.")
        if destination.is_symlink():
            raise UnsafeFixturePathError("Destination path must not be a symlink.")

        dest_resolved = destination.resolve()
        fixture_resolved = fixture_dir.resolve()
        if dest_resolved == fixture_resolved or dest_resolved.is_relative_to(fixture_resolved):
            raise UnsafeFixturePathError(
                "Candidate workspace destination must be outside the original fixture directory."
            )
        if fixture_resolved.is_relative_to(dest_resolved):
            raise UnsafeFixturePathError(
                "Candidate workspace destination cannot be an ancestor of the fixture directory."
            )

        if dest_resolved.exists():
            if not dest_resolved.is_dir():
                raise InvalidFixtureStructureError(
                    f"Workspace destination exists and is not a directory: {dest_resolved}"
                )
            if any(dest_resolved.iterdir()):
                raise InvalidFixtureStructureError(
                    f"Workspace destination must be empty: {dest_resolved}"
                )
        else:
            dest_resolved.mkdir(parents=True, exist_ok=True)

        for rel_path in loaded.public_files:
            src_file = _safe_resolve_within(fixture_resolved, rel_path)
            dst_file = _safe_resolve_within(dest_resolved, rel_path)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dst_file)

        return dest_resolved

    def _resolve_fixture_dir(self, fixture_id: str) -> Path:
        validated_id = _validate_fixture_id(fixture_id)
        candidate = self._fixtures_root / validated_id
        if candidate.is_symlink():
            raise UnsafeFixturePathError(f"Symlink fixture directory not permitted: {candidate}")
        if not candidate.exists() or not candidate.is_dir():
            raise FixtureNotFoundError(f"Unknown fixture ID: {validated_id!r}")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self._fixtures_root):
            raise UnsafeFixturePathError(f"Fixture directory escapes root: {validated_id!r}")
        return resolved

    def _read_and_validate_manifest(self, fixture_id: str, fixture_dir: Path) -> dict[str, Any]:
        manifest_path = _safe_resolve_within(fixture_dir, "manifest.json")
        if not manifest_path.exists() or not manifest_path.is_file():
            raise MissingFixtureFileError(f"Missing manifest.json in fixture {fixture_id!r}.")

        try:
            raw_text = manifest_path.read_text(encoding="utf-8")
            data = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidManifestError(f"Failed to parse manifest.json: {exc}") from exc

        if not isinstance(data, dict):
            raise InvalidManifestError("manifest.json root must be a JSON object.")

        missing_keys = sorted(_REQUIRED_MANIFEST_KEYS - set(data.keys()))
        if missing_keys:
            raise InvalidManifestError(
                f"manifest.json missing required fields: {', '.join(missing_keys)}"
            )

        if data.get("schema_version") != "1.0":
            raise InvalidManifestError(
                f"Unsupported manifest schema_version: {data.get('schema_version')!r}"
            )

        if data.get("fixture_id") != fixture_id:
            raise InvalidManifestError(
                f"Manifest fixture_id {data.get('fixture_id')!r} "
                f"does not match directory {fixture_id!r}."
            )

        return data

    def _build_validated_task(
        self, fixture_dir: Path, data: dict[str, Any]
    ) -> tuple[BenchmarkTask, list[str]]:
        affected_raw = data.get("affected_files")
        if not isinstance(affected_raw, list) or not affected_raw:
            raise InvalidManifestError("affected_files must be a non-empty list.")
        for path_str in affected_raw:
            _safe_resolve_within(fixture_dir, path_str)

        editable_raw = data.get("editable_files")
        if not isinstance(editable_raw, list) or not editable_raw:
            raise InvalidManifestError("editable_files must be a non-empty list.")
        editable_files: list[str] = []
        for path_str in editable_raw:
            _safe_resolve_within(fixture_dir, path_str)
            editable_files.append(path_str)

        gold_patch_ref = data.get("gold_patch_ref")
        if not isinstance(gold_patch_ref, str) or not gold_patch_ref.strip():
            raise InvalidManifestError("gold_patch_ref must be a non-empty string.")
        _safe_resolve_within(fixture_dir, gold_patch_ref)

        test_spec_raw = data.get("test_specification")
        if isinstance(test_spec_raw, dict) and "working_directory" in test_spec_raw:
            wd = test_spec_raw["working_directory"]
            if isinstance(wd, str):
                _safe_resolve_within(fixture_dir, wd, allow_dot=True)

        try:
            repository = RepositorySnapshot.model_validate(data["repository"])
            test_spec = TestSpecification.model_validate(data["test_specification"])
            # Scrub gold_patch_ref from public BenchmarkTask so oracle paths never leak.
            task = BenchmarkTask.model_validate(
                {
                    "task_id": data["task_id"],
                    "title": data["title"],
                    "description": data["description"],
                    "repository": repository,
                    "test_specification": test_spec,
                    "difficulty": data["difficulty"],
                    "bug_category": data["bug_category"],
                    "affected_files": affected_raw,
                    "gold_patch_ref": None,
                    "created_at": data["created_at"],
                }
            )
        except ValidationError as exc:
            raise InvalidManifestError(f"Manifest failed schema validation: {exc}") from exc

        return task, editable_files

    def _validate_required_structure(
        self,
        fixture_dir: Path,
        manifest_data: dict[str, Any],
        task: BenchmarkTask,
        editable_files: list[str],
    ) -> None:
        readme_path = _safe_resolve_within(fixture_dir, "README.md")
        if not readme_path.is_file():
            raise MissingFixtureFileError("Missing required public file: README.md")

        pyproject_path = _safe_resolve_within(fixture_dir, "pyproject.toml")
        requirements_path = _safe_resolve_within(fixture_dir, "requirements.txt")
        if not pyproject_path.is_file() and not requirements_path.is_file():
            raise MissingFixtureFileError(
                "Fixture must include pyproject.toml or requirements.txt."
            )

        src_dir = _safe_resolve_within(fixture_dir, "src")
        if not src_dir.is_dir():
            raise MissingFixtureFileError("Missing required source directory: src/")
        if not any(src_dir.rglob("*.py")):
            raise InvalidFixtureStructureError("Source directory src/ must contain Python files.")

        tests_dir = _safe_resolve_within(fixture_dir, "tests")
        if not tests_dir.is_dir():
            raise MissingFixtureFileError("Missing required public test directory: tests/")
        if not any(tests_dir.rglob("test_*.py")):
            raise InvalidFixtureStructureError(
                "Public tests/ directory must contain at least one test_*.py file."
            )

        wd_path = _safe_resolve_within(
            fixture_dir, task.test_specification.working_directory, allow_dot=True
        )
        if not wd_path.is_dir():
            raise InvalidFixtureStructureError(
                f"Configured test working_directory is not a directory: {wd_path}"
            )

        src_resolved = src_dir.resolve()
        for rel_path in list(task.affected_files) + editable_files:
            resolved_target = _safe_resolve_within(fixture_dir, rel_path)
            if not resolved_target.is_relative_to(src_resolved):
                raise UnsafeFixturePathError(
                    f"Affected/editable file must reside inside src/: {rel_path!r}"
                )
            if not resolved_target.is_file():
                raise MissingFixtureFileError(f"Referenced source file does not exist: {rel_path}")

        oracle_dir = _safe_resolve_within(fixture_dir, "oracle")
        if not oracle_dir.is_dir():
            raise MissingFixtureFileError("Missing required oracle directory: oracle/")

        gold_ref = manifest_data["gold_patch_ref"]
        gold_path = _safe_resolve_within(fixture_dir, gold_ref)
        if not gold_path.is_relative_to(oracle_dir.resolve()):
            raise UnsafeFixturePathError(f"gold_patch_ref must reside inside oracle/: {gold_ref!r}")
        if not gold_path.is_file() or not gold_path.read_text(encoding="utf-8").strip():
            raise MissingFixtureFileError(f"Missing or empty gold patch file: {gold_ref}")

        oracle_tests_dir = _safe_resolve_within(fixture_dir, "oracle/tests")
        if not oracle_tests_dir.is_dir():
            raise MissingFixtureFileError("Missing required hidden test directory: oracle/tests/")
        if not any(oracle_tests_dir.rglob("test_*.py")):
            raise InvalidFixtureStructureError(
                "Hidden oracle/tests/ directory must contain at least one test_*.py file."
            )
