"""Phase 5A — Historical Benchmark OHLC, TRI/NTR, and `ind_close_all` Ingestion & Reconciliation."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import io
import json
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Sequence, Set, Tuple

import requests

from swing_automate.data_foundation.config import DEFAULT_HTTP_ACCEPT_ENCODING
from swing_automate.data_foundation.exceptions import (
    DuplicateKeyError,
    ImmutabilityViolationError,
    SchemaValidationError,
    SourceDateValidationError,
)
from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    BenchmarkDailyOHLCVRecord,
    BenchmarkReconciliationRecord,
    CheckpointStatus,
    IngestionCheckpointRecord,
    SourceName,
)
from swing_automate.data_foundation.nse_http_fetcher import HttpFetchResponse
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import parse_source_date, validate_schema


BENCHMARK_DISPLAY_TO_ID: Dict[str, str] = {
    "NIFTY 50": "NIFTY_50",
    "NIFTY_50": "NIFTY_50",
    "NIFTY50": "NIFTY_50",
    "NIFTY 500": "NIFTY_500",
    "NIFTY_500": "NIFTY_500",
    "NIFTY500": "NIFTY_500",
}

CANONICAL_TO_DISPLAY_NAME: Dict[str, str] = {
    "NIFTY_50": "NIFTY 50",
    "NIFTY_500": "NIFTY 500",
}

IND_CLOSE_ALL_URL_TEMPLATE = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv"
NIFTY_INDICES_OHLC_URL = "https://www.niftyindices.com/BackPage/getHistoricaldatatabletoString"
NIFTY_INDICES_TRI_URL = "https://www.niftyindices.com/BackPage/getTotalReturnIndexString"


def normalize_benchmark_index_id(raw_name: str) -> str:
    cleaned = " ".join((raw_name or "").strip().upper().split())
    if cleaned in BENCHMARK_DISPLAY_TO_ID:
        return BENCHMARK_DISPLAY_TO_ID[cleaned]
    raise SchemaValidationError(f"Unsupported benchmark index name/id: {raw_name!r}")


def build_ind_close_all_url(trade_date: date | str) -> Tuple[str, str]:
    dt = parse_source_date(trade_date, field_name="trade_date")
    ddmmyyyy = dt.strftime("%d%m%Y")
    filename = f"ind_close_all_{ddmmyyyy}.csv"
    return IND_CLOSE_ALL_URL_TEMPLATE.format(ddmmyyyy=ddmmyyyy), filename


def _safe_float(raw: Optional[str]) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "")
    if not s or s in {"-", "--", "NA", "N/A", "null", "None"}:
        return None
    return float(s)


def _safe_int(raw: Optional[str]) -> Optional[int]:
    val = _safe_float(raw)
    if val is None:
        return None
    return int(round(val))


def _decode_text(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SchemaValidationError("Unable to decode payload bytes as UTF-8 or Latin-1")


class BenchmarkFetcherProtocol(Protocol):
    def fetch_historical_ohlc(self, index_id: str, start_date: str, end_date: str) -> HttpFetchResponse: ...

    def fetch_total_return_index(self, index_id: str, start_date: str, end_date: str) -> HttpFetchResponse: ...

    def fetch_ind_close_all(self, trade_date: date | str) -> HttpFetchResponse: ...


class NiftyAndNseBenchmarkHttpFetcher:
    """
    HTTP fetcher for official NSE `ind_close_all_{DDMMYYYY}.csv` static archives and
    Nifty Indices historical OHLC & TRI/NTR JSON endpoints.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        retry_backoff_seconds: float = 1.0,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept-Encoding": DEFAULT_HTTP_ACCEPT_ENCODING,
                "Accept-Language": "en-US,en;q=0.9",
            }
        )

    def _post_nifty_json(self, url: str, *, index_id: str, start_date: str, end_date: str, kind: str) -> HttpFetchResponse:
        canon = normalize_benchmark_index_id(index_id)
        display_name = CANONICAL_TO_DISPLAY_NAME[canon]
        dt_start = parse_source_date(start_date, field_name="start_date")
        dt_end = parse_source_date(end_date, field_name="end_date")
        cinfo_dict = {
            "name": display_name,
            "startDate": dt_start.strftime("%d-%b-%Y"),
            "endDate": dt_end.strftime("%d-%b-%Y"),
            "indexName": display_name,
        }
        payload = {"cinfo": json.dumps(cinfo_dict)}
        filename = f"{canon.lower()}_{kind}_{dt_start.isoformat()}_{dt_end.isoformat()}.json"
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://www.niftyindices.com/reports/historical-data",
            "Origin": "https://www.niftyindices.com",
        }

        last_err: Optional[str] = None
        last_status: Optional[int] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.post(url, json=payload, headers=headers, timeout=self.timeout_seconds)
                last_status = resp.status_code
                if resp.status_code == 200 and resp.content:
                    return HttpFetchResponse(
                        url=url,
                        filename=filename,
                        http_status=resp.status_code,
                        raw_bytes=resp.content,
                    )
                last_err = f"HTTP {resp.status_code}"
            except Exception as exc:
                last_err = str(exc)
            if attempt < self.max_retries:
                time.sleep(self.retry_backoff_seconds * attempt)
        return HttpFetchResponse(
            url=url,
            filename=filename,
            http_status=last_status,
            raw_bytes=None,
            error_message=last_err or "Failed POST request",
        )

    def fetch_historical_ohlc(self, index_id: str, start_date: str, end_date: str) -> HttpFetchResponse:
        return self._post_nifty_json(
            NIFTY_INDICES_OHLC_URL,
            index_id=index_id,
            start_date=start_date,
            end_date=end_date,
            kind="ohlc",
        )

    def fetch_total_return_index(self, index_id: str, start_date: str, end_date: str) -> HttpFetchResponse:
        return self._post_nifty_json(
            NIFTY_INDICES_TRI_URL,
            index_id=index_id,
            start_date=start_date,
            end_date=end_date,
            kind="tri",
        )

    def fetch_ind_close_all(self, trade_date: date | str) -> HttpFetchResponse:
        url, filename = build_ind_close_all_url(trade_date)
        last_err: Optional[str] = None
        last_status: Optional[int] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(
                    url,
                    headers={"Referer": "https://www.nseindia.com/", "Accept": "text/csv,*/*"},
                    timeout=self.timeout_seconds,
                )
                last_status = resp.status_code
                if resp.status_code == 200 and resp.content:
                    return HttpFetchResponse(
                        url=url,
                        filename=filename,
                        http_status=resp.status_code,
                        raw_bytes=resp.content,
                    )
                if resp.status_code == 404:
                    return HttpFetchResponse(
                        url=url,
                        filename=filename,
                        http_status=404,
                        raw_bytes=None,
                        error_message="HTTP 404 Not Found",
                    )
                last_err = f"HTTP {resp.status_code}"
            except Exception as exc:
                last_err = str(exc)
            if attempt < self.max_retries:
                time.sleep(self.retry_backoff_seconds * attempt)
        return HttpFetchResponse(
            url=url,
            filename=filename,
            http_status=last_status,
            raw_bytes=None,
            error_message=last_err or "Failed GET request",
        )


