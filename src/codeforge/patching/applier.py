"""Secure, deterministic unified-diff validation and atomic patch application."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from codeforge.fixtures import LoadedFixture
from codeforge.patching.exceptions import (
    PatchApplicationError,
    PatchSecurityError,
    PatchValidationError,
)

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$")
_INDEX_RE = re.compile(r"^index [0-9a-fA-F]+\.\.[0-9a-fA-F]+(?: \d+)?$")
_MODE_LINE_RE = re.compile(r"^(old mode|new mode|new file mode|deleted file mode) (\d+)$")
_SAFE_FILE_MODES = frozenset({"100644", "100755"})
_DANGEROUS_MODES = frozenset({"120000", "160000"})
_IGNORED_STAGING_NAMES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache"})


@dataclass(frozen=True)
class PatchValidationResult:
    """Result of validating a unified diff against syntax and security rules."""

    patch_sha256: str
    touched_files: tuple[str, ...]
    is_empty: bool
    strip_prefix_level: int


@dataclass(frozen=True)
class PatchApplicationResult:
    """Structured outcome of checking or applying a candidate patch."""

    applied: bool
    patch_sha256: str
    touched_files: tuple[str, ...]
    is_empty: bool
    error: str | None = None
    stderr: str = ""


def compute_patch_sha256(patch_text: str) -> str:
    """Compute the lowercase SHA-256 hex digest of a candidate patch string."""
    return hashlib.sha256(patch_text.encode("utf-8")).hexdigest()


def _reject_unsafe_path_string(raw: str) -> None:
    """Reject traversal, absolute paths, Windows drives, backslashes, or quoting."""
    if not raw or not raw.strip() or "\x00" in raw:
        raise PatchSecurityError(f"Unsafe or empty patch path: {raw!r}")
    if raw.startswith('"') or raw.endswith('"'):
        raise PatchSecurityError(f"Quoted or escaped patch paths are not permitted: {raw!r}")
    if "\\" in raw:
        raise PatchSecurityError(f"Backslashes are not permitted in patch paths: {raw!r}")
    if raw.startswith("/"):
        raise PatchSecurityError(f"Absolute path not permitted in patch: {raw!r}")
    win_path = PureWindowsPath(raw)
    posix_path = PurePosixPath(raw)
    if win_path.drive or win_path.is_absolute() or posix_path.is_absolute():
        raise PatchSecurityError(f"Absolute or drive-qualified path not permitted: {raw!r}")
    segments = raw.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise PatchSecurityError(f"Unsafe path segment in patch path: {raw!r}")


def _normalize_allowed_files(allowed_files: Collection[str]) -> frozenset[str]:
    """Validate and normalize the permitted relative target paths."""
    normalized: set[str] = set()
    for item in allowed_files:
        _reject_unsafe_path_string(item)
        normalized.add(item)
    return frozenset(normalized)


def _extract_header_path(header_line: str, prefix: str) -> tuple[str | None, bool]:
    """Extract path from a '--- ' or '+++ ' line and report whether it had a/ or b/."""
    raw_token = header_line[4:].split("\t", 1)[0].rstrip("\r")
    if raw_token == "/dev/null":
        return None, False
    _reject_unsafe_path_string(raw_token)
    expected_git_prefix = f"{prefix}/"
    if raw_token.startswith(expected_git_prefix):
        stripped = raw_token[len(expected_git_prefix) :]
        _reject_unsafe_path_string(stripped)
        return stripped, True
    return raw_token, False


def _validate_workspace_dir(workspace_dir: Path) -> Path:
    """Ensure workspace_dir is an isolated, symlink-free candidate workspace."""
    if "\x00" in str(workspace_dir):
        raise PatchSecurityError("Workspace path must not contain NUL bytes.")
    if workspace_dir.is_symlink():
        raise PatchSecurityError(f"Workspace path must not be a symlink: {workspace_dir}")
    if not workspace_dir.exists() or not workspace_dir.is_dir():
        raise PatchApplicationError(
            f"Candidate workspace directory does not exist: {workspace_dir}"
        )

    resolved_root = workspace_dir.resolve()
    # Defense-in-depth: refuse to patch a raw fixture directory containing oracle/ or manifest.json.
    if (resolved_root / "oracle").exists() or (resolved_root / "manifest.json").exists():
        raise PatchSecurityError(
            "Refusing to apply candidate patch to an unisolated fixture directory."
        )

    _ensure_no_symlinks_in_workspace(resolved_root, resolved_root)
    return resolved_root


def _ensure_no_symlinks_in_workspace(directory: Path, root_resolved: Path) -> None:
    """Verify no entry under directory is a symlink or escapes root_resolved."""
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink():
            raise PatchSecurityError(f"Symlink detected inside workspace: {entry}")
        resolved = entry.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise PatchSecurityError(f"Workspace entry escapes root: {entry}")
        if entry.is_dir():
            _ensure_no_symlinks_in_workspace(entry, root_resolved)


def _check_security_line(line: str) -> None:
    """Reject binary diffs, renames, copies, and dangerous git file modes."""
    if (
        line == "GIT binary patch"
        or line.startswith("Binary files ")
        or line.startswith("literal ")
        or line.startswith("delta ")
    ):
        raise PatchSecurityError("Binary patches are not permitted.")
    if (
        line.startswith("rename from ")
        or line.startswith("rename to ")
        or line.startswith("copy from ")
        or line.startswith("copy to ")
        or line.startswith("similarity index ")
        or line.startswith("dissimilarity index ")
    ):
        raise PatchSecurityError("Rename and copy patch operations are not permitted.")
    mode_match = _MODE_LINE_RE.fullmatch(line)
    if mode_match:
        mode = mode_match.group(2)
        if mode in _DANGEROUS_MODES or mode not in _SAFE_FILE_MODES:
            raise PatchSecurityError(f"Unsupported or dangerous file mode in patch: {mode}")


def _parse_diff_git_line(line: str) -> tuple[str, str]:
    """Parse and validate a 'diff --git a/... b/...' header line."""
    rest = line[len("diff --git ") :]
    parts = rest.split(" ")
    if len(parts) != 2:
        raise PatchSecurityError(f"Unsupported or ambiguous 'diff --git' header: {line!r}")
    left, right = parts
    _reject_unsafe_path_string(left)
    _reject_unsafe_path_string(right)
    if not left.startswith("a/") or not right.startswith("b/"):
        raise PatchSecurityError(f"'diff --git' paths must use a/ and b/ prefixes: {line!r}")
    left_rel = left[2:]
    right_rel = right[2:]
    _reject_unsafe_path_string(left_rel)
    _reject_unsafe_path_string(right_rel)
    if left_rel != right_rel:
        raise PatchSecurityError(
            f"Rename or mismatched paths in 'diff --git' header are not permitted: {line!r}"
        )
    return left_rel, right_rel


def _validate_target_against_allowlist(target_path: str, allowed: frozenset[str]) -> str:
    """Verify target_path is safe and explicitly permitted by allowed."""
    _reject_unsafe_path_string(target_path)
    if target_path not in allowed:
        raise PatchSecurityError(
            f"Patch targets unauthorized file {target_path!r}; permitted files: {sorted(allowed)}"
        )
    return target_path


def validate_patch(
    patch_text: str,
    *,
    allowed_files: Collection[str],
    allow_empty: bool = True,
) -> PatchValidationResult:
    """Validate unified diff syntax, security boundaries, and target allowlist."""
    if not isinstance(patch_text, str):
        raise PatchValidationError("Patch content must be a string.")
    if "\x00" in patch_text:
        raise PatchSecurityError("Patch content must not contain NUL bytes.")

    patch_sha256 = compute_patch_sha256(patch_text)
    normalized_allowed = _normalize_allowed_files(allowed_files)

    if not patch_text.strip():
        if not allow_empty:
            raise PatchValidationError("Empty patch is not permitted.")
        return PatchValidationResult(
            patch_sha256=patch_sha256,
            touched_files=(),
            is_empty=True,
            strip_prefix_level=1,
        )

    lines = patch_text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    touched_files: list[str] = []
    prefix_modes: set[bool] = set()
    idx = 0
    n = len(lines)

    while idx < n:
        line = lines[idx]
        if line == "":
            idx += 1
            continue

        _check_security_line(line)

        git_target: str | None = None
        if line.startswith("diff --git "):
            left_rel, _ = _parse_diff_git_line(line)
            git_target = _validate_target_against_allowlist(left_rel, normalized_allowed)
            idx += 1
            while idx < n:
                meta = lines[idx]
                _check_security_line(meta)
                if meta.startswith("--- "):
                    break
                if _MODE_LINE_RE.fullmatch(meta) or _INDEX_RE.fullmatch(meta):
                    idx += 1
                    continue
                raise PatchValidationError(f"Unexpected header line in diff block: {meta!r}")

        if idx >= n or not lines[idx].startswith("--- "):
            raise PatchValidationError(f"Expected '--- ' file header, found: {line!r}")

        old_path, old_prefixed = _extract_header_path(lines[idx], "a")
        idx += 1
        if idx >= n or not lines[idx].startswith("+++ "):
            raise PatchValidationError("Missing '+++ ' file header after '--- '.")
        new_path, new_prefixed = _extract_header_path(lines[idx], "b")
        idx += 1

        if old_path is None and new_path is None:
            raise PatchValidationError("Both '---' and '+++' cannot be /dev/null.")
        if old_path is not None and new_path is not None and old_path != new_path:
            raise PatchSecurityError(
                f"Mismatched '---' ({old_path!r}) and '+++' ({new_path!r}) paths are forbidden."
            )

        target_path = new_path if new_path is not None else old_path
        assert target_path is not None
        _validate_target_against_allowlist(target_path, normalized_allowed)
        if git_target is not None and target_path != git_target:
            raise PatchSecurityError(
                f"Header path {target_path!r} does not match diff --git path {git_target!r}."
            )

        if old_path is not None:
            prefix_modes.add(old_prefixed)
        if new_path is not None:
            prefix_modes.add(new_prefixed)

        hunk_count = 0
        while idx < n:
            cur = lines[idx]
            if cur.startswith("diff --git ") or cur.startswith("--- "):
                break
            _check_security_line(cur)
            hunk_match = _HUNK_HEADER_RE.fullmatch(cur)
            if not hunk_match:
                if cur == "" and idx == n - 1:
                    idx += 1
                    break
                raise PatchValidationError(f"Expected '@@ ... @@' hunk header, found: {cur!r}")

            hunk_count += 1
            old_remaining = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_remaining = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            idx += 1

            while idx < n and (old_remaining > 0 or new_remaining > 0):
                hline = lines[idx]
                if hline == r"\ No newline at end of file":
                    idx += 1
                    continue
                if hline.startswith(" "):
                    old_remaining -= 1
                    new_remaining -= 1
                elif hline.startswith("-"):
                    old_remaining -= 1
                elif hline.startswith("+"):
                    new_remaining -= 1
                else:
                    raise PatchValidationError(
                        f"Malformed hunk line inside {target_path!r}: {hline!r}"
                    )
                idx += 1

            if old_remaining != 0 or new_remaining != 0:
                raise PatchValidationError(
                    f"Truncated or mismatched hunk line counts in {target_path!r}."
                )

            if idx < n and lines[idx] == r"\ No newline at end of file":
                idx += 1

        if hunk_count == 0:
            raise PatchValidationError(f"Diff for {target_path!r} contains no hunks.")
        if target_path not in touched_files:
            touched_files.append(target_path)

    if len(prefix_modes) > 1:
        raise PatchValidationError("Inconsistent a/b path prefixing across diff headers.")

    strip_prefix_level = 1 if (not prefix_modes or next(iter(prefix_modes))) else 0
    return PatchValidationResult(
        patch_sha256=patch_sha256,
        touched_files=tuple(touched_files),
        is_empty=False,
        strip_prefix_level=strip_prefix_level,
    )


def _run_git_apply(
    staging_dir: Path,
    patch_bytes: bytes,
    *,
    strip_level: int,
    check_only: bool,
) -> subprocess.CompletedProcess[bytes]:
    """Execute git apply as an argument list isolated from any parent git repo."""
    cmd = [
        "git",
        "-c",
        "core.autocrlf=false",
        "apply",
        f"-p{strip_level}",
    ]
    if check_only:
        cmd.append("--check")
    cmd.append("-")

    env = os.environ.copy()
    env["GIT_CEILING_DIRECTORIES"] = str(staging_dir.resolve().parent)

    return subprocess.run(
        cmd,
        input=patch_bytes,
        cwd=staging_dir,
        env=env,
        capture_output=True,
        check=False,
    )


def _snapshot_files(root: Path) -> dict[str, bytes]:
    """Read relative file bytes under root for staging verification."""
    snapshot: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if any(part in _IGNORED_STAGING_NAMES for part in path.parts):
            continue
        if path.is_symlink():
            raise PatchSecurityError(f"Symlink appeared in staging workspace: {path}")
        if path.is_file():
            snapshot[path.relative_to(root).as_posix()] = path.read_bytes()
    return snapshot


def _atomic_write_file(target: Path, content: bytes, *, mode: int | None = None) -> None:
    """Write content to a sibling temp file, preserve mode if given, and atomically replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".codeforge_patch_")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class PatchApplier:
    """Validates and atomically applies candidate unified diffs to isolated workspaces."""

    def validate_patch(
        self,
        patch_text: str,
        *,
        allowed_files: Collection[str],
        allow_empty: bool = True,
    ) -> PatchValidationResult:
        """Validate a unified diff against syntax, security rules, and allowed_files."""
        return validate_patch(
            patch_text,
            allowed_files=allowed_files,
            allow_empty=allow_empty,
        )

    def check_patch(
        self,
        workspace_dir: Path,
        patch_text: str,
        *,
        allowed_files: Collection[str],
        allow_empty: bool = True,
    ) -> PatchApplicationResult:
        """Validate and dry-run apply a patch on a staged copy without mutating workspace_dir."""
        return self._execute_in_staging(
            workspace_dir=workspace_dir,
            patch_text=patch_text,
            allowed_files=allowed_files,
            allow_empty=allow_empty,
            commit_changes=False,
        )

    def apply_patch(
        self,
        workspace_dir: Path,
        patch_text: str,
        *,
        allowed_files: Collection[str],
        allow_empty: bool = True,
        raise_on_failure: bool = False,
    ) -> PatchApplicationResult:
        """Validate and atomically apply a candidate patch to workspace_dir."""
        result = self._execute_in_staging(
            workspace_dir=workspace_dir,
            patch_text=patch_text,
            allowed_files=allowed_files,
            allow_empty=allow_empty,
            commit_changes=True,
        )
        if not result.applied and raise_on_failure:
            raise PatchApplicationError(result.error or "Patch failed to apply cleanly.")
        return result

    def apply_patch_for_fixture(
        self,
        fixture: LoadedFixture,
        workspace_dir: Path,
        patch_text: str,
        *,
        allow_empty: bool = True,
        raise_on_failure: bool = False,
    ) -> PatchApplicationResult:
        """Apply a patch restricted to LoadedFixture.editable_files."""
        return self.apply_patch(
            workspace_dir=workspace_dir,
            patch_text=patch_text,
            allowed_files=fixture.editable_files,
            allow_empty=allow_empty,
            raise_on_failure=raise_on_failure,
        )

    def _execute_in_staging(
        self,
        *,
        workspace_dir: Path,
        patch_text: str,
        allowed_files: Collection[str],
        allow_empty: bool,
        commit_changes: bool,
    ) -> PatchApplicationResult:
        resolved_ws = _validate_workspace_dir(workspace_dir)
        validation = validate_patch(
            patch_text,
            allowed_files=allowed_files,
            allow_empty=allow_empty,
        )

        if validation.is_empty:
            return PatchApplicationResult(
                applied=True,
                patch_sha256=validation.patch_sha256,
                touched_files=(),
                is_empty=True,
            )

        patch_bytes = patch_text.replace("\r\n", "\n").encode("utf-8")

        with tempfile.TemporaryDirectory(prefix="codeforge_patch_stage_") as tmp_root:
            staging_dir = Path(tmp_root) / "ws"
            shutil.copytree(resolved_ws, staging_dir, symlinks=False)
            before_snapshot = _snapshot_files(staging_dir)

            check_proc = _run_git_apply(
                staging_dir,
                patch_bytes,
                strip_level=validation.strip_prefix_level,
                check_only=True,
            )
            if check_proc.returncode != 0:
                stderr_text = check_proc.stderr.decode("utf-8", errors="replace").strip()
                return PatchApplicationResult(
                    applied=False,
                    patch_sha256=validation.patch_sha256,
                    touched_files=validation.touched_files,
                    is_empty=False,
                    error=stderr_text or "Patch check failed: does not apply cleanly.",
                    stderr=stderr_text,
                )

            if not commit_changes:
                return PatchApplicationResult(
                    applied=True,
                    patch_sha256=validation.patch_sha256,
                    touched_files=validation.touched_files,
                    is_empty=False,
                )

            apply_proc = _run_git_apply(
                staging_dir,
                patch_bytes,
                strip_level=validation.strip_prefix_level,
                check_only=False,
            )
            if apply_proc.returncode != 0:
                stderr_text = apply_proc.stderr.decode("utf-8", errors="replace").strip()
                return PatchApplicationResult(
                    applied=False,
                    patch_sha256=validation.patch_sha256,
                    touched_files=validation.touched_files,
                    is_empty=False,
                    error=stderr_text or "Patch application failed.",
                    stderr=stderr_text,
                )

            after_snapshot = _snapshot_files(staging_dir)
            changed_keys = {
                key
                for key in set(before_snapshot) | set(after_snapshot)
                if before_snapshot.get(key) != after_snapshot.get(key)
            }
            allowed_set = set(validation.touched_files)
            unexpected = sorted(changed_keys - allowed_set)
            if unexpected:
                raise PatchSecurityError(
                    f"Patch modified unexpected files in staging: {unexpected}"
                )

            # Snapshot original state and validate all destination paths before mutating any file.
            resolved_targets: dict[str, Path] = {}
            original_snapshots: dict[Path, tuple[bool, bytes | None, int | None]] = {}
            for rel_path in validation.touched_files:
                candidate = resolved_ws / rel_path
                if candidate.is_symlink():
                    raise PatchSecurityError(f"Target file must not be a symlink: {rel_path}")
                target_file = candidate.resolve()
                if not target_file.is_relative_to(resolved_ws):
                    raise PatchSecurityError(f"Target file escapes workspace: {rel_path}")
                resolved_targets[rel_path] = target_file
                if target_file.exists():
                    if not target_file.is_file():
                        raise PatchApplicationError(
                            f"Target path exists and is not a regular file: {rel_path}"
                        )
                    orig_mode = stat.S_IMODE(target_file.stat().st_mode)
                    original_snapshots[target_file] = (True, target_file.read_bytes(), orig_mode)
                else:
                    original_snapshots[target_file] = (False, None, None)

            # Transactionally commit validated changes from staging to the candidate workspace.
            mutated_targets: list[Path] = []
            try:
                for rel_path in validation.touched_files:
                    target_file = resolved_targets[rel_path]
                    if rel_path in after_snapshot:
                        staged_file = staging_dir / rel_path
                        staged_mode = stat.S_IMODE(staged_file.stat().st_mode)
                        orig_existed, _orig_b, orig_mode = original_snapshots[target_file]
                        final_mode = orig_mode if orig_existed else staged_mode
                        mutated_targets.append(target_file)
                        _atomic_write_file(target_file, after_snapshot[rel_path], mode=final_mode)
                    elif target_file.exists():
                        mutated_targets.append(target_file)
                        target_file.unlink()
            except Exception as apply_exc:
                rollback_errors: list[str] = []
                for target_file in reversed(mutated_targets):
                    orig_existed, orig_bytes, orig_mode = original_snapshots[target_file]
                    try:
                        if orig_existed:
                            assert orig_bytes is not None
                            _atomic_write_file(target_file, orig_bytes, mode=orig_mode)
                        else:
                            target_file.unlink(missing_ok=True)
                            parent = target_file.parent
                            while parent != resolved_ws and parent.is_dir():
                                if any(parent.iterdir()):
                                    break
                                parent.rmdir()
                                parent = parent.parent
                    except Exception as rb_exc:
                        rollback_errors.append(f"{target_file}: {rb_exc}")

                if rollback_errors:
                    raise PatchApplicationError(
                        f"Multi-file patch transaction failed ({apply_exc}); "
                        f"rollback failed for {len(rollback_errors)} path(s): "
                        + "; ".join(rollback_errors)
                    ) from apply_exc
                if isinstance(apply_exc, PatchSecurityError):
                    raise
                raise PatchApplicationError(
                    f"Multi-file patch transaction rolled back after failure: {apply_exc}"
                ) from apply_exc

        return PatchApplicationResult(
            applied=True,
            patch_sha256=validation.patch_sha256,
            touched_files=validation.touched_files,
            is_empty=False,
        )
