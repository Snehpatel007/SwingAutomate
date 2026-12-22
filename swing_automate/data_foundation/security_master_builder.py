"""Phase 1: Cumulative Security Master, Effective-Dated Symbol History & Lineage Builder."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO, StringIO
import json
from typing import Dict, List, Optional, Sequence, Tuple
import uuid
import zipfile

from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    EntityLineageRecord,
    ISINLineageRecord,
    ISINStatus,
    IdentityExceptionRecord,
    MappingResolutionStatus,
    SecurityMasterRecord,
    SourceName,
    SymbolHistoryRecord,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import (
    parse_source_date,
    validate_isin,
    validate_no_duplicate_keys,
    validate_schema,
    validate_source_date,
)

# Series treated as core equity/SME instruments for exit-audit completeness checks.
CORE_EQUITY_SERIES = frozenset({"EQ", "BE", "BZ", "SM", "ST"})


@dataclass(frozen=True)
class BhavcopyIngestSummary:
    artifact_id: str
    logical_date: str
    source_name: SourceName
    total_rows: int
    unique_isins: int
    securities_created_or_updated: int
    symbol_intervals_created_or_updated: int
    ambiguous_symbol_claims: int
    invalid_isin_rows: int


@dataclass(frozen=True)
class SymbolChangeIngestSummary:
    artifact_id: str
    total_rows: int
    corroborated_transitions: int
    pre_coverage_corroborated: int
    ambiguous_rows: int
    unresolved_rows: int


@dataclass(frozen=True)
class DelistedIngestSummary:
    artifact_id: str
    total_rows: int
    matched_delisted: int
    ambiguous_rows: int
    unmatched_informational_rows: int


def _decode_text_preserving_legacy(raw_bytes: bytes) -> str:
    """Decode CSV payload preferring UTF-8 with BOM, falling back safely to CP1252 (e.g. delisted.csv)."""
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw_bytes.decode("cp1252", errors="replace")


def _extract_csv_text(raw_bytes: bytes, filename: str) -> str:
    """Extract CSV text from either a single-entry ZIP archive or raw CSV bytes."""
    if filename.lower().endswith(".zip") or raw_bytes[:2] == b"PK":
        with zipfile.ZipFile(BytesIO(raw_bytes)) as zf:
            csv_members = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if len(csv_members) != 1:
                raise ValueError(
                    f"Expected exactly 1 CSV member in Bhavcopy ZIP {filename!r}, found {csv_members}"
                )
            with zf.open(csv_members[0]) as member:
                return _decode_text_preserving_legacy(member.read())
    return _decode_text_preserving_legacy(raw_bytes)


def _deterministic_exc_id(kind: str, *parts: Optional[str]) -> str:
    key = "|".join(p or "" for p in (kind, *parts))
    return f"exc_{uuid.uuid5(uuid.NAMESPACE_URL, key).hex[:24]}"


class CumulativeSecurityMasterBuilder:
    """
    Builds cumulative canonical ISIN-keyed `security_master`, effective-dated `symbol_history`,
    `entity_lineage`, and `identity_resolution_exceptions` without ingesting bulk OHLCV.
    """

    PARSER_VERSION = "p1_sec_master_v1"

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def ingest_bhavcopy_bytes(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str,
        source_url: str,
        source_name: Optional[SourceName] = None,
        http_status: int = 200,
    ) -> BhavcopyIngestSummary:
        """
        Store immutable Bhavcopy artifact and extract cumulative ISIN + (Symbol, Series) identity.

        Strictly validates schema and internal date against `logical_date`; invalid payloads
        are quarantined and rejected before mutating `security_master`.
        Does NOT write price bars into `raw_daily_ohlcv`.
        """
        expected_dt = parse_source_date(logical_date, field_name="logical_date")
        expected_iso = expected_dt.isoformat()

        detected_source = source_name
        if detected_source is None:
            detected_source = (
                SourceName.NSE_BHAVCOPY_UDIFF
                if expected_iso >= "2024-07-08" or "BhavCopy_NSE_CM" in filename
                else SourceName.NSE_BHAVCOPY_LEGACY
            )
        schema_version = (
            "udiff_v1" if detected_source == SourceName.NSE_BHAVCOPY_UDIFF else "pre_udiff_v1"
        )

        # Parse & validate before activating in manifest; quarantine on validation error.
        try:
            csv_text = _extract_csv_text(raw_bytes, filename)
            reader = csv.reader(StringIO(csv_text))
            header = next(reader, None)
            if header is None:
                raise ValueError(f"Empty Bhavcopy CSV: {filename!r}")
            normalized_cols = validate_schema(
                detected_source,
                header,
                schema_version=schema_version,
            )

            rows = list(csv.reader(StringIO(csv_text)))
            # Use DictReader over raw CSV text matching normalized columns safely
            raw_headers = rows[0]
            dict_rows: List[Dict[str, str]] = []
            for raw_row in rows[1:]:
                if not any(cell.strip() for cell in raw_row):
                    continue
                rec = {
                    (raw_headers[idx].strip() if idx < len(raw_headers) else f"_extra_{idx}"): val.strip()
                    for idx, val in enumerate(raw_row)
                }
                dict_rows.append(rec)

            is_udiff = detected_source == SourceName.NSE_BHAVCOPY_UDIFF
            date_col = "TradDt" if is_udiff else "TIMESTAMP"
            sym_col = "TckrSymb" if is_udiff else "SYMBOL"
            ser_col = "SctySrs" if is_udiff else "SERIES"
            id_col = "FinInstrmId" if is_udiff else None
            name_col = "FinInstrmNm" if is_udiff else None

            if not dict_rows:
                raise ValueError(f"Bhavcopy contains 0 data rows: {filename!r}")

            for sample_row in dict_rows:
                validate_source_date(sample_row.get(date_col, ""), expected_dt, field_name=date_col)
        except Exception as exc:
            self.repo.vault.quarantine_artifact(
                source_name=detected_source,
                dataset_type="bhavcopy_identity_source",
                logical_date=expected_iso,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version=schema_version,
                parser_version=self.PARSER_VERSION,
                rejection_reason=str(exc),
                http_status=http_status,
            )
            raise

        manifest = self.repo.vault.store_raw_artifact(
            source_name=detected_source,
            dataset_type="bhavcopy_identity_source",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version=schema_version,
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        # Deduplicate valid rows keyed on (ISIN, SERIES) within one trading date
        parsed_entries: List[Tuple[str, str, str, Optional[str], str]] = []
        invalid_isin_rows = 0
        now_utc = datetime.now(timezone.utc).isoformat()

        for row in dict_rows:
            raw_isin = row.get("ISIN", "").strip()
            sym = row.get(sym_col, "").strip().upper()
            ser = row.get(ser_col, "").strip().upper()
            if not raw_isin or not sym or not ser:
                invalid_isin_rows += 1
                continue
            try:
                canon_isin = validate_isin(raw_isin)
            except Exception as isin_exc:
                invalid_isin_rows += 1
                self.repo.record_identity_exception(
                    IdentityExceptionRecord(
                        exception_id=_deterministic_exc_id("INVALID_ISIN_IN_BHAVCOPY", expected_iso, sym, ser, raw_isin),
                        exception_kind="INVALID_ISIN_IN_BHAVCOPY",
                        source_name=detected_source.value,
                        logical_date=expected_iso,
                        symbol=sym,
                        series=ser,
                        reported_isin=raw_isin,
                        details_json=json.dumps({"error": str(isin_exc), "file": filename}),
                        resolution_status="UNRESOLVED",
                        artifact_id=manifest.artifact_id,
                        created_at_utc=now_utc,
                    )
                )
                continue

            fin_id = row.get(id_col, "").strip() or None if id_col else None
            cname = row.get(name_col, "").strip() if name_col else ""
            parsed_entries.append((canon_isin, sym, ser, fin_id, cname))

        validate_no_duplicate_keys(
            parsed_entries,
            lambda e: (e[0], e[2]),
            context=f"bhavcopy_identity:{expected_iso}",
        )

        # Group series by ISIN so one security_master row summarizes primary series deterministically
        by_isin: Dict[str, List[Tuple[str, str, Optional[str], str]]] = {}
        today_sym_ser_isins: Dict[Tuple[str, str], set[str]] = {}
        for canon_isin, sym, ser, fin_id, cname in parsed_entries:
            by_isin.setdefault(canon_isin, []).append((sym, ser, fin_id, cname))
            today_sym_ser_isins.setdefault((sym, ser), set()).add(canon_isin)

        sec_count = 0
        hist_count = 0
        ambig_count = 0

        with self.repo.db.connect() as conn:
            for canon_isin, obs_list in sorted(by_isin.items()):
                # Pick canonical primary series precedence: EQ > BE > SM > BZ > first alphabetical
                priority = {"EQ": 0, "BE": 1, "SM": 2, "BZ": 3}
                chosen_sym, chosen_ser, chosen_fin_id, chosen_cname = min(
                    obs_list, key=lambda x: (priority.get(x[1], 99), x[1], x[0])
                )
                existing = conn.execute(
                    "SELECT current_symbol, company_name, primary_series, isin_status, "
                    "listing_date, delisting_date, delisting_reason, successor_isin, is_etf, "
                    "first_seen_bhav_date, last_seen_bhav_date, fin_instrm_id "
                    "FROM security_master WHERE canonical_isin = ?",
                    (canon_isin,),
                ).fetchone()

                if existing is None:
                    is_etf = 1 if ("ETF" in chosen_cname.upper() or chosen_cname.upper().startswith("NIFTY")) else 0
                    conn.execute(
                        """
                        INSERT INTO security_master (
                            canonical_isin, fin_instrm_id, current_symbol, company_name,
                            primary_series, isin_status, is_etf,
                            first_seen_bhav_date, last_seen_bhav_date, source_artifact_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            canon_isin,
                            chosen_fin_id,
                            chosen_sym,
                            chosen_cname or chosen_sym,
                            chosen_ser,
                            ISINStatus.ACTIVE.value,
                            is_etf,
                            expected_iso,
                            expected_iso,
                            manifest.artifact_id,
                        ),
                    )
                else:
                    prev_first = existing["first_seen_bhav_date"]
                    prev_last = existing["last_seen_bhav_date"]
                    new_first = min(prev_first, expected_iso) if prev_first else expected_iso
                    new_last = max(prev_last, expected_iso) if prev_last else expected_iso

                    # Preserve latest-observed symbol/series/fin_instrm_id when expected_iso >= prev_last
                    is_newer_or_equal = prev_last is None or expected_iso >= prev_last
                    upd_sym = chosen_sym if is_newer_or_equal else str(existing["current_symbol"])
                    upd_ser = chosen_ser if is_newer_or_equal else str(existing["primary_series"])
                    upd_fin = chosen_fin_id or existing["fin_instrm_id"]
                    upd_cname = (
                        chosen_cname
                        if chosen_cname and existing["company_name"] == existing["current_symbol"]
                        else str(existing["company_name"])
                    )
                    conn.execute(
                        """
                        UPDATE security_master
                           SET fin_instrm_id        = ?,
                               current_symbol       = ?,
                               company_name         = ?,
                               primary_series       = ?,
                               first_seen_bhav_date = ?,
                               last_seen_bhav_date  = ?,
                               source_artifact_id   = ?
                         WHERE canonical_isin = ?
                        """,
                        (
                            upd_fin,
                            upd_sym,
                            upd_cname,
                            upd_ser,
                            new_first,
                            new_last,
                            manifest.artifact_id,
                            canon_isin,
                        ),
                    )
                sec_count += 1

                for sym, ser, _, _ in obs_list:
                    today_claimants = today_sym_ser_isins[(sym, ser)]
                    if len(today_claimants) == 1:
                        self._close_sequential_prior_isin_takeover(
                            conn=conn,
                            new_isin=canon_isin,
                            symbol=sym,
                            series=ser,
                            trade_date_iso=expected_iso,
                            artifact_id=manifest.artifact_id,
                        )

                    hist_count += self._update_symbol_history_from_bhav(
                        conn=conn,
                        canonical_isin=canon_isin,
                        symbol=sym,
                        series=ser,
                        trade_date_iso=expected_iso,
                        artifact_id=manifest.artifact_id,
                    )

                    # Flag any distinct active ISIN claiming the exact same (symbol, series, trade_date)
                    conflicts = conn.execute(
                        """
                        SELECT DISTINCT canonical_isin
                          FROM symbol_history
                         WHERE symbol = ?
                           AND series = ?
                           AND effective_from <= ?
                           AND (effective_to IS NULL OR ? < effective_to)
                        """,
                        (sym, ser, expected_iso, expected_iso),
                    ).fetchall()
                    if len(conflicts) > 1:
                        ambig_count += 1
                        isins = sorted(str(c["canonical_isin"]) for c in conflicts)
                        conn.execute(
                            """
                            INSERT INTO identity_resolution_exceptions (
                                exception_id, exception_kind, source_name, logical_date,
                                symbol, series, reported_isin, company_name, details_json,
                                resolution_status, resolved_isin, artifact_id, created_at_utc
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'AMBIGUOUS', NULL, ?, ?)
                            ON CONFLICT(exception_id) DO UPDATE SET
                                details_json = excluded.details_json
                            """,
                            (
                                _deterministic_exc_id("AMBIGUOUS_SYMBOL_SERIES_CLAIM", expected_iso, sym, ser),
                                "AMBIGUOUS_SYMBOL_SERIES_CLAIM",
                                detected_source.value,
                                expected_iso,
                                sym,
                                ser,
                                canon_isin,
                                None,
                                json.dumps({"conflicting_isins": isins}),
                                manifest.artifact_id,
                                now_utc,
                            ),
                        )

            conn.commit()

        self.repo.vault.update_ingestion_status(manifest.artifact_id, ArtifactIngestionStatus.INGESTED)
        return BhavcopyIngestSummary(
            artifact_id=manifest.artifact_id,
            logical_date=expected_iso,
            source_name=detected_source,
            total_rows=len(dict_rows),
            unique_isins=len(by_isin),
            securities_created_or_updated=sec_count,
            symbol_intervals_created_or_updated=hist_count,
            ambiguous_symbol_claims=ambig_count,
            invalid_isin_rows=invalid_isin_rows,
        )

    def _close_sequential_prior_isin_takeover(
        self,
        *,
        conn,
        new_isin: str,
        symbol: str,
        series: str,
        trade_date_iso: str,
        artifact_id: str,
    ) -> None:
        """
        Handle sequential ISIN migrations on NSE (e.g., face-value split issuing a new ISIN
        for the exact same Symbol & Series after the old ISIN stopped trading).

        Only closes an older different ISIN's interval when its last_seen_bhav_date is
        strictly < `trade_date_iso`, guaranteeing true concurrent same-date dual claims remain
        AMBIGUOUS.
        """
        prior_rows = conn.execute(
            """
            SELECT sh.history_id, sh.canonical_isin, sm.last_seen_bhav_date, sm.primary_series, sm.isin_status
              FROM symbol_history sh
              JOIN security_master sm ON sm.canonical_isin = sh.canonical_isin
             WHERE sh.symbol = ?
               AND sh.series = ?
               AND sh.canonical_isin != ?
               AND sh.effective_from < ?
               AND (sh.effective_to IS NULL OR sh.effective_to > ?)
            """,
            (symbol, series, new_isin, trade_date_iso, trade_date_iso),
        ).fetchall()

        for pr in prior_rows:
            old_last = pr["last_seen_bhav_date"]
            if old_last is None or str(old_last) >= trade_date_iso:
                continue
            old_isin = str(pr["canonical_isin"])
            conn.execute(
                """
                UPDATE symbol_history
                   SET effective_to = ?,
                       change_reason = 'SYMBOL_REASSIGNED_ISIN_MIGRATION',
                       source_artifact_id = ?
                 WHERE history_id = ?
                """,
                (trade_date_iso, artifact_id, str(pr["history_id"])),
            )
            if str(pr["primary_series"]) == series and str(pr["isin_status"]) == ISINStatus.ACTIVE.value:
                conn.execute(
                    """
                    UPDATE security_master
                       SET isin_status = ?,
                           delisting_date = ?,
                           delisting_reason = 'ISIN_MIGRATION',
                           successor_isin = ?
                     WHERE canonical_isin = ?
                    """,
                    (ISINStatus.MIGRATED_SUPERSEDED.value, trade_date_iso, new_isin, old_isin),
                )
            lin_id = f"elin_{uuid.uuid5(uuid.NAMESPACE_URL, f'ISIN_MIG|{old_isin}|{new_isin}|{symbol}|{trade_date_iso}').hex[:20]}"
            conn.execute(
                """
                INSERT INTO entity_lineage (
                    lineage_id, parent_isin, child_isin, lineage_type,
                    old_symbol, new_symbol, effective_date, circular_ref, source_artifact_id
                ) VALUES (?, ?, ?, 'ISIN_MIGRATION', ?, ?, ?, 'BHAVCOPY_SEQUENTIAL_ISIN_TAKEOVER', ?)
                ON CONFLICT(parent_isin, child_isin, lineage_type, effective_date, old_symbol, new_symbol)
                DO NOTHING
                """,
                (lin_id, old_isin, new_isin, symbol, symbol, trade_date_iso, artifact_id),
            )

    def _update_symbol_history_from_bhav(
        self,
        *,
        conn,
        canonical_isin: str,
        symbol: str,
        series: str,
        trade_date_iso: str,
        artifact_id: str,
    ) -> int:
        """
        Maintain non-overlapping chronological half-open `[effective_from, effective_to)` intervals
        for `(canonical_isin, series)` as new Bhavcopy snapshots are ingested.
        """
        rows = conn.execute(
            """
            SELECT * FROM symbol_history
             WHERE canonical_isin = ? AND series = ?
             ORDER BY effective_from ASC
            """,
            (canonical_isin, series),
        ).fetchall()

        # Check if trade_date already lies inside an existing matching (symbol, series) interval
        for r in rows:
            eff_from = str(r["effective_from"])
            eff_to = r["effective_to"]
            if str(r["symbol"]) == symbol and eff_from <= trade_date_iso and (eff_to is None or trade_date_iso < str(eff_to)):
                return 0

        # If backfill date strictly precedes earliest row and matches its symbol, extend backwards
        if rows:
            earliest = rows[0]
            if trade_date_iso < str(earliest["effective_from"]) and str(earliest["symbol"]) == symbol:
                conn.execute(
                    """
                    UPDATE symbol_history
                       SET effective_from = ?,
                           source_artifact_id = ?
                     WHERE history_id = ?
                    """,
                    (trade_date_iso, artifact_id, str(earliest["history_id"])),
                )
                return 1

        # If there is an open interval on an older symbol before trade_date, close it at trade_date
        for r in reversed(rows):
            if r["effective_to"] is None and str(r["effective_from"]) < trade_date_iso:
                if str(r["symbol"]) != symbol:
                    conn.execute(
                        """
                        UPDATE symbol_history
                           SET effective_to = ?,
                               change_reason = ?,
                               source_artifact_id = ?
                         WHERE history_id = ?
                        """,
                        (
                            trade_date_iso,
                            "SYMBOL_SUPERSEDED_BY_BHAVCOPY",
                            artifact_id,
                            str(r["history_id"]),
                        ),
                    )
                break

        # Insert new interval; if a later interval exists for another symbol, cap effective_to cleanly
        next_later = None
        for r in rows:
            if str(r["effective_from"]) > trade_date_iso:
                next_later = str(r["effective_from"])
                break

        hist_id = f"sh_{uuid.uuid5(uuid.NAMESPACE_URL, f'{canonical_isin}|{symbol}|{series}|{trade_date_iso}').hex[:20]}"
        conn.execute(
            """
            INSERT INTO symbol_history (
                history_id, canonical_isin, symbol, series,
                effective_from, effective_to, change_reason, circular_ref,
                mapping_status, source_artifact_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(canonical_isin, symbol, series, effective_from) DO UPDATE SET
                effective_to = COALESCE(excluded.effective_to, symbol_history.effective_to),
                source_artifact_id = excluded.source_artifact_id
            """,
            (
                hist_id,
                canonical_isin,
                symbol,
                series,
                trade_date_iso,
                next_later,
                "BHAVCOPY_OBSERVATION",
                None,
                MappingResolutionStatus.RESOLVED.value,
                artifact_id,
            ),
        )
        return 1

    def ingest_equity_l_bytes(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str = "EQUITY_L.csv",
        source_url: str = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
        http_status: int = 200,
    ) -> Tuple[str, int]:
        """
        Enrich `security_master` with `EQUITY_L.csv` listing dates and official names.

        NEVER deletes or deactivates merged/delisted securities absent from `EQUITY_L.csv`.
        """
        expected_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        csv_text = _decode_text_preserving_legacy(raw_bytes)
        reader = csv.reader(StringIO(csv_text))
        header = next(reader, None)
        if header is None:
            raise ValueError("Empty EQUITY_L.csv")
        norm_cols = validate_schema(SourceName.NSE_EQUITY_L, header, schema_version="equity_l_v1")

        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_EQUITY_L,
            dataset_type="equity_master_list",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="equity_l_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        updated = 0
        with self.repo.db.connect() as conn:
            for raw_row in reader:
                if not any(cell.strip() for cell in raw_row):
                    continue
                rec = {norm_cols[i]: raw_row[i].strip() for i in range(min(len(norm_cols), len(raw_row)))}
                isin_raw = rec.get("ISIN NUMBER", "")
                if not isin_raw:
                    continue
                canon_isin = validate_isin(isin_raw)
                sym = rec["SYMBOL"].upper()
                ser = rec["SERIES"].upper()
                cname = rec["NAME OF COMPANY"]
                list_dt = parse_source_date(rec["DATE OF LISTING"], field_name="DATE OF LISTING").isoformat()
                is_etf = 1 if ("ETF" in cname.upper() or "EXCHANGE TRADED" in cname.upper()) else 0

                existing = conn.execute(
                    "SELECT canonical_isin, last_seen_bhav_date FROM security_master WHERE canonical_isin = ?",
                    (canon_isin,),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO security_master (
                            canonical_isin, current_symbol, company_name, primary_series,
                            isin_status, listing_date, is_etf, source_artifact_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            canon_isin,
                            sym,
                            cname,
                            ser,
                            ISINStatus.ACTIVE.value,
                            list_dt,
                            is_etf,
                            manifest.artifact_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE security_master
                           SET company_name = ?,
                               listing_date = ?,
                               is_etf       = ?
                         WHERE canonical_isin = ?
                        """,
                        (cname, list_dt, is_etf, canon_isin),
                    )
                updated += 1
            conn.commit()

        self.repo.vault.update_ingestion_status(manifest.artifact_id, ArtifactIngestionStatus.INGESTED)
        return manifest.artifact_id, updated

    def ingest_symbolchange_bytes(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str = "symbolchange.csv",
        source_url: str = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv",
        http_status: int = 200,
    ) -> SymbolChangeIngestSummary:
        """
        Process `symbolchange.csv` strictly as SUPPORTING EVIDENCE.

        - Never invents ISINs when symbols are absent from `security_master`.
        - Corroborates exact `effective_date` boundaries when both `OLD SYMBOL` and `NEW SYMBOL`
          map cleanly to the same single Bhavcopy-derived `canonical_isin`.
        - Flags unmatched or ambiguous rows explicitly in `identity_resolution_exceptions`.
        """
        expected_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        csv_text = _decode_text_preserving_legacy(raw_bytes)
        reader = csv.reader(StringIO(csv_text))
        header = next(reader, None)
        if header is None:
            raise ValueError("Empty symbolchange.csv")
        norm_cols = validate_schema(SourceName.NSE_SYMBOLCHANGE, header, schema_version="symbolchange_v1")

        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_SYMBOLCHANGE,
            dataset_type="symbol_change_register",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="symbolchange_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        now_utc = datetime.now(timezone.utc).isoformat()
        total_rows = 0
        corroborated = 0
        pre_coverage = 0
        ambiguous = 0
        unresolved = 0

        with self.repo.db.connect() as conn:
            for raw_row in reader:
                if not any(cell.strip() for cell in raw_row):
                    continue
                rec = {norm_cols[i]: raw_row[i].strip() for i in range(min(len(norm_cols), len(raw_row)))}
                old_sym = rec["OLD SYMBOL"].upper()
                new_sym = rec["NEW SYMBOL"].upper()
                cname = rec["NAME OF THE COMPANY"]
                eff_iso = parse_source_date(rec["EFFECTIVE DATE"], field_name="EFFECTIVE DATE").isoformat()
                total_rows += 1

                if not old_sym or not new_sym:
                    unresolved += 1
                    continue

                old_isins = {
                    str(r["canonical_isin"])
                    for r in conn.execute(
                        "SELECT DISTINCT canonical_isin FROM symbol_history WHERE symbol = ?",
                        (old_sym,),
                    ).fetchall()
                }
                new_isins = {
                    str(r["canonical_isin"])
                    for r in conn.execute(
                        "SELECT DISTINCT canonical_isin FROM symbol_history WHERE symbol = ?",
                        (new_sym,),
                    ).fetchall()
                } | {
                    str(r["canonical_isin"])
                    for r in conn.execute(
                        "SELECT DISTINCT canonical_isin FROM security_master WHERE current_symbol = ?",
                        (new_sym,),
                    ).fetchall()
                }

                shared = old_isins & new_isins
                if len(shared) == 1 and len(old_isins) == 1 and len(new_isins) == 1:
                    canon_isin = next(iter(shared))
                    self._corroborate_symbol_transition(
                        conn=conn,
                        canonical_isin=canon_isin,
                        old_symbol=old_sym,
                        new_symbol=new_sym,
                        effective_date=eff_iso,
                        artifact_id=manifest.artifact_id,
                    )
                    corroborated += 1
                elif len(old_isins) > 1 or len(new_isins) > 1 or (old_isins and new_isins and old_isins != new_isins):
                    ambiguous += 1
                    self._upsert_exc_in_conn(
                        conn=conn,
                        exc=IdentityExceptionRecord(
                            exception_id=_deterministic_exc_id("SYMBOLCHANGE_AMBIGUOUS", old_sym, new_sym, eff_iso),
                            exception_kind="SYMBOLCHANGE_AMBIGUOUS",
                            source_name=SourceName.NSE_SYMBOLCHANGE.value,
                            logical_date=eff_iso,
                            symbol=f"{old_sym}->{new_sym}",
                            company_name=cname,
                            details_json=json.dumps({
                                "old_isins": sorted(old_isins),
                                "new_isins": sorted(new_isins),
                                "effective_date": eff_iso,
                            }),
                            resolution_status="AMBIGUOUS",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        ),
                    )
                elif not old_isins and len(new_isins) == 1:
                    # e.g. IDFCBANK -> IDFCFIRSTB (2019-01-16) occurring before Bhavcopy start window
                    canon_isin = next(iter(new_isins))
                    pre_coverage += 1
                    lin_id = f"elin_{uuid.uuid5(uuid.NAMESPACE_URL, f'{canon_isin}|{old_sym}|{new_sym}|{eff_iso}').hex[:20]}"
                    conn.execute(
                        """
                        INSERT INTO entity_lineage (
                            lineage_id, parent_isin, child_isin, lineage_type,
                            old_symbol, new_symbol, effective_date, circular_ref, source_artifact_id
                        ) VALUES (?, ?, ?, 'SYMBOL_CHANGE', ?, ?, ?, ?, ?)
                        ON CONFLICT(parent_isin, child_isin, lineage_type, effective_date, old_symbol, new_symbol)
                        DO NOTHING
                        """,
                        (
                            lin_id,
                            canon_isin,
                            canon_isin,
                            old_sym,
                            new_sym,
                            eff_iso,
                            f"symbolchange.csv:{eff_iso}",
                            manifest.artifact_id,
                        ),
                    )
                else:
                    unresolved += 1
                    self._upsert_exc_in_conn(
                        conn=conn,
                        exc=IdentityExceptionRecord(
                            exception_id=_deterministic_exc_id("SYMBOLCHANGE_UNMATCHED", old_sym, new_sym, eff_iso),
                            exception_kind="SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER",
                            source_name=SourceName.NSE_SYMBOLCHANGE.value,
                            logical_date=eff_iso,
                            symbol=f"{old_sym}->{new_sym}",
                            company_name=cname,
                            details_json=json.dumps({
                                "old_symbol": old_sym,
                                "new_symbol": new_sym,
                                "effective_date": eff_iso,
                                "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master",
                            }),
                            resolution_status="UNRESOLVED",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        ),
                    )
            conn.commit()

        self.repo.vault.update_ingestion_status(manifest.artifact_id, ArtifactIngestionStatus.INGESTED)
        return SymbolChangeIngestSummary(
            artifact_id=manifest.artifact_id,
            total_rows=total_rows,
            corroborated_transitions=corroborated,
            pre_coverage_corroborated=pre_coverage,
            ambiguous_rows=ambiguous,
            unresolved_rows=unresolved,
        )

    def _corroborate_symbol_transition(
        self,
        *,
        conn,
        canonical_isin: str,
        old_symbol: str,
        new_symbol: str,
        effective_date: str,
        artifact_id: str,
    ) -> None:
        """Align `[from, to)` transition boundaries using verified symbolchange effective_date."""
        old_rows = conn.execute(
            """
            SELECT * FROM symbol_history
             WHERE canonical_isin = ? AND symbol = ?
             ORDER BY effective_from ASC
            """,
            (canonical_isin, old_symbol),
        ).fetchall()
        new_rows = conn.execute(
            """
            SELECT * FROM symbol_history
             WHERE canonical_isin = ? AND symbol = ?
             ORDER BY effective_from ASC
            """,
            (canonical_isin, new_symbol),
        ).fetchall()

        circular_ref = f"symbolchange.csv:{effective_date}"
        for r in old_rows:
            if str(r["effective_from"]) < effective_date:
                conn.execute(
                    """
                    UPDATE symbol_history
                       SET effective_to = ?,
                           change_reason = 'SYMBOLCHANGE_CORROBORATED',
                           circular_ref = ?
                     WHERE history_id = ?
                    """,
                    (effective_date, circular_ref, str(r["history_id"])),
                )
        for r in new_rows:
            cur_to = r["effective_to"]
            if (cur_to is None or effective_date < str(cur_to)) and str(r["effective_from"]) >= effective_date:
                conn.execute(
                    """
                    UPDATE symbol_history
                       SET effective_from = ?,
                           change_reason = 'SYMBOLCHANGE_CORROBORATED',
                           circular_ref = ?
                     WHERE history_id = ?
                    """,
                    (effective_date, circular_ref, str(r["history_id"])),
                )

        lin_id = f"elin_{uuid.uuid5(uuid.NAMESPACE_URL, f'{canonical_isin}|{old_symbol}|{new_symbol}|{effective_date}').hex[:20]}"
        conn.execute(
            """
            INSERT INTO entity_lineage (
                lineage_id, parent_isin, child_isin, lineage_type,
                old_symbol, new_symbol, effective_date, circular_ref, source_artifact_id
            ) VALUES (?, ?, ?, 'SYMBOL_CHANGE', ?, ?, ?, ?, ?)
            ON CONFLICT(parent_isin, child_isin, lineage_type, effective_date, old_symbol, new_symbol)
            DO NOTHING
            """,
            (lin_id, canonical_isin, canonical_isin, old_symbol, new_symbol, effective_date, circular_ref, artifact_id),
        )

    def ingest_delisted_bytes(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str = "delisted.csv",
        source_url: str = "https://nsearchives.nseindia.com/content/equities/delisted.csv",
        http_status: int = 200,
    ) -> DelistedIngestSummary:
        """
        Process `delisted.csv` safely (CP1252-compatible) against `security_master`.

        Refuses to fabricate ISINs for legacy/unknown delisted tickers; matches only unambiguous
        entries found via `symbol_history` / `security_master`.
        """
        expected_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        csv_text = _decode_text_preserving_legacy(raw_bytes)
        reader = csv.reader(StringIO(csv_text))
        header = next(reader, None)
        if header is None:
            raise ValueError("Empty delisted.csv")
        norm_cols = validate_schema(SourceName.NSE_DELISTED, header, schema_version="delisted_v1")

        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_DELISTED,
            dataset_type="delisted_equities_register",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="delisted_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        now_utc = datetime.now(timezone.utc).isoformat()
        total = 0
        matched = 0
        ambiguous = 0
        informational = 0

        with self.repo.db.connect() as conn:
            for raw_row in reader:
                if not any(cell.strip() for cell in raw_row):
                    continue
                rec = {norm_cols[i]: raw_row[i].strip() for i in range(min(len(norm_cols), len(raw_row)))}
                sym = rec["Symbol"].upper()
                comp = rec["Company"]
                del_raw = rec["Delisted Date"]
                dtype = rec["Type of Delisting"]
                total += 1
                try:
                    del_iso = self._parse_delisted_date(del_raw)
                except ValueError:
                    del_iso = del_raw

                candidates = {
                    str(r["canonical_isin"])
                    for r in conn.execute(
                        "SELECT DISTINCT canonical_isin FROM symbol_history WHERE symbol = ?",
                        (sym,),
                    ).fetchall()
                }
                if len(candidates) == 1:
                    canon_isin = next(iter(candidates))
                    conn.execute(
                        """
                        UPDATE security_master
                           SET isin_status = ?,
                               delisting_date = ?,
                               delisting_reason = ?
                         WHERE canonical_isin = ?
                        """,
                        (ISINStatus.DELISTED_EXTINCT.value, del_iso, dtype or "DELISTED", canon_isin),
                    )
                    conn.execute(
                        """
                        UPDATE symbol_history
                           SET effective_to = COALESCE(effective_to, ?)
                         WHERE canonical_isin = ? AND symbol = ? AND effective_to IS NULL AND effective_from < ?
                        """,
                        (del_iso, canon_isin, sym, del_iso),
                    )
                    matched += 1
                elif len(candidates) > 1:
                    ambiguous += 1
                    self._upsert_exc_in_conn(
                        conn=conn,
                        exc=IdentityExceptionRecord(
                            exception_id=_deterministic_exc_id("DELISTED_AMBIGUOUS", sym, str(del_iso)),
                            exception_kind="DELISTED_AMBIGUOUS_SYMBOL",
                            source_name=SourceName.NSE_DELISTED.value,
                            logical_date=str(del_iso),
                            symbol=sym,
                            company_name=comp,
                            details_json=json.dumps({"candidates": sorted(candidates), "type": dtype}),
                            resolution_status="AMBIGUOUS",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        ),
                    )
                else:
                    informational += 1
                    self._upsert_exc_in_conn(
                        conn=conn,
                        exc=IdentityExceptionRecord(
                            exception_id=_deterministic_exc_id("DELISTED_NOT_IN_MASTER", sym, str(del_iso)),
                            exception_kind="DELISTED_OUTSIDE_BHAVCOPY_COVERAGE",
                            source_name=SourceName.NSE_DELISTED.value,
                            logical_date=str(del_iso),
                            symbol=sym,
                            company_name=comp,
                            details_json=json.dumps({"delisted_date": str(del_iso), "type": dtype}),
                            resolution_status="INFORMATIONAL",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        ),
                    )
            conn.commit()

        self.repo.vault.update_ingestion_status(manifest.artifact_id, ArtifactIngestionStatus.INGESTED)
        return DelistedIngestSummary(
            artifact_id=manifest.artifact_id,
            total_rows=total,
            matched_delisted=matched,
            ambiguous_rows=ambiguous,
            unmatched_informational_rows=informational,
        )

    def apply_verified_merger_or_delisting(
        self,
        *,
        extinct_isin: str,
        effective_exit_date: str,
        exit_reason: str,
        circular_ref: str,
        artifact_id: str,
        successor_isin: Optional[str] = None,
    ) -> None:
        """
        Apply a verified merger or delisting notice without deleting the extinct security.

        Closes open symbol_history intervals at `effective_exit_date`, preserves historical
        lookup integrity prior to exit, and records `entity_lineage` when `successor_isin` exists.
        """
        extinct = validate_isin(extinct_isin)
        exit_iso = parse_source_date(effective_exit_date, field_name="effective_exit_date").isoformat()
        succ = validate_isin(successor_isin) if successor_isin else None
        new_status = ISINStatus.MERGED_EXTINCT if succ is not None else ISINStatus.DELISTED_EXTINCT

        with self.repo.db.connect() as conn:
            row = conn.execute(
                "SELECT canonical_isin, current_symbol FROM security_master WHERE canonical_isin = ?",
                (extinct,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown extinct_isin in security_master: {extinct!r}")
            extinct_sym = str(row["current_symbol"])

            conn.execute(
                """
                UPDATE security_master
                   SET isin_status = ?,
                       delisting_date = ?,
                       delisting_reason = ?,
                       successor_isin = COALESCE(?, successor_isin)
                 WHERE canonical_isin = ?
                """,
                (new_status.value, exit_iso, exit_reason, succ, extinct),
            )
            conn.execute(
                """
                UPDATE symbol_history
                   SET effective_to = ?,
                       change_reason = ?,
                       circular_ref = ?
                 WHERE canonical_isin = ?
                   AND (effective_to IS NULL OR effective_to > ?)
                   AND effective_from < ?
                """,
                (exit_iso, exit_reason, circular_ref, extinct, exit_iso, exit_iso),
            )
            if succ is not None:
                succ_row = conn.execute(
                    "SELECT current_symbol FROM security_master WHERE canonical_isin = ?",
                    (succ,),
                ).fetchone()
                succ_sym = str(succ_row["current_symbol"]) if succ_row else None
                lin_id = f"elin_{uuid.uuid5(uuid.NAMESPACE_URL, f'MERGER|{extinct}|{succ}|{exit_iso}').hex[:20]}"
                conn.execute(
                    """
                    INSERT INTO entity_lineage (
                        lineage_id, parent_isin, child_isin, lineage_type,
                        old_symbol, new_symbol, effective_date, circular_ref, source_artifact_id
                    ) VALUES (?, ?, ?, 'MERGER_ABSORPTION', ?, ?, ?, ?, ?)
                    ON CONFLICT(parent_isin, child_isin, lineage_type, effective_date, old_symbol, new_symbol)
                    DO UPDATE SET
                        circular_ref = excluded.circular_ref,
                        source_artifact_id = excluded.source_artifact_id
                    """,
                    (lin_id, extinct, succ, extinct_sym, succ_sym, exit_iso, circular_ref, artifact_id),
                )
            conn.commit()

    def audit_unexplained_equity_exits(self, *, latest_bhav_date: str) -> int:
        """
        Detect core-equity Bhavcopy securities (`EQ`/`BE`/`BZ`/`SM`/`ST`) whose `last_seen_bhav_date`
        predates `latest_bhav_date` and have no verified exit/merger notice yet.

        Never guesses a delisting/merger date; persists explicit UNRESOLVED exceptions.
        """
        latest_iso = parse_source_date(latest_bhav_date, field_name="latest_bhav_date").isoformat()
        now_utc = datetime.now(timezone.utc).isoformat()
        flagged = 0
        with self.repo.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT canonical_isin, current_symbol, primary_series, company_name,
                       first_seen_bhav_date, last_seen_bhav_date, source_artifact_id
                  FROM security_master
                 WHERE isin_status = 'ACTIVE'
                   AND last_seen_bhav_date IS NOT NULL
                   AND last_seen_bhav_date < ?
                 ORDER BY canonical_isin ASC
                """,
                (latest_iso,),
            ).fetchall()
            for r in rows:
                if str(r["primary_series"]) not in CORE_EQUITY_SERIES:
                    continue
                canon = str(r["canonical_isin"])
                sym = str(r["current_symbol"])
                last_seen = str(r["last_seen_bhav_date"])
                flagged += 1
                self._upsert_exc_in_conn(
                    conn=conn,
                    exc=IdentityExceptionRecord(
                        exception_id=_deterministic_exc_id("UNCONFIRMED_EXIT_MISSING_CIRCULAR", canon),
                        exception_kind="UNCONFIRMED_EXIT_MISSING_CIRCULAR",
                        source_name="SECURITY_MASTER_AUDIT",
                        logical_date=last_seen,
                        symbol=sym,
                        series=str(r["primary_series"]),
                        reported_isin=canon,
                        company_name=str(r["company_name"]),
                        details_json=json.dumps({
                            "first_seen_bhav_date": r["first_seen_bhav_date"],
                            "last_seen_bhav_date": last_seen,
                            "latest_ingested_bhav_date": latest_iso,
                            "reason": "Disappeared before latest Bhavcopy without verified delisting/merger circular",
                        }),
                        resolution_status="UNRESOLVED",
                        artifact_id=str(r["source_artifact_id"]),
                        created_at_utc=now_utc,
                    ),
                )
            conn.commit()
        return flagged

    @staticmethod
    def _parse_delisted_date(raw: str) -> str:
        text = raw.strip()
        for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                continue
        raise ValueError(f"Unrecognized delisted date: {raw!r}")

    @staticmethod
    def _upsert_exc_in_conn(*, conn, exc: IdentityExceptionRecord) -> None:
        conn.execute(
            """
            INSERT INTO identity_resolution_exceptions (
                exception_id, exception_kind, source_name, logical_date,
                symbol, series, reported_isin, company_name, details_json,
                resolution_status, resolved_isin, artifact_id, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(exception_id) DO UPDATE SET
                details_json = excluded.details_json,
                artifact_id  = COALESCE(excluded.artifact_id, identity_resolution_exceptions.artifact_id)
            """,
            (
                exc.exception_id,
                exc.exception_kind,
                exc.source_name,
                exc.logical_date,
                exc.symbol,
                exc.series,
                exc.reported_isin,
                exc.company_name,
                exc.details_json,
                exc.resolution_status,
                exc.resolved_isin,
                exc.artifact_id,
                exc.created_at_utc,
            ),
        )