@dataclass(frozen=True)
class BenchmarkJsonIngestResult:
    index_id: str
    artifact_id: str
    total_rows: int
    inserted_rows: int
    enriched_rows: int
    unchanged_rows: int
    orphan_rows: int = 0
    min_date: Optional[str] = None
    max_date: Optional[str] = None


@dataclass(frozen=True)
class IndCloseAllIngestResult:
    logical_date: str
    artifact_id: str
    matched_indices: Tuple[str, ...]
    inserted_rows: int
    enriched_rows: int
    mismatch_indices: Tuple[str, ...] = ()
    max_abs_diff_by_index: Dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class BenchmarkCalendarReconSummary:
    start_date: str
    end_date: str
    confirmed_trading_days: int
    equity_ohlcv_days: int
    reconciled_by_index: Dict[str, Dict[str, int]]


def _parse_nifty_json_rows(raw_bytes: bytes) -> List[Dict[str, Any]]:
    text = _decode_text(raw_bytes)
    try:
        top = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SchemaValidationError(f"Invalid Nifty Indices JSON payload: {exc}") from exc

    if isinstance(top, dict) and "d" in top:
        inner = top["d"]
        if isinstance(inner, str):
            try:
                rows = json.loads(inner)
            except json.JSONDecodeError as exc:
                raise SchemaValidationError(f"Invalid nested JSON in Nifty Indices 'd' field: {exc}") from exc
        elif isinstance(inner, list):
            rows = inner
        else:
            raise SchemaValidationError(f"Unexpected type for Nifty Indices 'd' field: {type(inner).__name__}")
    elif isinstance(top, list):
        rows = top
    else:
        raise SchemaValidationError("Unexpected Nifty Indices JSON payload structure")

    if not isinstance(rows, list):
        raise SchemaValidationError("Nifty Indices decoded rows must be a list")
    return [r for r in rows if isinstance(r, dict)]


