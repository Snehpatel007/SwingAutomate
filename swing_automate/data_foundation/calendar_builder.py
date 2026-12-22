"""Phase 1: Evidence-Backed 2022-2026 Trading Calendar & Bar-Session Classification."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from typing import Dict, Iterable, List, Mapping, Optional, Set, Tuple
import uuid

from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    ExchangeSpecialSessionRecord,
    IdentityExceptionRecord,
    MissingDataClassification,
    SessionStatus,
    SourceName,
    TradingCalendarRecord,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import (
    parse_source_date,
    validate_isin,
)


@dataclass(frozen=True)
class VerifiedHolidayCircular:
    """Explicitly circular-backed NSE holiday entry."""

    holiday_date: str
    holiday_name: str
    evidence_source: str
    circular_ref: Optional[str] = None
    source_artifact_id: Optional[str] = None


@dataclass(frozen=True)
class CalendarBuildSummary:
    start_date: str
    end_date: str
    total_days: int
    confirmed_trading: int
    exceptional_trading: int
    confirmed_holidays: int
    weekends: int
    unconfirmed_unknown_weekdays: int
    special_sessions_recorded: int
    discrepancy_warnings: Tuple[str, ...]


# Default regular NSE trading window JSON payload
_REGULAR_WINDOWS_JSON = json.dumps([{"open": "09:15:00", "close": "15:30:00", "description": "Regular Equity Window"}])
_EMPTY_WINDOWS_JSON = "[]"


class TradingCalendarBuilder:
    """
    Constructs the 2022-2026 NSE Cash-Market trading calendar purely from verifiable evidence.

    Strict honesty rules:
    - Never infers or fabricates holidays for missing weekdays without holiday-master/circular proof.
    - Confirmed exchange trading proof (e.g. Nifty 50 / Bhavcopy presence) overrides stale static holidays
      and records an audit discrepancy.
    - Weekdays lacking both trading proof and holiday circular proof remain `UNCONFIRMED_UNKNOWN`
      and are explicitly surfaced in `identity_resolution_exceptions` and quality reports.
    """

    PARSER_VERSION = "p1_calendar_v1"

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo
        self._trading_evidence_dates: Dict[str, Tuple[str, str]] = {}  # date_iso -> (evidence_source, artifact_id)
        self._holiday_evidence_dates: Dict[str, VerifiedHolidayCircular] = {}
        self._special_session_hints: Dict[str, Tuple[str, str, Optional[str], Optional[str]]] = {}
        # date_iso -> (event_type, circular_ref, windows_json, artifact_id)

    def ingest_nse_holiday_master_json(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str = "nse_holiday_master.json",
        source_url: str = "https://www.nseindia.com/api/holiday-master?type=trading",
        segment: str = "CM",
        http_status: int = 200,
    ) -> Tuple[str, int]:
        """Store raw NSE holiday-master JSON in vault and register confirmed segment holidays."""
        expected_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        payload = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(payload, dict) or segment not in payload:
            raise ValueError(f"NSE holiday-master JSON missing segment {segment!r}")

        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_HOLIDAY_MASTER,
            dataset_type="trading_holiday_master",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="nse_holiday_master_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        count = 0
        for entry in payload[segment]:
            td_raw = str(entry.get("tradingDate", "")).strip()
            desc = str(entry.get("description", "")).strip()
            if not td_raw or not desc:
                continue
            dt_iso = parse_source_date(td_raw, field_name="tradingDate").isoformat()
            # Note NSE holiday-master includes weekend holidays and Diwali Laxmi Pujan* (Muhurat evening session).
            if "*" in desc and "muhurat" in desc.lower() or "laxmi pujan*" in desc.lower():
                self._special_session_hints[dt_iso] = (
                    "MUHURAT_SESSION",
                    f"NSE Holiday Master ({td_raw}: {desc})",
                    _EMPTY_WINDOWS_JSON,
                    manifest.artifact_id,
                )
                continue
            self._holiday_evidence_dates[dt_iso] = VerifiedHolidayCircular(
                holiday_date=dt_iso,
                holiday_name=desc,
                evidence_source=f"NSE_HOLIDAY_MASTER_{segment}_{dt_iso[:4]}",
                circular_ref=f"holiday-master:{segment}:sr_{entry.get('Sr_no', '')}",
                source_artifact_id=manifest.artifact_id,
            )
            count += 1

        self.repo.vault.update_ingestion_status(manifest.artifact_id, ArtifactIngestionStatus.INGESTED)
        return manifest.artifact_id, count

    def ingest_nifty_index_sessions_json(
        self,
        *,
        raw_bytes: bytes,
        logical_date: str,
        filename: str = "nifty50_historical.json",
        source_url: str = "https://www.niftyindices.com/BackPage/getHistoricaldatatabletoString",
        http_status: int = 200,
    ) -> Tuple[str, int]:
        """Store official Nifty 50 historical JSON in vault and register verified trading dates."""
        expected_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        parsed = json.loads(raw_bytes.decode("utf-8"))
        if isinstance(parsed, dict) and "d" in parsed and isinstance(parsed["d"], str):
            rows = json.loads(parsed["d"])
        elif isinstance(parsed, list):
            rows = parsed
        else:
            raise ValueError("Unexpected Nifty historical JSON structure")

        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NIFTY_INDICES_HISTORICAL_API,
            dataset_type="index_session_calendar_evidence",
            logical_date=expected_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="nifty_historical_json_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )

        count = 0
        for row in rows:
            raw_dt = row.get("HistoricalDate") or row.get("Date")
            if not raw_dt:
                continue
            dt_iso = parse_source_date(raw_dt, field_name="HistoricalDate").isoformat()
            self._trading_evidence_dates[dt_iso] = ("NIFTY_50_OFFICIAL_INDEX_SESSION", manifest.artifact_id)
            count += 1

        self.repo.vault.update_ingestion_status(manifest.artifact_id, ArtifactIngestionStatus.INGESTED)
        return manifest.artifact_id, count

    def register_verified_holiday_circulars(self, holidays: Iterable[VerifiedHolidayCircular]) -> int:
        """Register explicitly circular-verified holiday entries (does not override live trading proof)."""
        added = 0
        for h in holidays:
            dt_iso = parse_source_date(h.holiday_date, field_name="holiday_date").isoformat()
            if not h.evidence_source.strip():
                raise ValueError(f"Verified holiday circular requires evidence_source ({dt_iso})")
            self._holiday_evidence_dates.setdefault(
                dt_iso,
                VerifiedHolidayCircular(
                    holiday_date=dt_iso,
                    holiday_name=h.holiday_name,
                    evidence_source=h.evidence_source,
                    circular_ref=h.circular_ref,
                    source_artifact_id=h.source_artifact_id,
                ),
            )
            added += 1
        return added

    def register_special_session_hint(
        self,
        *,
        session_date: str,
        event_type: str,
        circular_ref: str,
        windows_json: Optional[str] = None,
        artifact_id: Optional[str] = None,
    ) -> None:
        """Attach verified circular metadata (DR / Muhurat / Budget) for a known special session."""
        dt_iso = parse_source_date(session_date, field_name="session_date").isoformat()
        self._special_session_hints[dt_iso] = (event_type, circular_ref, windows_json, artifact_id)

    def build_calendar(
        self,
        *,
        start_date: str = "2022-01-01",
        end_date: str = "2026-12-31",
    ) -> CalendarBuildSummary:
        """
        Populate `trading_calendar` & exchange-wide `exchange_special_sessions` across `[start_date, end_date]`.

        Merges Bhavcopy artifact dates already present in `raw_artifact_manifest` with ingested
        Nifty Index session dates, NSE Holiday Master entries, and verified circulars.
        """
        start_dt = parse_source_date(start_date, field_name="start_date")
        end_dt = parse_source_date(end_date, field_name="end_date")
        if end_dt < start_dt:
            raise ValueError(f"end_date ({end_date}) < start_date ({start_date})")

        # Pull active Bhavcopy dates already verified in raw_artifact_manifest
        bhav_trading: Dict[str, str] = {}
        with self.repo.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT logical_date, artifact_id
                  FROM raw_artifact_manifest
                 WHERE source_name IN ('NSE_BHAVCOPY_LEGACY', 'NSE_BHAVCOPY_UDIFF')
                   AND is_active = 1
                   AND ingestion_status IN ('STORED_RAW', 'VALIDATED', 'INGESTED')
                   AND logical_date IS NOT NULL
                """
            ).fetchall()
            for r in rows:
                bhav_trading[str(r["logical_date"])] = str(r["artifact_id"])

        total_days = 0
        confirmed_trading = 0
        exceptional_trading = 0
        confirmed_holidays = 0
        weekends = 0
        unconfirmed_unknown = 0
        special_sessions_count = 0
        discrepancies: List[str] = []
        now_utc = datetime.now(timezone.utc).isoformat()

        cur = start_dt
        while cur <= end_dt:
            iso = cur.isoformat()
            total_days += 1
            is_weekend = cur.weekday() >= 5

            has_bhav = iso in bhav_trading
            has_index = iso in self._trading_evidence_dates
            hint = self._special_session_hints.get(iso)
            hol = self._holiday_evidence_dates.get(iso)

            if has_bhav or has_index:
                if has_bhav and has_index:
                    ev_src = f"BHAVCOPY_AND_{self._trading_evidence_dates[iso][0]}"
                    art_id = bhav_trading[iso]
                elif has_bhav:
                    ev_src = "BHAVCOPY_PRESENT"
                    art_id = bhav_trading[iso]
                else:
                    ev_src, art_id = self._trading_evidence_dates[iso]

                if hol is not None:
                    msg = (
                        f"Date {iso}: exchange trading proof ({ev_src}) overrides holiday entry "
                        f"({hol.holiday_name} / {hol.evidence_source})"
                    )
                    discrepancies.append(msg)
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=f"exc_{uuid.uuid5(uuid.NAMESPACE_URL, f'CAL_DISC|{iso}').hex[:24]}",
                            exception_kind="CALENDAR_SOURCE_DISCREPANCY",
                            source_name="CALENDAR_BUILDER",
                            logical_date=iso,
                            details_json=json.dumps({"message": msg}),
                            resolution_status="INFORMATIONAL",
                            artifact_id=art_id,
                            created_at_utc=now_utc,
                        )
                    )

                if is_weekend or hint is not None:
                    event_type = hint[0] if hint else ("MUHURAT_SESSION" if cur.weekday() == 6 else "DR_SESSION")
                    circ_ref = hint[1] if hint else ev_src
                    win_json = hint[2] if (hint and hint[2]) else _EMPTY_WINDOWS_JSON
                    self.repo.upsert_calendar_session(
                        TradingCalendarRecord(
                            session_date=iso,
                            session_status=SessionStatus.EXCEPTIONAL_TRADING,
                            is_trading_day=True,
                            is_confirmed=True,
                            session_kind=event_type,
                            windows_json=win_json,
                            holiday_name=None,
                            evidence_source=ev_src,
                            circular_ref=circ_ref,
                            source_artifact_id=art_id,
                        )
                    )
                    self.repo.upsert_special_session(
                        ExchangeSpecialSessionRecord(
                            session_id=f"spec_{iso}_{event_type}",
                            canonical_isin=None,
                            session_date=iso,
                            event_type=event_type,
                            circular_ref=circ_ref,
                            artifact_id=art_id,
                        )
                    )
                    exceptional_trading += 1
                    special_sessions_count += 1
                else:
                    self.repo.upsert_calendar_session(
                        TradingCalendarRecord(
                            session_date=iso,
                            session_status=SessionStatus.CONFIRMED_TRADING,
                            is_trading_day=True,
                            is_confirmed=True,
                            session_kind="REGULAR",
                            windows_json=_REGULAR_WINDOWS_JSON,
                            holiday_name=None,
                            evidence_source=ev_src,
                            circular_ref=None,
                            source_artifact_id=art_id,
                        )
                    )
                    confirmed_trading += 1

            elif hol is not None:
                self.repo.upsert_calendar_session(
                    TradingCalendarRecord(
                        session_date=iso,
                        session_status=SessionStatus.CONFIRMED_HOLIDAY,
                        is_trading_day=False,
                        is_confirmed=True,
                        session_kind="HOLIDAY",
                        windows_json=_EMPTY_WINDOWS_JSON,
                        holiday_name=hol.holiday_name,
                        evidence_source=hol.evidence_source,
                        circular_ref=hol.circular_ref,
                        source_artifact_id=hol.source_artifact_id,
                    )
                )
                confirmed_holidays += 1

            elif is_weekend:
                self.repo.upsert_calendar_session(
                    TradingCalendarRecord(
                        session_date=iso,
                        session_status=SessionStatus.CONFIRMED_HOLIDAY,
                        is_trading_day=False,
                        is_confirmed=True,
                        session_kind="WEEKEND",
                        windows_json=_EMPTY_WINDOWS_JSON,
                        holiday_name="Weekend",
                        evidence_source="STANDARD_NSE_WEEKEND",
                        circular_ref=None,
                        source_artifact_id=None,
                    )
                )
                weekends += 1

            else:
                # Weekday with ZERO trading proof and ZERO verified holiday circular: NEVER invent holiday!
                self.repo.upsert_calendar_session(
                    TradingCalendarRecord(
                        session_date=iso,
                        session_status=SessionStatus.UNCONFIRMED_UNKNOWN,
                        is_trading_day=False,
                        is_confirmed=False,
                        session_kind="UNKNOWN",
                        windows_json=_EMPTY_WINDOWS_JSON,
                        holiday_name=None,
                        evidence_source="NO_TRADING_OR_HOLIDAY_EVIDENCE",
                        circular_ref=None,
                        source_artifact_id=None,
                    )
                )
                unconfirmed_unknown += 1
                self.repo.record_identity_exception(
                    IdentityExceptionRecord(
                        exception_id=f"exc_{uuid.uuid5(uuid.NAMESPACE_URL, f'CAL_UNCONF|{iso}').hex[:24]}",
                        exception_kind="CALENDAR_UNCONFIRMED_WEEKDAY",
                        source_name="CALENDAR_BUILDER",
                        logical_date=iso,
                        details_json=json.dumps({
                            "date": iso,
                            "reason": "Weekday lacks both exchange trading evidence and confirmed holiday circular",
                        }),
                        resolution_status="UNRESOLVED",
                        artifact_id=None,
                        created_at_utc=now_utc,
                    )
                )

            cur += timedelta(days=1)

        reconciled_total = (
            confirmed_trading
            + exceptional_trading
            + confirmed_holidays
            + weekends
            + unconfirmed_unknown
        )
        if reconciled_total != total_days:
            raise AssertionError(
                f"Calendar bucket counts must be mutually exclusive and sum to total_days={total_days}, "
                f"got {reconciled_total}"
            )

        return CalendarBuildSummary(
            start_date=start_dt.isoformat(),
            end_date=end_dt.isoformat(),
            total_days=total_days,
            confirmed_trading=confirmed_trading,
            exceptional_trading=exceptional_trading,
            confirmed_holidays=confirmed_holidays,
            weekends=weekends,
            unconfirmed_unknown_weekdays=unconfirmed_unknown,
            special_sessions_recorded=special_sessions_count,
            discrepancy_warnings=tuple(discrepancies),
        )


