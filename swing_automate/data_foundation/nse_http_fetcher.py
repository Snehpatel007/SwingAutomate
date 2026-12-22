"""Phase 2 — Static NSE Archive HTTP Fetcher & Checkpointed Backfill Runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import time
from typing import Dict, Iterable, List, Optional, Protocol, Sequence, Set, Tuple
import uuid

import requests

from swing_automate.data_foundation.config import DEFAULT_HTTP_ACCEPT_ENCODING
from swing_automate.data_foundation.models import (
    CheckpointStatus,
    DailyIngestionCoverageRecord,
    IdentityExceptionRecord,
    IngestionCheckpointRecord,
    MissingDataClassification,
    SessionStatus,
)
from swing_automate.data_foundation.ohlcv_ingestor import (
    CM_BHAVCOPY_FAMILY,
    DEFAULT_UDIFF_TRANSITION_DATE,
    SEC_BHAVDATA_FULL_FAMILY,
    RawOHLCVAndDeliveryIngestor,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import parse_source_date


def build_cm_bhavcopy_url(
    trade_date: date | str,
    *,
    udiff_transition_date: date = DEFAULT_UDIFF_TRANSITION_DATE,
) -> Tuple[str, str]:
    """Return `(url, filename)` for the NSE CM Bhavcopy archive on `trade_date`."""
    dt = parse_source_date(trade_date, field_name="trade_date")
    if dt >= udiff_transition_date:
        ymd = dt.strftime("%Y%m%d")
        filename = f"BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
        url = f"https://nsearchives.nseindia.com/content/cm/{filename}"
        return url, filename
    mmm = dt.strftime("%b").upper()
    ddmmmyyyy = dt.strftime("%d%b%Y").upper()
    filename = f"cm{ddmmmyyyy}bhav.csv.zip"
    url = f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{dt.year}/{mmm}/{filename}"
    return url, filename


def build_sec_bhavdata_full_url(trade_date: date | str) -> Tuple[str, str]:
    """Return `(url, filename)` for `sec_bhavdata_full` on `trade_date`."""
    dt = parse_source_date(trade_date, field_name="trade_date")
    ddmmyyyy = dt.strftime("%d%m%Y")
    filename = f"sec_bhavdata_full_{ddmmyyyy}.csv"
    url = f"https://nsearchives.nseindia.com/products/content/{filename}"
    return url, filename


@dataclass(frozen=True)
class HttpFetchResponse:
    url: str
    filename: str
    http_status: Optional[int]
    raw_bytes: Optional[bytes]
    error_message: Optional[str] = None
    from_local_cache: bool = False


class ArchiveFetcherProtocol(Protocol):
    def fetch_cm_bhavcopy(self, trade_date: date) -> HttpFetchResponse: ...

    def fetch_sec_bhavdata_full(self, trade_date: date) -> HttpFetchResponse: ...


class NseArchiveHttpFetcher:
    """
    HTTP client for static `nsearchives.nseindia.com` CM Bhavcopy and `sec_bhavdata_full` archives.

    Features:
    - Uses explicit `Accept-Encoding: gzip, deflate` (never advertises `br`).
    - Optional local verified cache directory lookup (e.g., Phase 0B files) keyed by exact filename
      or Phase 0B short names (`BhavCopy_NSE_CM_{YYYYMMDD}.csv.zip`).
    - Retries transient 429 / 5xx / timeout responses with backoff; returns 404 immediately.
    """

    def __init__(
        self,
        *,
        udiff_transition_date: date = DEFAULT_UDIFF_TRANSITION_DATE,
        local_cache_dir: Optional[Path] = None,
        request_delay_seconds: float = 0.08,
        timeout_seconds: float = 20.0,
        max_retries: int = 3,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.udiff_transition_date = udiff_transition_date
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

    def _lookup_local_cache(self, candidates: Sequence[str]) -> Optional[bytes]:
        if not self.local_cache_dir:
            return None
        for name in candidates:
            candidate_path = self.local_cache_dir / name
            if candidate_path.is_file():
                return candidate_path.read_bytes()
        return None

    def _get_bytes(self, url: str, filename: str, cache_candidates: Sequence[str] = ()) -> HttpFetchResponse:
        cached = self._lookup_local_cache(cache_candidates or (filename,))
        if cached is not None:
            return HttpFetchResponse(
                url=url,
                filename=filename,
                http_status=200,
                raw_bytes=cached,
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
                    return HttpFetchResponse(
                        url=url,
                        filename=filename,
                        http_status=200,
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
                if resp.status_code in (403, 429, 500, 502, 503, 504) and attempt + 1 < self.max_retries:
                    time.sleep(min(2.0 * (2**attempt), 8.0))
                    continue
                return HttpFetchResponse(
                    url=url,
                    filename=filename,
                    http_status=resp.status_code,
                    raw_bytes=None,
                    error_message=last_err,
                )
            except requests.RequestException as exc:
                last_err = str(exc)
                if attempt + 1 < self.max_retries:
                    time.sleep(min(1.5 * (2**attempt), 6.0))
                    continue

        return HttpFetchResponse(
            url=url,
            filename=filename,
            http_status=last_status,
            raw_bytes=None,
            error_message=last_err or "Unknown HTTP error",
        )

    def fetch_cm_bhavcopy(self, trade_date: date) -> HttpFetchResponse:
        url, filename = build_cm_bhavcopy_url(
            trade_date, udiff_transition_date=self.udiff_transition_date
        )
        ymd = trade_date.strftime("%Y%m%d")
        cache_candidates = (filename, f"BhavCopy_NSE_CM_{ymd}.csv.zip")
        return self._get_bytes(url, filename, cache_candidates=cache_candidates)

    def fetch_sec_bhavdata_full(self, trade_date: date) -> HttpFetchResponse:
        url, filename = build_sec_bhavdata_full_url(trade_date)
        return self._get_bytes(url, filename, cache_candidates=(filename,))


@dataclass(frozen=True)
class BackfillSummary:
    start_date: str
    end_date: str
    total_calendar_dates: int
    holiday_or_weekend_skipped: int
    bhavcopy_ingested_dates: int
    bhavcopy_skipped_existing_dates: int
    bhavcopy_missing_404_dates: int
    bhavcopy_rejected_dates: int
    bhavcopy_http_error_dates: int
    delivery_ingested_dates: int
    delivery_skipped_existing_dates: int
    delivery_missing_404_dates: int
    delivery_rejected_dates: int
    delivery_http_error_dates: int
    total_ohlcv_rows_inserted: int
    total_delivery_rows_inserted: int
    missing_confirmed_trading_dates: Tuple[str, ...] = field(default_factory=tuple)


class Phase2BackfillRunner:
    """
    Checkpointed historical ingestion runner over `[start_date, end_date]` using Phase 1
    trading calendar evidence + Phase 2 `RawOHLCVAndDeliveryIngestor`.
    """

    PIPELINE_NAME = "phase2_ohlcv_delivery_backfill"

    def __init__(
        self,
        repo: HistoricalFoundationRepository,
        fetcher: ArchiveFetcherProtocol,
        *,
        ingestor: Optional[RawOHLCVAndDeliveryIngestor] = None,
    ) -> None:
        self.repo = repo
        self.fetcher = fetcher
        self.ingestor = ingestor or RawOHLCVAndDeliveryIngestor(repo)

    def _record_skip_or_failure_coverage(
        self,
        *,
        trade_date_iso: str,
        dataset_family: str,
        expected_day_status: str,
        source_status: str,
        http_status: Optional[int] = None,
        error_message: Optional[str] = None,
    ) -> None:
        self.repo.upsert_daily_coverage(
            DailyIngestionCoverageRecord(
                trade_date=trade_date_iso,
                dataset_family=dataset_family,
                expected_day_status=expected_day_status,
                source_status=source_status,
                http_status=http_status,
                artifact_id=None,
                total_rows=0,
                accepted_rows=0,
                rejected_rows=0,
                error_message=error_message,
                updated_at_utc=datetime.now(timezone.utc).isoformat(),
            )
        )

    def _record_missing_session_exception(
        self,
        *,
        trade_date_iso: str,
        dataset_family: str,
        expected_day_status: str,
        http_status: Optional[int],
        error_message: Optional[str],
    ) -> None:
        self.repo.record_identity_exception(
            IdentityExceptionRecord(
                exception_id=f"exc_miss_{dataset_family.lower()}_{trade_date_iso}",
                exception_kind="MISSING_EXCHANGE_SESSION_SOURCE",
                source_name=dataset_family,
                logical_date=trade_date_iso,
                details_json=json.dumps(
                    {
                        "expected_day_status": expected_day_status,
                        "http_status": http_status,
                        "error_message": error_message,
                        "classification": MissingDataClassification.MISSING_EXCHANGE_SOURCE.value,
                    }
                ),
                resolution_status="UNRESOLVED",
                created_at_utc=datetime.now(timezone.utc).isoformat(),
            )
        )

    def run(
        self,
        start_date: date | str,
        end_date: date | str,
        *,
        allow_new_security_discovery: bool = True,
        probe_holiday_dates: Optional[Iterable[date | str]] = None,
        partition_key: str = "2022_2026_all",
        checkpoint_every: int = 10,
    ) -> BackfillSummary:
        """
        Execute checkpointed CM Bhavcopy & `sec_bhavdata_full` ingestion across `[start_date, end_date]`.

        Dates confirmed as `CONFIRMED_HOLIDAY` or `WEEKEND` in `trading_calendar` are marked
        `HOLIDAY_SKIPPED` without fabricating bars, unless explicitly listed in `probe_holiday_dates`
        (e.g., to audit stale HTTP 200 delivery responses on holidays such as `2022-01-26`).
        """
        start_dt = parse_source_date(start_date, field_name="start_date")
        end_dt = parse_source_date(end_date, field_name="end_date")
        if end_dt < start_dt:
            raise ValueError(f"end_date {end_dt} precedes start_date {start_dt}")

        probe_set: Set[str] = {
            parse_source_date(d, field_name="probe_holiday_date").isoformat()
            for d in (probe_holiday_dates or ())
        }

        existing_cp = self.repo.get_checkpoint(self.PIPELINE_NAME, partition_key)
        attempt_count = (existing_cp.attempt_count if existing_cp else 0) + 1
        self.repo.upsert_checkpoint(
            IngestionCheckpointRecord(
                pipeline_name=self.PIPELINE_NAME,
                partition_key=partition_key,
                status=CheckpointStatus.IN_PROGRESS,
                last_completed_date=existing_cp.last_completed_date if existing_cp else None,
                attempt_count=attempt_count,
                checkpoint_meta_json=json.dumps({"start_date": start_dt.isoformat(), "end_date": end_dt.isoformat()}),
                updated_at_utc=datetime.now(timezone.utc).isoformat(),
            )
        )

        total_days = 0
        holiday_or_weekend_skipped = 0
        bhav_ingested = 0
        bhav_skipped_existing = 0
        bhav_404 = 0
        bhav_rejected = 0
        bhav_http_err = 0
        deliv_ingested = 0
        deliv_skipped_existing = 0
        deliv_404 = 0
        deliv_rejected = 0
        deliv_http_err = 0
        total_ohlcv_rows = 0
        total_deliv_rows = 0
        missing_confirmed: List[str] = []

        cur = start_dt
        try:
            while cur <= end_dt:
                total_days += 1
                iso = cur.isoformat()
                cal = self.repo.get_calendar_session(iso)
                expected_status = cal.session_status.value if cal is not None else "MISSING_CALENDAR"

                is_non_trading = (
                    cal is not None
                    and cal.session_status == SessionStatus.CONFIRMED_HOLIDAY
                    and iso not in probe_set
                )
                if is_non_trading:
                    holiday_or_weekend_skipped += 1
                    self._record_skip_or_failure_coverage(
                        trade_date_iso=iso,
                        dataset_family=CM_BHAVCOPY_FAMILY,
                        expected_day_status=expected_status,
                        source_status="HOLIDAY_SKIPPED",
                    )
                    self._record_skip_or_failure_coverage(
                        trade_date_iso=iso,
                        dataset_family=SEC_BHAVDATA_FULL_FAMILY,
                        expected_day_status=expected_status,
                        source_status="HOLIDAY_SKIPPED",
                    )
                    cur += timedelta(days=1)
                    continue

                # 1. CM Bhavcopy
                if self.repo.has_ohlcv_for_date(iso):
                    bhav_skipped_existing += 1
                else:
                    bhav_resp = self.fetcher.fetch_cm_bhavcopy(cur)
                    if bhav_resp.http_status == 200 and bhav_resp.raw_bytes is not None:
                        res = self.ingestor.ingest_cm_bhavcopy_bytes(
                            bhav_resp.raw_bytes,
                            expected_trade_date=iso,
                            filename=bhav_resp.filename,
                            source_url=bhav_resp.url,
                            http_status=bhav_resp.http_status,
                            allow_new_security_discovery=allow_new_security_discovery,
                        )
                        if res.status == "INGESTED":
                            bhav_ingested += 1
                            total_ohlcv_rows += res.accepted_rows
                        else:
                            bhav_rejected += 1
                    elif bhav_resp.http_status == 404:
                        bhav_404 += 1
                        self._record_skip_or_failure_coverage(
                            trade_date_iso=iso,
                            dataset_family=CM_BHAVCOPY_FAMILY,
                            expected_day_status=expected_status,
                            source_status="MISSING_SOURCE_404",
                            http_status=404,
                            error_message=bhav_resp.error_message,
                        )
                        if expected_status in (
                            SessionStatus.CONFIRMED_TRADING.value,
                            SessionStatus.EXCEPTIONAL_TRADING.value,
                        ):
                            missing_confirmed.append(iso)
                            self._record_missing_session_exception(
                                trade_date_iso=iso,
                                dataset_family=CM_BHAVCOPY_FAMILY,
                                expected_day_status=expected_status,
                                http_status=404,
                                error_message=bhav_resp.error_message,
                            )
                    else:
                        bhav_http_err += 1
                        self._record_skip_or_failure_coverage(
                            trade_date_iso=iso,
                            dataset_family=CM_BHAVCOPY_FAMILY,
                            expected_day_status=expected_status,
                            source_status="HTTP_ERROR",
                            http_status=bhav_resp.http_status,
                            error_message=bhav_resp.error_message,
                        )
                        if expected_status in (
                            SessionStatus.CONFIRMED_TRADING.value,
                            SessionStatus.EXCEPTIONAL_TRADING.value,
                        ):
                            missing_confirmed.append(iso)
                            self._record_missing_session_exception(
                                trade_date_iso=iso,
                                dataset_family=CM_BHAVCOPY_FAMILY,
                                expected_day_status=expected_status,
                                http_status=bhav_resp.http_status,
                                error_message=bhav_resp.error_message,
                            )

                # 2. sec_bhavdata_full delivery
                if self.repo.has_delivery_for_date(iso):
                    deliv_skipped_existing += 1
                else:
                    deliv_resp = self.fetcher.fetch_sec_bhavdata_full(cur)
                    if deliv_resp.http_status == 200 and deliv_resp.raw_bytes is not None:
                        dres = self.ingestor.ingest_sec_bhavdata_full_bytes(
                            deliv_resp.raw_bytes,
                            expected_trade_date=iso,
                            filename=deliv_resp.filename,
                            source_url=deliv_resp.url,
                            http_status=deliv_resp.http_status,
                        )
                        if dres.status == "INGESTED":
                            deliv_ingested += 1
                            total_deliv_rows += dres.accepted_rows
                        else:
                            deliv_rejected += 1
                    elif deliv_resp.http_status == 404:
                        deliv_404 += 1
                        self._record_skip_or_failure_coverage(
                            trade_date_iso=iso,
                            dataset_family=SEC_BHAVDATA_FULL_FAMILY,
                            expected_day_status=expected_status,
                            source_status="MISSING_SOURCE_404",
                            http_status=404,
                            error_message=deliv_resp.error_message,
                        )
                        if expected_status in (
                            SessionStatus.CONFIRMED_TRADING.value,
                            SessionStatus.EXCEPTIONAL_TRADING.value,
                        ):
                            self._record_missing_session_exception(
                                trade_date_iso=iso,
                                dataset_family=SEC_BHAVDATA_FULL_FAMILY,
                                expected_day_status=expected_status,
                                http_status=404,
                                error_message=deliv_resp.error_message,
                            )
                    else:
                        deliv_http_err += 1
                        self._record_skip_or_failure_coverage(
                            trade_date_iso=iso,
                            dataset_family=SEC_BHAVDATA_FULL_FAMILY,
                            expected_day_status=expected_status,
                            source_status="HTTP_ERROR",
                            http_status=deliv_resp.http_status,
                            error_message=deliv_resp.error_message,
                        )

                if checkpoint_every > 0 and (total_days % checkpoint_every == 0):
                    self.repo.upsert_checkpoint(
                        IngestionCheckpointRecord(
                            pipeline_name=self.PIPELINE_NAME,
                            partition_key=partition_key,
                            status=CheckpointStatus.IN_PROGRESS,
                            last_completed_date=iso,
                            attempt_count=attempt_count,
                            checkpoint_meta_json=json.dumps(
                                {
                                    "bhav_ingested": bhav_ingested,
                                    "deliv_ingested": deliv_ingested,
                                    "total_ohlcv_rows": total_ohlcv_rows,
                                    "total_deliv_rows": total_deliv_rows,
                                }
                            ),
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
                    attempt_count=attempt_count,
                    checkpoint_meta_json=json.dumps(
                        {
                            "bhav_ingested": bhav_ingested,
                            "deliv_ingested": deliv_ingested,
                            "total_ohlcv_rows": total_ohlcv_rows,
                            "total_deliv_rows": total_deliv_rows,
                            "missing_confirmed": len(missing_confirmed),
                        }
                    ),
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
                    attempt_count=attempt_count,
                    last_error=str(exc),
                    updated_at_utc=datetime.now(timezone.utc).isoformat(),
                )
            )
            raise

        return BackfillSummary(
            start_date=start_dt.isoformat(),
            end_date=end_dt.isoformat(),
            total_calendar_dates=total_days,
            holiday_or_weekend_skipped=holiday_or_weekend_skipped,
            bhavcopy_ingested_dates=bhav_ingested,
            bhavcopy_skipped_existing_dates=bhav_skipped_existing,
            bhavcopy_missing_404_dates=bhav_404,
            bhavcopy_rejected_dates=bhav_rejected,
            bhavcopy_http_error_dates=bhav_http_err,
            delivery_ingested_dates=deliv_ingested,
            delivery_skipped_existing_dates=deliv_skipped_existing,
            delivery_missing_404_dates=deliv_404,
            delivery_rejected_dates=deliv_rejected,
            delivery_http_error_dates=deliv_http_err,
            total_ohlcv_rows_inserted=total_ohlcv_rows,
            total_delivery_rows_inserted=total_deliv_rows,
            missing_confirmed_trading_dates=tuple(sorted(set(missing_confirmed))),
        )
