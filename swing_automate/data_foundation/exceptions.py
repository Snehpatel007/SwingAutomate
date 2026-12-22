"""Explicit exception hierarchy for the Historical Data Foundation package."""

from __future__ import annotations


class DataFoundationError(Exception):
    """Base error for all Historical Data Foundation operations."""


class SchemaMigrationError(DataFoundationError):
    """Raised when SQLite schema migration or version verification fails."""


class ArtifactImmutabilityError(DataFoundationError):
    """Raised when an operation attempts to alter or duplicate an immutable raw artifact."""


class DuplicateArtifactError(ArtifactImmutabilityError):
    """Raised when an artifact with an identical SHA-256 digest already exists."""


class ChecksumMismatchError(ArtifactImmutabilityError):
    """Raised when a vault artifact file fails SHA-256 or byte-size verification."""


class SourceDateValidationError(DataFoundationError):
    """Raised when internal payload dates do not match the expected logical date."""


class SchemaValidationError(DataFoundationError):
    """Raised when a source file header or schema version violates its contract."""


class DuplicateKeyError(DataFoundationError):
    """Raised when duplicate primary/business keys are detected within a batch."""


class ISINValidationError(DataFoundationError):
    """Raised when an ISIN string fails ISO-6166 structural or check-digit validation."""


class IdentityResolutionError(DataFoundationError):
    """Raised when effective-dated ISIN or symbol resolution fails."""


class AmbiguousIdentityError(IdentityResolutionError):
    """Raised when multiple active identities match a query as of an effective date."""


class ImmutabilityViolationError(DataFoundationError):
    """Raised when code attempts to overwrite or mutate immutable raw exchange data."""

