"""Security, atomicity, and validation tests for candidate patch application."""

from __future__ import annotations

import difflib
import hashlib
import os
import shutil
from pathlib import Path

import pytest

from codeforge.fixtures import FixtureLoader
from codeforge.patching import (
    PatchApplicationError,
    PatchApplier,
    PatchSecurityError,
    PatchValidationError,
    compute_patch_sha256,
)


def _snapshot_hashes(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            hashes[path.relative_to(root).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return hashes


def _build_unified_diff(rel_path: str, old_text: str, new_text: str) -> str:
    return "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )


def _prepare_data_pipeline_ws(tmp_path: Path) -> tuple[FixtureLoader, Path]:
    loader = FixtureLoader()
    ws = loader.prepare_candidate_workspace("data_pipeline", tmp_path / "ws")
    return loader, ws


def test_valid_source_code_patch_updates_file_contents(tmp_path: Path) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    target = ws / "src" / "data_pipeline" / "pipeline.py"
    original_text = target.read_text(encoding="utf-8")
    updated_text = original_text.replace(
        "and event.occurred_at <= self._state.last_watermark",
        "and event.occurred_at < self._state.last_watermark",
    )
    patch = _build_unified_diff("src/data_pipeline/pipeline.py", original_text, updated_text)

    applier = PatchApplier()
    check_res = applier.check_patch(ws, patch, allowed_files=loaded.editable_files)
    assert check_res.applied is True
    assert target.read_text(encoding="utf-8") == original_text

    apply_res = applier.apply_patch_for_fixture(loaded, ws, patch)
    assert apply_res.applied is True
    assert apply_res.is_empty is False
    assert apply_res.touched_files == ("src/data_pipeline/pipeline.py",)
    assert apply_res.patch_sha256 == compute_patch_sha256(patch)
    assert target.read_text(encoding="utf-8") == updated_text


def test_patch_that_does_not_apply_leaves_workspace_unchanged(tmp_path: Path) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    before = _snapshot_hashes(ws)

    non_matching_patch = (
        "--- a/src/data_pipeline/pipeline.py\n"
        "+++ b/src/data_pipeline/pipeline.py\n"
        "@@ -1,3 +1,3 @@\n"
        " line_that_does_not_exist_1\n"
        "-line_that_does_not_exist_2\n"
        "+replacement_line\n"
        " line_that_does_not_exist_3\n"
    )

    applier = PatchApplier()
    res = applier.apply_patch(ws, non_matching_patch, allowed_files=loaded.editable_files)
    assert res.applied is False
    assert res.error is not None
    assert _snapshot_hashes(ws) == before

    with pytest.raises(PatchApplicationError):
        applier.apply_patch(
            ws,
            non_matching_patch,
            allowed_files=loaded.editable_files,
            raise_on_failure=True,
        )
    assert _snapshot_hashes(ws) == before


@pytest.mark.parametrize(
    "bad_diff",
    [
        "Here is your fix:\n```diff\n--- a/x.py\n```",
        "--- a/src/data_pipeline/pipeline.py\n",
        "--- a/src/data_pipeline/pipeline.py\n+++ b/src/data_pipeline/pipeline.py\n",
        (
            "--- a/src/data_pipeline/pipeline.py\n"
            "+++ b/src/data_pipeline/pipeline.py\n"
            "@@ -1,5 +1,5 @@\n"
            " only_one_line\n"
        ),
    ],
)
def test_malformed_unified_diff_rejected(tmp_path: Path, bad_diff: str) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    before = _snapshot_hashes(ws)

    applier = PatchApplier()
    with pytest.raises(PatchValidationError):
        applier.apply_patch(ws, bad_diff, allowed_files=loaded.editable_files)
    assert _snapshot_hashes(ws) == before


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "/etc/passwd",
        "a//etc/passwd",
        "../outside.py",
        "src/data_pipeline/../../outside.py",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
        "src\\data_pipeline\\pipeline.py",
    ],
)
def test_unsafe_patch_paths_rejected(tmp_path: Path, unsafe_path: str) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    before = _snapshot_hashes(ws)

    patch = f"--- a/{unsafe_path}\n+++ b/{unsafe_path}\n@@ -1,1 +1,1 @@\n-old\n+new\n"
    if unsafe_path.startswith("/"):
        patch = f"--- {unsafe_path}\n+++ {unsafe_path}\n@@ -1,1 +1,1 @@\n-old\n+new\n"

    applier = PatchApplier()
    with pytest.raises(PatchSecurityError):
        applier.apply_patch(ws, patch, allowed_files=loaded.editable_files)
    assert _snapshot_hashes(ws) == before


