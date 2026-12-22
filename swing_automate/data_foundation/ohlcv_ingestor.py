"""Phase 2 — Raw Historical CM Bhavcopy & `sec_bhavdata_full` Delivery Ingestion."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import hashlib
import io
import json
import math
from typing import Dict, List, Optional, Sequence, Set, Tuple

from swing_automate.data_foundation.exceptions import (
    DataFoundationError,
    DuplicateKeyError,
    ISINValidationError,
    SchemaValidationError,
    SourceDateValidationError,
)
from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    DailyIngestionCoverageRecord,
    DeliveryStatus,
    IdentityExceptionRecord,
    MappingResolutionStatus,
    MissingDataClassification,
    RawArtifactManifestRecord,
    RawDailyDeliveryRecord,
    RawDailyOHLCVRecord,
    SourceName,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.security_master_builder import (
    CumulativeSecurityMasterBuilder,
    _extract_csv_text,
)
from swing_automate.data_foundation.validators import (
    parse_source_date,
    validate_isin,
    validate_raw_delivery_record,
    validate_raw_ohlcv_record,
    validate_schema,
    validate_source_date,
)

CM_BHAVCOPY_FAMILY = "CM_BHAVCOPY"
SEC_BHAVDATA_FULL_FAMILY = "SEC_BHAVDATA_FULL"
DEFAULT_UDIFF_TRANSITION_DATE = date(2024, 7, 8)
_DASH_TOKENS = {"-", "--", "N/A", "NA", "NULL"}


def _deterministic_exc_id(kind: str, logical_date: str, symbol: str, series: str, extra: str) -> str:
    payload = f"{kind}|{logical_date}|{symbol}|{series}|{extra}".encode("utf-8")
    return f"exc_{hashlib.sha256(payload).hexdigest()[:24]}"


def _parse_required_float(raw: Optional[str], field_name: str) -> float:
    text = (raw or "").strip()
    if not text or text.upper() in _DASH_TOKENS:
        raise SchemaValidationError(f"Missing required float field {field_name!r}: {raw!r}")
    try:
        val = float(text)
    except ValueError as exc:
        raise SchemaValidationError(f"Malformed float in {field_name!r}: {raw!r}") from exc
    if not math.isfinite(val):
        raise SchemaValidationError(f"Non-finite float in {field_name!r}: {raw!r}")
    return val


def _parse_optional_float(raw: Optional[str], field_name: str) -> Optional[float]:
    text = (raw or "").strip()
    if not text or text.upper() in _DASH_TOKENS:
        return None
    try:
        val = float(text)
    except ValueError as exc:
        raise SchemaValidationError(f"Malformed float in optional field {field_name!r}: {raw!r}") from exc
    if not math.isfinite(val):
        raise SchemaValidationError(f"Non-finite float in optional field {field_name!r}: {raw!r}")
    return val


def _parse_required_int(raw: Optional[str], field_name: str) -> int:
    text = (raw or "").strip()
    if not text or text.upper() in _DASH_TOKENS:
        raise SchemaValidationError(f"Missing required integer field {field_name!r}: {raw!r}")
    try:
        num = float(text)
    except ValueError as exc:
        raise SchemaValidationError(f"Malformed integer in {field_name!r}: {raw!r}") from exc
    if not math.isfinite(num) or not num.is_integer():
        raise SchemaValidationError(f"Non-integer value in {field_name!r}: {raw!r}")
    return int(num)


def _parse_optional_int(raw: Optional[str], field_name: str) -> Optional[int]:
    text = (raw or "").strip()
    if not text or text.upper() in _DASH_TOKENS:
        return None
    try:
        num = float(text)
    except ValueError as exc:
        raise SchemaValidationError(f"Malformed integer in optional field {field_name!r}: {raw!r}") from exc
    if not math.isfinite(num) or not num.is_integer():
        raise SchemaValidationError(f"Non-integer value in optional field {field_name!r}: {raw!r}")
    return int(num)


def _detect_bhavcopy_schema(headers: Sequence[str], expected_dt: date, transition_dt: date) -> Tuple[SourceName, str]:
    cleaned = {h.strip() for h in headers if h.strip()}
    if "TradDt" in cleaned or "TckrSymb" in cleaned:
        return SourceName.NSE_BHAVCOPY_UDIFF, "udiff_v1"
    if "TIMESTAMP" in cleaned or "SYMBOL" in cleaned:
        return SourceName.NSE_BHAVCOPY_LEGACY, "pre_udiff_v1"
    if expected_dt >= transition_dt:
        return SourceName.NSE_BHAVCOPY_UDIFF, "udiff_v1"
    return SourceName.NSE_BHAVCOPY_LEGACY, "pre_udiff_v1"


@dataclass(frozen=True)
class BhavcopyOHLCVIngestResult:
    trade_date: str
    status: str  # INGESTED, REJECTED_STALE_DATE, REJECTED_SCHEMA
    source_name: str
    schema_version: str
    artifact_id: Optional[str]
    was_duplicate: bool
    total_rows: int
    accepted_rows: int
    rejected_rows: int
    unresolved_identity_rows: int
    discovered_new_isins: int
    error_message: Optional[str] = None
    row_errors: Tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class DeliveryIngestResult:
    trade_date: str
    status: str  # INGESTED, REJECTED_STALE_DATE, REJECTED_SCHEMA
    source_name: str
    schema_version: str
    artifact_id: Optional[str]
    was_duplicate: bool
    total_rows: int
    accepted_rows: int
    rejected_rows: int
    unresolved_identity_rows: int
    t2t_dash_rows: int
    missing_delivery_field_rows: int
    error_message: Optional[str] = None
    row_errors: Tuple[str, ...] = field(default_factory=tuple)


class RawOHLCVAndDeliveryIngestor:
    """
    Phase 2 causal raw exchange bar & delivery ingestor.

    Guarantees:
    - Raw exchange prices and turnover are stored completely unadjusted.
    - Legacy pre-UDiFF (`pre_udiff_v1`) and post-UDiFF (`udiff_v1`) Bhavcopy payloads
      normalize into the single `raw_daily_ohlcv` contract keyed on `(canonical_isin, series, trade_date)`.
    - `sec_bhavdata_full` delivery payloads (`sec_bhavdata_full_v1`) are stored separately
      into `raw_daily_delivery` after whitespace stripping, `DATE1` equality checking,
      explicit `'-'` / missing handling, and Phase 1 `IdentityResolver.resolve_symbol` lookup.
    - Stale-date payloads (even with HTTP 200) and corrupt schemas are quarantined, recorded in
      `daily_ingestion_coverage`, and never inserted into raw market data tables.
    """

    PARSER_VERSION = "phase2_raw_ohlcv_delivery_v1"

    def __init__(
        self,
        repo: HistoricalFoundationRepository,
        *,
        udiff_transition_date: date = DEFAULT_UDIFF_TRANSITION_DATE,
    ) -> None:
        self.repo = repo
        self.udiff_transition_date = udiff_transition_date
        self._sec_builder = CumulativeSecurityMasterBuilder(repo)

    def _expected_day_status(self, iso_date: str) -> str:
        cal = self.repo.get_calendar_session(iso_date)
        return cal.session_status.value if cal is not None else "MISSING_CALENDAR"

    def _known_isins(self) -> Set[str]:
        with self.repo.db.connect() as conn:
            rows = conn.execute("SELECT canonical_isin FROM security_master").fetchall()
        return {str(r["canonical_isin"]) for r in rows}

    def ingest_cm_bhavcopy_bytes(
        self,
        raw_bytes: bytes,
        *,
        expected_trade_date: date | str,
        filename: str,
        source_url: str,
        http_status: Optional[int] = 200,
        allow_new_security_discovery: bool = True,
    ) -> BhavcopyOHLCVIngestResult:
        """
        Validate, vault, resolve identity, and persist immutable `raw_daily_ohlcv` bars
        from one NSE CM Bhavcopy archive/CSV.
        """
        expected_dt = parse_source_date(expected_trade_date, field_name="expected_trade_date")
        expected_iso = expected_dt.isoformat()
        expected_day_status = self._expected_day_status(expected_iso)
        now_utc = datetime.now(timezone.utc).isoformat()

        detected_source = (
            SourceName.NSE_BHAVCOPY_UDIFF
            if expected_dt >= self.udiff_transition_date
            else SourceName.NSE_BHAVCOPY_LEGACY
        )
        schema_version = "udiff_v1" if detected_source == SourceName.NSE_BHAVCOPY_UDIFF else "pre_udiff_v1"

        # 1. Extract, validate schema, and validate every row's embedded trade date BEFORE Vault activation
        try:
            csv_text = _extract_csv_text(raw_bytes, filename)
            reader = csv.reader(io.StringIO(csv_text))
            raw_headers = next(reader, None)
            if not raw_headers:
                raise SchemaValidationError(f"Empty CSV or missing header row in {filename!r}")

            detected_source, schema_version = _detect_bhavcopy_schema(
                raw_headers, expected_dt, self.udiff_transition_date
            )
            validate_schema(detected_source, raw_headers, schema_version=schema_version)

            dict_rows: List[Dict[str, str]] = []
            for raw_row in reader:
                if not any(cell.strip() for cell in raw_row):
                    continue
                rec = {
                    (raw_headers[idx].strip() if idx < len(raw_headers) else f"_extra_{idx}"): val.strip()
                    for idx, val in enumerate(raw_row)
                }
                dict_rows.append(rec)

            if not dict_rows:
                raise SchemaValidationError(f"Bhavcopy contains 0 data rows in {filename!r}")

            date_col = "TradDt" if detected_source == SourceName.NSE_BHAVCOPY_UDIFF else "TIMESTAMP"
            for row in dict_rows:
                validate_source_date(row.get(date_col, ""), expected_dt, field_name=date_col)
        except SourceDateValidationError as exc:
            quar = self.repo.vault.quarantine_artifact(
                source_name=detected_source,
                dataset_type="cm_bhavcopy_ohlcv",
                logical_date=expected_iso,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version=schema_version,
                parser_version=self.PARSER_VERSION,
                rejection_reason=f"STALE_OR_MISMATCHED_DATE: {exc}",
                http_status=http_status,
            )
            quar_art_id = quar.artifact_id if quar.ingestion_status == ArtifactIngestionStatus.QUARANTINED else None
            err_msg = (
                str(exc)
                if quar_art_id is not None
                else f"Stale replay matching prior artifact {quar.artifact_id} ({quar.logical_date}): {exc}"
            )
            self.repo.upsert_daily_coverage(
                DailyIngestionCoverageRecord(
                    trade_date=expected_iso,
                    dataset_family=CM_BHAVCOPY_FAMILY,
                    expected_day_status=expected_day_status,
                    source_status="REJECTED_STALE_DATE",
                    http_status=http_status,
                    artifact_id=quar_art_id,
                    total_rows=0,
                    accepted_rows=0,
                    rejected_rows=0,
                    error_message=err_msg,
                    updated_at_utc=now_utc,
                )
            )
            return BhavcopyOHLCVIngestResult(
                trade_date=expected_iso,
                status="REJECTED_STALE_DATE",
                source_name=detected_source.value,
                schema_version=schema_version,
                artifact_id=quar_art_id,
                was_duplicate=False,
                total_rows=0,
                accepted_rows=0,
                rejected_rows=0,
                unresolved_identity_rows=0,
                discovered_new_isins=0,
                error_message=err_msg,
            )
        except Exception as exc:
            quar = self.repo.vault.quarantine_artifact(
                source_name=detected_source,
                dataset_type="cm_bhavcopy_ohlcv",
                logical_date=expected_iso,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version=schema_version,
                parser_version=self.PARSER_VERSION,
                rejection_reason=f"SCHEMA_OR_PARSE_ERROR: {exc}",
                http_status=http_status,
            )
            self.repo.upsert_daily_coverage(
                DailyIngestionCoverageRecord(
                    trade_date=expected_iso,
                    dataset_family=CM_BHAVCOPY_FAMILY,
                    expected_day_status=expected_day_status,
                    source_status="REJECTED_SCHEMA",
                    http_status=http_status,
                    artifact_id=quar.artifact_id,
                    total_rows=0,
                    accepted_rows=0,
                    rejected_rows=0,
                    error_message=str(exc),
                    updated_at_utc=now_utc,
                )
            )
            return BhavcopyOHLCVIngestResult(
                trade_date=expected_iso,
                status="REJECTED_SCHEMA",
                source_name=detected_source.value,
                schema_version=schema_version,
                artifact_id=quar.artifact_id,
                was_duplicate=False,
                total_rows=0,
                accepted_rows=0,
                rejected_rows=0,
                unresolved_identity_rows=0,
                discovered_new_isins=0,
                error_message=str(exc),
            )

        # 2. Store immutable raw artifact in vault (idempotent on duplicate bytes)
        manifest = self.repo.vault.store_raw_artifact(
            source_name=detected_source,
            dataset_type="cm_bhavcopy_ohlcv",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version=schema_version,
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        # Idempotent short-circuit if date/artifact already persisted into raw_daily_ohlcv
        if self.repo.has_ohlcv_for_artifact(manifest.artifact_id) or self.repo.has_ohlcv_for_date(expected_iso):
            return BhavcopyOHLCVIngestResult(
                trade_date=expected_iso,
                status="INGESTED",
                source_name=detected_source.value,
                schema_version=schema_version,
                artifact_id=manifest.artifact_id,
                was_duplicate=True,
                total_rows=len(dict_rows),
                accepted_rows=0,
                rejected_rows=0,
                unresolved_identity_rows=0,
                discovered_new_isins=0,
            )

        # 3. Optional auditable new-ISIN discovery via Phase 1 Security Master builder
        discovered_new_isins = 0
        if allow_new_security_discovery:
            isins_before = self._known_isins()
            try:
                self._sec_builder.ingest_bhavcopy_bytes(
                    raw_bytes=raw_bytes,
                    logical_date=expected_iso,
                    filename=filename,
                    source_url=source_url,
                    source_name=detected_source,
                    http_status=http_status or 200,
                )
            except DuplicateKeyError:
                # Duplicate `(ISIN, SERIES)` in raw file is handled row-by-row cleanly below
                pass
            isins_after = self._known_isins()
            discovered_new_isins = len(isins_after - isins_before)

        # 4. Normalize Pre-UDiFF vs UDiFF rows and enforce per-row identity + geometry checks
        is_udiff = detected_source == SourceName.NSE_BHAVCOPY_UDIFF
        sym_col = "TckrSymb" if is_udiff else "SYMBOL"
        ser_col = "SctySrs" if is_udiff else "SERIES"
        open_col = "OpnPric" if is_udiff else "OPEN"
        high_col = "HghPric" if is_udiff else "HIGH"
        low_col = "LwPric" if is_udiff else "LOW"
        close_col = "ClsPric" if is_udiff else "CLOSE"
        last_col = "LastPric" if is_udiff else "LAST"
        prev_col = "PrvsClsgPric" if is_udiff else "PREVCLOSE"
        vol_col = "TtlTradgVol" if is_udiff else "TOTTRDQTY"
        val_col = "TtlTrfVal" if is_udiff else "TOTTRDVAL"
        trades_col = "TtlNbOfTxsExctd" if is_udiff else "TOTALTRADES"
        fin_col = "FinInstrmId" if is_udiff else None

        accepted_bars: List[RawDailyOHLCVRecord] = []
        seen_keys: Set[Tuple[str, str, str]] = set()
        rejected_rows = 0
        unresolved_identity_rows = 0
        row_errors: List[str] = []

        with self.repo.db.connect() as read_conn:
            for idx, row in enumerate(dict_rows, start=1):
                sym = row.get(sym_col, "").strip().upper()
                ser = row.get(ser_col, "").strip().upper()
                raw_isin = row.get("ISIN", "").strip().upper()

                try:
                    clean_isin = validate_isin(raw_isin)
                except ISINValidationError as exc:
                    rejected_rows += 1
                    row_errors.append(f"row {idx} ({sym},{ser}): {exc}")
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=_deterministic_exc_id("OHLCV_INVALID_ISIN", expected_iso, sym, ser, raw_isin),
                            exception_kind="OHLCV_INVALID_ISIN",
                            source_name=detected_source.value,
                            logical_date=expected_iso,
                            symbol=sym or None,
                            series=ser or None,
                            reported_isin=raw_isin or None,
                            details_json=json.dumps({"error": str(exc), "file": filename}),
                            resolution_status="UNRESOLVED",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    continue

                resolution = self.repo.identity.resolve_isin(clean_isin, expected_iso, conn=read_conn)
                if resolution.status != MappingResolutionStatus.RESOLVED or not resolution.canonical_isin:
                    rejected_rows += 1
                    unresolved_identity_rows += 1
                    is_ambig = resolution.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW
                    kind = "OHLCV_AMBIGUOUS_ISIN" if is_ambig else "OHLCV_UNKNOWN_ISIN"
                    res_status = "AMBIGUOUS" if is_ambig else "UNRESOLVED"
                    row_errors.append(f"row {idx} ({clean_isin},{sym},{ser}): {resolution.reason}")
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=_deterministic_exc_id(kind, expected_iso, sym, ser, clean_isin),
                            exception_kind=kind,
                            source_name=detected_source.value,
                            logical_date=expected_iso,
                            symbol=sym or None,
                            series=ser or None,
                            reported_isin=clean_isin,
                            details_json=json.dumps({
                                "error": resolution.reason,
                                "matched_isins": list(resolution.matched_isins),
                                "file": filename,
                            }),
                            resolution_status=res_status,
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    continue

                canonical_isin = resolution.canonical_isin
                bar_key = (canonical_isin, ser, expected_iso)
                if bar_key in seen_keys:
                    rejected_rows += 1
                    row_errors.append(f"row {idx}: duplicate primary key {bar_key}")
                    continue

                try:
                    open_px = _parse_required_float(row.get(open_col), open_col)
                    high_px = _parse_required_float(row.get(high_col), high_col)
                    low_px = _parse_required_float(row.get(low_col), low_col)
                    close_px = _parse_required_float(row.get(close_col), close_col)
                    prev_close_px = _parse_optional_float(row.get(prev_col), prev_col)
                    last_px = _parse_optional_float(row.get(last_col), last_col)
                    volume = _parse_required_int(row.get(vol_col), vol_col)
                    turnover_inr = _parse_required_float(row.get(val_col), val_col)
                    total_trades = _parse_optional_int(row.get(trades_col), trades_col)
                    fin_id = (row.get(fin_col, "").strip() or None) if fin_col else None

                    bar_class = (
                        MissingDataClassification.VERIFIED_ZERO_TRADE_OR_HALT
                        if volume == 0
                        else MissingDataClassification.TRADED_PRESENT
                    )
                    bar = RawDailyOHLCVRecord(
                        canonical_isin=canonical_isin,
                        series=ser,
                        trade_date=expected_iso,
                        symbol_at_date=sym,
                        fin_instrm_id=fin_id,
                        open=open_px,
                        high=high_px,
                        low=low_px,
                        close=close_px,
                        prev_close=prev_close_px,
                        last_price=last_px,
                        avg_price=None,
                        volume=volume,
                        turnover_inr=turnover_inr,
                        total_trades=total_trades,
                        deliv_qty=None,
                        deliv_per=None,
                        bar_classification=bar_class,
                        is_raw_immutable=True,
                        artifact_id=manifest.artifact_id,
                    )
                    validate_raw_ohlcv_record(bar)
                except DataFoundationError as exc:
                    rejected_rows += 1
                    row_errors.append(f"row {idx} ({canonical_isin},{sym},{ser}): {exc}")
                    continue

                seen_keys.add(bar_key)
                accepted_bars.append(bar)

        inserted = self.repo.insert_raw_ohlcv_bars(accepted_bars)
        if accepted_bars:
            self.repo.vault.update_ingestion_status(
                manifest.artifact_id,
                ArtifactIngestionStatus.INGESTED,
                notes=f"OHLCV ingested: accepted={inserted}, rejected={rejected_rows}, discovered_new={discovered_new_isins}",
            )
            cov_status = "INGESTED"
            err_msg = None
        else:
            self.repo.vault.update_ingestion_status(
                manifest.artifact_id,
                ArtifactIngestionStatus.REJECTED_VALIDATION,
                notes=f"Zero valid OHLCV bars inserted (rejected={rejected_rows})",
            )
            cov_status = "REJECTED_SCHEMA"
            err_msg = row_errors[0] if row_errors else "No valid OHLCV rows accepted"

        self.repo.upsert_daily_coverage(
            DailyIngestionCoverageRecord(
                trade_date=expected_iso,
                dataset_family=CM_BHAVCOPY_FAMILY,
                expected_day_status=expected_day_status,
                source_status=cov_status,
                http_status=http_status,
                artifact_id=manifest.artifact_id,
                total_rows=len(dict_rows),
                accepted_rows=inserted,
                rejected_rows=rejected_rows,
                unresolved_identity_rows=unresolved_identity_rows,
                discovered_new_isins=discovered_new_isins,
                error_message=err_msg,
                updated_at_utc=now_utc,
            )
        )
        return BhavcopyOHLCVIngestResult(
            trade_date=expected_iso,
            status=cov_status,
            source_name=detected_source.value,
            schema_version=schema_version,
            artifact_id=manifest.artifact_id,
            was_duplicate=False,
            total_rows=len(dict_rows),
            accepted_rows=inserted,
            rejected_rows=rejected_rows,
            unresolved_identity_rows=unresolved_identity_rows,
            discovered_new_isins=discovered_new_isins,
            error_message=err_msg,
            row_errors=tuple(row_errors[:25]),
        )

    def ingest_sec_bhavdata_full_bytes(
        self,
        raw_bytes: bytes,
        *,
        expected_trade_date: date | str,
        filename: str,
        source_url: str,
        http_status: Optional[int] = 200,
    ) -> DeliveryIngestResult:
        """
        Validate, vault, strip whitespace, resolve `(SYMBOL, SERIES)` via Phase 1
        `IdentityResolver.resolve_symbol`, and persist immutable `raw_daily_delivery` rows.
        """
        expected_dt = parse_source_date(expected_trade_date, field_name="expected_trade_date")
        expected_iso = expected_dt.isoformat()
        expected_day_status = self._expected_day_status(expected_iso)
        now_utc = datetime.now(timezone.utc).isoformat()
        source_name = SourceName.NSE_SEC_BHAVDATA_FULL
        schema_version = "sec_bhavdata_full_v1"

        try:
            csv_text = _extract_csv_text(raw_bytes, filename)
            reader = csv.reader(io.StringIO(csv_text))
            raw_headers = next(reader, None)
            if not raw_headers:
                raise SchemaValidationError(f"Empty CSV or missing header row in {filename!r}")
            validate_schema(source_name, raw_headers, schema_version=schema_version)

            dict_rows: List[Dict[str, str]] = []
            for raw_row in reader:
                if not any(cell.strip() for cell in raw_row):
                    continue
                rec = {
                    (raw_headers[idx].strip() if idx < len(raw_headers) else f"_extra_{idx}"): val.strip()
                    for idx, val in enumerate(raw_row)
                }
                dict_rows.append(rec)

            if not dict_rows:
                raise SchemaValidationError(f"sec_bhavdata_full contains 0 data rows in {filename!r}")

            for row in dict_rows:
                validate_source_date(row.get("DATE1", ""), expected_dt, field_name="DATE1")
        except SourceDateValidationError as exc:
            quar = self.repo.vault.quarantine_artifact(
                source_name=source_name,
                dataset_type="sec_bhavdata_full_delivery",
                logical_date=expected_iso,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version=schema_version,
                parser_version=self.PARSER_VERSION,
                rejection_reason=f"STALE_OR_MISMATCHED_DATE: {exc}",
                http_status=http_status,
            )
            quar_art_id = quar.artifact_id if quar.ingestion_status == ArtifactIngestionStatus.QUARANTINED else None
            err_msg = (
                str(exc)
                if quar_art_id is not None
                else f"Stale replay matching prior artifact {quar.artifact_id} ({quar.logical_date}): {exc}"
            )
            self.repo.upsert_daily_coverage(
                DailyIngestionCoverageRecord(
                    trade_date=expected_iso,
                    dataset_family=SEC_BHAVDATA_FULL_FAMILY,
                    expected_day_status=expected_day_status,
                    source_status="REJECTED_STALE_DATE",
                    http_status=http_status,
                    artifact_id=quar_art_id,
                    total_rows=0,
                    accepted_rows=0,
                    rejected_rows=0,
                    error_message=err_msg,
                    updated_at_utc=now_utc,
                )
            )
            return DeliveryIngestResult(
                trade_date=expected_iso,
                status="REJECTED_STALE_DATE",
                source_name=source_name.value,
                schema_version=schema_version,
                artifact_id=quar_art_id,
                was_duplicate=False,
                total_rows=0,
                accepted_rows=0,
                rejected_rows=0,
                unresolved_identity_rows=0,
                t2t_dash_rows=0,
                missing_delivery_field_rows=0,
                error_message=err_msg,
            )
        except Exception as exc:
            quar = self.repo.vault.quarantine_artifact(
                source_name=source_name,
                dataset_type="sec_bhavdata_full_delivery",
                logical_date=expected_iso,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version=schema_version,
                parser_version=self.PARSER_VERSION,
                rejection_reason=f"SCHEMA_OR_PARSE_ERROR: {exc}",
                http_status=http_status,
            )
            self.repo.upsert_daily_coverage(
                DailyIngestionCoverageRecord(
                    trade_date=expected_iso,
                    dataset_family=SEC_BHAVDATA_FULL_FAMILY,
                    expected_day_status=expected_day_status,
                    source_status="REJECTED_SCHEMA",
                    http_status=http_status,
                    artifact_id=quar.artifact_id,
                    total_rows=0,
                    accepted_rows=0,
                    rejected_rows=0,
                    error_message=str(exc),
                    updated_at_utc=now_utc,
                )
            )
            return DeliveryIngestResult(
                trade_date=expected_iso,
                status="REJECTED_SCHEMA",
                source_name=source_name.value,
                schema_version=schema_version,
                artifact_id=quar.artifact_id,
                was_duplicate=False,
                total_rows=0,
                accepted_rows=0,
                rejected_rows=0,
                unresolved_identity_rows=0,
                t2t_dash_rows=0,
                missing_delivery_field_rows=0,
                error_message=str(exc),
            )

        manifest: RawArtifactManifestRecord = self.repo.vault.store_raw_artifact(
            source_name=source_name,
            dataset_type="sec_bhavdata_full_delivery",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version=schema_version,
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        if self.repo.has_delivery_for_artifact(manifest.artifact_id) or self.repo.has_delivery_for_date(expected_iso):
            return DeliveryIngestResult(
                trade_date=expected_iso,
                status="INGESTED",
                source_name=source_name.value,
                schema_version=schema_version,
                artifact_id=manifest.artifact_id,
                was_duplicate=True,
                total_rows=len(dict_rows),
                accepted_rows=0,
                rejected_rows=0,
                unresolved_identity_rows=0,
                t2t_dash_rows=0,
                missing_delivery_field_rows=0,
            )

        accepted_delivery: List[RawDailyDeliveryRecord] = []
        seen_keys: Set[Tuple[str, str, str]] = set()
        rejected_rows = 0
        unresolved_identity_rows = 0
        t2t_dash_rows = 0
        missing_delivery_field_rows = 0
        row_errors: List[str] = []

        with self.repo.db.connect() as read_conn:
            for idx, row in enumerate(dict_rows, start=1):
                sym = row.get("SYMBOL", "").strip().upper()
                ser = row.get("SERIES", "").strip().upper()

                resolution = self.repo.identity.resolve_symbol(sym, ser or None, expected_iso, conn=read_conn)
                if resolution.status != MappingResolutionStatus.RESOLVED or not resolution.canonical_isin:
                    rejected_rows += 1
                    unresolved_identity_rows += 1
                    is_ambig = resolution.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW
                    kind = "DELIVERY_AMBIGUOUS_SYMBOL" if is_ambig else "DELIVERY_UNRESOLVED_SYMBOL"
                    res_status = "AMBIGUOUS" if is_ambig else "UNRESOLVED"
                    row_errors.append(f"row {idx} ({sym},{ser}): {resolution.reason}")
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=_deterministic_exc_id(kind, expected_iso, sym, ser, ""),
                            exception_kind=kind,
                            source_name=source_name.value,
                            logical_date=expected_iso,
                            symbol=sym or None,
                            series=ser or None,
                            reported_isin=None,
                            details_json=json.dumps({
                                "error": resolution.reason,
                                "matched_isins": list(resolution.matched_isins),
                                "file": filename,
                            }),
                            resolution_status=res_status,
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    continue

                canonical_isin = resolution.canonical_isin
                key = (canonical_isin, ser, expected_iso)
                if key in seen_keys:
                    rejected_rows += 1
                    row_errors.append(f"row {idx}: duplicate primary key {key}")
                    continue

                raw_dqty = row.get("DELIV_QTY", "").strip()
                raw_dper = row.get("DELIV_PER", "").strip()
                try:
                    avg_price = _parse_optional_float(row.get("AVG_PRICE"), "AVG_PRICE")
                    ttl_trd_qnty = _parse_required_int(row.get("TTL_TRD_QNTY"), "TTL_TRD_QNTY")
                    turnover_lacs = _parse_required_float(row.get("TURNOVER_LACS"), "TURNOVER_LACS")
                    no_of_trades = _parse_optional_int(row.get("NO_OF_TRADES"), "NO_OF_TRADES")

                    if raw_dqty == "-" and raw_dper == "-":
                        d_status = DeliveryStatus.NOT_APPLICABLE_T2T_DASH
                        deliv_qty = None
                        deliv_per = None
                        t2t_dash_rows += 1
                    elif not raw_dqty and not raw_dper:
                        d_status = DeliveryStatus.MISSING_DELIVERY_FIELDS
                        deliv_qty = None
                        deliv_per = None
                        missing_delivery_field_rows += 1
                    elif raw_dqty in _DASH_TOKENS or raw_dper in _DASH_TOKENS or not raw_dqty or not raw_dper:
                        d_status = DeliveryStatus.MISSING_DELIVERY_FIELDS
                        deliv_qty = _parse_optional_int(raw_dqty, "DELIV_QTY")
                        deliv_per = _parse_optional_float(raw_dper, "DELIV_PER")
                        missing_delivery_field_rows += 1
                    else:
                        d_status = DeliveryStatus.DELIVERY_AVAILABLE
                        deliv_qty = _parse_required_int(raw_dqty, "DELIV_QTY")
                        deliv_per = _parse_required_float(raw_dper, "DELIV_PER")

                    rec = RawDailyDeliveryRecord(
                        canonical_isin=canonical_isin,
                        series=ser,
                        trade_date=expected_iso,
                        symbol_at_date=sym,
                        avg_price=avg_price,
                        ttl_trd_qnty=ttl_trd_qnty,
                        turnover_lacs=turnover_lacs,
                        no_of_trades=no_of_trades,
                        deliv_qty=deliv_qty,
                        deliv_per=deliv_per,
                        delivery_status=d_status,
                        is_raw_immutable=True,
                        artifact_id=manifest.artifact_id,
                    )
                    validate_raw_delivery_record(rec)
                except DataFoundationError as exc:
                    rejected_rows += 1
                    row_errors.append(f"row {idx} ({canonical_isin},{sym},{ser}): {exc}")
                    continue

                seen_keys.add(key)
                accepted_delivery.append(rec)

        inserted = self.repo.insert_raw_delivery_bars(accepted_delivery)
        if accepted_delivery:
            self.repo.vault.update_ingestion_status(
                manifest.artifact_id,
                ArtifactIngestionStatus.INGESTED,
                notes=(
                    f"Delivery ingested: accepted={inserted}, rejected={rejected_rows}, "
                    f"t2t_dash={t2t_dash_rows}, missing_fields={missing_delivery_field_rows}"
                ),
            )
            cov_status = "INGESTED"
            err_msg = None
        else:
            self.repo.vault.update_ingestion_status(
                manifest.artifact_id,
                ArtifactIngestionStatus.REJECTED_VALIDATION,
                notes=f"Zero valid delivery rows inserted (rejected={rejected_rows})",
            )
            cov_status = "REJECTED_SCHEMA"
            err_msg = row_errors[0] if row_errors else "No valid delivery rows accepted"

        self.repo.upsert_daily_coverage(
            DailyIngestionCoverageRecord(
                trade_date=expected_iso,
                dataset_family=SEC_BHAVDATA_FULL_FAMILY,
                expected_day_status=expected_day_status,
                source_status=cov_status,
                http_status=http_status,
                artifact_id=manifest.artifact_id,
                total_rows=len(dict_rows),
                accepted_rows=inserted,
                rejected_rows=rejected_rows,
                unresolved_identity_rows=unresolved_identity_rows,
                discovered_new_isins=0,
                error_message=err_msg,
                updated_at_utc=now_utc,
            )
        )
        return DeliveryIngestResult(
            trade_date=expected_iso,
            status=cov_status,
            source_name=source_name.value,
            schema_version=schema_version,
            artifact_id=manifest.artifact_id,
            was_duplicate=False,
            total_rows=len(dict_rows),
            accepted_rows=inserted,
            rejected_rows=rejected_rows,
            unresolved_identity_rows=unresolved_identity_rows,
            t2t_dash_rows=t2t_dash_rows,
            missing_delivery_field_rows=missing_delivery_field_rows,
            error_message=err_msg,
            row_errors=tuple(row_errors[:25]),
        )
