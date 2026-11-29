"""Secure unified-diff validation and atomic candidate patch application."""

from codeforge.patching.applier import (
    PatchApplicationResult,
    PatchApplier,
    PatchValidationResult,
    compute_patch_sha256,
    validate_patch,
)
from codeforge.patching.exceptions import (
    PatchApplicationError,
    PatchError,
    PatchSecurityError,
    PatchValidationError,
)

__all__ = [
    "PatchApplicationError",
    "PatchApplicationResult",
    "PatchApplier",
    "PatchError",
    "PatchSecurityError",
    "PatchValidationError",
    "PatchValidationResult",
    "compute_patch_sha256",
    "validate_patch",
]
