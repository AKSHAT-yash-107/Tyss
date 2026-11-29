"""Exceptions raised during unified diff validation and safe patch application."""


class PatchError(Exception):
    """Base exception for candidate patch validation and application."""


class PatchValidationError(PatchError):
    """Raised when a patch is malformed or not a valid unified diff."""


class PatchSecurityError(PatchError):
    """Raised when a patch violates path, mode, symlink, or allowlist rules."""


class PatchApplicationError(PatchError):
    """Raised when a valid patch fails to apply cleanly to a workspace."""
