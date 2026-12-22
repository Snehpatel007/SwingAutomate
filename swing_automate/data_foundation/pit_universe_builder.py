"""Phase 5B — Point-in-Time Nifty 50 & Nifty 500 Constituent Builder and Auditable Reconstruction Workflow."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import io
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import uuid

import requests

from swing_automate.data_foundation.config import DEFAULT_HTTP_ACCEPT_ENCODING
from swing_automate.data_foundation.exceptions import SchemaValidationError
from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    MappingResolutionStatus,
    PITConstituentSnapshotRecord,
    PITIndexIntervalRecord,
    PITMembershipEventRecord,
    PITMembershipExceptionRecord,
    SourceName,
)
from swing_automate.data_foundation.nse_http_fetcher import HttpFetchResponse
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import parse_source_date, validate_isin, validate_schema


STATIC_ANCHOR_URLS: Dict[str, Tuple[str, str]] = {
    "NIFTY_50": ("https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv", "ind_nifty50list.csv"),
    "NIFTY_500": ("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv", "ind_nifty500list.csv"),
}

EXPECTED_INDEX_CONSTITUENT_COUNTS: Dict[str, int] = {
    "NIFTY_50": 50,
    "NIFTY_500": 500,
}

# Explicit historical merger & continuity entities required by Phase 5 acceptance checks.
REQUIRED_MERGER_WATCHLIST: Tuple[Dict[str, str], ...] = (
    {
        "symbol": "HDFC",
        "expected_isin": "INE001A01036",
        "transition": "HDFC merged into HDFCBANK (effective Jul 2023)",
    },
    {
        "symbol": "IDFC",
        "expected_isin": "INE043D01016",
        "transition": "IDFC merged into IDFCFIRSTB (effective Oct 2024)",
    },
    {
        "symbol": "MINDTREE",
        "expected_isin": "INE018I01017",
        "transition": "MINDTREE merged into LTI/LTIM/LTM (effective Nov 2022)",
    },
)


def normalize_pit_index_name(raw: str) -> str:
    cleaned = " ".join((raw or "").strip().upper().split())
    mapping = {
        "NIFTY 50": "NIFTY_50",
        "NIFTY_50": "NIFTY_50",
        "NIFTY50": "NIFTY_50",
        "NIFTY 500": "NIFTY_500",
        "NIFTY_500": "NIFTY_500",
        "NIFTY500": "NIFTY_500",
    }
    if cleaned in mapping:
        return mapping[cleaned]
    raise SchemaValidationError(f"Unsupported PIT index name: {raw!r}")


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SchemaValidationError("Unable to decode CSV bytes")


@dataclass(frozen=True)
class VendorProcurementStatus:
    vendor_dir: str
    available: bool
    status: str  # PROCURED_EOD_AVAILABLE | UNAVAILABLE_PROCUREMENT_REQUIRED
    files: Tuple[str, ...]
    notes: str


@dataclass(frozen=True)
class AnchorIngestResult:
    index_name: str
    snapshot_date: str
    artifact_id: str
    row_count: int
    resolved_count: int
    unresolved_count: int
    expected_count: int
    count_matches_expected: bool


@dataclass(frozen=True)
class BaselineIngestResult:
    index_name: str
    snapshot_date: str
    artifact_id: str
    row_count: int
    resolved_count: int
    unresolved_count: int
    ambiguous_count: int
    baseline_events_created: int


@dataclass(frozen=True)
class MembershipEventsIngestResult:
    artifact_id: str
    events_ingested: int
    unresolved_identity_events: int


@dataclass(frozen=True)
class PITValidationResult:
    index_name: str
    status: str  # PIT_COMPLETE_VALIDATED | INCOMPLETE_PROCUREMENT_OR_MANUAL_AUDIT_REQUIRED | FAILED_VALIDATION
    is_pit_complete: bool
    expected_constituent_count: int
    anchor_row_count: int
    jan2022_baseline_count: int
    verified_events_count: int
    intervals_reconstructed: int
    trading_dates_evaluated: int
    trading_dates_matching_exact_count: int
    anchor_parity_ok: bool
    blocker_exceptions_count: int
    warning_exceptions_count: int
    merger_checks: Dict[str, str] = field(default_factory=dict)


class NseStaticConstituentFetcher:
    """
    Fetches ONLY official static NSE index constituent anchor CSV files
    (`nsearchives.nseindia.com/content/indices/ind_nifty{50,500}list.csv`).
    Does NOT scrape niftyindices.com HTML/PDF pages.
    """

    def __init__(self, *, timeout_seconds: float = 30.0) -> None:
        self.timeout_seconds = timeout_seconds
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept-Encoding": DEFAULT_HTTP_ACCEPT_ENCODING,
                "Referer": "https://www.nseindia.com/",
            }
        )

    def fetch_current_anchor(self, index_name: str) -> HttpFetchResponse:
        canon = normalize_pit_index_name(index_name)
        url, filename = STATIC_ANCHOR_URLS[canon]
        resp = self.session.get(url, timeout=self.timeout_seconds)
        if resp.status_code == 200 and resp.content:
            return HttpFetchResponse(url=url, filename=filename, http_status=200, raw_bytes=resp.content)
        return HttpFetchResponse(
            url=url,
            filename=filename,
            http_status=resp.status_code,
            raw_bytes=None,
            error_message=f"HTTP {resp.status_code}",
        )


class PITUniverseBuilder:
    """
    Fail-closed Point-in-Time constituent builder & auditable manual reconstruction engine.

    Never fabricates or forward/back-fills missing historical membership.
    Supports:
    - Commercial vendor EOD interval/snapshot ingestion (if procured and supplied)
    - Official NSE current anchor ingestion (`ind_nifty50list.csv`, `ind_nifty500list.csv`)
    - Auditable January 2022 baseline CSV ingestion + Phase 1 identity resolution
    - Auditable event-sourced inclusion/exclusion/merger/symbol-change ledger
    - Strict PIT interval reconstruction & completeness verification (`== 50` / `== 500`, forward/backward parity,
      zero unexplained transitions, explicit `HDFC`/`IDFC`/`MINDTREE` merger exits).
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def inspect_procured_vendor_sources(
        self,
        *,
        vendor_dir: Optional[Path] = None,
    ) -> VendorProcurementStatus:
        target_dir = vendor_dir or (self.repo.config.vault_root / "pit_universe" / "vendor_eod")
        data_files: List[str] = []
        if target_dir.is_dir():
            for p in sorted(target_dir.iterdir()):
                if not p.is_file():
                    continue
                if p.name.startswith(".") or p.name.upper().startswith("README"):
                    continue
                if p.suffix.lower() in {".csv", ".parquet", ".json"} and p.stat().st_size > 0:
                    data_files.append(p.name)

        available = len(data_files) > 0
        return VendorProcurementStatus(
            vendor_dir=str(target_dir),
            available=available,
            status="PROCURED_EOD_AVAILABLE" if available else "UNAVAILABLE_PROCUREMENT_REQUIRED",
            files=tuple(data_files),
            notes=(
                f"Detected {len(data_files)} supplied vendor EOD file(s)"
                if available
                else "No commercial NSE/Nifty Indices historical EOD constituent history found locally; "
                "official reconstruction requires either vendor procurement or manual download of "
                "Jan-2022 baseline + all 2022-2026 semi-annual/ad-hoc reconstitution circulars."
            ),
        )

    def _isin_exists_in_security_master(self, isin: str) -> bool:
        clean = validate_isin(isin)
        with self.repo.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM security_master WHERE canonical_isin = ?",
                (clean,),
            ).fetchone()
        return row is not None

    def _resolve_canonical_isin_for_date(
        self,
        *,
        symbol: str,
        as_of_date: str,
        reported_isin: Optional[str] = None,
        series: str = "EQ",
    ) -> Tuple[Optional[str], str]:
        sym = (symbol or "").strip().upper()
        iso_dt = parse_source_date(as_of_date, field_name="as_of_date").isoformat()

        if reported_isin and reported_isin.strip():
            isin_res = self.repo.identity.resolve_isin(reported_isin, iso_dt)
            return isin_res.canonical_isin, isin_res.status.value

        res = self.repo.identity.resolve_symbol(symbol=sym, series=series, as_of_date=iso_dt)
        if res.status == MappingResolutionStatus.RESOLVED and res.canonical_isin:
            return res.canonical_isin, MappingResolutionStatus.RESOLVED.value
        if res.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW:
            return None, MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW.value
        # Try series-agnostic lookup if requested series was absent
        alt = self.repo.identity.resolve_symbol(symbol=sym, series=None, as_of_date=iso_dt)
        if alt.status == MappingResolutionStatus.RESOLVED and alt.canonical_isin:
            return alt.canonical_isin, MappingResolutionStatus.RESOLVED.value
        return None, alt.status.value

    def ingest_current_anchor_csv_bytes(
        self,
        *,
        index_name: str,
        raw_bytes: bytes,
        anchor_date: str,
        filename: Optional[str] = None,
        source_url: Optional[str] = None,
        http_status: int = 200,
        on_duplicate: str = "return_existing",
    ) -> AnchorIngestResult:
        canon_idx = normalize_pit_index_name(index_name)
        anchor_iso = parse_source_date(anchor_date, field_name="anchor_date").isoformat()
        default_url, default_name = STATIC_ANCHOR_URLS[canon_idx]

        artifact = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NIFTY_CONSTITUENT_LIST_CSV,
            dataset_type="pit_current_anchor_csv",
            logical_date=anchor_iso,
            filename=filename or f"{canon_idx.lower()}_anchor_{anchor_iso}_{default_name}",
            raw_bytes=raw_bytes,
            source_url=source_url or default_url,
            schema_version="nifty_constituents_v1",
            parser_version="pit_universe_builder_v1",
            http_status=http_status,
            on_duplicate=on_duplicate,
        )

        try:
            text = _decode_csv_bytes(raw_bytes)
            reader = csv.DictReader(io.StringIO(text))
            if reader.fieldnames is None:
                raise SchemaValidationError(f"Empty anchor CSV for {canon_idx}")
            validate_schema(
                SourceName.NIFTY_CONSTITUENT_LIST_CSV,
                reader.fieldnames,
                schema_version="nifty_constituents_v1",
            )

            now_utc = datetime.now(timezone.utc).isoformat()
            total = resolved = unresolved = 0
            seen_symbols: Set[str] = set()

            for row in reader:
                sym = (row.get("Symbol") or "").strip().upper()
                if not sym:
                    continue
                if sym in seen_symbols:
                    raise SchemaValidationError(f"Duplicate symbol {sym} in {canon_idx} anchor CSV")
                seen_symbols.add(sym)
                series = (row.get("Series") or "EQ").strip().upper()
                comp = (row.get("Company Name") or sym).strip()
                ind = (row.get("Industry") or "").strip() or None
                rep_isin = (row.get("ISIN Code") or "").strip().upper()

                canon_isin, id_status = self._resolve_canonical_isin_for_date(
                    symbol=sym,
                    as_of_date=anchor_iso,
                    reported_isin=rep_isin,
                    series=series,
                )
                total += 1
                if canon_isin is not None:
                    resolved += 1
                else:
                    unresolved += 1

                snap_id = f"snap_{canon_idx}_{anchor_iso}_ANCHOR_{sym}"
                self.repo.upsert_pit_snapshot(
                    PITConstituentSnapshotRecord(
                        snapshot_id=snap_id,
                        index_name=canon_idx,
                        snapshot_date=anchor_iso,
                        snapshot_role="CURRENT_ANCHOR",
                        symbol=sym,
                        series=series,
                        company_name=comp,
                        industry=ind,
                        canonical_isin=canon_isin,
                        reported_isin=rep_isin or None,
                        identity_status=id_status,
                        source_artifact_id=artifact.artifact_id,
                        created_at_utc=now_utc,
                    )
                )

            expected = EXPECTED_INDEX_CONSTITUENT_COUNTS[canon_idx]
            self.repo.vault.update_ingestion_status(artifact.artifact_id, ArtifactIngestionStatus.INGESTED)
            return AnchorIngestResult(
                index_name=canon_idx,
                snapshot_date=anchor_iso,
                artifact_id=artifact.artifact_id,
                row_count=total,
                resolved_count=resolved,
                unresolved_count=unresolved,
                expected_count=expected,
                count_matches_expected=(total == expected),
            )
        except Exception as exc:
            self.repo.vault.update_ingestion_status(
                artifact.artifact_id, ArtifactIngestionStatus.REJECTED_VALIDATION, notes=str(exc)
            )
            raise

    def ingest_jan2022_baseline_csv_bytes(
        self,
        *,
        index_name: str,
        raw_bytes: bytes,
        baseline_date: str = "2022-01-31",
        filename: Optional[str] = None,
        source_url: str = "manual://jan2022_baseline_csv",
        source_name: SourceName = SourceName.MANUAL_CIRCULAR_AUDIT,
        on_duplicate: str = "return_existing",
    ) -> BaselineIngestResult:
        """
        Ingest an auditable January 2022 constituent baseline CSV (`Symbol`, `Company Name`, optional
        `Industry`, `Series`, `ISIN Code`, `Weightage (%)`), resolving historical ISINs through Phase 1.
        """
        canon_idx = normalize_pit_index_name(index_name)
        base_iso = parse_source_date(baseline_date, field_name="baseline_date").isoformat()

        artifact = self.repo.vault.store_raw_artifact(
            source_name=source_name,
            dataset_type="pit_jan2022_baseline_csv",
            logical_date=base_iso,
            filename=filename or f"{canon_idx.lower()}_baseline_{base_iso}.csv",
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="pit_baseline_csv_v1",
            parser_version="pit_universe_builder_v1",
            http_status=200,
            on_duplicate=on_duplicate,
        )

        try:
            text = _decode_csv_bytes(raw_bytes)
            reader = csv.DictReader(io.StringIO(text))
            if not reader.fieldnames:
                raise SchemaValidationError("Empty Jan 2022 baseline CSV")
            headers = {h.strip() for h in reader.fieldnames if h}
            if "Symbol" not in headers:
                raise SchemaValidationError(f"Jan 2022 baseline CSV missing required column 'Symbol': {sorted(headers)}")

            now_utc = datetime.now(timezone.utc).isoformat()
            total = resolved = unresolved = ambiguous = events_created = 0
            seen_symbols: Set[str] = set()

            for row in reader:
                sym = (row.get("Symbol") or "").strip().upper()
                if not sym:
                    continue
                if sym in seen_symbols:
                    raise SchemaValidationError(f"Duplicate symbol {sym} in Jan 2022 baseline CSV")
                seen_symbols.add(sym)

                comp = (row.get("Company Name") or row.get("Security Name") or sym).strip()
                ind = (row.get("Industry") or "").strip() or None
                series = (row.get("Series") or "EQ").strip().upper()
                rep_isin = (row.get("ISIN Code") or row.get("ISIN") or "").strip().upper() or None
                wt_raw = (row.get("Weightage (%)") or row.get("Weight") or "").strip()
                wt = float(wt_raw) if wt_raw else None

                canon_isin, id_status = self._resolve_canonical_isin_for_date(
                    symbol=sym,
                    as_of_date=base_iso,
                    reported_isin=rep_isin,
                    series=series,
                )
                total += 1
                if canon_isin is not None:
                    resolved += 1
                    evt_id = f"pit_base_{canon_idx}_{base_iso}_{canon_isin}"
                    self.repo.insert_pit_membership_event(
                        PITMembershipEventRecord(
                            event_id=evt_id,
                            index_name=canon_idx,
                            effective_date=base_iso,
                            event_type="BASELINE_MEMBER",
                            canonical_isin=canon_isin,
                            symbol=sym,
                            company_name=comp,
                            circular_ref=f"JAN2022_BASELINE_{base_iso}",
                            verification_status="VERIFIED_MANUAL",
                            source_artifact_id=artifact.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    events_created += 1
                elif id_status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW.value:
                    ambiguous += 1
                else:
                    unresolved += 1

                snap_id = f"snap_{canon_idx}_{base_iso}_BASE_{sym}"
                self.repo.upsert_pit_snapshot(
                    PITConstituentSnapshotRecord(
                        snapshot_id=snap_id,
                        index_name=canon_idx,
                        snapshot_date=base_iso,
                        snapshot_role="JAN_2022_BASELINE",
                        symbol=sym,
                        series=series,
                        company_name=comp,
                        industry=ind,
                        canonical_isin=canon_isin,
                        reported_isin=rep_isin,
                        identity_status=id_status,
                        weight_pct=wt,
                        source_artifact_id=artifact.artifact_id,
                        created_at_utc=now_utc,
                    )
                )

            self.repo.vault.update_ingestion_status(artifact.artifact_id, ArtifactIngestionStatus.INGESTED)
            return BaselineIngestResult(
                index_name=canon_idx,
                snapshot_date=base_iso,
                artifact_id=artifact.artifact_id,
                row_count=total,
                resolved_count=resolved,
                unresolved_count=unresolved,
                ambiguous_count=ambiguous,
                baseline_events_created=events_created,
            )
        except Exception as exc:
            self.repo.vault.update_ingestion_status(
                artifact.artifact_id, ArtifactIngestionStatus.REJECTED_VALIDATION, notes=str(exc)
            )
            raise

    def ingest_membership_events_csv_bytes(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str = "pit_membership_events.csv",
        source_url: str = "manual://pit_membership_events",
        source_name: SourceName = SourceName.MANUAL_CIRCULAR_AUDIT,
        on_duplicate: str = "return_existing",
    ) -> MembershipEventsIngestResult:
        """
        Ingest source-backed reconstitution events (`INCLUSION`, `EXCLUSION`, `MERGER_EXIT`,
        `SYMBOL_CHANGE`, `BASELINE_MEMBER`) from CSV.
        """
        logical_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        artifact = self.repo.vault.store_raw_artifact(
            source_name=source_name,
            dataset_type="pit_membership_events_csv",
            logical_date=logical_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="pit_membership_events_v1",
            parser_version="pit_universe_builder_v1",
            http_status=200,
            on_duplicate=on_duplicate,
        )

        try:
            text = _decode_csv_bytes(raw_bytes)
            reader = csv.DictReader(io.StringIO(text))
            req = {"index_name", "effective_date", "event_type", "symbol", "circular_ref"}
            if not reader.fieldnames:
                raise SchemaValidationError("Empty PIT membership events CSV")
            present = {h.strip() for h in reader.fieldnames if h}
            missing = sorted(req - present)
            if missing:
                raise SchemaValidationError(f"PIT membership events CSV missing required columns: {missing}")

            now_utc = datetime.now(timezone.utc).isoformat()
            total = unresolved = 0

            for row in reader:
                idx = normalize_pit_index_name(row.get("index_name", ""))
                eff_iso = parse_source_date(row.get("effective_date", ""), field_name="effective_date").isoformat()
                etype = (row.get("event_type") or "").strip().upper()
                sym = (row.get("symbol") or "").strip().upper()
                circ = (row.get("circular_ref") or "").strip()
                comp = (row.get("company_name") or "").strip() or None
                rep_isin = (row.get("isin") or "").strip().upper() or None
                repl_isin = (row.get("replacement_for_isin") or "").strip().upper() or None
                ver_status = (row.get("verification_status") or "VERIFIED_MANUAL").strip().upper()
                notes = (row.get("notes") or "").strip() or None

                canon_isin, _ = self._resolve_canonical_isin_for_date(
                    symbol=sym,
                    as_of_date=eff_iso,
                    reported_isin=rep_isin,
                    series="EQ",
                )
                if canon_isin is None:
                    unresolved += 1
                    ver_status = "PENDING_MANUAL_REVIEW"

                evt_id = (row.get("event_id") or "").strip() or f"pit_evt_{idx}_{eff_iso}_{etype}_{canon_isin or sym}"
                self.repo.insert_pit_membership_event(
                    PITMembershipEventRecord(
                        event_id=evt_id,
                        index_name=idx,
                        effective_date=eff_iso,
                        event_type=etype,
                        canonical_isin=canon_isin,
                        symbol=sym,
                        company_name=comp,
                        replacement_for_isin=repl_isin,
                        circular_ref=circ,
                        verification_status=ver_status,
                        source_artifact_id=artifact.artifact_id,
                        notes=notes,
                        created_at_utc=now_utc,
                    )
                )
                total += 1

            self.repo.vault.update_ingestion_status(artifact.artifact_id, ArtifactIngestionStatus.INGESTED)
            return MembershipEventsIngestResult(
                artifact_id=artifact.artifact_id,
                events_ingested=total,
                unresolved_identity_events=unresolved,
            )
        except Exception as exc:
            self.repo.vault.update_ingestion_status(
                artifact.artifact_id, ArtifactIngestionStatus.REJECTED_VALIDATION, notes=str(exc)
            )
            raise

    def audit_merger_watchlist_history(self) -> Dict[str, str]:
        """Inspect Phase 1/2 security master and raw OHLCV dates for HDFC, IDFC, MINDTREE."""
        findings: Dict[str, str] = {}
        with self.repo.db.connect() as conn:
            for item in REQUIRED_MERGER_WATCHLIST:
                sym = item["symbol"]
                isin = item["expected_isin"]
                sm = conn.execute(
                    "SELECT isin_status, listing_date, delisting_date, company_name FROM security_master WHERE canonical_isin = ?",
                    (isin,),
                ).fetchone()
                bar_span = conn.execute(
                    "SELECT COUNT(*) AS cnt, MIN(trade_date) AS min_dt, MAX(trade_date) AS max_dt FROM raw_daily_ohlcv WHERE canonical_isin = ?",
                    (isin,),
                ).fetchone()
                evts = conn.execute(
                    "SELECT COUNT(*) FROM pit_membership_events WHERE canonical_isin = ? AND event_type = 'MERGER_EXIT'",
                    (isin,),
                ).fetchone()[0]
                if sm is None:
                    findings[sym] = f"MISSING_IN_SECURITY_MASTER (expected ISIN {isin})"
                else:
                    findings[sym] = (
                        f"ISIN={isin}, status={sm['isin_status']}, delist_date={sm['delisting_date']}, "
                        f"raw_ohlcv_bars={bar_span['cnt']} ({bar_span['min_dt']}..{bar_span['max_dt']}), "
                        f"pit_merger_exit_events={evts}"
                    )
        return findings

    def reconstruct_and_validate_pit(
        self,
        *,
        index_name: str,
        start_date: str = "2022-01-01",
        end_date: str = "2026-12-08",
    ) -> PITValidationResult:
        """
        Deterministically reconstruct `pit_index_intervals` from verified baseline + event ledger
        and run strict acceptance gates. Always fails closed when data/procurement is missing.
        """
        canon_idx = normalize_pit_index_name(index_name)
        expected_cnt = EXPECTED_INDEX_CONSTITUENT_COUNTS[canon_idx]
        start_iso = parse_source_date(start_date, field_name="start_date").isoformat()
        end_iso = parse_source_date(end_date, field_name="end_date").isoformat()
        now_utc = datetime.now(timezone.utc).isoformat()

        self.repo.clear_pit_exceptions(index_name=canon_idx)
        self.repo.clear_pit_index_intervals(canon_idx)

        anchor_rows = self.repo.list_pit_snapshots(index_name=canon_idx, snapshot_role="CURRENT_ANCHOR")
        baseline_rows = self.repo.list_pit_snapshots(index_name=canon_idx, snapshot_role="JAN_2022_BASELINE")
        events = self.repo.list_pit_membership_events(index_name=canon_idx)
        vendor_status = self.inspect_procured_vendor_sources()

        verified_events = [
            e for e in events if e.verification_status in {"VERIFIED_OFFICIAL", "VERIFIED_MANUAL"} and e.canonical_isin
        ]
        unverified_events = [
            e for e in events if e.verification_status not in {"VERIFIED_OFFICIAL", "VERIFIED_MANUAL"} or not e.canonical_isin
        ]

        blockers = 0
        warnings = 0

        if not anchor_rows:
            blockers += 1
            self.repo.record_pit_exception(
                PITMembershipExceptionRecord(
                    exception_id=f"pit_exc_{canon_idx}_NO_ANCHOR",
                    index_name=canon_idx,
                    exception_code="MISSING_CURRENT_ANCHOR",
                    severity="BLOCKER",
                    expected_count=expected_cnt,
                    observed_count=0,
                    details=f"No CURRENT_ANCHOR snapshot loaded for {canon_idx}.",
                    created_at_utc=now_utc,
                )
            )
        elif len(anchor_rows) != expected_cnt:
            blockers += 1
            self.repo.record_pit_exception(
                PITMembershipExceptionRecord(
                    exception_id=f"pit_exc_{canon_idx}_ANCHOR_COUNT",
                    index_name=canon_idx,
                    exception_code="ANCHOR_COUNT_MISMATCH",
                    severity="BLOCKER",
                    exception_date=anchor_rows[-1].snapshot_date,
                    expected_count=expected_cnt,
                    observed_count=len(anchor_rows),
                    details=f"CURRENT_ANCHOR for {canon_idx} has {len(anchor_rows)} rows != {expected_cnt}.",
                    created_at_utc=now_utc,
                )
            )

        if not baseline_rows and not vendor_status.available:
            blockers += 1
            self.repo.record_pit_exception(
                PITMembershipExceptionRecord(
                    exception_id=f"pit_exc_{canon_idx}_NO_PROCUREMENT_OR_BASELINE",
                    index_name=canon_idx,
                    exception_code="MISSING_PROCURED_EOD_AND_JAN2022_BASELINE",
                    severity="BLOCKER",
                    exception_date=start_iso,
                    expected_count=expected_cnt,
                    observed_count=0,
                    details=(
                        f"Neither commercial historical EOD constituent history ({vendor_status.vendor_dir}) "
                        f"nor audited Jan-2022 baseline exists for {canon_idx}. Zero synthetic intervals created."
                    ),
                    created_at_utc=now_utc,
                )
            )

        for snap in baseline_rows:
            if not snap.canonical_isin:
                blockers += 1
                self.repo.record_pit_exception(
                    PITMembershipExceptionRecord(
                        exception_id=f"pit_exc_{canon_idx}_BASE_UNRES_{snap.symbol}",
                        index_name=canon_idx,
                        exception_code="UNRESOLVED_BASELINE_IDENTITY",
                        severity="BLOCKER",
                        exception_date=snap.snapshot_date,
                        symbol=snap.symbol,
                        details=f"Jan-2022 baseline symbol {snap.symbol} ({snap.company_name}) unresolved ({snap.identity_status}).",
                        source_artifact_id=snap.source_artifact_id,
                        created_at_utc=now_utc,
                    )
                )

        for evt in unverified_events:
            blockers += 1
            self.repo.record_pit_exception(
                PITMembershipExceptionRecord(
                    exception_id=f"pit_exc_{canon_idx}_UNVER_EVT_{evt.event_id}",
                    index_name=canon_idx,
                    exception_code="UNVERIFIED_OR_UNRESOLVED_EVENT",
                    severity="BLOCKER",
                    exception_date=evt.effective_date,
                    symbol=evt.symbol,
                    canonical_isin=evt.canonical_isin,
                    details=f"Event {evt.event_id} ({evt.event_type}) status={evt.verification_status}.",
                    source_artifact_id=evt.source_artifact_id,
                    created_at_utc=now_utc,
                )
            )

        # Build intervals strictly from verified events (never synthetic).
        # State model: active[isin] = (entry_date, symbol_at_entry, circular_ref, source_artifact_id, ver_method)
        active: Dict[str, Tuple[str, str, str, str, str]] = {}
        reconstructed_count = 0

        for evt in sorted(verified_events, key=lambda e: (e.effective_date, 0 if e.event_type == "BASELINE_MEMBER" else 1 if e.event_type in {"EXCLUSION", "MERGER_EXIT"} else 2)):
            isin = evt.canonical_isin or ""
            art_id = evt.source_artifact_id or (anchor_rows[0].source_artifact_id if anchor_rows else "")
            if not art_id:
                continue

            if evt.event_type in {"BASELINE_MEMBER", "INCLUSION"}:
                if isin in active:
                    warnings += 1
                    self.repo.record_pit_exception(
                        PITMembershipExceptionRecord(
                            exception_id=f"pit_exc_{canon_idx}_DUP_INCL_{evt.event_id}",
                            index_name=canon_idx,
                            exception_code="DUPLICATE_ACTIVE_INCLUSION",
                            severity="WARNING",
                            exception_date=evt.effective_date,
                            symbol=evt.symbol,
                            canonical_isin=isin,
                            details=f"{isin} ({evt.symbol}) already active before {evt.event_type} on {evt.effective_date}.",
                            created_at_utc=now_utc,
                        )
                    )
                else:
                    active[isin] = (evt.effective_date, evt.symbol, evt.circular_ref, art_id, evt.verification_status)

            elif evt.event_type in {"EXCLUSION", "MERGER_EXIT"}:
                if isin not in active:
                    blockers += 1
                    self.repo.record_pit_exception(
                        PITMembershipExceptionRecord(
                            exception_id=f"pit_exc_{canon_idx}_ORPHAN_EXIT_{evt.event_id}",
                            index_name=canon_idx,
                            exception_code="EXIT_WITHOUT_ACTIVE_MEMBERSHIP",
                            severity="BLOCKER",
                            exception_date=evt.effective_date,
                            symbol=evt.symbol,
                            canonical_isin=isin,
                            details=f"{evt.event_type} for inactive ISIN {isin} ({evt.symbol}) on {evt.effective_date}.",
                            created_at_utc=now_utc,
                        )
                    )
                else:
                    entry_dt, sym_entry, circ, src_art, ver_m = active.pop(isin)
                    if evt.effective_date <= entry_dt:
                        blockers += 1
                        self.repo.record_pit_exception(
                            PITMembershipExceptionRecord(
                                exception_id=f"pit_exc_{canon_idx}_INV_DATE_{evt.event_id}",
                                index_name=canon_idx,
                                exception_code="INVALID_EXIT_BEFORE_ENTRY",
                                severity="BLOCKER",
                                exception_date=evt.effective_date,
                                symbol=evt.symbol,
                                canonical_isin=isin,
                                details=f"Exit {evt.effective_date} <= entry {entry_dt} for {isin}.",
                                created_at_utc=now_utc,
                            )
                        )
                    else:
                        self.repo.upsert_pit_index_interval(
                            PITIndexIntervalRecord(
                                index_name=canon_idx,
                                canonical_isin=isin,
                                symbol_at_entry=sym_entry,
                                entry_date=entry_dt,
                                exit_date=evt.effective_date,
                                verification_method=ver_m,
                                circular_ref=f"{circ} -> {evt.circular_ref}",
                                source_artifact_id=src_art,
                            )
                        )
                        reconstructed_count += 1

        # Persist still-open intervals (exit_date=None)
        for isin, (entry_dt, sym_entry, circ, src_art, ver_m) in active.items():
            self.repo.upsert_pit_index_interval(
                PITIndexIntervalRecord(
                    index_name=canon_idx,
                    canonical_isin=isin,
                    symbol_at_entry=sym_entry,
                    entry_date=entry_dt,
                    exit_date=None,
                    verification_method=ver_m,
                    circular_ref=circ,
                    source_artifact_id=src_art,
                )
            )
            reconstructed_count += 1

        # Evaluate trading-date count parity and forward anchor parity
        intervals = self.repo.list_pit_index_intervals(index_name=canon_idx)
        with self.repo.db.connect() as conn:
            trading_dates = [
                str(r[0])
                for r in conn.execute(
                    """
                    SELECT session_date
                      FROM trading_calendar
                     WHERE session_date BETWEEN ? AND ?
                       AND session_status IN ('CONFIRMED_TRADING', 'EXCEPTIONAL_TRADING')
                     ORDER BY session_date ASC
                    """,
                    (start_iso, end_iso),
                ).fetchall()
            ]

        exact_count_days = 0
        if intervals and trading_dates:
            mismatch_dates: List[Tuple[str, int]] = []
            for dt in trading_dates:
                # Active on dt: entry_date <= dt and (exit_date is None or dt < exit_date)
                # Note: dates before baseline entry date won't match unless baseline covers start_date.
                cnt = sum(
                    1
                    for iv in intervals
                    if iv.entry_date <= dt and (iv.exit_date is None or dt < iv.exit_date)
                )
                if cnt == expected_cnt:
                    exact_count_days += 1
                else:
                    mismatch_dates.append((dt, cnt))
            if mismatch_dates:
                blockers += 1
                first_dt, first_cnt = mismatch_dates[0]
                self.repo.record_pit_exception(
                    PITMembershipExceptionRecord(
                        exception_id=f"pit_exc_{canon_idx}_DAILY_COUNT_MISMATCH",
                        index_name=canon_idx,
                        exception_code="DAILY_CONSTITUENT_COUNT_MISMATCH",
                        severity="BLOCKER",
                        exception_date=first_dt,
                        expected_count=expected_cnt,
                        observed_count=first_cnt,
                        details=(
                            f"{len(mismatch_dates)} confirmed trading date(s) failed count == {expected_cnt}; "
                            f"first={first_dt} (observed={first_cnt})."
                        ),
                        created_at_utc=now_utc,
                    )
                )

        anchor_parity_ok = False
        if anchor_rows and intervals:
            anchor_isins = {r.canonical_isin for r in anchor_rows if r.canonical_isin}
            anchor_dt = max(r.snapshot_date for r in anchor_rows)
            active_at_anchor = {
                iv.canonical_isin
                for iv in intervals
                if iv.entry_date <= anchor_dt and (iv.exit_date is None or anchor_dt < iv.exit_date)
            }
            if len(anchor_isins) == expected_cnt and active_at_anchor == anchor_isins:
                anchor_parity_ok = True
            else:
                missing_from_recon = sorted(anchor_isins - active_at_anchor)
                extra_in_recon = sorted(active_at_anchor - anchor_isins)
                blockers += 1
                self.repo.record_pit_exception(
                    PITMembershipExceptionRecord(
                        exception_id=f"pit_exc_{canon_idx}_ANCHOR_PARITY",
                        index_name=canon_idx,
                        exception_code="FORWARD_ANCHOR_PARITY_MISMATCH",
                        severity="BLOCKER",
                        exception_date=anchor_dt,
                        expected_count=expected_cnt,
                        observed_count=len(active_at_anchor),
                        details=(
                            f"Anchor parity mismatch on {anchor_dt}: "
                            f"missing_in_reconstructed={missing_from_recon[:10]}, extra_in_reconstructed={extra_in_recon[:10]}"
                        ),
                        created_at_utc=now_utc,
                    )
                )

        # Verify HDFC, IDFC, MINDTREE explicit merger exit handling if any of them ever entered this index
        merger_checks = self.audit_merger_watchlist_history()
        for item in REQUIRED_MERGER_WATCHLIST:
            m_isin = item["expected_isin"]
            m_sym = item["symbol"]
            touched = any(iv.canonical_isin == m_isin for iv in intervals)
            still_open_past_extinct = any(iv.canonical_isin == m_isin and iv.exit_date is None for iv in intervals)
            if still_open_past_extinct:
                blockers += 1
                self.repo.record_pit_exception(
                    PITMembershipExceptionRecord(
                        exception_id=f"pit_exc_{canon_idx}_OPEN_MERGED_{m_sym}",
                        index_name=canon_idx,
                        exception_code="MERGED_SECURITY_STILL_ACTIVE_IN_PIT",
                        severity="BLOCKER",
                        symbol=m_sym,
                        canonical_isin=m_isin,
                        details=f"{item['transition']} lacks a closed exit_date in {canon_idx}.",
                        created_at_utc=now_utc,
                    )
                )
            elif touched:
                merger_checks[m_sym] = merger_checks.get(m_sym, "") + f"; {canon_idx}_interval=CLOSED_OK"

        is_complete = (
            blockers == 0
            and len(anchor_rows) == expected_cnt
            and reconstructed_count > 0
            and len(trading_dates) > 0
            and exact_count_days == len(trading_dates)
            and anchor_parity_ok
        )
        status = (
            "PIT_COMPLETE_VALIDATED"
            if is_complete
            else "INCOMPLETE_PROCUREMENT_OR_MANUAL_AUDIT_REQUIRED"
        )
        return PITValidationResult(
            index_name=canon_idx,
            status=status,
            is_pit_complete=is_complete,
            expected_constituent_count=expected_cnt,
            anchor_row_count=len(anchor_rows),
            jan2022_baseline_count=len(baseline_rows),
            verified_events_count=len(verified_events),
            intervals_reconstructed=reconstructed_count,
            trading_dates_evaluated=len(trading_dates),
            trading_dates_matching_exact_count=exact_count_days,
            anchor_parity_ok=anchor_parity_ok,
            blocker_exceptions_count=blockers,
            warning_exceptions_count=warnings,
            merger_checks=merger_checks,
        )

    def generate_manual_reconstruction_packet(self, *, output_dir: Optional[Path] = None) -> Dict[str, str]:
        """
        Write auditable manual-reconstruction templates and workflow instructions into
        `evaluations/historical_vault/pit_universe/manual_audits/` (zero synthetic constituents).
        """
        out = output_dir or (self.repo.config.vault_root / "pit_universe" / "manual_audits")
        out.mkdir(parents=True, exist_ok=True)
        merger_info = self.audit_merger_watchlist_history()

        workflow_path = out / "pit_jan2022_baseline_workflow.md"
        base50_tpl = out / "jan2022_nifty50_baseline_template.csv"
        base500_tpl = out / "jan2022_nifty500_baseline_template.csv"
        events_tpl = out / "pit_reconstitution_events_template.csv"

        base50_tpl.write_text("Symbol,Company Name,Industry,Series,ISIN Code,Weightage (%)\n", encoding="utf-8")
        base500_tpl.write_text("Symbol,Company Name,Industry,Series,ISIN Code,Weightage (%)\n", encoding="utf-8")
        events_tpl.write_text(
            "index_name,effective_date,event_type,symbol,isin,company_name,replacement_for_isin,circular_ref,verification_status,notes\n",
            encoding="utf-8",
        )

        lines = [
            "# PIT Nifty 50 & Nifty 500 Auditable Manual Reconstruction Workflow (2022–2026)",
            "",
            "Commercial historical EOD constituent files are not present locally, and Nifty Indices Terms of Use ",
            "prohibit unauthorized automated scraping of reconstitution PDFs/pages.",
            "",
            "## 1. Two Permitted Completion Paths",
            "1. **Commercial Procurement (Fastest, Highest Confidence):** Place licensed EOD index constituent archives ",
            f"   inside `{self.repo.config.vault_root / 'pit_universe' / 'vendor_eod'}` and run the vendor importer.",
            "2. **Auditable Manual Official Reconstruction:**",
            "   - Obtain official **January 2022** month-end Factsheet / Index Weightage constituent lists manually from Nifty Indices ",
            "     and populate `jan2022_nifty50_baseline_template.csv` (50 rows) and `jan2022_nifty500_baseline_template.csv` (500 rows).",
            "   - Note: `NIFTY_500_Jan2022.pdf` provides `Symbol`, `Security Name`, `Industry`, `Close Price`, `Index Mcap`, `Weightage (%)` without ISINs; ",
            "     leaving `ISIN Code` blank allows Phase 5B `ingest_jan2022_baseline_csv_bytes()` to resolve canonical ISINs deterministically via Phase 1 `IdentityResolver` as of `2022-01-31`.",
            "   - Obtain every semi-annual Nifty reconstitution press release (Mar/Sep 2022–2026) and ad-hoc merger/demerger replacement notice ",
            "     and log each `INCLUSION`, `EXCLUSION`, `MERGER_EXIT`, and `SYMBOL_CHANGE` in `pit_reconstitution_events_template.csv`.",
            "   - Re-run `PITUniverseBuilder.reconstruct_and_validate_pit(...)` until both `NIFTY_50` and `NIFTY_500` achieve:",
            "     - Daily active count == `50` / `500` on 100% of confirmed trading sessions",
            "     - Forward parity against NSE static current anchor (`ind_nifty50list.csv` / `ind_nifty500list.csv`)",
            "     - Zero `BLOCKER` exceptions.",
            "",
            "## 2. Historical Merger Watchlist Observed in Phase 1–3 Vault",
            "",
        ]
        for sym, desc in merger_info.items():
            lines.append(f"- **{sym}:** {desc}")
        lines.append("")
        workflow_path.write_text("\n".join(lines), encoding="utf-8")

        return {
            "workflow_md": str(workflow_path),
            "nifty50_baseline_template_csv": str(base50_tpl),
            "nifty500_baseline_template_csv": str(base500_tpl),
            "events_template_csv": str(events_tpl),
        }

    def ingest_vendor_eod_intervals_csv_bytes(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str = "vendor_eod_intervals.csv",
        source_url: str = "vendor://eod_constituents",
        on_duplicate: str = "return_existing",
    ) -> MembershipEventsIngestResult:
        """
        Ingest commercial vendor interval history (`index_name, symbol, isin, entry_date, exit_date, circular_ref`)
        into immutable vault artifacts and verified `pit_membership_events`.
        """
        logical_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        artifact = self.repo.vault.store_raw_artifact(
            source_name=SourceName.VENDOR_EOD_CONSTITUENTS,
            dataset_type="vendor_eod_intervals_csv",
            logical_date=logical_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="vendor_eod_intervals_v1",
            parser_version="pit_universe_builder_v1",
            http_status=200,
            on_duplicate=on_duplicate,
        )
        try:
            text = _decode_csv_bytes(raw_bytes)
            reader = csv.DictReader(io.StringIO(text))
            req = {"index_name", "symbol", "entry_date"}
            if not reader.fieldnames:
                raise SchemaValidationError("Empty vendor EOD intervals CSV")
            missing = sorted(req - {h.strip() for h in reader.fieldnames if h})
            if missing:
                raise SchemaValidationError(f"Vendor EOD intervals CSV missing columns: {missing}")

            now_utc = datetime.now(timezone.utc).isoformat()
            events_count = unresolved = 0
            for row in reader:
                idx = normalize_pit_index_name(row.get("index_name", ""))
                sym = (row.get("symbol") or "").strip().upper()
                entry_iso = parse_source_date(row.get("entry_date", ""), field_name="entry_date").isoformat()
                exit_raw = (row.get("exit_date") or "").strip()
                exit_iso = parse_source_date(exit_raw, field_name="exit_date").isoformat() if exit_raw else None
                rep_isin = (row.get("isin") or row.get("canonical_isin") or "").strip().upper() or None
                circ = (row.get("circular_ref") or "VENDOR_EOD").strip()
                comp = (row.get("company_name") or "").strip() or None

                canon_isin, _ = self._resolve_canonical_isin_for_date(
                    symbol=sym,
                    as_of_date=entry_iso,
                    reported_isin=rep_isin,
                    series="EQ",
                )
                ver_st = "VERIFIED_OFFICIAL" if canon_isin else "PENDING_MANUAL_REVIEW"
                if canon_isin is None:
                    unresolved += 1

                self.repo.insert_pit_membership_event(
                    PITMembershipEventRecord(
                        event_id=f"vnd_in_{idx}_{entry_iso}_{canon_isin or sym}",
                        index_name=idx,
                        effective_date=entry_iso,
                        event_type="INCLUSION",
                        canonical_isin=canon_isin,
                        symbol=sym,
                        company_name=comp,
                        circular_ref=circ,
                        verification_status=ver_st,
                        source_artifact_id=artifact.artifact_id,
                        created_at_utc=now_utc,
                    )
                )
                events_count += 1
                if exit_iso is not None:
                    self.repo.insert_pit_membership_event(
                        PITMembershipEventRecord(
                            event_id=f"vnd_out_{idx}_{exit_iso}_{canon_isin or sym}",
                            index_name=idx,
                            effective_date=exit_iso,
                            event_type="EXCLUSION",
                            canonical_isin=canon_isin,
                            symbol=sym,
                            company_name=comp,
                            circular_ref=circ,
                            verification_status=ver_st,
                            source_artifact_id=artifact.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    events_count += 1

            self.repo.vault.update_ingestion_status(artifact.artifact_id, ArtifactIngestionStatus.INGESTED)
            return MembershipEventsIngestResult(
                artifact_id=artifact.artifact_id,
                events_ingested=events_count,
                unresolved_identity_events=unresolved,
            )
        except Exception as exc:
            self.repo.vault.update_ingestion_status(
                artifact.artifact_id, ArtifactIngestionStatus.REJECTED_VALIDATION, notes=str(exc)
            )
            raise