@pytest.mark.parametrize(
    "forbidden_target",
    [
        "tests/test_pipeline.py",
        "oracle/gold.patch",
        "oracle/tests/test_hidden_edge_cases.py",
        "manifest.json",
        "README.md",
        "pyproject.toml",
        "src/data_pipeline/models.py",
    ],
)
def test_unauthorized_file_modification_rejected(tmp_path: Path, forbidden_target: str) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    before = _snapshot_hashes(ws)

    patch = f"--- a/{forbidden_target}\n+++ b/{forbidden_target}\n@@ -1,1 +1,1 @@\n-old\n+new\n"

    applier = PatchApplier()
    with pytest.raises(PatchSecurityError):
        applier.apply_patch(ws, patch, allowed_files=loaded.editable_files)
    assert _snapshot_hashes(ws) == before


@pytest.mark.parametrize(
    "binary_patch",
    [
        (
            "diff --git a/src/data_pipeline/pipeline.py b/src/data_pipeline/pipeline.py\n"
            "index 1111111..2222222 100644\n"
            "GIT binary patch\n"
            "literal 4\n"
            "LcmZQzU|<5P00001\n"
        ),
        (
            "diff --git a/src/data_pipeline/pipeline.py b/src/data_pipeline/pipeline.py\n"
            "Binary files a/src/data_pipeline/pipeline.py "
            "and b/src/data_pipeline/pipeline.py differ\n"
        ),
    ],
)
def test_binary_patch_rejected(tmp_path: Path, binary_patch: str) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")

    applier = PatchApplier()
    with pytest.raises(PatchSecurityError):
        applier.apply_patch(ws, binary_patch, allowed_files=loaded.editable_files)


@pytest.mark.parametrize(
    "rename_or_copy_patch",
    [
        (
            "diff --git a/src/data_pipeline/pipeline.py b/src/data_pipeline/other.py\n"
            "similarity index 100%\n"
            "rename from src/data_pipeline/pipeline.py\n"
            "rename to src/data_pipeline/other.py\n"
        ),
        (
            "diff --git a/src/data_pipeline/pipeline.py b/src/data_pipeline/copy.py\n"
            "copy from src/data_pipeline/pipeline.py\n"
            "copy to src/data_pipeline/copy.py\n"
        ),
        (
            "--- a/src/data_pipeline/pipeline.py\n"
            "+++ b/tests/test_pipeline.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-a\n"
            "+b\n"
        ),
    ],
)
def test_rename_and_copy_operations_rejected(tmp_path: Path, rename_or_copy_patch: str) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")

    applier = PatchApplier()
    with pytest.raises(PatchSecurityError):
        applier.apply_patch(ws, rename_or_copy_patch, allowed_files=loaded.editable_files)


def test_symlink_escape_attempts_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    applier = PatchApplier()

    symlink_mode_patch = (
        "diff --git a/src/data_pipeline/pipeline.py b/src/data_pipeline/pipeline.py\n"
        "new file mode 120000\n"
        "--- /dev/null\n"
        "+++ b/src/data_pipeline/pipeline.py\n"
        "@@ -0,0 +1 @@\n"
        "+/etc/passwd\n"
    )
    with pytest.raises(PatchSecurityError):
        applier.apply_patch(ws, symlink_mode_patch, allowed_files=loaded.editable_files)

    # Also verify symlinked files inside the workspace are rejected.
    target = ws / "src" / "data_pipeline" / "pipeline.py"
    outside = tmp_path / "outside.py"
    outside.write_text("# outside\n", encoding="utf-8")
    try:
        target.unlink()
        os.symlink(outside, target)
    except OSError:
        target.write_text("# simulated symlink\n", encoding="utf-8")
        orig_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            if self == target:
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    with pytest.raises(PatchSecurityError):
        applier.apply_patch(ws, "", allowed_files=loaded.editable_files)


