"""Exceptions raised by deterministic fixture discovery and loading."""


class FixtureError(Exception):
    """Base exception for fixture discovery, validation, and workspace setup."""


class InvalidFixtureIDError(FixtureError):
    """Raised when a fixture identifier is malformed or invalid."""


class FixtureNotFoundError(FixtureError):
    """Raised when the fixtures root or requested fixture directory does not exist."""


class InvalidManifestError(FixtureError):
    """Raised when manifest.json is missing, unparseable, or fails schema validation."""


class MissingFixtureFileError(FixtureError):
    """Raised when a required public or oracle fixture file/directory is missing."""


class UnsafeFixturePathError(FixtureError):
    """Raised on path traversal, absolute paths, or symlinks escaping the fixture root."""


class InvalidFixtureStructureError(FixtureError):
    """Raised when a fixture directory or workspace destination violates structural rules."""
