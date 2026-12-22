"""SQLite database initialization, WAL configuration, and idempotent schema migrations."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Dict, List, Sequence

from swing_automate.data_foundation.exceptions import SchemaMigrationError
from swing_automate.data_foundation.migrations import Migration, SCHEMA_MIGRATIONS


class DatabaseManager:
    """Manages `historical_foundation.db` connection PRAGMAs and versioned migrations."""

    def __init__(
        self,
        db_path: Path,
        migrations: Sequence[Migration] = SCHEMA_MIGRATIONS,
    ) -> None:
        self.db_path = Path(db_path)
        self.migrations = tuple(sorted(migrations, key=lambda m: m.version))
        self._validate_migration_registry()

    def _validate_migration_registry(self) -> None:
        seen_versions = set()
        for migration in self.migrations:
            if migration.version <= 0:
                raise SchemaMigrationError(f"Migration version must be positive, got {migration.version}")
            if migration.version in seen_versions:
                raise SchemaMigrationError(f"Duplicate migration version registered: {migration.version}")
            seen_versions.add(migration.version)

    def connect(self) -> sqlite3.Connection:
        """Open a configured SQLite connection with WAL and foreign-key enforcement."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA recursive_triggers = ON;")
        return conn

    def initialize(self) -> List[int]:
        """
        Idempotently initialize schema_migrations and apply pending migrations.

        Returns list of migration versions newly applied during this call.
        Raises SchemaMigrationError if an already-applied migration checksum drifted.
        """
        applied_now: List[int] = []
        conn = self.connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version        INTEGER PRIMARY KEY,
                    name           TEXT NOT NULL,
                    checksum       TEXT NOT NULL,
                    applied_at_utc TEXT NOT NULL
                );
                """
            )
            conn.commit()

            existing_rows = conn.execute(
                "SELECT version, name, checksum FROM schema_migrations ORDER BY version"
            ).fetchall()
            applied_map: Dict[int, sqlite3.Row] = {int(r["version"]): r for r in existing_rows}

            for migration in self.migrations:
                if migration.version in applied_map:
                    prev = applied_map[migration.version]
                    if prev["checksum"] != migration.checksum:
                        raise SchemaMigrationError(
                            f"Checksum mismatch for already-applied migration v{migration.version} "
                            f"({migration.name}): expected {prev['checksum']}, got {migration.checksum}"
                        )
                    continue

                now_utc = datetime.now(timezone.utc).isoformat()
                try:
                    # executescript implicitly commits any open transaction first; instead
                    # strip comments/split or use explicit BEGIN IMMEDIATE around statements.
                    with conn:
                        for stmt in _split_sql_statements(migration.sql):
                            conn.execute(stmt)
                        conn.execute(
                            """
                            INSERT INTO schema_migrations (version, name, checksum, applied_at_utc)
                            VALUES (?, ?, ?, ?)
                            """,
                            (migration.version, migration.name, migration.checksum, now_utc),
                        )
                except sqlite3.Error as exc:
                    raise SchemaMigrationError(
                        f"Failed applying migration v{migration.version} ({migration.name}): {exc}"
                    ) from exc

                applied_now.append(migration.version)

            return applied_now
        finally:
            conn.close()

    def get_applied_versions(self) -> List[Dict[str, str | int]]:
        """Return applied migration metadata ordered by version."""
        with self.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
            if not exists:
                return []
            rows = conn.execute(
                "SELECT version, name, checksum, applied_at_utc FROM schema_migrations ORDER BY version"
            ).fetchall()
            return [dict(r) for r in rows]

    def current_version(self) -> int:
        """Return highest applied schema version, or 0 if uninitialized."""
        applied = self.get_applied_versions()
        return int(applied[-1]["version"]) if applied else 0

    def list_tables(self) -> List[str]:
        """Return user table names present in the database."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            return [str(r["name"]) for r in rows]


def _split_sql_statements(sql: str) -> List[str]:
    """
    Split SQL script containing CREATE TABLE/INDEX/TRIGGER statements into individual
    executable SQL statements while preserving TRIGGER BEGIN ... END; blocks.
    """
    statements: List[str] = []
    buffer: List[str] = []
    in_trigger_body = False

    for raw_line in sql.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("--"):
            continue

        upper = stripped.upper()
        if upper.startswith("CREATE TRIGGER"):
            in_trigger_body = True

        buffer.append(raw_line)

        if in_trigger_body:
            if upper == "END;":
                statements.append("\n".join(buffer).strip())
                buffer = []
                in_trigger_body = False
        elif stripped.endswith(";"):
            statements.append("\n".join(buffer).strip())
            buffer = []

    if buffer:
        tail = "\n".join(buffer).strip()
        if tail:
            statements.append(tail)

    return statements