class BarSessionClassifier:
    """
    Distinguishes exchange holidays, outside-listing-span dates, verified zero-trade/halt
    sessions, and unexplained missing exchange data without fabricating missing records.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def classify_security_session(
        self,
        *,
        canonical_isin: str,
        target_date: date | str,
        has_exchange_bhavcopy_for_date: bool,
        bhavcopy_row_volume: Optional[int] = None,
    ) -> MissingDataClassification:
        """Classify a security's session state strictly from stored calendar, lifecycle, and halt evidence."""
        canon = validate_isin(canonical_isin)
        iso = parse_source_date(target_date, field_name="target_date").isoformat()

        cal = self.repo.get_calendar_session(iso)
        if cal is None or cal.session_status == SessionStatus.UNCONFIRMED_UNKNOWN:
            return MissingDataClassification.UNEXPLAINED_MISSING

        if cal.session_status == SessionStatus.CONFIRMED_HOLIDAY:
            return MissingDataClassification.EXCHANGE_HOLIDAY

        sec = self.repo.get_security_master(canon)
        if sec is not None:
            effective_start = sec.listing_date or sec.first_seen_bhav_date
            if effective_start is not None and iso < effective_start:
                return MissingDataClassification.OUTSIDE_LISTING_SPAN
            if sec.delisting_date is not None and iso >= sec.delisting_date:
                return MissingDataClassification.OUTSIDE_LISTING_SPAN

        if not has_exchange_bhavcopy_for_date:
            return MissingDataClassification.MISSING_EXCHANGE_SOURCE

        if bhavcopy_row_volume is not None:
            if bhavcopy_row_volume > 0:
                return MissingDataClassification.TRADED_PRESENT
            return MissingDataClassification.VERIFIED_ZERO_TRADE_OR_HALT

        # Security absent from ingested Bhavcopy on confirmed trading session inside listing span:
        # Allowed as VERIFIED_ZERO_TRADE_OR_HALT ONLY when corroborating halt/zero-trade circular exists.
        specials = self.repo.get_special_sessions(session_date=iso, canonical_isin=canon)
        halt_types = {"SUSPENSION_CIRCULAR", "VERIFIED_ZERO_TRADE_EVIDENCE"}
        if any(s.event_type in halt_types for s in specials):
            return MissingDataClassification.VERIFIED_ZERO_TRADE_OR_HALT

        return MissingDataClassification.MISSING_EXCHANGE_SOURCE

