"""Phase 4 — Historical NSE `sec_list` & `eq_band_changes` Ingestion and Reconciliation."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence, Set, Tuple
import uuid

import requests

from swing_automate.data_foundation.config import DEFAULT_HTTP_ACCEPT_ENCODING
from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    CheckpointStatus,
    CircuitBandKind,
    CircuitBandRecord,
    CircuitDailyCoverageRecord,
    EqBandChangeRecord,
    IdentityExceptionRecord,
    IngestionCheckpointRecord,
    MappingResolutionStatus,
    SessionStatus,
    SourceName,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.security_master_builder import _decode_text_preserving_legacy
from swing_automate.data_foundation.validators import (
    parse_source_date,
    validate_circuit_band_record,
    validate_schema,
)

SEC_LIST_FAMILY = "SEC_LIST"
EQ_BAND_CHANGES_FAMILY = "EQ_BAND_CHANGES"
_STANDARD_BANDS = {2.0, 5.0, 10.0, 20.0, 40.0}
_MISSING_BAND_TOKENS = {"", "-", "--", "NA", "N/A", "NULL", "NONE"}


def build_sec_list_url(trade_date: date | str) -> Tuple[str, str]:
    dt = parse_source_date(trade_date, field_name="trade_date")
    filename = f"sec_list_{dt.strftime('%d%m%Y')}.csv"
    return f"https://nsearchives.nseindia.com/content/equities/{filename}", filename


def build_eq_band_changes_url(trade_date: date | str) -> Tuple[str, str]:
    dt = parse_source_date(trade_date, field_name="trade_date")
    filename = f"eq_band_changes_{dt.strftime('%d%m%Y')}.csv"
    return f"https://nsearchives.nseindia.com/content/equities/{filename}", filename


def _deterministic_id(prefix: str, *parts: str) -> str:
    payload = "|".join(parts).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(payload).hexdigest()[:24]}"


def _parse_band_field(raw_band: str) -> Tuple[CircuitBandKind, Optional[float], bool, str]:
    """
    Parse raw NSE `Band` / `To` token into strict explicit states.

    NEVER infers `EXPLICIT_NO_BAND` from blank or missing text.
    """
    clean = (raw_band or "").strip()
    if clean.upper() in _MISSING_BAND_TOKENS:
        return CircuitBandKind.MISSING_CIRCUIT_DATA, None, False, "MISSING_CIRCUIT_DATA"
    if clean.replace(" ", "").upper() == "NOBAND":
        return CircuitBandKind.EXPLICIT_NO_BAND, None, True, "AVAILABLE_VALID"
    try:
        pct = float(clean)
    except ValueError:
        return CircuitBandKind.CORRUPTED_SOURCE, None, False, "CORRUPTED_LIMITS"
    if pct <= 0.0 or pct > 100.0:
        return CircuitBandKind.CORRUPTED_SOURCE, None, False, "CORRUPTED_LIMITS"
    return CircuitBandKind.FIXED_BAND, pct, False, "AVAILABLE_VALID"


def _bands_match(eq_band_to: str, db_band_kind: str, db_band_pct: Optional[float], db_is_no_band: bool) -> bool:
    kind_to, pct_to, no_band_to, _ = _parse_band_field(eq_band_to)
    if kind_to == CircuitBandKind.EXPLICIT_NO_BAND:
        return db_band_kind == CircuitBandKind.EXPLICIT_NO_BAND.value and db_is_no_band
    if kind_to == CircuitBandKind.FIXED_BAND and pct_to is not None:
        return (
            db_band_kind == CircuitBandKind.FIXED_BAND.value
            and db_band_pct is not None
            and abs(float(db_band_pct) - pct_to) < 1e-6
        )
    return False


@dataclass(frozen=True)
class CircuitFetchResponse:
    url: str
    filename: str
    http_status: Optional[int]
    raw_bytes: Optional[bytes]
    error_message: Optional[str] = None
    from_local_cache: bool = False


class CircuitFetcherProtocol(Protocol):
    def fetch_sec_list(self, trade_date: date) -> CircuitFetchResponse: ...

    def fetch_eq_band_changes(self, trade_date: date) -> CircuitFetchResponse: ...


class NseCircuitHttpFetcher:
    """HTTP client for `sec_list_{DDMMYYYY}.csv` and `eq_band_changes_{DDMMYYYY}.csv`."""

    def __init__(
        self,
        *,
        local_cache_dir: Optional[Path] = None,
        request_delay_seconds: float = 0.04,
        timeout_seconds: float = 20.0,
        max_retries: int = 3,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.local_cache_dir = Path(local_cache_dir) if local_cache_dir else None
        self.request_delay_seconds = max(0.0, float(request_delay_seconds))
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = max(1, int(max_retries))
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept": "*/*",
                "Accept-Encoding": DEFAULT_HTTP_ACCEPT_ENCODING,
                "Referer": "https://www.nseindia.com/",
            }
        )
        self._last_request_monotonic: Optional[float] = None

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def _get(self, url: str, filename: str) -> CircuitFetchResponse:
        if self.local_cache_dir:
            cached = self.local_cache_dir / filename
            if cached.is_file():
                return CircuitFetchResponse(
                    url=url,
                    filename=filename,
                    http_status=200,
                    raw_bytes=cached.read_bytes(),
                    from_local_cache=True,
                )

        last_err: Optional[str] = None
        last_status: Optional[int] = None
        for attempt in range(self.max_retries):
            if self._last_request_monotonic is not None and self.request_delay_seconds > 0.0:
                elapsed = time.monotonic() - self._last_request_monotonic
                if elapsed < self.request_delay_seconds:
                    time.sleep(self.request_delay_seconds - elapsed)
            self._last_request_monotonic = time.monotonic()
            try:
                resp = self._session.get(url, timeout=self.timeout_seconds)
                last_status = resp.status_code
                if resp.status_code == 200:
                    return CircuitFetchResponse(url=url, filename=filename, http_status=200, raw_bytes=resp.content)
                if resp.status_code == 404:
                    return CircuitFetchResponse(
                        url=url, filename=filename, http_status=404, raw_bytes=None, error_message="HTTP 404 Not Found"
                    )
                last_err = f"HTTP {resp.status_code}"
                if resp.status_code in (403, 429, 500, 502, 503, 504) and attempt + 1 < self.max_retries:
                    time.sleep(min(2.0 * (2**attempt), 8.0))
                    continue
                return CircuitFetchResponse(
                    url=url, filename=filename, http_status=resp.status_code, raw_bytes=None, error_message=last_err
                )
            except requests.RequestException as exc:
                last_err = str(exc)
                if attempt + 1 < self.max_retries:
                    time.sleep(min(1.5 * (2**attempt), 6.0))
                    continue

        return CircuitFetchResponse(
            url=url,
            filename=filename,
            http_status=last_status,
            raw_bytes=None,
            error_message=last_err or "Unknown HTTP error",
        )

    def fetch_sec_list(self, trade_date: date) -> CircuitFetchResponse:
        url, filename = build_sec_list_url(trade_date)
        return self._get(url, filename)

    def fetch_eq_band_changes(self, trade_date: date) -> CircuitFetchResponse:
        url, filename = build_eq_band_changes_url(trade_date)
        return self._get(url, filename)


@dataclass(frozen=True)
class SecListIngestResult:
    trade_date: str
    status: str  # INGESTED, REJECTED_SCHEMA
    artifact_id: str
    was_duplicate: bool
    total_rows: int
    inserted_rows: int
    fixed_band_rows: int
    no_band_rows: int
    unresolved_identity_rows: int
    ambiguous_identity_rows: int
    conflicting_rows: int
    error_message: Optional[str] = None


@dataclass(frozen=True)
class EqBandChangesIngestResult:
    trade_date: str
    status: str  # INGESTED, EMPTY_0_ROWS, REJECTED_SCHEMA
    artifact_id: str
    was_duplicate: bool
    total_rows: int
    matched_sec_list: int
    conflicting_with_sec_list: int
    absent_from_sec_list: int
    unresolved_identity_rows: int
    error_message: Optional[str] = None


class CircuitBandIngestor:
    """
    Phase 4 ingestor for `sec_list_{DDMMYYYY}.csv` and `eq_band_changes_{DDMMYYYY}.csv`.

    Guarantees:
    - Preserves immutable raw CSV artifacts with SHA-256 digests.
    - Distinguishes fixed bands (`2, 5, 10, 20, 40`), explicit `EXPLICIT_NO_BAND`,
      `MISSING_CIRCUIT_DATA`, `AMBIGUOUS_IDENTITY`, unresolved `(Symbol, Series)`,
      and `CORRUPTED_SOURCE` (`CONFLICTING_BAND_EVIDENCE`).
    - Reconciles `eq_band_changes.To` against `sec_list.Band`; conflicts degrade the
      affected `(symbol, series, trade_date)` record cleanly to `CORRUPTED_SOURCE` (`CONFLICTING_BAND_EVIDENCE`)
      so downstream Gate 10 checks fail closed.
    """

    PARSER_VERSION = "phase4_circuit_v1"

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def _expected_day_status(self, iso_date: str) -> str:
        cal = self.repo.get_calendar_session(iso_date)
        return cal.session_status.value if cal is not None else "MISSING_CALENDAR"

    def ingest_sec_list_bytes(
        self,
        raw_bytes: bytes,
        *,
        expected_trade_date: date | str,
        filename: str,
        source_url: str,
        http_status: Optional[int] = 200,
    ) -> SecListIngestResult:
        iso_date = parse_source_date(expected_trade_date, field_name="expected_trade_date").isoformat()
        expected_day_status = self._expected_day_status(iso_date)
        now_utc = datetime.now(timezone.utc).isoformat()

        try:
            text = _decode_text_preserving_legacy(raw_bytes)
            reader = csv.reader(io.StringIO(text))
            raw_headers = next(reader, None)
            if not raw_headers:
                raise ValueError(f"Empty sec_list CSV: {filename!r}")
            norm_headers = validate_schema(SourceName.NSE_SEC_LIST, raw_headers, schema_version="sec_list_v1")

            raw_rows: List[Dict[str, str]] = []
            for raw_row in reader:
                if not any(c.strip() for c in raw_row):
                    continue
                rec = {
                    (norm_headers[idx] if idx < len(norm_headers) else f"_extra_{idx}"): val.strip()
                    for idx, val in enumerate(raw_row)
                }
                raw_rows.append(rec)
            if not raw_rows:
                raise ValueError(f"sec_list contains 0 data rows: {filename!r}")
        except Exception as exc:
            quar = self.repo.vault.quarantine_artifact(
                source_name=SourceName.NSE_SEC_LIST,
                dataset_type="sec_list_circuit_bands",
                logical_date=iso_date,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version="sec_list_v1",
                parser_version=self.PARSER_VERSION,
                rejection_reason=f"SCHEMA_OR_PARSE_ERROR: {exc}",
                http_status=http_status,
            )
            self.repo.upsert_circuit_daily_coverage(
                CircuitDailyCoverageRecord(
                    trade_date=iso_date,
                    dataset_family=SEC_LIST_FAMILY,
                    expected_day_status=expected_day_status,
                    source_status="REJECTED_SCHEMA",
                    http_status=http_status,
                    artifact_id=quar.artifact_id,
                    error_message=str(exc),
                    updated_at_utc=now_utc,
                )
            )
            return SecListIngestResult(
                trade_date=iso_date,
                status="REJECTED_SCHEMA",
                artifact_id=quar.artifact_id,
                was_duplicate=False,
                total_rows=0,
                inserted_rows=0,
                fixed_band_rows=0,
                no_band_rows=0,
                unresolved_identity_rows=0,
                ambiguous_identity_rows=0,
                conflicting_rows=0,
                error_message=str(exc),
            )

        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_SEC_LIST,
            dataset_type="sec_list_circuit_bands",
            logical_date=iso_date,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="sec_list_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        if manifest.ingestion_status == ArtifactIngestionStatus.INGESTED or self.repo.has_circuit_bands_for_date(iso_date):
            return SecListIngestResult(
                trade_date=iso_date,
                status="INGESTED",
                artifact_id=manifest.artifact_id,
                was_duplicate=True,
                total_rows=len(raw_rows),
                inserted_rows=0,
                fixed_band_rows=0,
                no_band_rows=0,
                unresolved_identity_rows=0,
                ambiguous_identity_rows=0,
                conflicting_rows=0,
            )

        # Group by `(Symbol, Series)` first to detect conflicting duplicate rows inside same file
        grouped: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
        for row in raw_rows:
            sym = row.get("Symbol", "").strip().upper()
            ser = row.get("Series", "").strip().upper()
            if not sym or not ser:
                continue
            grouped.setdefault((sym, ser), []).append(row)

        fixed_cnt = 0
        no_band_cnt = 0
        unresolved_cnt = 0
        ambig_cnt = 0
        conflict_cnt = 0
        seen_canon_series: Set[Tuple[str, str]] = set()
        candidates: List[CircuitBandRecord] = []

        with self.repo.db.connect() as read_conn:
            for (sym, ser), items in sorted(grouped.items()):
                distinct_bands = {(it.get("Band", "").strip()) for it in items}
                remarks_joined = "; ".join(
                    sorted({it.get("Remarks", "").strip() for it in items if it.get("Remarks", "").strip()})
                ) or None

                res = self.repo.identity.resolve_symbol(sym, ser, iso_date, conn=read_conn)
                if res.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW:
                    ambig_cnt += 1
                    candidates.append(
                        CircuitBandRecord(
                            canonical_isin=None,
                            trade_date=iso_date,
                            series=ser,
                            symbol_at_date=sym,
                            band_kind=CircuitBandKind.AMBIGUOUS_IDENTITY,
                            band_pct=None,
                            is_no_band=False,
                            remarks=remarks_joined,
                            source_status="AMBIGUOUS_IDENTITY",
                            identity_resolution_status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
                            artifact_id=manifest.artifact_id,
                        )
                    )
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=_deterministic_id("exc_cb_ambig", iso_date, sym, ser),
                            exception_kind="CIRCUIT_AMBIGUOUS_SYMBOL",
                            source_name=SourceName.NSE_SEC_LIST.value,
                            logical_date=iso_date,
                            symbol=sym,
                            series=ser,
                            company_name=items[0].get("Security Name") or None,
                            details_json=json.dumps({"reason": res.reason, "matched_isins": list(res.matched_isins)}),
                            resolution_status="AMBIGUOUS",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    continue

                if res.status != MappingResolutionStatus.RESOLVED or not res.canonical_isin:
                    canon_isin: Optional[str] = None
                    id_status = MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW
                    unresolved_cnt += 1
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=_deterministic_id("exc_cb_unres", iso_date, sym, ser),
                            exception_kind="CIRCUIT_UNRESOLVED_SYMBOL",
                            source_name=SourceName.NSE_SEC_LIST.value,
                            logical_date=iso_date,
                            symbol=sym,
                            series=ser,
                            company_name=items[0].get("Security Name") or None,
                            details_json=json.dumps({"reason": res.reason, "band": items[0].get("Band")}),
                            resolution_status="UNRESOLVED",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                else:
                    canon_isin = res.canonical_isin
                    id_status = MappingResolutionStatus.RESOLVED

                # Guard against duplicate (canonical_isin, series) via distinct symbols on same date
                if canon_isin is not None and (canon_isin, ser) in seen_canon_series:
                    conflict_cnt += 1
                    candidates.append(
                        CircuitBandRecord(
                            canonical_isin=None,
                            trade_date=iso_date,
                            series=ser,
                            symbol_at_date=sym,
                            band_kind=CircuitBandKind.CORRUPTED_SOURCE,
                            band_pct=None,
                            is_no_band=False,
                            remarks=f"Duplicate canonical ISIN {canon_isin} on same (series={ser}, date={iso_date})",
                            source_status="CONFLICTING_BAND_EVIDENCE",
                            identity_resolution_status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
                            artifact_id=manifest.artifact_id,
                        )
                    )
                    continue

                if canon_isin is not None:
                    seen_canon_series.add((canon_isin, ser))

                if len(distinct_bands) > 1:
                    conflict_cnt += 1
                    candidates.append(
                        CircuitBandRecord(
                            canonical_isin=canon_isin,
                            trade_date=iso_date,
                            series=ser,
                            symbol_at_date=sym,
                            band_kind=CircuitBandKind.CORRUPTED_SOURCE,
                            band_pct=None,
                            is_no_band=False,
                            remarks=f"Conflicting duplicate rows in sec_list: {sorted(distinct_bands)}",
                            source_status="CONFLICTING_BAND_EVIDENCE",
                            identity_resolution_status=id_status,
                            artifact_id=manifest.artifact_id,
                        )
                    )
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=_deterministic_id("exc_cb_conf", iso_date, sym, ser),
                            exception_kind="CIRCUIT_CONFLICTING_EVIDENCE",
                            source_name=SourceName.NSE_SEC_LIST.value,
                            logical_date=iso_date,
                            symbol=sym,
                            series=ser,
                            reported_isin=canon_isin,
                            details_json=json.dumps({"conflicting_bands": sorted(distinct_bands)}),
                            resolution_status="AMBIGUOUS",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    continue

                raw_band = items[0].get("Band", "")
                band_kind, band_pct, is_no_band, src_status = _parse_band_field(raw_band)
                if band_kind == CircuitBandKind.FIXED_BAND:
                    fixed_cnt += 1
                elif band_kind == CircuitBandKind.EXPLICIT_NO_BAND:
                    no_band_cnt += 1

                candidates.append(
                    CircuitBandRecord(
                        canonical_isin=canon_isin,
                        trade_date=iso_date,
                        series=ser,
                        symbol_at_date=sym,
                        band_kind=band_kind,
                        band_pct=band_pct,
                        is_no_band=is_no_band,
                        remarks=remarks_joined,
                        source_status=src_status,
                        identity_resolution_status=id_status,
                        artifact_id=manifest.artifact_id,
                    )
                )

        inserted = self.repo.insert_circuit_bands_batch(candidates)
        self.repo.vault.update_ingestion_status(
            manifest.artifact_id,
            ArtifactIngestionStatus.INGESTED,
            notes=(
                f"sec_list ingested: inserted={inserted}, fixed={fixed_cnt}, no_band={no_band_cnt}, "
                f"unres={unresolved_cnt}, ambig={ambig_cnt}, conflict={conflict_cnt}"
            ),
        )
        self.repo.upsert_circuit_daily_coverage(
            CircuitDailyCoverageRecord(
                trade_date=iso_date,
                dataset_family=SEC_LIST_FAMILY,
                expected_day_status=expected_day_status,
                source_status="INGESTED",
                http_status=http_status,
                artifact_id=manifest.artifact_id,
                total_rows=len(raw_rows),
                fixed_band_rows=fixed_cnt,
                no_band_rows=no_band_cnt,
                unresolved_identity_rows=unresolved_cnt,
                ambiguous_identity_rows=ambig_cnt,
                conflicting_rows=conflict_cnt,
                reconciled_band_changes=0,
                updated_at_utc=now_utc,
            )
        )
        return SecListIngestResult(
            trade_date=iso_date,
            status="INGESTED",
            artifact_id=manifest.artifact_id,
            was_duplicate=False,
            total_rows=len(raw_rows),
            inserted_rows=inserted,
            fixed_band_rows=fixed_cnt,
            no_band_rows=no_band_cnt,
            unresolved_identity_rows=unresolved_cnt,
            ambiguous_identity_rows=ambig_cnt,
            conflicting_rows=conflict_cnt,
        )

    def ingest_eq_band_changes_bytes(
        self,
        raw_bytes: bytes,
        *,
        expected_trade_date: date | str,
        filename: str,
        source_url: str,
        http_status: Optional[int] = 200,
    ) -> EqBandChangesIngestResult:
        iso_date = parse_source_date(expected_trade_date, field_name="expected_trade_date").isoformat()
        expected_day_status = self._expected_day_status(iso_date)
        now_utc = datetime.now(timezone.utc).isoformat()

        try:
            text = _decode_text_preserving_legacy(raw_bytes)
            reader = csv.reader(io.StringIO(text))
            raw_headers = next(reader, None)
            if not raw_headers:
                raise ValueError(f"Empty eq_band_changes CSV: {filename!r}")
            norm_headers = validate_schema(
                SourceName.NSE_EQ_BAND_CHANGES, raw_headers, schema_version="eq_band_changes_v1"
            )

            raw_rows: List[Dict[str, str]] = []
            for raw_row in reader:
                if not any(c.strip() for c in raw_row):
                    continue
                rec = {
                    (norm_headers[idx] if idx < len(norm_headers) else f"_extra_{idx}"): val.strip()
                    for idx, val in enumerate(raw_row)
                }
                if rec.get("Symbol", "").strip() and rec.get("Series", "").strip():
                    raw_rows.append(rec)
        except Exception as exc:
            quar = self.repo.vault.quarantine_artifact(
                source_name=SourceName.NSE_EQ_BAND_CHANGES,
                dataset_type="eq_band_changes",
                logical_date=iso_date,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version="eq_band_changes_v1",
                parser_version=self.PARSER_VERSION,
                rejection_reason=f"SCHEMA_OR_PARSE_ERROR: {exc}",
                http_status=http_status,
            )
            self.repo.upsert_circuit_daily_coverage(
                CircuitDailyCoverageRecord(
                    trade_date=iso_date,
                    dataset_family=EQ_BAND_CHANGES_FAMILY,
                    expected_day_status=expected_day_status,
                    source_status="REJECTED_SCHEMA",
                    http_status=http_status,
                    artifact_id=quar.artifact_id,
                    error_message=str(exc),
                    updated_at_utc=now_utc,
                )
            )
            return EqBandChangesIngestResult(
                trade_date=iso_date,
                status="REJECTED_SCHEMA",
                artifact_id=quar.artifact_id,
                was_duplicate=False,
                total_rows=0,
                matched_sec_list=0,
                conflicting_with_sec_list=0,
                absent_from_sec_list=0,
                unresolved_identity_rows=0,
                error_message=str(exc),
            )

        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_EQ_BAND_CHANGES,
            dataset_type="eq_band_changes",
            logical_date=iso_date,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="eq_band_changes_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        if manifest.ingestion_status == ArtifactIngestionStatus.INGESTED or self.repo.has_eq_band_changes_for_date(iso_date):
            return EqBandChangesIngestResult(
                trade_date=iso_date,
                status="EMPTY_0_ROWS" if not raw_rows else "INGESTED",
                artifact_id=manifest.artifact_id,
                was_duplicate=True,
                total_rows=len(raw_rows),
                matched_sec_list=0,
                conflicting_with_sec_list=0,
                absent_from_sec_list=0,
                unresolved_identity_rows=0,
            )

        if not raw_rows:
            self.repo.vault.update_ingestion_status(
                manifest.artifact_id, ArtifactIngestionStatus.INGESTED, notes="eq_band_changes 0 change rows"
            )
            self.repo.upsert_circuit_daily_coverage(
                CircuitDailyCoverageRecord(
                    trade_date=iso_date,
                    dataset_family=EQ_BAND_CHANGES_FAMILY,
                    expected_day_status=expected_day_status,
                    source_status="EMPTY_0_ROWS",
                    http_status=http_status,
                    artifact_id=manifest.artifact_id,
                    total_rows=0,
                    updated_at_utc=now_utc,
                )
            )
            return EqBandChangesIngestResult(
                trade_date=iso_date,
                status="EMPTY_0_ROWS",
                artifact_id=manifest.artifact_id,
                was_duplicate=False,
                total_rows=0,
                matched_sec_list=0,
                conflicting_with_sec_list=0,
                absent_from_sec_list=0,
                unresolved_identity_rows=0,
            )

        matched = 0
        conflicting = 0
        absent = 0
        unresolved = 0
        events: List[EqBandChangeRecord] = []
        conflict_updates: List[Tuple[str, str, str, str]] = []

        with self.repo.db.connect() as conn:
            sec_rows = {
                (str(r["symbol_at_date"]), str(r["series"])): r
                for r in conn.execute(
                    "SELECT band_id, symbol_at_date, series, band_kind, band_pct, is_no_band "
                    "FROM daily_circuit_bands WHERE trade_date = ?",
                    (iso_date,),
                ).fetchall()
            }
            has_sec_list_today = bool(sec_rows)

            for r in raw_rows:
                sym = r.get("Symbol", "").strip().upper()
                ser = r.get("Series", "").strip().upper()
                sec_name = r.get("Security Name", "").strip()
                b_from = r.get("From", "").strip()
                b_to = r.get("To", "").strip()
                remarks = r.get("Remarks", "").strip() or None

                id_res = self.repo.identity.resolve_symbol(sym, ser, iso_date, conn=conn)
                canon = id_res.canonical_isin if id_res.status == MappingResolutionStatus.RESOLVED else None
                if canon is None:
                    unresolved += 1

                if not has_sec_list_today:
                    recon_status = "PENDING_SEC_LIST"
                elif (sym, ser) not in sec_rows:
                    recon_status = "ABSENT_FROM_SEC_LIST"
                    absent += 1
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=_deterministic_id("exc_ec_abs", iso_date, sym, ser),
                            exception_kind="CIRCUIT_CHANGE_ABSENT_IN_SEC_LIST",
                            source_name=SourceName.NSE_EQ_BAND_CHANGES.value,
                            logical_date=iso_date,
                            symbol=sym,
                            series=ser,
                            reported_isin=canon,
                            company_name=sec_name or None,
                            details_json=json.dumps({"from": b_from, "to": b_to}),
                            resolution_status="INFORMATIONAL",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                else:
                    sec_row = sec_rows[(sym, ser)]
                    if _bands_match(
                        b_to,
                        str(sec_row["band_kind"]),
                        float(sec_row["band_pct"]) if sec_row["band_pct"] is not None else None,
                        bool(int(sec_row["is_no_band"])),
                    ):
                        recon_status = "MATCHED_SEC_LIST"
                        matched += 1
                    else:
                        recon_status = "CONFLICTING_WITH_SEC_LIST"
                        conflicting += 1
                        conflict_note = (
                            f"Conflict on {iso_date}: sec_list band="
                            f"{sec_row['band_pct'] if not int(sec_row['is_no_band']) else 'No Band'} "
                            f"!= eq_band_changes To={b_to!r}"
                        )
                        conflict_updates.append((conflict_note, str(sec_row["band_id"]), sym, ser))
                        self.repo.record_identity_exception(
                            IdentityExceptionRecord(
                                exception_id=_deterministic_id("exc_ec_conf", iso_date, sym, ser),
                                exception_kind="CIRCUIT_CONFLICTING_EVIDENCE",
                                source_name=SourceName.NSE_EQ_BAND_CHANGES.value,
                                logical_date=iso_date,
                                symbol=sym,
                                series=ser,
                                reported_isin=canon,
                                company_name=sec_name or None,
                                details_json=json.dumps(
                                    {
                                        "sec_list_band": sec_row["band_pct"] if not int(sec_row["is_no_band"]) else "No Band",
                                        "eq_band_changes_from": b_from,
                                        "eq_band_changes_to": b_to,
                                    }
                                ),
                                resolution_status="AMBIGUOUS",
                                artifact_id=manifest.artifact_id,
                                created_at_utc=now_utc,
                            )
                        )

                events.append(
                    EqBandChangeRecord(
                        change_id=_deterministic_id("ebc", iso_date, sym, ser, b_from, b_to),
                        trade_date=iso_date,
                        symbol=sym,
                        series=ser,
                        security_name=sec_name,
                        canonical_isin=canon,
                        identity_resolution_status=id_res.status,
                        band_from=b_from,
                        band_to=b_to,
                        remarks=remarks,
                        reconciliation_status=recon_status,
                        artifact_id=manifest.artifact_id,
                    )
                )

            for conflict_note, band_id, _, _ in conflict_updates:
                conn.execute(
                    """
                    UPDATE daily_circuit_bands
                       SET band_kind     = 'CORRUPTED_SOURCE',
                           band_pct      = NULL,
                           is_no_band    = 0,
                           source_status = 'CONFLICTING_BAND_EVIDENCE',
                           remarks       = COALESCE(remarks || ' | ', '') || ?
                     WHERE band_id = ?
                    """,
                    (conflict_note, band_id),
                )
            conn.commit()

        self.repo.insert_eq_band_changes_batch(events)
        self.repo.vault.update_ingestion_status(
            manifest.artifact_id,
            ArtifactIngestionStatus.INGESTED,
            notes=(
                f"eq_band_changes ingested: rows={len(events)}, matched={matched}, "
                f"conflicting={conflicting}, absent={absent}"
            ),
        )
        self.repo.upsert_circuit_daily_coverage(
            CircuitDailyCoverageRecord(
                trade_date=iso_date,
                dataset_family=EQ_BAND_CHANGES_FAMILY,
                expected_day_status=expected_day_status,
                source_status="INGESTED",
                http_status=http_status,
                artifact_id=manifest.artifact_id,
                total_rows=len(events),
                unresolved_identity_rows=unresolved,
                conflicting_rows=conflicting,
                reconciled_band_changes=matched,
                updated_at_utc=now_utc,
            )
        )
        return EqBandChangesIngestResult(
            trade_date=iso_date,
            status="INGESTED",
            artifact_id=manifest.artifact_id,
            was_duplicate=False,
            total_rows=len(events),
            matched_sec_list=matched,
            conflicting_with_sec_list=conflicting,
            absent_from_sec_list=absent,
            unresolved_identity_rows=unresolved,
        )


@dataclass(frozen=True)
class Phase4BackfillSummary:
    start_date: str
    end_date: str
    total_calendar_dates: int
    holiday_or_weekend_skipped: int
    sec_list_ingested_dates: int
    sec_list_skipped_existing_dates: int
    sec_list_missing_404_dates: int
    sec_list_rejected_dates: int
    sec_list_http_error_dates: int
    eq_changes_ingested_dates: int
    eq_changes_empty_dates: int
    eq_changes_skipped_existing_dates: int
    eq_changes_missing_404_dates: int
    eq_changes_rejected_dates: int
    eq_changes_http_error_dates: int
    total_circuit_rows_inserted: int
    missing_confirmed_sec_list_dates: Tuple[str, ...] = field(default_factory=tuple)


class Phase4BackfillRunner:
    """Checkpointed historical `sec_list` & `eq_band_changes` backfill runner."""

    PIPELINE_NAME = "phase4_circuit_backfill"

    def __init__(
        self,
        repo: HistoricalFoundationRepository,
        fetcher: CircuitFetcherProtocol,
        *,
        ingestor: Optional[CircuitBandIngestor] = None,
    ) -> None:
        self.repo = repo
        self.fetcher = fetcher
        self.ingestor = ingestor or CircuitBandIngestor(repo)

    def run(
        self,
        start_date: date | str,
        end_date: date | str,
        *,
        partition_key: str = "circuit_2022_2026",
        checkpoint_every: int = 10,
    ) -> Phase4BackfillSummary:
        start_dt = parse_source_date(start_date, field_name="start_date")
        end_dt = parse_source_date(end_date, field_name="end_date")
        if end_dt < start_dt:
            raise ValueError(f"end_date {end_dt} precedes start_date {start_dt}")

        existing_cp = self.repo.get_checkpoint(self.PIPELINE_NAME, partition_key)
        attempt = (existing_cp.attempt_count if existing_cp else 0) + 1
        self.repo.upsert_checkpoint(
            IngestionCheckpointRecord(
                pipeline_name=self.PIPELINE_NAME,
                partition_key=partition_key,
                status=CheckpointStatus.IN_PROGRESS,
                last_completed_date=existing_cp.last_completed_date if existing_cp else None,
                attempt_count=attempt,
                checkpoint_meta_json=json.dumps({"start_date": start_dt.isoformat(), "end_date": end_dt.isoformat()}),
                updated_at_utc=datetime.now(timezone.utc).isoformat(),
            )
        )

        total_days = 0
        holiday_skipped = 0
        sl_ing, sl_skip, sl_404, sl_rej, sl_err = 0, 0, 0, 0, 0
        ec_ing, ec_emp, ec_skip, ec_404, ec_rej, ec_err = 0, 0, 0, 0, 0, 0
        total_rows = 0
        missing_confirmed: List[str] = []

        cur = start_dt
        try:
            while cur <= end_dt:
                total_days += 1
                iso = cur.isoformat()
                cal = self.repo.get_calendar_session(iso)
                expected_status = cal.session_status.value if cal is not None else "MISSING_CALENDAR"

                if cal is not None and cal.session_status == SessionStatus.CONFIRMED_HOLIDAY:
                    holiday_skipped += 1
                    now_utc = datetime.now(timezone.utc).isoformat()
                    for fam in (SEC_LIST_FAMILY, EQ_BAND_CHANGES_FAMILY):
                        self.repo.upsert_circuit_daily_coverage(
                            CircuitDailyCoverageRecord(
                                trade_date=iso,
                                dataset_family=fam,
                                expected_day_status=expected_status,
                                source_status="HOLIDAY_SKIPPED",
                                updated_at_utc=now_utc,
                            )
                        )
                    cur += timedelta(days=1)
                    continue

                if self.repo.has_circuit_bands_for_date(iso):
                    sl_skip += 1
                else:
                    sl_resp = self.fetcher.fetch_sec_list(cur)
                    if sl_resp.http_status == 200 and sl_resp.raw_bytes is not None:
                        sres = self.ingestor.ingest_sec_list_bytes(
                            sl_resp.raw_bytes,
                            expected_trade_date=iso,
                            filename=sl_resp.filename,
                            source_url=sl_resp.url,
                            http_status=200,
                        )
                        if sres.status == "INGESTED":
                            sl_ing += 1
                            total_rows += sres.inserted_rows
                        else:
                            sl_rej += 1
                    elif sl_resp.http_status == 404:
                        sl_404 += 1
                        self.repo.upsert_circuit_daily_coverage(
                            CircuitDailyCoverageRecord(
                                trade_date=iso,
                                dataset_family=SEC_LIST_FAMILY,
                                expected_day_status=expected_status,
                                source_status="MISSING_SOURCE_404",
                                http_status=404,
                                error_message=sl_resp.error_message,
                                updated_at_utc=datetime.now(timezone.utc).isoformat(),
                            )
                        )
                        if expected_status in (
                            SessionStatus.CONFIRMED_TRADING.value,
                            SessionStatus.EXCEPTIONAL_TRADING.value,
                        ):
                            missing_confirmed.append(iso)
                            self.repo.record_identity_exception(
                                IdentityExceptionRecord(
                                    exception_id=_deterministic_id("exc_miss_seclist", iso),
                                    exception_kind="MISSING_CIRCUIT_SESSION_SOURCE",
                                    source_name=SEC_LIST_FAMILY,
                                    logical_date=iso,
                                    details_json=json.dumps({"expected_day_status": expected_status, "http_status": 404}),
                                    resolution_status="UNRESOLVED",
                                    created_at_utc=datetime.now(timezone.utc).isoformat(),
                                )
                            )
                    else:
                        sl_err += 1
                        self.repo.upsert_circuit_daily_coverage(
                            CircuitDailyCoverageRecord(
                                trade_date=iso,
                                dataset_family=SEC_LIST_FAMILY,
                                expected_day_status=expected_status,
                                source_status="HTTP_ERROR",
                                http_status=sl_resp.http_status,
                                error_message=sl_resp.error_message,
                                updated_at_utc=datetime.now(timezone.utc).isoformat(),
                            )
                        )
                        if expected_status in (
                            SessionStatus.CONFIRMED_TRADING.value,
                            SessionStatus.EXCEPTIONAL_TRADING.value,
                        ):
                            missing_confirmed.append(iso)

                if self.repo.has_eq_band_changes_for_date(iso):
                    ec_skip += 1
                else:
                    ec_resp = self.fetcher.fetch_eq_band_changes(cur)
                    if ec_resp.http_status == 200 and ec_resp.raw_bytes is not None:
                        eres = self.ingestor.ingest_eq_band_changes_bytes(
                            ec_resp.raw_bytes,
                            expected_trade_date=iso,
                            filename=ec_resp.filename,
                            source_url=ec_resp.url,
                            http_status=200,
                        )
                        if eres.status == "INGESTED":
                            ec_ing += 1
                        elif eres.status == "EMPTY_0_ROWS":
                            ec_emp += 1
                        else:
                            ec_rej += 1
                    elif ec_resp.http_status == 404:
                        ec_404 += 1
                        self.repo.upsert_circuit_daily_coverage(
                            CircuitDailyCoverageRecord(
                                trade_date=iso,
                                dataset_family=EQ_BAND_CHANGES_FAMILY,
                                expected_day_status=expected_status,
                                source_status="MISSING_SOURCE_404",
                                http_status=404,
                                error_message=ec_resp.error_message,
                                updated_at_utc=datetime.now(timezone.utc).isoformat(),
                            )
                        )
                    else:
                        ec_err += 1
                        self.repo.upsert_circuit_daily_coverage(
                            CircuitDailyCoverageRecord(
                                trade_date=iso,
                                dataset_family=EQ_BAND_CHANGES_FAMILY,
                                expected_day_status=expected_status,
                                source_status="HTTP_ERROR",
                                http_status=ec_resp.http_status,
                                error_message=ec_resp.error_message,
                                updated_at_utc=datetime.now(timezone.utc).isoformat(),
                            )
                        )

                if checkpoint_every > 0 and (total_days % checkpoint_every == 0):
                    self.repo.upsert_checkpoint(
                        IngestionCheckpointRecord(
                            pipeline_name=self.PIPELINE_NAME,
                            partition_key=partition_key,
                            status=CheckpointStatus.IN_PROGRESS,
                            last_completed_date=iso,
                            attempt_count=attempt,
                            checkpoint_meta_json=json.dumps({"sl_ing": sl_ing, "ec_ing": ec_ing, "rows": total_rows}),
                            updated_at_utc=datetime.now(timezone.utc).isoformat(),
                        )
                    )
                cur += timedelta(days=1)

            self.repo.upsert_checkpoint(
                IngestionCheckpointRecord(
                    pipeline_name=self.PIPELINE_NAME,
                    partition_key=partition_key,
                    status=CheckpointStatus.COMPLETED,
                    last_completed_date=end_dt.isoformat(),
                    attempt_count=attempt,
                    checkpoint_meta_json=json.dumps({"sl_ing": sl_ing, "ec_ing": ec_ing, "rows": total_rows}),
                    updated_at_utc=datetime.now(timezone.utc).isoformat(),
                )
            )
        except Exception as exc:
            self.repo.upsert_checkpoint(
                IngestionCheckpointRecord(
                    pipeline_name=self.PIPELINE_NAME,
                    partition_key=partition_key,
                    status=CheckpointStatus.FAILED,
                    last_completed_date=cur.isoformat(),
                    attempt_count=attempt,
                    last_error=str(exc),
                    updated_at_utc=datetime.now(timezone.utc).isoformat(),
                )
            )
            raise

        return Phase4BackfillSummary(
            start_date=start_dt.isoformat(),
            end_date=end_dt.isoformat(),
            total_calendar_dates=total_days,
            holiday_or_weekend_skipped=holiday_skipped,
            sec_list_ingested_dates=sl_ing,
            sec_list_skipped_existing_dates=sl_skip,
            sec_list_missing_404_dates=sl_404,
            sec_list_rejected_dates=sl_rej,
            sec_list_http_error_dates=sl_err,
            eq_changes_ingested_dates=ec_ing,
            eq_changes_empty_dates=ec_emp,
            eq_changes_skipped_existing_dates=ec_skip,
            eq_changes_missing_404_dates=ec_404,
            eq_changes_rejected_dates=ec_rej,
            eq_changes_http_error_dates=ec_err,
            total_circuit_rows_inserted=total_rows,
            missing_confirmed_sec_list_dates=tuple(sorted(set(missing_confirmed))),
        )