class BenchmarkIngestor:
    """
    Workstream A ingestor & cross-source reconciler for NIFTY 50 & NIFTY 500:
    1. Official Nifty Indices Historical OHLC (`getHistoricaldatatabletoString`)
    2. Official Nifty Indices TRI/NTR (`getTotalReturnIndexString`)
    3. Official NSE Daily `ind_close_all_{DDMMYYYY}.csv` (OHLC cross-verification + Volume/Turnover/PE/PB/DivYield)
    4. Strict trading-calendar and Phase 2 equity-session alignment check.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def _calendar_status_map(self) -> Dict[str, str]:
        with self.repo.db.connect() as conn:
            rows = conn.execute("SELECT session_date, session_status FROM trading_calendar").fetchall()
        return {str(r["session_date"]): str(r["session_status"]) for r in rows}

    def _equity_session_dates(self) -> Set[str]:
        with self.repo.db.connect() as conn:
            rows = conn.execute("SELECT DISTINCT trade_date FROM raw_daily_ohlcv").fetchall()
        return {str(r["trade_date"]) for r in rows}

    def ingest_nifty_ohlc_json_bytes(
        self,
        *,
        index_id: str,
        raw_bytes: bytes,
        logical_end_date: str,
        filename: Optional[str] = None,
        source_url: str = NIFTY_INDICES_OHLC_URL,
        http_status: int = 200,
        on_duplicate: str = "return_existing",
    ) -> BenchmarkJsonIngestResult:
        canon = normalize_benchmark_index_id(index_id)
        logical_iso = parse_source_date(logical_end_date, field_name="logical_end_date").isoformat()
        rows = _parse_nifty_json_rows(raw_bytes)
        if not rows:
            raise SchemaValidationError(f"Empty OHLC payload for {canon}")

        parsed_rows: List[BenchmarkDailyOHLCVRecord] = []
        seen_dates: Set[str] = set()

        artifact = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NIFTY_INDICES_HISTORICAL_API,
            dataset_type="benchmark_ohlc_json",
            logical_date=logical_iso,
            filename=filename or f"{canon.lower()}_ohlc_{logical_iso}.json",
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="nifty_indices_ohlc_v1",
            parser_version="benchmark_ingestor_v1",
            http_status=http_status,
            on_duplicate=on_duplicate,
        )

        try:
            for item in rows:
                row_idx_raw = item.get("Index Name") or item.get("INDEX_NAME") or canon
                row_idx = normalize_benchmark_index_id(str(row_idx_raw))
                if row_idx != canon:
                    raise SchemaValidationError(
                        f"Index mismatch inside {canon} OHLC payload: saw {row_idx_raw!r}"
                    )
                dt_raw = item.get("HistoricalDate") or item.get("Date")
                if not dt_raw:
                    raise SchemaValidationError(f"Missing HistoricalDate in {canon} OHLC row: {item!r}")
                iso_dt = parse_source_date(str(dt_raw), field_name="HistoricalDate").isoformat()
                if iso_dt in seen_dates:
                    raise DuplicateKeyError(f"Duplicate date {iso_dt} inside {canon} OHLC payload")
                seen_dates.add(iso_dt)

                o = _safe_float(item.get("OPEN"))
                h = _safe_float(item.get("HIGH"))
                l = _safe_float(item.get("LOW"))
                c = _safe_float(item.get("CLOSE"))
                if None in (o, h, l, c):
                    raise SchemaValidationError(f"Missing OHLC field for {canon} {iso_dt}: {item!r}")
                parsed_rows.append(
                    BenchmarkDailyOHLCVRecord(
                        index_id=canon,
                        trade_date=iso_dt,
                        open=float(o),
                        high=float(h),
                        low=float(l),
                        close=float(c),
                        artifact_id=artifact.artifact_id,
                    )
                )

            cal_map = self._calendar_status_map()
            eq_dates = self._equity_session_dates()
            now_utc = datetime.now(timezone.utc).isoformat()
            inserted = enriched = unchanged = 0
            recon_batch: List[BenchmarkReconciliationRecord] = []

            for rec in sorted(parsed_rows, key=lambda r: r.trade_date):
                outcome = self.repo.upsert_benchmark_bar(rec)
                if outcome == "inserted":
                    inserted += 1
                elif outcome == "enriched":
                    enriched += 1
                else:
                    unchanged += 1

                recon_batch.append(
                    BenchmarkReconciliationRecord(
                        index_id=canon,
                        trade_date=rec.trade_date,
                        calendar_status=cal_map.get(rec.trade_date, "UNKNOWN"),
                        nifty_ohlc_present=True,
                        equity_session_present=(rec.trade_date in eq_dates),
                        reconciliation_status="OHLC_LOADED",
                        ohlc_artifact_id=artifact.artifact_id,
                        updated_at_utc=now_utc,
                    )
                )
            self.repo.upsert_benchmark_reconciliations(recon_batch)

            self.repo.vault.update_ingestion_status(artifact.artifact_id, ArtifactIngestionStatus.INGESTED)
            dates_sorted = sorted(seen_dates)
            return BenchmarkJsonIngestResult(
                index_id=canon,
                artifact_id=artifact.artifact_id,
                total_rows=len(parsed_rows),
                inserted_rows=inserted,
                enriched_rows=enriched,
                unchanged_rows=unchanged,
                min_date=dates_sorted[0],
                max_date=dates_sorted[-1],
            )
        except Exception as exc:
            self.repo.vault.update_ingestion_status(
                artifact.artifact_id, ArtifactIngestionStatus.REJECTED_VALIDATION, notes=str(exc)
            )
            raise

    def ingest_nifty_tri_json_bytes(
        self,
        *,
        index_id: str,
        raw_bytes: bytes,
        logical_end_date: str,
        filename: Optional[str] = None,
        source_url: str = NIFTY_INDICES_TRI_URL,
        http_status: int = 200,
        on_duplicate: str = "return_existing",
    ) -> BenchmarkJsonIngestResult:
        canon = normalize_benchmark_index_id(index_id)
        logical_iso = parse_source_date(logical_end_date, field_name="logical_end_date").isoformat()
        rows = _parse_nifty_json_rows(raw_bytes)
        if not rows:
            raise SchemaValidationError(f"Empty TRI/NTR payload for {canon}")

        artifact = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NIFTY_INDICES_TRI_API,
            dataset_type="benchmark_tri_json",
            logical_date=logical_iso,
            filename=filename or f"{canon.lower()}_tri_{logical_iso}.json",
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="nifty_indices_tri_v1",
            parser_version="benchmark_ingestor_v1",
            http_status=http_status,
            on_duplicate=on_duplicate,
        )

        seen_dates: Set[str] = set()
        parsed_tri: List[Tuple[str, float, Optional[float]]] = []
        try:
            for item in rows:
                row_idx_raw = item.get("Index Name") or item.get("INDEX_NAME") or canon
                row_idx = normalize_benchmark_index_id(str(row_idx_raw))
                if row_idx != canon:
                    raise SchemaValidationError(
                        f"Index mismatch inside {canon} TRI payload: saw {row_idx_raw!r}"
                    )
                dt_raw = item.get("Date") or item.get("HistoricalDate")
                if not dt_raw:
                    raise SchemaValidationError(f"Missing Date in {canon} TRI row: {item!r}")
                iso_dt = parse_source_date(str(dt_raw), field_name="Date").isoformat()
                if iso_dt in seen_dates:
                    raise DuplicateKeyError(f"Duplicate date {iso_dt} inside {canon} TRI payload")
                seen_dates.add(iso_dt)

                tri_val = _safe_float(item.get("TotalReturnsIndex"))
                ntr_val = _safe_float(item.get("NTR_Value"))
                if tri_val is None or tri_val <= 0:
                    raise SchemaValidationError(f"Invalid TotalReturnsIndex for {canon} {iso_dt}: {item!r}")
                if ntr_val is not None and ntr_val <= 0:
                    raise SchemaValidationError(f"Invalid NTR_Value for {canon} {iso_dt}: {item!r}")
                parsed_tri.append((iso_dt, float(tri_val), float(ntr_val) if ntr_val is not None else None))

            cal_map = self._calendar_status_map()
            eq_dates = self._equity_session_dates()
            now_utc = datetime.now(timezone.utc).isoformat()
            enriched = unchanged = orphan = 0
            recon_batch: List[BenchmarkReconciliationRecord] = []

            with self.repo.db.connect() as conn:
                for iso_dt, tri_val, ntr_val in sorted(parsed_tri, key=lambda x: x[0]):
                    existing = conn.execute(
                        "SELECT open, high, low, close, tri_close, ntr_close FROM benchmark_daily_ohlcv WHERE index_id = ? AND trade_date = ?",
                        (canon, iso_dt),
                    ).fetchone()
                    if existing is None:
                        orphan += 1
                        recon_batch.append(
                            BenchmarkReconciliationRecord(
                                index_id=canon,
                                trade_date=iso_dt,
                                calendar_status=cal_map.get(iso_dt, "UNKNOWN"),
                                tri_present=True,
                                ntr_present=(ntr_val is not None),
                                equity_session_present=(iso_dt in eq_dates),
                                reconciliation_status="TRI_ORPHAN_MISSING_OHLC",
                                notes="TRI/NTR present without base OHLC row",
                                tri_artifact_id=artifact.artifact_id,
                                updated_at_utc=now_utc,
                            )
                        )
                        continue

                    new_tri = existing["tri_close"] if existing["tri_close"] is not None else tri_val
                    new_ntr = existing["ntr_close"] if existing["ntr_close"] is not None else ntr_val
                    if new_tri == existing["tri_close"] and new_ntr == existing["ntr_close"]:
                        unchanged += 1
                    else:
                        conn.execute(
                            "UPDATE benchmark_daily_ohlcv SET tri_close = ?, ntr_close = ? WHERE index_id = ? AND trade_date = ?",
                            (new_tri, new_ntr, canon, iso_dt),
                        )
                        enriched += 1

                    recon_batch.append(
                        BenchmarkReconciliationRecord(
                            index_id=canon,
                            trade_date=iso_dt,
                            calendar_status=cal_map.get(iso_dt, "UNKNOWN"),
                            nifty_ohlc_present=True,
                            tri_present=True,
                            ntr_present=(new_ntr is not None),
                            equity_session_present=(iso_dt in eq_dates),
                            reconciliation_status="OHLC_AND_TRI_LOADED",
                            tri_artifact_id=artifact.artifact_id,
                            updated_at_utc=now_utc,
                        )
                    )
                conn.commit()
            self.repo.upsert_benchmark_reconciliations(recon_batch)

            self.repo.vault.update_ingestion_status(artifact.artifact_id, ArtifactIngestionStatus.INGESTED)
            dates_sorted = sorted(seen_dates)
            return BenchmarkJsonIngestResult(
                index_id=canon,
                artifact_id=artifact.artifact_id,
                total_rows=len(parsed_tri),
                inserted_rows=0,
                enriched_rows=enriched,
                unchanged_rows=unchanged,
                orphan_rows=orphan,
                min_date=dates_sorted[0],
                max_date=dates_sorted[-1],
            )
        except Exception as exc:
            self.repo.vault.update_ingestion_status(
                artifact.artifact_id, ArtifactIngestionStatus.REJECTED_VALIDATION, notes=str(exc)
            )
            raise

    def ingest_ind_close_all_csv_bytes(
        self,
        *,
        logical_date: date | str,
        raw_bytes: bytes,
        filename: Optional[str] = None,
        source_url: Optional[str] = None,
        http_status: int = 200,
        on_duplicate: str = "return_existing",
        ohlc_tolerance: float = 0.05,
    ) -> IndCloseAllIngestResult:
        logical_dt = parse_source_date(logical_date, field_name="logical_date")
        logical_iso = logical_dt.isoformat()
        default_url, default_name = build_ind_close_all_url(logical_dt)

        artifact = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_IND_CLOSE_ALL,
            dataset_type="ind_close_all_csv",
            logical_date=logical_iso,
            filename=filename or default_name,
            raw_bytes=raw_bytes,
            source_url=source_url or default_url,
            schema_version="ind_close_all_v1",
            parser_version="benchmark_ingestor_v1",
            http_status=http_status,
            on_duplicate=on_duplicate,
        )

        try:
            text = _decode_text(raw_bytes)
            reader = csv.DictReader(io.StringIO(text))
            if reader.fieldnames is None:
                raise SchemaValidationError(f"Empty ind_close_all CSV for {logical_iso}")
            cleaned_headers = set(
                validate_schema(
                    SourceName.NSE_IND_CLOSE_ALL,
                    reader.fieldnames,
                    schema_version="ind_close_all_v1",
                )
            )

            cal_map = self._calendar_status_map()
            eq_dates = self._equity_session_dates()
            now_utc = datetime.now(timezone.utc).isoformat()

            matched: List[str] = []
            mismatches: List[str] = []
            diffs_by_index: Dict[str, float] = {}
            inserted = enriched = 0
            seen_indices: Set[str] = set()

            for raw_row in reader:
                row = {
                    (k.strip() if k is not None else ""): (v.strip() if v is not None else "")
                    for k, v in raw_row.items()
                    if k is not None and k.strip() in cleaned_headers
                }
                idx_name = " ".join(row.get("Index Name", "").upper().split())
                if idx_name not in {"NIFTY 50", "NIFTY 500"}:
                    continue
                canon = BENCHMARK_DISPLAY_TO_ID[idx_name]
                if canon in seen_indices:
                    raise DuplicateKeyError(f"Duplicate {canon} row in ind_close_all for {logical_iso}")
                seen_indices.add(canon)

                row_dt = parse_source_date(row.get("Index Date", ""), field_name="Index Date")
                if row_dt != logical_dt:
                    raise SourceDateValidationError(
                        f"Stale/mismatched ind_close_all Index Date {row_dt.isoformat()} != requested {logical_iso}"
                    )

                o = _safe_float(row.get("Open Index Value"))
                h = _safe_float(row.get("High Index Value"))
                l = _safe_float(row.get("Low Index Value"))
                c = _safe_float(row.get("Closing Index Value"))
                if None in (o, h, l, c):
                    raise SchemaValidationError(f"Missing OHLC values for {canon} in ind_close_all {logical_iso}")
                vol = _safe_int(row.get("Volume"))
                turnover_cr = _safe_float(row.get("Turnover (Rs. Cr.)"))
                turnover_inr = float(turnover_cr) * 1e7 if turnover_cr is not None else None
                pe = _safe_float(row.get("P/E"))
                pb = _safe_float(row.get("P/B"))
                div_yield = _safe_float(row.get("Div Yield"))

                bar = BenchmarkDailyOHLCVRecord(
                    index_id=canon,
                    trade_date=logical_iso,
                    open=float(o),
                    high=float(h),
                    low=float(l),
                    close=float(c),
                    volume=vol,
                    turnover_inr=turnover_inr,
                    pe=pe,
                    pb=pb,
                    div_yield=div_yield,
                    artifact_id=artifact.artifact_id,
                )

                matched.append(canon)
                existing_bars = self.repo.get_benchmark_bars(canon, start_date=logical_iso, end_date=logical_iso)
                max_diff = 0.0
                if existing_bars:
                    ex = existing_bars[0]
                    max_diff = max(
                        abs(ex.open - float(o)),
                        abs(ex.high - float(h)),
                        abs(ex.low - float(l)),
                        abs(ex.close - float(c)),
                    )
                diffs_by_index[canon] = round(max_diff, 6)

                try:
                    outcome = self.repo.upsert_benchmark_bar(bar, ohlc_tolerance=ohlc_tolerance)
                    if outcome == "inserted":
                        inserted += 1
                    elif outcome == "enriched":
                        enriched += 1
                    recon_status = "IND_CLOSE_ALL_MATCHED"
                    notes = None
                except ImmutabilityViolationError as exc:
                    mismatches.append(canon)
                    recon_status = "OHLC_MISMATCH_IND_CLOSE_ALL"
                    notes = str(exc)

                self.repo.upsert_benchmark_reconciliation(
                    BenchmarkReconciliationRecord(
                        index_id=canon,
                        trade_date=logical_iso,
                        calendar_status=cal_map.get(logical_iso, "UNKNOWN"),
                        ind_close_all_present=True,
                        equity_session_present=(logical_iso in eq_dates),
                        max_ohlc_abs_diff=round(max_diff, 6),
                        reconciliation_status=recon_status,
                        notes=notes,
                        ind_close_artifact_id=artifact.artifact_id,
                        updated_at_utc=now_utc,
                    )
                )

            if len(seen_indices) == 0:
                raise SchemaValidationError(f"ind_close_all for {logical_iso} lacked both NIFTY 50 and NIFTY 500")

            self.repo.vault.update_ingestion_status(artifact.artifact_id, ArtifactIngestionStatus.INGESTED)
            return IndCloseAllIngestResult(
                logical_date=logical_iso,
                artifact_id=artifact.artifact_id,
                matched_indices=tuple(sorted(matched)),
                inserted_rows=inserted,
                enriched_rows=enriched,
                mismatch_indices=tuple(sorted(mismatches)),
                max_abs_diff_by_index=diffs_by_index,
            )
        except Exception as exc:
            self.repo.vault.update_ingestion_status(
                artifact.artifact_id, ArtifactIngestionStatus.REJECTED_VALIDATION, notes=str(exc)
            )
            raise

    def reconcile_calendar_and_sessions(
        self,
        *,
        start_date: str = "2022-01-01",
        end_date: str = "2026-12-31",
    ) -> BenchmarkCalendarReconSummary:
        start_iso = parse_source_date(start_date, field_name="start_date").isoformat()
        end_iso = parse_source_date(end_date, field_name="end_date").isoformat()

        with self.repo.db.connect() as conn:
            cal_rows = conn.execute(
                """
                SELECT session_date, session_status
                  FROM trading_calendar
                 WHERE session_date BETWEEN ? AND ?
                 ORDER BY session_date ASC
                """,
                (start_iso, end_iso),
            ).fetchall()
            eq_dates = {
                str(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT trade_date FROM raw_daily_ohlcv WHERE trade_date BETWEEN ? AND ?",
                    (start_iso, end_iso),
                ).fetchall()
            }
            existing_recon = {
                (str(r["index_id"]), str(r["trade_date"])): r
                for r in conn.execute(
                    "SELECT * FROM benchmark_reconciliation_log WHERE trade_date BETWEEN ? AND ?",
                    (start_iso, end_iso),
                ).fetchall()
            }

        cal_map = {str(r["session_date"]): str(r["session_status"]) for r in cal_rows}
        confirmed_trading = sorted(
            dt
            for dt, st in cal_map.items()
            if st in {"CONFIRMED_TRADING", "EXCEPTIONAL_TRADING"}
        )
        now_utc = datetime.now(timezone.utc).isoformat()
        reconciled_counts: Dict[str, Dict[str, int]] = {}

        for canon in ("NIFTY_50", "NIFTY_500"):
            bars_by_dt = {
                b.trade_date: b
                for b in self.repo.get_benchmark_bars(canon, start_date=start_iso, end_date=end_iso)
            }
            all_dates = sorted(set(confirmed_trading) | set(bars_by_dt.keys()) | set(eq_dates))
            counts: Dict[str, int] = {}
            recon_batch: List[BenchmarkReconciliationRecord] = []

            for dt in all_dates:
                cal_st = cal_map.get(dt, "UNKNOWN")
                bar = bars_by_dt.get(dt)
                prev = existing_recon.get((canon, dt))
                ind_present = bool(prev["ind_close_all_present"]) if prev is not None else False
                max_diff = float(prev["max_ohlc_abs_diff"]) if prev is not None and prev["max_ohlc_abs_diff"] is not None else None
                nifty_present = bool(prev["nifty_ohlc_present"]) if prev is not None else (bar is not None)
                tri_present = bar is not None and bar.tri_close is not None
                ntr_present = bar is not None and bar.ntr_close is not None
                eq_present = dt in eq_dates

                if cal_st == "CONFIRMED_HOLIDAY" and bar is not None:
                    status = "CALENDAR_HOLIDAY_CONFLICT"
                    notes = "Benchmark bar present on confirmed exchange holiday"
                elif bar is None and (cal_st in {"CONFIRMED_TRADING", "EXCEPTIONAL_TRADING"} or eq_present):
                    status = "MISSING_BENCHMARK_BAR"
                    notes = f"Missing {canon} bar on calendar={cal_st}, equity_present={eq_present}"
                elif max_diff is not None and max_diff > 0.05:
                    status = "OHLC_MISMATCH"
                    notes = f"ind_close_all OHLC max abs diff {max_diff:.4f} > 0.05"
                elif bar is not None and not tri_present:
                    status = "MISSING_TRI"
                    notes = "Benchmark OHLC present without tri_close"
                elif bar is not None and ind_present:
                    status = "RECONCILED_OK"
                    notes = None
                elif bar is not None:
                    status = "RECONCILED_NO_IND_CLOSE_ALL"
                    notes = "OHLC + TRI verified; supplementary ind_close_all absent"
                else:
                    status = "NON_TRADING_DATE"
                    notes = None

                counts[status] = counts.get(status, 0) + 1
                recon_batch.append(
                    BenchmarkReconciliationRecord(
                        index_id=canon,
                        trade_date=dt,
                        calendar_status=cal_st,
                        nifty_ohlc_present=nifty_present or (bar is not None),
                        tri_present=tri_present,
                        ntr_present=ntr_present,
                        ind_close_all_present=ind_present,
                        equity_session_present=eq_present,
                        max_ohlc_abs_diff=max_diff,
                        reconciliation_status=status,
                        notes=notes,
                        ohlc_artifact_id=prev["ohlc_artifact_id"] if prev is not None else None,
                        tri_artifact_id=prev["tri_artifact_id"] if prev is not None else None,
                        ind_close_artifact_id=prev["ind_close_artifact_id"] if prev is not None else None,
                        updated_at_utc=now_utc,
                    )
                )
            self.repo.upsert_benchmark_reconciliations(recon_batch)
            reconciled_counts[canon] = counts

        return BenchmarkCalendarReconSummary(
            start_date=start_iso,
            end_date=end_iso,
            confirmed_trading_days=len(confirmed_trading),
            equity_ohlcv_days=len(eq_dates),
            reconciled_by_index=reconciled_counts,
        )


@dataclass(frozen=True)
class Phase5BenchmarkBackfillSummary:
    ohlc_results: Dict[str, BenchmarkJsonIngestResult]
    tri_results: Dict[str, BenchmarkJsonIngestResult]
    ind_close_ingested_dates: int
    ind_close_missing_404_dates: Tuple[str, ...]
    ind_close_failed_dates: Dict[str, str]
    calendar_recon: BenchmarkCalendarReconSummary


class Phase5BenchmarkBackfillRunner:
    """Orchestrates checkpointed backfill for Workstream A (OHLC, TRI/NTR, ind_close_all)."""

    def __init__(
        self,
        repo: HistoricalFoundationRepository,
        fetcher: BenchmarkFetcherProtocol,
        *,
        ingestor: Optional[BenchmarkIngestor] = None,
    ) -> None:
        self.repo = repo
        self.fetcher = fetcher
        self.ingestor = ingestor or BenchmarkIngestor(repo)

    def run_backfill(
        self,
        *,
        start_date: str = "2022-01-01",
        end_date: str = "2026-12-08",
        include_ind_close_all: bool = True,
        sleep_seconds: float = 0.0,
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
    ) -> Phase5BenchmarkBackfillSummary:
        start_iso = parse_source_date(start_date, field_name="start_date").isoformat()
        end_iso = parse_source_date(end_date, field_name="end_date").isoformat()

        ohlc_results: Dict[str, BenchmarkJsonIngestResult] = {}
        tri_results: Dict[str, BenchmarkJsonIngestResult] = {}

        for idx in ("NIFTY_50", "NIFTY_500"):
            ohlc_fname = f"{idx.lower()}_ohlc_{start_iso}_{end_iso}.json"
            tri_fname = f"{idx.lower()}_tri_{start_iso}_{end_iso}.json"
            with self.repo.db.connect() as conn:
                has_ohlc_art = conn.execute(
                    "SELECT 1 FROM raw_artifact_manifest WHERE source_name = 'NIFTY_INDICES_HISTORICAL_API' AND logical_date = ? AND local_relpath LIKE ? AND ingestion_status = 'INGESTED'",
                    (end_iso, f"%{ohlc_fname}"),
                ).fetchone()
                has_tri_art = conn.execute(
                    "SELECT 1 FROM raw_artifact_manifest WHERE source_name = 'NIFTY_INDICES_TRI_API' AND logical_date = ? AND local_relpath LIKE ? AND ingestion_status = 'INGESTED'",
                    (end_iso, f"%{tri_fname}"),
                ).fetchone()

            if has_ohlc_art is not None:
                bars = self.repo.get_benchmark_bars(idx, start_date=start_iso, end_date=end_iso)
                ohlc_results[idx] = BenchmarkJsonIngestResult(
                    index_id=idx,
                    artifact_id="cached",
                    total_rows=len(bars),
                    inserted_rows=0,
                    enriched_rows=0,
                    unchanged_rows=len(bars),
                    min_date=bars[0].trade_date if bars else None,
                    max_date=bars[-1].trade_date if bars else None,
                )
            else:
                ohlc_resp = self.fetcher.fetch_historical_ohlc(idx, start_iso, end_iso)
                if ohlc_resp.raw_bytes is None:
                    raise RuntimeError(f"Failed fetching {idx} historical OHLC: {ohlc_resp.error_message}")
                ohlc_results[idx] = self.ingestor.ingest_nifty_ohlc_json_bytes(
                    index_id=idx,
                    raw_bytes=ohlc_resp.raw_bytes,
                    logical_end_date=end_iso,
                    filename=ohlc_resp.filename,
                    source_url=ohlc_resp.url,
                    http_status=ohlc_resp.http_status or 200,
                )

            if has_tri_art is not None:
                bars = self.repo.get_benchmark_bars(idx, start_date=start_iso, end_date=end_iso)
                tri_rows = [b for b in bars if b.tri_close is not None]
                tri_results[idx] = BenchmarkJsonIngestResult(
                    index_id=idx,
                    artifact_id="cached",
                    total_rows=len(tri_rows),
                    inserted_rows=0,
                    enriched_rows=0,
                    unchanged_rows=len(tri_rows),
                    min_date=tri_rows[0].trade_date if tri_rows else None,
                    max_date=tri_rows[-1].trade_date if tri_rows else None,
                )
            else:
                tri_resp = self.fetcher.fetch_total_return_index(idx, start_iso, end_iso)
                if tri_resp.raw_bytes is None:
                    raise RuntimeError(f"Failed fetching {idx} TRI/NTR: {tri_resp.error_message}")
                tri_results[idx] = self.ingestor.ingest_nifty_tri_json_bytes(
                    index_id=idx,
                    raw_bytes=tri_resp.raw_bytes,
                    logical_end_date=end_iso,
                    filename=tri_resp.filename,
                    source_url=tri_resp.url,
                    http_status=tri_resp.http_status or 200,
                )

        ind_ingested = 0
        missing_404: List[str] = []
        failed_dates: Dict[str, str] = {}

        if include_ind_close_all:
            with self.repo.db.connect() as conn:
                target_dates = [
                    str(r[0])
                    for r in conn.execute(
                        """
                        SELECT dt FROM (
                            SELECT session_date AS dt
                              FROM trading_calendar
                             WHERE session_date BETWEEN ? AND ?
                               AND session_status IN ('CONFIRMED_TRADING', 'EXCEPTIONAL_TRADING')
                            UNION
                            SELECT DISTINCT trade_date AS dt
                              FROM raw_daily_ohlcv
                             WHERE trade_date BETWEEN ? AND ?
                        )
                        ORDER BY dt ASC
                        """,
                        (start_iso, end_iso, start_iso, end_iso),
                    ).fetchall()
                ]
                already_done = {
                    str(r[0])
                    for r in conn.execute(
                        """
                        SELECT trade_date
                          FROM benchmark_reconciliation_log
                         WHERE ind_close_all_present = 1
                         GROUP BY trade_date
                        HAVING COUNT(DISTINCT index_id) = 2
                        """
                    ).fetchall()
                }

            pending = [d for d in target_dates if d not in already_done]
            total_pending = len(pending)
            for pos, iso_dt in enumerate(pending, start=1):
                resp = self.fetcher.fetch_ind_close_all(iso_dt)
                if resp.raw_bytes is not None:
                    try:
                        self.ingestor.ingest_ind_close_all_csv_bytes(
                            logical_date=iso_dt,
                            raw_bytes=resp.raw_bytes,
                            filename=resp.filename,
                            source_url=resp.url,
                            http_status=resp.http_status or 200,
                        )
                        ind_ingested += 1
                    except Exception as exc:
                        failed_dates[iso_dt] = str(exc)
                elif resp.http_status == 404:
                    missing_404.append(iso_dt)
                else:
                    failed_dates[iso_dt] = resp.error_message or f"HTTP {resp.http_status}"

                if pos % 50 == 0 or pos == total_pending:
                    self.repo.upsert_checkpoint(
                        IngestionCheckpointRecord(
                            pipeline_name="PHASE5_BENCHMARKS",
                            partition_key="ind_close_all",
                            last_completed_date=iso_dt,
                            status=CheckpointStatus.IN_PROGRESS if pos < total_pending else CheckpointStatus.COMPLETED,
                            updated_at_utc=datetime.now(timezone.utc).isoformat(),
                            checkpoint_meta_json=json.dumps(
                                {
                                    "progress": f"{pos}/{total_pending}",
                                    "ingested": ind_ingested,
                                    "missing_404": len(missing_404),
                                    "failed": len(failed_dates),
                                }
                            ),
                        )
                    )
                if progress_callback is not None:
                    progress_callback(iso_dt, pos, total_pending)
                if sleep_seconds > 0 and pos < total_pending:
                    time.sleep(sleep_seconds)

        cal_recon = self.ingestor.reconcile_calendar_and_sessions(start_date=start_iso, end_date=end_iso)
        return Phase5BenchmarkBackfillSummary(
            ohlc_results=ohlc_results,
            tri_results=tri_results,
            ind_close_ingested_dates=ind_ingested,
            ind_close_missing_404_dates=tuple(missing_404),
            ind_close_failed_dates=failed_dates,
            calendar_recon=cal_recon,
        )
