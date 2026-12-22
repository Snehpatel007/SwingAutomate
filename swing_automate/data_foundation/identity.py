"""Explicit effective-dated identity resolution for ISIN aliases and symbol history."""

from __future__ import annotations

from datetime import date
import sqlite3
from typing import Optional

from swing_automate.data_foundation.database import DatabaseManager
from swing_automate.data_foundation.models import (
    IdentityResolution,
    MappingResolutionStatus,
)
from swing_automate.data_foundation.validators import parse_source_date, validate_isin


class IdentityResolver:
    """
    Resolves reported ISINs and exchange (symbol, series) pairs as of `as_of_date`.

    Strict design guarantees:
    - All resolution uses explicit database rows in `security_master`, `isin_lineage`,
      and `symbol_history` with half-open effective intervals `[effective_from, effective_to)`.
    - NEVER uses ISIN-prefix heuristics (e.g. `isin[:8]`) to guess aliases automatically.
    - Multiple active candidates on `as_of_date` always return `AMBIGUOUS_MANUAL_REVIEW`
      rather than selecting an arbitrary winner.
    """

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    def resolve_isin(
        self,
        reported_isin: str,
        as_of_date: date | str,
        *,
        conn: Optional[sqlite3.Connection] = None,
    ) -> IdentityResolution:
        """
        Resolve a reported ISIN string as of `as_of_date`.

        First validates ISO-6166 check digit, then checks effective-dated `isin_lineage`
        aliases, falling back only to exact `security_master.canonical_isin` matches.
        """
        normalized = validate_isin(reported_isin)
        as_of_iso = parse_source_date(as_of_date, field_name="as_of_date").isoformat()

        def _query(active_conn: sqlite3.Connection):
            lineage = active_conn.execute(
                """
                SELECT lineage_id, canonical_isin, mapping_status
                  FROM isin_lineage
                 WHERE old_isin = ?
                   AND effective_from <= ?
                   AND (effective_to IS NULL OR ? < effective_to)
                 ORDER BY effective_from DESC, lineage_id ASC
                """,
                (normalized, as_of_iso, as_of_iso),
            ).fetchall()
            master = None
            if not lineage:
                master = active_conn.execute(
                    "SELECT canonical_isin, isin_status FROM security_master WHERE canonical_isin = ?",
                    (normalized,),
                ).fetchone()
            return lineage, master

        if conn is not None:
            lineage_rows, master_row = _query(conn)
        else:
            with self.db_manager.connect() as owned_conn:
                lineage_rows, master_row = _query(owned_conn)

        if lineage_rows:
            targets = tuple(sorted({str(r["canonical_isin"]) for r in lineage_rows}))
            lineage_ids = tuple(str(r["lineage_id"]) for r in lineage_rows)
            statuses = {str(r["mapping_status"]) for r in lineage_rows}

            if len(targets) > 1 or MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW.value in statuses:
                return IdentityResolution(
                    status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
                    canonical_isin=None,
                    matched_isins=targets,
                    matched_lineage_ids=lineage_ids,
                    reason=f"Ambiguous explicit ISIN lineage matches for {normalized} on {as_of_iso}: {targets}",
                )
            if MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW.value in statuses:
                return IdentityResolution(
                    status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
                    canonical_isin=None,
                    matched_isins=targets,
                    matched_lineage_ids=lineage_ids,
                    reason=f"ISIN lineage marked UNRESOLVED_PENDING_REVIEW for {normalized} on {as_of_iso}",
                )
            return IdentityResolution(
                status=MappingResolutionStatus.RESOLVED,
                canonical_isin=targets[0],
                matched_isins=targets,
                matched_lineage_ids=lineage_ids,
                reason=f"Resolved via explicit ISIN lineage on {as_of_iso}",
            )

        if master_row is not None:
            return IdentityResolution(
                status=MappingResolutionStatus.RESOLVED,
                canonical_isin=str(master_row["canonical_isin"]),
                matched_isins=(str(master_row["canonical_isin"]),),
                reason=f"Exact match on security_master ({master_row['isin_status']})",
            )

        return IdentityResolution(
            status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
            canonical_isin=None,
            matched_isins=(),
            reason=(
                f"No exact security_master entry or active explicit isin_lineage row for "
                f"{normalized} on {as_of_iso} (prefix guessing forbidden)"
            ),
        )

    def resolve_symbol(
        self,
        symbol: str,
        series: Optional[str],
        as_of_date: date | str,
        *,
        conn: Optional[sqlite3.Connection] = None,
    ) -> IdentityResolution:
        """
        Resolve `(symbol, series)` as of `as_of_date` via half-open `[effective_from, effective_to)`
        windows in `symbol_history`.
        """
        clean_symbol = symbol.strip().upper()
        if not clean_symbol:
            return IdentityResolution(
                status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
                canonical_isin=None,
                reason="Empty symbol cannot be resolved",
            )
        clean_series = series.strip().upper() if series and series.strip() else None
        as_of_iso = parse_source_date(as_of_date, field_name="as_of_date").isoformat()

        def _query(active_conn: sqlite3.Connection):
            if clean_series is not None:
                return active_conn.execute(
                    """
                    SELECT history_id, canonical_isin, mapping_status
                      FROM symbol_history
                     WHERE symbol = ?
                       AND series = ?
                       AND effective_from <= ?
                       AND (effective_to IS NULL OR ? < effective_to)
                     ORDER BY effective_from DESC, history_id ASC
                    """,
                    (clean_symbol, clean_series, as_of_iso, as_of_iso),
                ).fetchall()
            return active_conn.execute(
                """
                SELECT history_id, canonical_isin, mapping_status
                  FROM symbol_history
                 WHERE symbol = ?
                   AND effective_from <= ?
                   AND (effective_to IS NULL OR ? < effective_to)
                 ORDER BY effective_from DESC, history_id ASC
                """,
                (clean_symbol, as_of_iso, as_of_iso),
            ).fetchall()

        if conn is not None:
            rows = _query(conn)
        else:
            with self.db_manager.connect() as owned_conn:
                rows = _query(owned_conn)

        if not rows:
            return IdentityResolution(
                status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
                canonical_isin=None,
                matched_isins=(),
                reason=f"No active symbol_history window for ({clean_symbol}, {clean_series}) on {as_of_iso}",
            )

        targets = tuple(sorted({str(r["canonical_isin"]) for r in rows}))
        history_ids = tuple(str(r["history_id"]) for r in rows)
        statuses = {str(r["mapping_status"]) for r in rows}

        if len(targets) > 1 or MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW.value in statuses:
            return IdentityResolution(
                status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
                canonical_isin=None,
                matched_isins=targets,
                matched_lineage_ids=history_ids,
                reason=(
                    f"Ambiguous symbol_history matches for ({clean_symbol}, {clean_series}) "
                    f"on {as_of_iso}: {targets}"
                ),
            )

        if MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW.value in statuses:
            return IdentityResolution(
                status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
                canonical_isin=None,
                matched_isins=targets,
                matched_lineage_ids=history_ids,
                reason=f"symbol_history marked UNRESOLVED_PENDING_REVIEW for {clean_symbol} on {as_of_iso}",
            )

        return IdentityResolution(
            status=MappingResolutionStatus.RESOLVED,
            canonical_isin=targets[0],
            matched_isins=targets,
            matched_lineage_ids=history_ids,
            reason=f"Resolved via symbol_history on {as_of_iso}",
        )