def test_multifile_patch_atomicity_on_invalid_or_failing_second_file(tmp_path: Path) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    pipeline_file = ws / "src" / "data_pipeline" / "pipeline.py"
    models_file = ws / "src" / "data_pipeline" / "models.py"
    orig_pipeline = pipeline_file.read_text(encoding="utf-8")
    orig_models = models_file.read_text(encoding="utf-8")

    valid_hunk_1 = _build_unified_diff(
        "src/data_pipeline/pipeline.py",
        orig_pipeline,
        orig_pipeline.replace("skipped_late += 1", "skipped_late += 1  # edited"),
    )

    # 1) Second target is unauthorized -> rejected before modifying file 1.
    mixed_unauthorized = (
        valid_hunk_1
        + "--- a/tests/test_pipeline.py\n"
        + "+++ b/tests/test_pipeline.py\n"
        + "@@ -1,1 +1,1 @@\n-x\n+y\n"
    )
    applier = PatchApplier()
    with pytest.raises(PatchSecurityError):
        applier.apply_patch(ws, mixed_unauthorized, allowed_files=loaded.editable_files)
    assert pipeline_file.read_text(encoding="utf-8") == orig_pipeline

    # 2) Both targets permitted, but second file hunk fails context -> file 1 unchanged.
    mixed_failing = (
        valid_hunk_1
        + "--- a/src/data_pipeline/models.py\n"
        + "+++ b/src/data_pipeline/models.py\n"
        + "@@ -1,2 +1,2 @@\n"
        + " nonexistent_context_line\n"
        + "-nonexistent_old_line\n"
        + "+new_line\n"
    )
    res = applier.apply_patch(
        ws,
        mixed_failing,
        allowed_files=("src/data_pipeline/pipeline.py", "src/data_pipeline/models.py"),
    )
    assert res.applied is False
    assert pipeline_file.read_text(encoding="utf-8") == orig_pipeline
    assert models_file.read_text(encoding="utf-8") == orig_models


def test_original_fixture_remains_unchanged(tmp_path: Path) -> None:
    repo_fixtures = FixtureLoader().fixtures_root
    fx_root = tmp_path / "fixtures"
    fx_root.mkdir()
    fx_copy = fx_root / "data_pipeline"
    shutil.copytree(repo_fixtures / "data_pipeline", fx_copy)
    before_fixture = _snapshot_hashes(fx_copy)

    loader = FixtureLoader(fx_root)
    loaded = loader.load_fixture("data_pipeline")
    ws = loader.prepare_candidate_workspace("data_pipeline", tmp_path / "ws")

    target = ws / "src" / "data_pipeline" / "pipeline.py"
    orig_text = target.read_text(encoding="utf-8")
    patch = _build_unified_diff(
        "src/data_pipeline/pipeline.py",
        orig_text,
        orig_text.replace("skipped_late += 1", "skipped_late += 1  # patched"),
    )

    applier = PatchApplier()
    res = applier.apply_patch_for_fixture(loaded, ws, patch)
    assert res.applied is True
    assert _snapshot_hashes(fx_copy) == before_fixture

    # Refuses patching raw fixture root directly.
    with pytest.raises(PatchSecurityError):
        applier.apply_patch_for_fixture(loaded, fx_copy, patch)


def test_repeated_application_behavior(tmp_path: Path) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    target = ws / "src" / "data_pipeline" / "pipeline.py"
    orig_text = target.read_text(encoding="utf-8")
    updated_text = orig_text.replace(
        "and event.occurred_at <= self._state.last_watermark",
        "and event.occurred_at < self._state.last_watermark",
    )
    patch = _build_unified_diff("src/data_pipeline/pipeline.py", orig_text, updated_text)

    applier = PatchApplier()
    first = applier.apply_patch_for_fixture(loaded, ws, patch)
    assert first.applied is True
    assert target.read_text(encoding="utf-8") == updated_text

    second = applier.apply_patch_for_fixture(loaded, ws, patch)
    assert second.applied is False
    assert target.read_text(encoding="utf-8") == updated_text


def test_empty_patch_behavior(tmp_path: Path) -> None:
    loader, ws = _prepare_data_pipeline_ws(tmp_path)
    loaded = loader.load_fixture("data_pipeline")
    before = _snapshot_hashes(ws)

    applier = PatchApplier()
    res = applier.apply_patch_for_fixture(loaded, ws, "")
    assert res.applied is True
    assert res.is_empty is True
    assert res.touched_files == ()
    assert res.patch_sha256 == compute_patch_sha256("")
    assert _snapshot_hashes(ws) == before

    res_ws = applier.apply_patch_for_fixture(loaded, ws, "   \n\t\n")
    assert res_ws.applied is True
    assert res_ws.is_empty is True
    assert _snapshot_hashes(ws) == before

    with pytest.raises(PatchValidationError):
        applier.apply_patch_for_fixture(loaded, ws, "", allow_empty=False)


