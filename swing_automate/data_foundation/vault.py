"""Immutable raw artifact vault backed by SHA-256 checksums and SQLite manifest."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Optional
import uuid

from swing_automate.data_foundation.config import DataFoundationConfig
from swing_automate.data_foundation.database import DatabaseManager
from swing_automate.data_foundation.exceptions import (
    ArtifactImmutabilityError,
    ChecksumMismatchError,
    DuplicateArtifactError,
)
from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    RawArtifactManifestRecord,
    SourceName,
)


def compute_sha256(data: bytes) -> str:
    """Compute lowercase hexadecimal SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def _sanitize_filename(filename: str) -> str:
    """Validate single-component safe filename without path traversal."""
    trimmed = filename.strip()
    if not trimmed or trimmed in {".", ".."}:
        raise ArtifactImmutabilityError(f"Invalid artifact filename: {filename!r}")
    if "/" in trimmed or "\\" in trimmed or "\x00" in trimmed:
        raise ArtifactImmutabilityError(f"Path separators forbidden in artifact filename: {filename!r}")
    return trimmed


class RawArtifactVault:
    """
    Append-only filesystem + manifest store for immutable raw downloaded exchange files.

    Guarantees:
    - Files are written atomically and chmod'd read-only (0o444).
    - Existing vault files are never overwritten.
    - Duplicate SHA-256 digests are detected and rejected by default.
    - Every read verifies byte size and SHA-256 digest against `raw_artifact_manifest`.
    """

    def __init__(self, config: DataFoundationConfig, db_manager: DatabaseManager) -> None:
        self.config = config
        self.db_manager = db_manager
        self.config.ensure_layout()

    def store_raw_artifact(
        self,
        *,
        source_name: SourceName | str,
        dataset_type: str,
        logical_date: Optional[str],
        filename: str,
        raw_bytes: bytes,
        source_url: str,
        schema_version: str,
        parser_version: str,
        http_status: Optional[int] = 200,
        download_timestamp_utc: Optional[str] = None,
        ingestion_status: ArtifactIngestionStatus = ArtifactIngestionStatus.STORED_RAW,
        notes: Optional[str] = None,
        on_duplicate: str = "raise",
    ) -> RawArtifactManifestRecord:
        """
        Store an immutable raw artifact file in the isolated vault and register its manifest row.

        Args:
            on_duplicate: 'raise' raises DuplicateArtifactError on existing SHA-256;
                          'return_existing' verifies integrity and returns existing manifest record.
        """
        if on_duplicate not in {"raise", "return_existing"}:
            raise ValueError(f"Unsupported on_duplicate policy: {on_duplicate!r}")

        src_enum = source_name if isinstance(source_name, SourceName) else SourceName(source_name)
        safe_name = _sanitize_filename(filename)
        digest = compute_sha256(raw_bytes)
        file_size = len(raw_bytes)
        ts_utc = download_timestamp_utc or datetime.now(timezone.utc).isoformat()
        date_bucket = logical_date.strip() if logical_date and logical_date.strip() else "undated"

        with self.db_manager.connect() as conn:
            existing_row = conn.execute(
                "SELECT * FROM raw_artifact_manifest WHERE sha256 = ?",
                (digest,),
            ).fetchone()

        if existing_row is not None:
            if on_duplicate == "return_existing":
                rec = self._row_to_record(existing_row)
                self.verify_artifact(rec.artifact_id)
                return rec
            raise DuplicateArtifactError(
                f"Duplicate raw artifact SHA-256 {digest} already stored under "
                f"artifact_id={existing_row['artifact_id']}"
            )

        target_dir = self.config.vault_dir_for_source(src_enum.value) / date_bucket
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / safe_name

        if target_path.exists():
            raise ArtifactImmutabilityError(
                f"Target vault path already exists and cannot be overwritten: {target_path}"
            )

        relpath = target_path.relative_to(self.config.vault_root).as_posix()
        artifact_id = f"art_{uuid.uuid4().hex}"

        self._atomic_write_readonly(target_path, raw_bytes)

        record = RawArtifactManifestRecord(
            artifact_id=artifact_id,
            source_name=src_enum,
            dataset_type=dataset_type.strip(),
            logical_date=logical_date.strip() if logical_date else None,
            source_url=source_url.strip(),
            local_relpath=relpath,
            sha256=digest,
            file_size_bytes=file_size,
            http_status=http_status,
            download_timestamp_utc=ts_utc,
            ingestion_status=ingestion_status,
            schema_version=schema_version.strip(),
            parser_version=parser_version.strip(),
            notes=notes,
            is_active=True,
            superseded_artifact_id=None,
        )

        try:
            self._insert_manifest_row(record)
        except Exception:
            self._remove_newly_written_file(target_path)
            raise

        return record

    def quarantine_artifact(
        self,
        *,
        source_name: SourceName | str,
        dataset_type: str,
        logical_date: Optional[str],
        filename: str,
        raw_bytes: bytes,
        source_url: str,
        schema_version: str,
        parser_version: str,
        rejection_reason: str,
        http_status: Optional[int] = None,
        download_timestamp_utc: Optional[str] = None,
    ) -> RawArtifactManifestRecord:
        """
        Store a rejected/corrupted payload in vault quarantine for audit without activating it.
        """
        src_enum = source_name if isinstance(source_name, SourceName) else SourceName(source_name)
        safe_name = _sanitize_filename(filename)
        digest = compute_sha256(raw_bytes)
        file_size = len(raw_bytes)
        ts_utc = download_timestamp_utc or datetime.now(timezone.utc).isoformat()
        date_bucket = logical_date.strip() if logical_date and logical_date.strip() else "undated"

        with self.db_manager.connect() as conn:
            existing_row = conn.execute(
                "SELECT * FROM raw_artifact_manifest WHERE sha256 = ?",
                (digest,),
            ).fetchone()
        if existing_row is not None:
            return self._row_to_record(existing_row)

        artifact_id = f"quar_{uuid.uuid4().hex}"
        target_dir = self.config.quarantine_dir() / src_enum.value.lower() / date_bucket
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / f"{artifact_id}_{safe_name}"

        self._atomic_write_readonly(target_path, raw_bytes)
        relpath = target_path.relative_to(self.config.vault_root).as_posix()

        record = RawArtifactManifestRecord(
            artifact_id=artifact_id,
            source_name=src_enum,
            dataset_type=dataset_type.strip(),
            logical_date=logical_date.strip() if logical_date else None,
            source_url=source_url.strip(),
            local_relpath=relpath,
            sha256=digest,
            file_size_bytes=file_size,
            http_status=http_status,
            download_timestamp_utc=ts_utc,
            ingestion_status=ArtifactIngestionStatus.QUARANTINED,
            schema_version=schema_version.strip(),
            parser_version=parser_version.strip(),
            notes=rejection_reason,
            is_active=False,
            superseded_artifact_id=None,
        )
        try:
            self._insert_manifest_row(record)
        except Exception:
            self._remove_newly_written_file(target_path)
            raise
        return record

    def get_manifest(self, artifact_id: str) -> RawArtifactManifestRecord:
        """Retrieve a manifest record by artifact_id."""
        with self.db_manager.connect() as conn:
            row = conn.execute(
                "SELECT * FROM raw_artifact_manifest WHERE artifact_id = ?",
                (artifact_id,),
            ).fetchone()
        if row is None:
            raise ArtifactImmutabilityError(f"Unknown artifact_id in manifest: {artifact_id!r}")
        return self._row_to_record(row)

    def resolve_path(self, manifest: RawArtifactManifestRecord) -> Path:
        """Resolve canonical filesystem path ensuring confinement under vault_root."""
        root = self.config.vault_root.resolve()
        candidate = (root / manifest.local_relpath).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ArtifactImmutabilityError(
                f"Manifest path escapes vault root: {manifest.local_relpath!r}"
            ) from exc
        return candidate

    def verify_artifact(self, artifact_id: str) -> RawArtifactManifestRecord:
        """Verify file existence, exact byte size, and SHA-256 digest against manifest."""
        manifest = self.get_manifest(artifact_id)
        path = self.resolve_path(manifest)
        if not path.is_file():
            raise ChecksumMismatchError(f"Vault file missing on disk for {artifact_id}: {path}")

        actual_size = path.stat().st_size
        if actual_size != manifest.file_size_bytes:
            raise ChecksumMismatchError(
                f"File size mismatch for {artifact_id}: manifest={manifest.file_size_bytes}, "
                f"disk={actual_size}"
            )

        raw = path.read_bytes()
        actual_sha = compute_sha256(raw)
        if actual_sha != manifest.sha256:
            raise ChecksumMismatchError(
                f"SHA-256 checksum mismatch for {artifact_id}: manifest={manifest.sha256}, "
                f"disk={actual_sha}"
            )
        return manifest

    def read_raw_bytes(self, artifact_id: str) -> bytes:
        """Verify integrity and return immutable raw bytes for the requested artifact."""
        manifest = self.verify_artifact(artifact_id)
        return self.resolve_path(manifest).read_bytes()

    def update_ingestion_status(
        self,
        artifact_id: str,
        status: ArtifactIngestionStatus,
        *,
        notes: Optional[str] = None,
    ) -> None:
        """Transition ingestion_status without mutating any immutable provenance fields."""
        with self.db_manager.connect() as conn:
            cur = conn.execute(
                """
                UPDATE raw_artifact_manifest
                   SET ingestion_status = ?,
                       notes = COALESCE(?, notes)
                 WHERE artifact_id = ?
                """,
                (status.value, notes, artifact_id),
            )
            if cur.rowcount == 0:
                raise ArtifactImmutabilityError(f"Cannot update unknown artifact_id: {artifact_id!r}")
            conn.commit()

    def supersede_artifact(self, old_artifact_id: str, replacement_artifact_id: str) -> None:
        """Mark an older artifact SUPERSEDED cleanly without deleting raw bytes."""
        if old_artifact_id == replacement_artifact_id:
            raise ArtifactImmutabilityError("Artifact cannot supersede itself")
        with self.db_manager.connect() as conn:
            cur = conn.execute(
                """
                UPDATE raw_artifact_manifest
                   SET ingestion_status = ?,
                       is_active = 0,
                       superseded_artifact_id = ?
                 WHERE artifact_id = ?
                """,
                (ArtifactIngestionStatus.SUPERSEDED.value, replacement_artifact_id, old_artifact_id),
            )
            if cur.rowcount == 0:
                raise ArtifactImmutabilityError(f"Cannot supersede unknown artifact_id: {old_artifact_id!r}")
            conn.commit()

    def _insert_manifest_row(self, record: RawArtifactManifestRecord) -> None:
        try:
            with self.db_manager.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO raw_artifact_manifest (
                        artifact_id, source_name, dataset_type, logical_date,
                        source_url, local_relpath, sha256, file_size_bytes,
                        http_status, download_timestamp_utc, ingestion_status,
                        schema_version, parser_version, notes, is_active,
                        superseded_artifact_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.artifact_id,
                        record.source_name.value,
                        record.dataset_type,
                        record.logical_date,
                        record.source_url,
                        record.local_relpath,
                        record.sha256,
                        record.file_size_bytes,
                        record.http_status,
                        record.download_timestamp_utc,
                        record.ingestion_status.value,
                        record.schema_version,
                        record.parser_version,
                        record.notes,
                        1 if record.is_active else 0,
                        record.superseded_artifact_id,
                    ),
                )
                conn.commit()
        except sqlite3.IntegrityError as exc:
            raise DuplicateArtifactError(f"Manifest integrity conflict: {exc}") from exc

    @staticmethod
    def _atomic_write_readonly(target_path: Path, data: bytes) -> None:
        fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), prefix=".tmp_raw_")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target_path)
            os.chmod(target_path, 0o444)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _remove_newly_written_file(path: Path) -> None:
        if path.exists():
            try:
                os.chmod(path, 0o644)
            except OSError:
                pass
            path.unlink(missing_ok=True)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> RawArtifactManifestRecord:
        return RawArtifactManifestRecord(
            artifact_id=str(row["artifact_id"]),
            source_name=SourceName(str(row["source_name"])),
            dataset_type=str(row["dataset_type"]),
            logical_date=row["logical_date"],
            source_url=str(row["source_url"]),
            local_relpath=str(row["local_relpath"]),
            sha256=str(row["sha256"]),
            file_size_bytes=int(row["file_size_bytes"]),
            http_status=int(row["http_status"]) if row["http_status"] is not None else None,
            download_timestamp_utc=str(row["download_timestamp_utc"]),
            ingestion_status=ArtifactIngestionStatus(str(row["ingestion_status"])),
            schema_version=str(row["schema_version"]),
            parser_version=str(row["parser_version"]),
            notes=row["notes"],
            is_active=bool(int(row["is_active"])),
            superseded_artifact_id=row["superseded_artifact_id"],
        )

