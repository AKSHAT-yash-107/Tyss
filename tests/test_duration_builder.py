"""Offline unit tests for specs/duration and the Harbor task builder."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from codeforge.factory import build_task
from codeforge.patching import PatchSecurityError
from codeforge.patching import validate_patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_build_duration_task_to_tmp_dir(tmp_path: Path) -> None:
    out_dir = tmp_path / "duration"
    result = build_task(PROJECT_ROOT / "specs" / "duration", out_dir)

    assert result.task_name == "codeforge/duration"
    assert len(result.generated_files) == 8

    task_toml = tomllib.loads((out_dir / "task.toml").read_text(encoding="utf-8"))
    assert task_toml["metadata"]["base_commit"] == "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"
    assert task_toml["verifier"]["environment_mode"] == "separate"
    assert task_toml["agent"]["user"] == "agent"
    assert task_toml["artifacts"] == ["/workspace"]

    for rel in (
        "environment/Dockerfile",
        "tests/Dockerfile",
        "solution/solve.sh",
        "tests/test.sh",
    ):
        raw = (out_dir / rel).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"BOM found in {rel}"
        assert b"\r" not in raw, f"CR found in {rel}"


def test_reference_patch_enforces_two_file_allowlist(tmp_path: Path) -> None:
    spec_copy = tmp_path / "specs" / "duration"
    (spec_copy / "tests").mkdir(parents=True)
    (spec_copy / "spec.toml").write_text(
        (PROJECT_ROOT / "specs" / "duration" / "spec.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (spec_copy / "instruction.md").write_text(
        (PROJECT_ROOT / "specs" / "duration" / "instruction.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (spec_copy / "tests" / "test_duration.py").write_text(
        (PROJECT_ROOT / "specs" / "duration" / "tests" / "test_duration.py").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    (spec_copy / "solution.patch").write_text(
        "--- a/src/click/extra.py\n"
        "+++ b/src/click/extra.py\n"
        "@@ -0,0 +1 @@\n"
        "+x = 1\n",
        encoding="utf-8",
    )

    with pytest.raises(PatchSecurityError):
        build_task(spec_copy, tmp_path / "tasks" / "duration")


def test_specs_duration_patch_validates_with_patching() -> None:
    patch_text = (PROJECT_ROOT / "specs" / "duration" / "solution.patch").read_text(
        encoding="utf-8"
    )
    res = validate_patch(
        patch_text,
        allowed_files=("src/click/__init__.py", "src/click/types.py"),
        allow_empty=False,
    )
    assert res.touched_files == ("src/click/__init__.py", "src/click/types.py")
