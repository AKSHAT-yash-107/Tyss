"""Unit tests for deterministic fixture discovery, validation, and isolation."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from codeforge.fixtures import (
    FixtureLoader,
    FixtureNotFoundError,
    InvalidFixtureIDError,
    InvalidFixtureStructureError,
    InvalidManifestError,
    MissingFixtureFileError,
    UnsafeFixturePathError,
)
from codeforge.schemas import BenchmarkTask

EXPECTED_FIXTURES = ["api_validation", "data_pipeline", "state_machine"]


def _copy_fixture(repo_fixtures: Path, dest_root: Path, name: str) -> Path:
    dest = dest_root / name
    shutil.copytree(repo_fixtures / name, dest)
    return dest


def _snapshot_tree_hashes(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def test_discover_all_three_fixtures() -> None:
    loader = FixtureLoader()
    assert loader.list_fixtures() == EXPECTED_FIXTURES


@pytest.mark.parametrize("fixture_id", EXPECTED_FIXTURES)
def test_load_each_fixture_returns_public_metadata_without_oracle_leak(fixture_id: str) -> None:
    loader = FixtureLoader()
    loaded = loader.load_fixture(fixture_id)

    assert loaded.fixture_id == fixture_id
    assert isinstance(loaded.task, BenchmarkTask)
    assert loaded.task.gold_patch_ref is None
    assert len(loaded.editable_files) >= 1
    assert all(path.startswith("src/") for path in loaded.editable_files)

    serialized = loaded.task.model_dump_json()
    assert "gold.patch" not in serialized
    assert "oracle" not in serialized
    assert all("oracle" not in p and "gold.patch" not in p for p in loaded.public_files)


def test_unknown_and_invalid_fixture_ids() -> None:
    loader = FixtureLoader()

    with pytest.raises(FixtureNotFoundError):
        loader.load_fixture("does_not_exist")

    for bad_id in ("", "   ", "Bad_ID", "has space", "bad!id"):
        with pytest.raises(InvalidFixtureIDError):
            loader.load_fixture(bad_id)


@pytest.mark.parametrize(
    "unsafe_id",
    [
        "../data_pipeline",
        "../../etc",
        "data_pipeline/oracle",
        "data_pipeline\\oracle",
        "/etc/passwd",
        "C:\\Windows\\System32",
        "C:relative",
    ],
)
def test_fixture_id_traversal_and_absolute_paths_rejected(unsafe_id: str) -> None:
    loader = FixtureLoader()
    with pytest.raises(UnsafeFixturePathError):
        loader.load_fixture(unsafe_id)


def test_missing_and_invalid_manifests(tmp_path: Path) -> None:
    repo_fixtures = FixtureLoader().fixtures_root

    missing_dir = _copy_fixture(repo_fixtures, tmp_path, "data_pipeline")
    (missing_dir / "manifest.json").unlink()
    loader = FixtureLoader(tmp_path)
    with pytest.raises(MissingFixtureFileError):
        loader.load_fixture("data_pipeline")

    (missing_dir / "manifest.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(InvalidManifestError):
        loader.load_fixture("data_pipeline")

    bad_fields_dir = _copy_fixture(repo_fixtures, tmp_path, "api_validation")
    manifest = json.loads((bad_fields_dir / "manifest.json").read_text(encoding="utf-8"))
    del manifest["title"]
    (bad_fields_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(InvalidManifestError):
        loader.load_fixture("api_validation")

    bad_sha_dir = _copy_fixture(repo_fixtures, tmp_path, "state_machine")
    sm_manifest = json.loads((bad_sha_dir / "manifest.json").read_text(encoding="utf-8"))
    sm_manifest["repository"]["commit_sha"] = "short"
    (bad_sha_dir / "manifest.json").write_text(json.dumps(sm_manifest), encoding="utf-8")
    with pytest.raises(InvalidManifestError):
        loader.load_fixture("state_machine")


@pytest.mark.parametrize(
    "rel_to_remove",
    [
        "README.md",
        "src/data_pipeline/pipeline.py",
        "oracle/gold.patch",
    ],
)
def test_missing_required_files_rejected(tmp_path: Path, rel_to_remove: str) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_dir = _copy_fixture(repo_fixtures, tmp_path, "data_pipeline")
    (fx_dir / rel_to_remove).unlink()

    loader = FixtureLoader(tmp_path)
    with pytest.raises(MissingFixtureFileError):
        loader.load_fixture("data_pipeline")


def test_missing_oracle_tests_rejected(tmp_path: Path) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_dir = _copy_fixture(repo_fixtures, tmp_path, "data_pipeline")
    shutil.rmtree(fx_dir / "oracle" / "tests")

    loader = FixtureLoader(tmp_path)
    with pytest.raises(MissingFixtureFileError):
        loader.load_fixture("data_pipeline")


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    [
        ("affected_files", ["../escape.py"]),
        ("affected_files", ["/etc/passwd"]),
        ("affected_files", ["C:\\Windows\\win.ini"]),
        ("editable_files", ["tests/test_pipeline.py"]),
        ("gold_patch_ref", "../other/gold.patch"),
        ("gold_patch_ref", "src/data_pipeline/pipeline.py"),
    ],
)
def test_manifest_path_traversal_and_absolute_paths_rejected(
    tmp_path: Path, field_name: str, bad_value: object
) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_dir = _copy_fixture(repo_fixtures, tmp_path, "data_pipeline")
    manifest_path = fx_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[field_name] = bad_value
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loader = FixtureLoader(tmp_path)
    with pytest.raises(UnsafeFixturePathError):
        loader.load_fixture("data_pipeline")


def test_manifest_working_directory_traversal_rejected(tmp_path: Path) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_dir = _copy_fixture(repo_fixtures, tmp_path, "data_pipeline")
    manifest_path = fx_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["test_specification"]["working_directory"] = "../../outside"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loader = FixtureLoader(tmp_path)
    with pytest.raises(UnsafeFixturePathError):
        loader.load_fixture("data_pipeline")


def test_candidate_workspace_allowlist_and_oracle_exclusion(tmp_path: Path) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_root = tmp_path / "fixtures"
    fx_root.mkdir()
    fx_dir = _copy_fixture(repo_fixtures, fx_root, "data_pipeline")
    # Drop an un-allowlisted file at fixture root; allowlist must exclude it too.
    (fx_dir / "secret_notes.txt").write_text("should never be copied", encoding="utf-8")

    loader = FixtureLoader(fx_root)
    workspace = tmp_path / "candidate_ws"
    prepared = loader.prepare_candidate_workspace("data_pipeline", workspace)

    assert prepared == workspace.resolve()
    assert (prepared / "README.md").is_file()
    assert (prepared / "pyproject.toml").is_file()
    assert (prepared / "requirements.txt").is_file()
    assert (prepared / "src" / "data_pipeline" / "pipeline.py").is_file()
    assert (prepared / "tests" / "test_pipeline.py").is_file()

    # Explicitly prove oracle material, manifest, and non-allowlisted files are absent.
    assert not (prepared / "oracle").exists()
    assert not (prepared / "gold.patch").exists()
    assert not (prepared / "manifest.json").exists()
    assert not (prepared / "secret_notes.txt").exists()
    all_rel_paths = [p.relative_to(prepared).as_posix() for p in prepared.rglob("*")]
    assert not any("gold.patch" in p for p in all_rel_paths)
    assert not any("test_hidden_edge_cases" in p for p in all_rel_paths)
    assert not any(p.startswith("oracle") for p in all_rel_paths)


def test_workspace_isolation_does_not_modify_original_fixture(tmp_path: Path) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_root = tmp_path / "fixtures"
    fx_root.mkdir()
    fx_dir = _copy_fixture(repo_fixtures, fx_root, "state_machine")
    before_hashes = _snapshot_tree_hashes(fx_dir)

    loader = FixtureLoader(fx_root)
    workspace = tmp_path / "ws"
    loader.prepare_candidate_workspace("state_machine", workspace)

    # Modify candidate workspace file and verify original fixture is untouched.
    target = workspace / "src" / "state_machine" / "workflow.py"
    target.write_text("# candidate edit\n", encoding="utf-8")
    assert _snapshot_tree_hashes(fx_dir) == before_hashes

    # Reject preparing a workspace inside the fixture directory or non-empty target.
    with pytest.raises(UnsafeFixturePathError):
        loader.prepare_candidate_workspace("state_machine", fx_dir / "nested_ws")
    with pytest.raises(InvalidFixtureStructureError):
        loader.prepare_candidate_workspace("state_machine", workspace)


def test_deterministic_repeated_workspace_creation(tmp_path: Path) -> None:
    loader = FixtureLoader()
    ws1 = loader.prepare_candidate_workspace("api_validation", tmp_path / "ws1")
    ws2 = loader.prepare_candidate_workspace("api_validation", tmp_path / "ws2")

    assert _snapshot_tree_hashes(ws1) == _snapshot_tree_hashes(ws2)


def test_symlink_escaping_fixture_root_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_root = tmp_path / "fixtures"
    fx_root.mkdir()
    fx_dir = _copy_fixture(repo_fixtures, fx_root, "data_pipeline")
    outside_secret = tmp_path / "outside_secret.py"
    outside_secret.write_text("SECRET = '123'\n", encoding="utf-8")

    symlink_path = fx_dir / "src" / "data_pipeline" / "leak.py"
    try:
        os.symlink(outside_secret, symlink_path)
    except OSError:
        # Windows hosts without Developer Mode forbid unprivileged symlinks;
        # create a regular file and simulate symlink detection for that path.
        symlink_path.write_text("SECRET = '123'\n", encoding="utf-8")
        orig_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            if self == symlink_path:
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    loader = FixtureLoader(fx_root)
    with pytest.raises(UnsafeFixturePathError):
        loader.load_fixture("data_pipeline")