def test_multi_file_patch_rolls_back_modifications_creations_and_deletions_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat

    import codeforge.patching.applier as applier_mod

    ws = tmp_path / "ws"
    (ws / "src" / "pkg").mkdir(parents=True)
    mod_file = ws / "src" / "pkg" / "a.py"
    del_file = ws / "src" / "pkg" / "old.py"
    fail_file = ws / "src" / "pkg" / "z_target.py"
    mod_file.write_bytes(b"VAL = 1\n")
    del_file.write_bytes(b"LEGACY = True\n")
    fail_file.write_bytes(b"FAIL_TARGET = 0\n")
    orig_mode = stat.S_IMODE(mod_file.stat().st_mode)
    before = _snapshot_hashes(ws)

    multi_patch = (
        "--- a/src/pkg/a.py\n"
        "+++ b/src/pkg/a.py\n"
        "@@ -1 +1 @@\n"
        "-VAL = 1\n"
        "+VAL = 2\n"
        "--- /dev/null\n"
        "+++ b/src/pkg/sub/new_mod.py\n"
        "@@ -0,0 +1 @@\n"
        "+CREATED = True\n"
        "--- a/src/pkg/old.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-LEGACY = True\n"
        "--- a/src/pkg/z_target.py\n"
        "+++ b/src/pkg/z_target.py\n"
        "@@ -1 +1 @@\n"
        "-FAIL_TARGET = 0\n"
        "+FAIL_TARGET = 9\n"
    )

    real_atomic_write = applier_mod._atomic_write_file

    def _inject_write_failure(target: Path, content: bytes, *, mode: int | None = None) -> None:
        if target == fail_file.resolve() and b"FAIL_TARGET = 9" in content:
            raise OSError("injected disk full on z_target.py")
        real_atomic_write(target, content, mode=mode)

    monkeypatch.setattr(applier_mod, "_atomic_write_file", _inject_write_failure)
    applier = PatchApplier()
    with pytest.raises(PatchApplicationError, match="rolled back") as exc_info:
        applier.apply_patch(
            ws,
            multi_patch,
            allowed_files=(
                "src/pkg/a.py",
                "src/pkg/sub/new_mod.py",
                "src/pkg/old.py",
                "src/pkg/z_target.py",
            ),
        )

    assert isinstance(exc_info.value.__cause__, OSError)
    assert "injected disk full" in str(exc_info.value.__cause__)
    assert _snapshot_hashes(ws) == before
    assert stat.S_IMODE(mod_file.stat().st_mode) == orig_mode
    assert not (ws / "src" / "pkg" / "sub").exists()


def test_multi_file_patch_rolls_back_on_unlink_failure_and_reports_rollback_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import codeforge.patching.applier as applier_mod

    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    f_mod = ws / "src" / "a.py"
    f_del = ws / "src" / "b.py"
    f_mod.write_bytes(b"X = 10\n")
    f_del.write_bytes(b"Y = 20\n")
    before = _snapshot_hashes(ws)

    patch = (
        "--- a/src/a.py\n"
        "+++ b/src/a.py\n"
        "@@ -1 +1 @@\n"
        "-X = 10\n"
        "+X = 99\n"
        "--- a/src/b.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-Y = 20\n"
    )

    orig_unlink = Path.unlink

    def _inject_unlink_err(self: Path, missing_ok: bool = False) -> None:
        if self == f_del.resolve():
            raise PermissionError("injected unlink denied")
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _inject_unlink_err)
    applier = PatchApplier()
    with pytest.raises(PatchApplicationError, match="rolled back") as unlink_exc:
        applier.apply_patch(ws, patch, allowed_files=("src/a.py", "src/b.py"))

    assert isinstance(unlink_exc.value.__cause__, PermissionError)
    assert _snapshot_hashes(ws) == before

    # Failure during rollback itself must be explicitly reported while preserving original cause.
    real_atomic_write = applier_mod._atomic_write_file

    def _fail_both_unlink_and_rollback_write(
        target: Path, content: bytes, *, mode: int | None = None
    ) -> None:
        if target == f_mod.resolve() and b"X = 10" in content:
            raise OSError("injected rollback write failure")
        real_atomic_write(target, content, mode=mode)

    monkeypatch.setattr(applier_mod, "_atomic_write_file", _fail_both_unlink_and_rollback_write)
    with pytest.raises(PatchApplicationError, match="rollback failed") as rb_exc:
        applier.apply_patch(ws, patch, allowed_files=("src/a.py", "src/b.py"))

    assert isinstance(rb_exc.value.__cause__, PermissionError)
    assert "injected rollback write failure" in str(rb_exc.value)
    assert "a.py" in str(rb_exc.value)
