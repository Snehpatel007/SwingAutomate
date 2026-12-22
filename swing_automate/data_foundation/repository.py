"""Repository facade orchestrating DB schema, immutable vault, validation, and PIT metadata."""

from __future__ import annotations

from datetime import date, datetime, timezone
import sqlite3
from typing import Iterable, List, Optional, Tuple
import uuid

from swing_automate.data_foundation.config import DataFoundationConfig
from swing_automate.data_foundation.database import DatabaseManager
from swing_automate.data_foundation.exceptions import (
    ImmutabilityViolationError,
    SchemaValidationError,
    SourceDateValidationError,
)
from swing_automate.data_foundation.identity import IdentityResolver
from swing_automate.data_foundation.models import (
    BenchmarkDailyOHLCVRecord,
    BenchmarkReconciliationRecord,
    CAReconciliationMethod,
    CAReviewStatus,
    CheckpointStatus,
    CircuitBandKind,
    CircuitBandRecord,
    CircuitDailyCoverageRecord,
    CircuitEligibilityResult,
    CorporateActionRecord,
    CorporateActionSourceLedgerRecord,
    CorporateActionType,
    DatasetQualityReportRecord,
    DailyIngestionCoverageRecord,
    DeliveryStatus,
    DividendEntitlementRecord,
    DividendSettlementStatus,
    EntityLineageRecord,
    EqBandChangeRecord,
    ExchangeSpecialSessionRecord,
    ISINLineageRecord,
    IdentityExceptionRecord,
    IngestionCheckpointRecord,
    MappingResolutionStatus,
    PITConstituentSnapshotRecord,
    PITIndexIntervalRecord,
    PITMembershipEventRecord,
    PITMembershipExceptionRecord,
    RawDailyDeliveryRecord,
    RawDailyOHLCVRecord,
    SecurityMasterRecord,
    SessionStatus,
    SymbolHistoryRecord,
    TradingCalendarRecord,
)
from swing_automate.data_foundation.validators import (
    parse_source_date,
    validate_circuit_band_record,
    validate_corporate_action_record,
    validate_dividend_entitlement_record,
    validate_isin,
    validate_no_duplicate_keys,
    validate_raw_delivery_record,
    validate_raw_ohlcv_record,
)
from swing_automate.data_foundation.vault import RawArtifactVault


class HistoricalFoundationRepository:
    """
    Phase 0A foundation storage & contract layer for `historical_foundation.db`.

    Enforces raw exchange immutability, explicit effective-dated identity resolution,
    evidence-backed trading calendar semantics, same-date multi-CA storage, and
    strict separation between `EXPLICIT_NO_BAND` and missing circuit records.
    """

    def __init__(self, config: Optional[DataFoundationConfig] = None) -> None:
        self.config = config or DataFoundationConfig()
        self.db = DatabaseManager(self.config.db_path)
        self.db.initialize()
        self.vault = RawArtifactVault(self.config, self.db)
        self.identity = IdentityResolver(self.db)

    def upsert_security_master(self, record: SecurityMasterRecord) -> None:
        canonical = validate_isin(record.canonical_isin)
        if record.successor_isin is not None:
            validate_isin(record.successor_isin)
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO security_master (
                    canonical_isin, fin_instrm_id, current_symbol, company_name,
                    primary_series, isin_status, listing_date, delisting_date,
                    delisting_reason, successor_isin, is_etf, first_seen_bhav_date,
                    last_seen_bhav_date, source_artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(canonical_isin) DO UPDATE SET
                    fin_instrm_id        = COALESCE(excluded.fin_instrm_id, security_master.fin_instrm_id),
                    current_symbol       = excluded.current_symbol,
                    company_name         = excluded.company_name,
                    primary_series       = excluded.primary_series,
                    isin_status          = excluded.isin_status,
                    listing_date         = COALESCE(excluded.listing_date, security_master.listing_date),
                    delisting_date       = COALESCE(excluded.delisting_date, security_master.delisting_date),
                    delisting_reason     = COALESCE(excluded.delisting_reason, security_master.delisting_reason),
                    successor_isin       = COALESCE(excluded.successor_isin, security_master.successor_isin),
                    is_etf               = excluded.is_etf,
                    first_seen_bhav_date = COALESCE(
                        MIN(security_master.first_seen_bhav_date, excluded.first_seen_bhav_date),
                        excluded.first_seen_bhav_date,
                        security_master.first_seen_bhav_date
                    ),
                    last_seen_bhav_date  = COALESCE(
                        MAX(security_master.last_seen_bhav_date, excluded.last_seen_bhav_date),
                        excluded.last_seen_bhav_date,
                        security_master.last_seen_bhav_date
                    ),
                    source_artifact_id   = excluded.source_artifact_id
                """,
                (
                    canonical,
                    record.fin_instrm_id,
                    record.current_symbol.strip().upper(),
                    record.company_name.strip(),
                    record.primary_series.strip().upper(),
                    record.isin_status.value,
                    record.listing_date,
                    record.delisting_date,
                    record.delisting_reason,
                    record.successor_isin,
                    1 if record.is_etf else 0,
                    record.first_seen_bhav_date,
                    record.last_seen_bhav_date,
                    record.source_artifact_id,
                ),
            )
            conn.commit()

    def register_isin_lineage(self, record: ISINLineageRecord) -> None:
        old_isin = validate_isin(record.old_isin)
        canon_isin = validate_isin(record.canonical_isin)
        eff_from = parse_source_date(record.effective_from, field_name="effective_from").isoformat()
        eff_to = (
            parse_source_date(record.effective_to, field_name="effective_to").isoformat()
            if record.effective_to is not None
            else None
        )
        if eff_to is not None and eff_to <= eff_from:
            raise SchemaValidationError(f"effective_to ({eff_to}) must be strictly > effective_from ({eff_from})")

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO isin_lineage (
                    lineage_id, old_isin, canonical_isin, lineage_type,
                    effective_from, effective_to, circular_ref, mapping_status,
                    notes, source_artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.lineage_id,
                    old_isin,
                    canon_isin,
                    record.lineage_type,
                    eff_from,
                    eff_to,
                    record.circular_ref,
                    record.mapping_status.value,
                    record.notes,
                    record.source_artifact_id,
                ),
            )
            conn.commit()

    def register_symbol_history(self, record: SymbolHistoryRecord) -> None:
        canon_isin = validate_isin(record.canonical_isin)
        eff_from = parse_source_date(record.effective_from, field_name="effective_from").isoformat()
        eff_to = (
            parse_source_date(record.effective_to, field_name="effective_to").isoformat()
            if record.effective_to is not None
            else None
        )
        if eff_to is not None and eff_to <= eff_from:
            raise SchemaValidationError(f"effective_to ({eff_to}) must be strictly > effective_from ({eff_from})")

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO symbol_history (
                    history_id, canonical_isin, symbol, series,
                    effective_from, effective_to, change_reason, circular_ref,
                    mapping_status, source_artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(canonical_isin, symbol, series, effective_from) DO UPDATE SET
                    effective_to       = COALESCE(excluded.effective_to, symbol_history.effective_to),
                    change_reason      = excluded.change_reason,
                    circular_ref       = COALESCE(excluded.circular_ref, symbol_history.circular_ref),
                    mapping_status     = excluded.mapping_status,
                    source_artifact_id = excluded.source_artifact_id
                """,
                (
                    record.history_id,
                    canon_isin,
                    record.symbol.strip().upper(),
                    record.series.strip().upper(),
                    eff_from,
                    eff_to,
                    record.change_reason,
                    record.circular_ref,
                    record.mapping_status.value,
                    record.source_artifact_id,
                ),
            )
            conn.commit()

    def get_security_master(self, canonical_isin: str) -> Optional[SecurityMasterRecord]:
        """Fetch a canonical security_master record by ISIN."""
        from swing_automate.data_foundation.models import ISINStatus

        canon = validate_isin(canonical_isin)
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM security_master WHERE canonical_isin = ?",
                (canon,),
            ).fetchone()
        if row is None:
            return None
        return SecurityMasterRecord(
            canonical_isin=str(row["canonical_isin"]),
            fin_instrm_id=row["fin_instrm_id"],
            current_symbol=str(row["current_symbol"]),
            company_name=str(row["company_name"]),
            primary_series=str(row["primary_series"]),
            isin_status=ISINStatus(str(row["isin_status"])),
            listing_date=row["listing_date"],
            delisting_date=row["delisting_date"],
            delisting_reason=row["delisting_reason"],
            successor_isin=row["successor_isin"],
            is_etf=bool(int(row["is_etf"])),
            first_seen_bhav_date=row["first_seen_bhav_date"],
            last_seen_bhav_date=row["last_seen_bhav_date"],
            source_artifact_id=str(row["source_artifact_id"]),
        )

    def register_isin_lineage_idempotent(self, record: ISINLineageRecord) -> None:
        """Idempotently register an explicit effective-dated ISIN alias/lineage row."""
        old_isin = validate_isin(record.old_isin)
        canon_isin = validate_isin(record.canonical_isin)
        eff_from = parse_source_date(record.effective_from, field_name="effective_from").isoformat()
        eff_to = (
            parse_source_date(record.effective_to, field_name="effective_to").isoformat()
            if record.effective_to is not None
            else None
        )
        if eff_to is not None and eff_to <= eff_from:
            raise SchemaValidationError(f"effective_to ({eff_to}) must be strictly > effective_from ({eff_from})")

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO isin_lineage (
                    lineage_id, old_isin, canonical_isin, lineage_type,
                    effective_from, effective_to, circular_ref, mapping_status,
                    notes, source_artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(old_isin, canonical_isin, effective_from) DO UPDATE SET
                    effective_to       = COALESCE(excluded.effective_to, isin_lineage.effective_to),
                    circular_ref       = COALESCE(excluded.circular_ref, isin_lineage.circular_ref),
                    mapping_status     = excluded.mapping_status,
                    notes              = COALESCE(excluded.notes, isin_lineage.notes),
                    source_artifact_id = excluded.source_artifact_id
                """,
                (
                    record.lineage_id,
                    old_isin,
                    canon_isin,
                    record.lineage_type,
                    eff_from,
                    eff_to,
                    record.circular_ref,
                    record.mapping_status.value,
                    record.notes,
                    record.source_artifact_id,
                ),
            )
            conn.commit()

    def register_entity_lineage(self, record: EntityLineageRecord) -> None:
        """Idempotently register corporate entity lineage (symbol change, merger, demerger)."""
        parent_isin = validate_isin(record.parent_isin)
        child_isin = validate_isin(record.child_isin)
        eff_iso = parse_source_date(record.effective_date, field_name="effective_date").isoformat()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO entity_lineage (
                    lineage_id, parent_isin, child_isin, lineage_type,
                    old_symbol, new_symbol, effective_date, ratio_parent_to_child,
                    cost_allocation_pct, circular_ref, source_artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(parent_isin, child_isin, lineage_type, effective_date, old_symbol, new_symbol)
                DO UPDATE SET
                    ratio_parent_to_child = COALESCE(excluded.ratio_parent_to_child, entity_lineage.ratio_parent_to_child),
                    cost_allocation_pct   = COALESCE(excluded.cost_allocation_pct, entity_lineage.cost_allocation_pct),
                    circular_ref          = COALESCE(excluded.circular_ref, entity_lineage.circular_ref),
                    source_artifact_id    = excluded.source_artifact_id
                """,
                (
                    record.lineage_id,
                    parent_isin,
                    child_isin,
                    record.lineage_type,
                    record.old_symbol.strip().upper() if record.old_symbol else None,
                    record.new_symbol.strip().upper() if record.new_symbol else None,
                    eff_iso,
                    record.ratio_parent_to_child,
                    record.cost_allocation_pct,
                    record.circular_ref,
                    record.source_artifact_id,
                ),
            )
            conn.commit()

    def upsert_special_session(self, record: ExchangeSpecialSessionRecord) -> None:
        """Persist exchange-level or security-level special session / verified halt provenance."""
        iso_date = parse_source_date(record.session_date, field_name="session_date").isoformat()
        canon_isin = validate_isin(record.canonical_isin) if record.canonical_isin else None
        with self.db.connect() as conn:
            existing = conn.execute(
                """
                SELECT session_id FROM exchange_special_sessions
                 WHERE session_id = ?
                    OR (canonical_isin IS ? AND session_date = ? AND event_type = ?)
                """,
                (record.session_id, canon_isin, iso_date, record.event_type),
            ).fetchone()

            if existing is not None:
                conn.execute(
                    """
                    UPDATE exchange_special_sessions
                       SET spos_category     = COALESCE(?, spos_category),
                           pcas_batches_json = COALESCE(?, pcas_batches_json),
                           cas_eligible      = ?,
                           cas_ref_price     = COALESCE(?, cas_ref_price),
                           cas_eq_price      = COALESCE(?, cas_eq_price),
                           halt_reason       = COALESCE(?, halt_reason),
                           circular_ref      = COALESCE(?, circular_ref),
                           artifact_id       = COALESCE(?, artifact_id)
                     WHERE session_id = ?
                    """,
                    (
                        record.spos_category,
                        record.pcas_batches_json,
                        1 if record.cas_eligible else 0,
                        record.cas_ref_price,
                        record.cas_eq_price,
                        record.halt_reason,
                        record.circular_ref,
                        record.artifact_id,
                        str(existing["session_id"]),
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO exchange_special_sessions (
                        session_id, canonical_isin, session_date, event_type,
                        spos_category, pcas_batches_json, cas_eligible,
                        cas_ref_price, cas_eq_price, halt_reason, circular_ref, artifact_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.session_id,
                        canon_isin,
                        iso_date,
                        record.event_type,
                        record.spos_category,
                        record.pcas_batches_json,
                        1 if record.cas_eligible else 0,
                        record.cas_ref_price,
                        record.cas_eq_price,
                        record.halt_reason,
                        record.circular_ref,
                        record.artifact_id,
                    ),
                )
            conn.commit()

    def get_special_sessions(
        self,
        *,
        session_date: Optional[date | str] = None,
        canonical_isin: Optional[str] = None,
    ) -> List[ExchangeSpecialSessionRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if session_date is not None:
            clauses.append("session_date = ?")
            params.append(parse_source_date(session_date).isoformat())
        if canonical_isin is not None:
            clauses.append("canonical_isin = ?")
            params.append(validate_isin(canonical_isin))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM exchange_special_sessions {where_sql} ORDER BY session_date ASC, event_type ASC",
                tuple(params),
            ).fetchall()
        return [
            ExchangeSpecialSessionRecord(
                session_id=str(r["session_id"]),
                canonical_isin=r["canonical_isin"],
                session_date=str(r["session_date"]),
                event_type=str(r["event_type"]),
                spos_category=r["spos_category"],
                pcas_batches_json=r["pcas_batches_json"],
                cas_eligible=bool(int(r["cas_eligible"])),
                cas_ref_price=float(r["cas_ref_price"]) if r["cas_ref_price"] is not None else None,
                cas_eq_price=float(r["cas_eq_price"]) if r["cas_eq_price"] is not None else None,
                halt_reason=r["halt_reason"],
                circular_ref=r["circular_ref"],
                artifact_id=r["artifact_id"],
            )
            for r in rows
        ]

    def record_identity_exception(self, exc: IdentityExceptionRecord) -> None:
        """Persist an auditable identity or calendar exception idempotently."""
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO identity_resolution_exceptions (
                    exception_id, exception_kind, source_name, logical_date,
                    symbol, series, reported_isin, company_name, details_json,
                    resolution_status, resolved_isin, artifact_id, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exception_id) DO UPDATE SET
                    details_json      = excluded.details_json,
                    resolution_status = excluded.resolution_status,
                    resolved_isin     = COALESCE(excluded.resolved_isin, identity_resolution_exceptions.resolved_isin),
                    artifact_id       = COALESCE(excluded.artifact_id, identity_resolution_exceptions.artifact_id)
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
                    validate_isin(exc.resolved_isin) if exc.resolved_isin else None,
                    exc.artifact_id,
                    exc.created_at_utc,
                ),
            )
            conn.commit()

    def list_identity_exceptions(
        self,
        *,
        resolution_status: Optional[str] = None,
        exception_kind: Optional[str] = None,
    ) -> List[IdentityExceptionRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if resolution_status is not None:
            clauses.append("resolution_status = ?")
            params.append(resolution_status)
        if exception_kind is not None:
            clauses.append("exception_kind = ?")
            params.append(exception_kind)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM identity_resolution_exceptions
                {where_sql}
                ORDER BY logical_date ASC, exception_kind ASC, symbol ASC, exception_id ASC
                """,
                tuple(params),
            ).fetchall()
        return [
            IdentityExceptionRecord(
                exception_id=str(r["exception_id"]),
                exception_kind=str(r["exception_kind"]),
                source_name=str(r["source_name"]),
                logical_date=r["logical_date"],
                symbol=r["symbol"],
                series=r["series"],
                reported_isin=r["reported_isin"],
                company_name=r["company_name"],
                details_json=str(r["details_json"]),
                resolution_status=str(r["resolution_status"]),
                resolved_isin=r["resolved_isin"],
                artifact_id=r["artifact_id"],
                created_at_utc=str(r["created_at_utc"]),
            )
            for r in rows
        ]

    def upsert_calendar_session(self, record: TradingCalendarRecord) -> None:
        """
        Persist explicit session status.

        Forbids marking a date as CONFIRMED_HOLIDAY without non-empty `evidence_source`.
        """
        iso_date = parse_source_date(record.session_date, field_name="session_date").isoformat()
        if record.session_status == SessionStatus.CONFIRMED_HOLIDAY:
            if record.is_trading_day or not record.evidence_source.strip():
                raise SourceDateValidationError(
                    f"CONFIRMED_HOLIDAY on {iso_date} requires is_trading_day=False and explicit evidence_source"
                )
        if record.session_status == SessionStatus.UNCONFIRMED_UNKNOWN and record.is_confirmed:
            raise SourceDateValidationError(
                f"UNCONFIRMED_UNKNOWN session on {iso_date} cannot set is_confirmed=True"
            )

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO trading_calendar (
                    session_date, session_status, is_trading_day, is_confirmed,
                    session_kind, windows_json, holiday_name, evidence_source,
                    circular_ref, source_artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_date) DO UPDATE SET
                    session_status     = excluded.session_status,
                    is_trading_day     = excluded.is_trading_day,
                    is_confirmed       = excluded.is_confirmed,
                    session_kind       = excluded.session_kind,
                    windows_json       = excluded.windows_json,
                    holiday_name       = excluded.holiday_name,
                    evidence_source    = excluded.evidence_source,
                    circular_ref       = excluded.circular_ref,
                    source_artifact_id = COALESCE(excluded.source_artifact_id, trading_calendar.source_artifact_id)
                """,
                (
                    iso_date,
                    record.session_status.value,
                    1 if record.is_trading_day else 0,
                    1 if record.is_confirmed else 0,
                    record.session_kind,
                    record.windows_json,
                    record.holiday_name,
                    record.evidence_source.strip(),
                    record.circular_ref,
                    record.source_artifact_id,
                ),
            )
            conn.commit()

    def get_calendar_session(self, target_date: date | str) -> Optional[TradingCalendarRecord]:
        """Return persisted calendar row or None (missing rows are never treated as holidays)."""
        iso_date = parse_source_date(target_date, field_name="target_date").isoformat()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM trading_calendar WHERE session_date = ?",
                (iso_date,),
            ).fetchone()
        if row is None:
            return None
        return TradingCalendarRecord(
            session_date=str(row["session_date"]),
            session_status=SessionStatus(str(row["session_status"])),
            is_trading_day=bool(int(row["is_trading_day"])),
            is_confirmed=bool(int(row["is_confirmed"])),
            session_kind=str(row["session_kind"]),
            windows_json=str(row["windows_json"]),
            holiday_name=row["holiday_name"],
            evidence_source=str(row["evidence_source"]),
            circular_ref=row["circular_ref"],
            source_artifact_id=row["source_artifact_id"],
        )

    def insert_raw_ohlcv_bars(self, records: Iterable[RawDailyOHLCVRecord]) -> int:
        """
        Insert raw unadjusted exchange OHLCV bars strictly honoring immutability.

        Any attempt to overwrite an existing `(canonical_isin, series, trade_date)` fails
        closed via primary key conflict / immutability error.
        """
        batch = list(records)
        validate_no_duplicate_keys(
            batch,
            lambda r: (validate_isin(r.canonical_isin), r.series.strip().upper(), parse_source_date(r.trade_date).isoformat()),
            context="raw_daily_ohlcv",
        )
        for rec in batch:
            validate_raw_ohlcv_record(rec)

        try:
            with self.db.connect() as conn:
                conn.executemany(
                    """
                    INSERT INTO raw_daily_ohlcv (
                        canonical_isin, series, trade_date, symbol_at_date, fin_instrm_id,
                        open, high, low, close, prev_close, last_price, avg_price,
                        volume, turnover_inr, total_trades, deliv_qty, deliv_per,
                        bar_classification, is_raw_immutable, artifact_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    [
                        (
                            validate_isin(r.canonical_isin),
                            r.series.strip().upper(),
                            parse_source_date(r.trade_date).isoformat(),
                            r.symbol_at_date.strip().upper(),
                            r.fin_instrm_id,
                            float(r.open),
                            float(r.high),
                            float(r.low),
                            float(r.close),
                            float(r.prev_close) if r.prev_close is not None else None,
                            float(r.last_price) if r.last_price is not None else None,
                            float(r.avg_price) if r.avg_price is not None else None,
                            int(r.volume),
                            float(r.turnover_inr),
                            int(r.total_trades) if r.total_trades is not None else None,
                            int(r.deliv_qty) if r.deliv_qty is not None else None,
                            float(r.deliv_per) if r.deliv_per is not None else None,
                            r.bar_classification.value,
                            r.artifact_id,
                        )
                        for r in batch
                    ],
                )
                conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ImmutabilityViolationError(
                f"Refused duplicate/overwrite write into immutable raw_daily_ohlcv: {exc}"
            ) from exc
        return len(batch)

    def insert_raw_delivery_bars(self, records: Iterable[RawDailyDeliveryRecord]) -> int:
        """
        Insert raw unadjusted delivery rows from `sec_bhavdata_full` honoring immutability.

        Any duplicate `(canonical_isin, series, trade_date)` fails closed via ImmutabilityViolationError.
        """
        batch = list(records)
        if not batch:
            return 0
        validate_no_duplicate_keys(
            batch,
            lambda r: (
                validate_isin(r.canonical_isin),
                r.series.strip().upper(),
                parse_source_date(r.trade_date).isoformat(),
            ),
            context="raw_daily_delivery",
        )
        for rec in batch:
            validate_raw_delivery_record(rec)

        try:
            with self.db.connect() as conn:
                conn.executemany(
                    """
                    INSERT INTO raw_daily_delivery (
                        canonical_isin, series, trade_date, symbol_at_date,
                        avg_price, ttl_trd_qnty, turnover_lacs, no_of_trades,
                        deliv_qty, deliv_per, delivery_status, is_raw_immutable, artifact_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    [
                        (
                            validate_isin(r.canonical_isin),
                            r.series.strip().upper(),
                            parse_source_date(r.trade_date).isoformat(),
                            r.symbol_at_date.strip().upper(),
                            float(r.avg_price) if r.avg_price is not None else None,
                            int(r.ttl_trd_qnty),
                            float(r.turnover_lacs),
                            int(r.no_of_trades) if r.no_of_trades is not None else None,
                            int(r.deliv_qty) if r.deliv_qty is not None else None,
                            float(r.deliv_per) if r.deliv_per is not None else None,
                            r.delivery_status.value,
                            r.artifact_id,
                        )
                        for r in batch
                    ],
                )
                conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ImmutabilityViolationError(
                f"Refused duplicate/overwrite write into immutable raw_daily_delivery: {exc}"
            ) from exc
        return len(batch)

    def has_ohlcv_for_artifact(self, artifact_id: str) -> bool:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM raw_daily_ohlcv WHERE artifact_id = ? LIMIT 1",
                (artifact_id,),
            ).fetchone()
        return row is not None

    def has_delivery_for_artifact(self, artifact_id: str) -> bool:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM raw_daily_delivery WHERE artifact_id = ? LIMIT 1",
                (artifact_id,),
            ).fetchone()
        return row is not None

    def has_ohlcv_for_date(self, trade_date: date | str) -> bool:
        iso_date = parse_source_date(trade_date, field_name="trade_date").isoformat()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM raw_daily_ohlcv WHERE trade_date = ? LIMIT 1",
                (iso_date,),
            ).fetchone()
        return row is not None

    def has_delivery_for_date(self, trade_date: date | str) -> bool:
        iso_date = parse_source_date(trade_date, field_name="trade_date").isoformat()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM raw_daily_delivery WHERE trade_date = ? LIMIT 1",
                (iso_date,),
            ).fetchone()
        return row is not None

    def upsert_daily_coverage(self, record: DailyIngestionCoverageRecord) -> None:
        iso_date = parse_source_date(record.trade_date, field_name="trade_date").isoformat()
        updated = record.updated_at_utc or datetime.now(timezone.utc).isoformat()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO daily_ingestion_coverage (
                    trade_date, dataset_family, expected_day_status, source_status,
                    http_status, artifact_id, total_rows, accepted_rows, rejected_rows,
                    unresolved_identity_rows, discovered_new_isins, error_message, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date, dataset_family) DO UPDATE SET
                    expected_day_status      = excluded.expected_day_status,
                    source_status            = excluded.source_status,
                    http_status              = COALESCE(excluded.http_status, daily_ingestion_coverage.http_status),
                    artifact_id              = COALESCE(excluded.artifact_id, daily_ingestion_coverage.artifact_id),
                    total_rows               = excluded.total_rows,
                    accepted_rows            = excluded.accepted_rows,
                    rejected_rows            = excluded.rejected_rows,
                    unresolved_identity_rows = excluded.unresolved_identity_rows,
                    discovered_new_isins     = excluded.discovered_new_isins,
                    error_message            = excluded.error_message,
                    updated_at_utc           = excluded.updated_at_utc
                """,
                (
                    iso_date,
                    record.dataset_family.strip().upper(),
                    record.expected_day_status.strip(),
                    record.source_status.strip().upper(),
                    record.http_status,
                    record.artifact_id,
                    int(record.total_rows),
                    int(record.accepted_rows),
                    int(record.rejected_rows),
                    int(record.unresolved_identity_rows),
                    int(record.discovered_new_isins),
                    record.error_message,
                    updated,
                ),
            )
            conn.commit()

    def list_daily_coverage(
        self,
        *,
        dataset_family: Optional[str] = None,
        source_status: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[DailyIngestionCoverageRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if dataset_family is not None:
            clauses.append("dataset_family = ?")
            params.append(dataset_family.strip().upper())
        if source_status is not None:
            clauses.append("source_status = ?")
            params.append(source_status.strip().upper())
        if start_date is not None:
            clauses.append("trade_date >= ?")
            params.append(parse_source_date(start_date, field_name="start_date").isoformat())
        if end_date is not None:
            clauses.append("trade_date <= ?")
            params.append(parse_source_date(end_date, field_name="end_date").isoformat())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM daily_ingestion_coverage {where_sql} ORDER BY trade_date ASC, dataset_family ASC",
                params,
            ).fetchall()
        return [
            DailyIngestionCoverageRecord(
                trade_date=str(r["trade_date"]),
                dataset_family=str(r["dataset_family"]),
                expected_day_status=str(r["expected_day_status"]),
                source_status=str(r["source_status"]),
                updated_at_utc=str(r["updated_at_utc"]),
                http_status=int(r["http_status"]) if r["http_status"] is not None else None,
                artifact_id=r["artifact_id"],
                total_rows=int(r["total_rows"]),
                accepted_rows=int(r["accepted_rows"]),
                rejected_rows=int(r["rejected_rows"]),
                unresolved_identity_rows=int(r["unresolved_identity_rows"]),
                discovered_new_isins=int(r["discovered_new_isins"]),
                error_message=r["error_message"],
            )
            for r in rows
        ]

    def insert_benchmark_bars(self, records: Iterable[BenchmarkDailyOHLCVRecord]) -> int:
        batch = list(records)
        validate_no_duplicate_keys(
            batch,
            lambda r: (r.index_id.strip().upper(), parse_source_date(r.trade_date).isoformat()),
            context="benchmark_daily_ohlcv",
        )
        with self.db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO benchmark_daily_ohlcv (
                    index_id, trade_date, open, high, low, close,
                    volume, turnover_inr, pe, pb, div_yield, tri_close, ntr_close, artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r.index_id.strip().upper(),
                        parse_source_date(r.trade_date).isoformat(),
                        float(r.open),
                        float(r.high),
                        float(r.low),
                        float(r.close),
                        r.volume,
                        r.turnover_inr,
                        r.pe,
                        r.pb,
                        r.div_yield,
                        r.tri_close,
                        r.ntr_close,
                        r.artifact_id,
                    )
                    for r in batch
                ],
            )
            conn.commit()
        return len(batch)

    def insert_corporate_action(self, record: CorporateActionRecord) -> None:
        """Insert a validated corporate action row supporting multiple actions per (isin, ex_date)."""
        validate_corporate_action_record(record)
        ex_iso = parse_source_date(record.ex_date, field_name="ex_date").isoformat()
        canon_isin = validate_isin(record.canonical_isin) if record.canonical_isin else None
        raw_isin = record.raw_isin_reported.strip().upper()
        if not raw_isin:
            raise SchemaValidationError("raw_isin_reported must be non-empty")
        res_isin = validate_isin(record.resulting_isin) if record.resulting_isin else None

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO corporate_actions_events (
                    action_id, canonical_isin, raw_isin_reported, ex_date, action_type,
                    seq, revision_seq, is_active, superseded_by_action_id, symbol_at_ex,
                    series_at_ex, cum_date, record_date, bc_start_date, bc_end_date,
                    payout_date, ratio_num, ratio_den, multiplier_k, cash_dividend_inr,
                    is_extraordinary_adj, parent_cost_alloc_pct, resulting_isin,
                    purpose_raw, review_status, identity_resolution_status,
                    circular_ref, artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.action_id,
                    canon_isin,
                    raw_isin,
                    ex_iso,
                    record.action_type.value,
                    record.seq,
                    record.revision_seq,
                    1 if record.is_active else 0,
                    record.superseded_by_action_id,
                    record.symbol_at_ex.strip().upper(),
                    record.series_at_ex.strip().upper(),
                    record.cum_date,
                    record.record_date,
                    record.bc_start_date,
                    record.bc_end_date,
                    record.payout_date,
                    record.ratio_num,
                    record.ratio_den,
                    record.multiplier_k,
                    record.cash_dividend_inr,
                    1 if record.is_extraordinary_adj else 0,
                    record.parent_cost_alloc_pct,
                    res_isin,
                    record.purpose_raw,
                    record.review_status.value,
                    record.identity_resolution_status.value,
                    record.circular_ref,
                    record.artifact_id,
                ),
            )
            conn.commit()

    def revise_corporate_action(self, old_action_id: str, revised_record: CorporateActionRecord) -> None:
        """
        Atomically supersede an existing active corporate action with a new higher revision.

        Handles transitioning even previously unresolved/ambiguous rows (`canonical_isin IS NULL`)
        into a resolved `revision_seq + 1` active event without losing audit history.
        """
        validate_corporate_action_record(revised_record)
        if not revised_record.is_active:
            raise SchemaValidationError("Revised replacement corporate action must set is_active=True")
        if revised_record.action_id == old_action_id:
            raise SchemaValidationError("Revised corporate action must use a distinct action_id")

        ex_iso = parse_source_date(revised_record.ex_date, field_name="ex_date").isoformat()
        canon_isin = validate_isin(revised_record.canonical_isin) if revised_record.canonical_isin else None
        raw_isin = revised_record.raw_isin_reported.strip().upper()
        if not raw_isin:
            raise SchemaValidationError("raw_isin_reported must be non-empty")
        res_isin = validate_isin(revised_record.resulting_isin) if revised_record.resulting_isin else None

        with self.db.connect() as conn:
            with conn:
                old_row = conn.execute(
                    "SELECT action_id, revision_seq, is_active FROM corporate_actions_events WHERE action_id = ?",
                    (old_action_id,),
                ).fetchone()
                if old_row is None:
                    raise SchemaValidationError(f"Cannot revise unknown corporate action {old_action_id!r}")
                if int(old_row["is_active"]) != 1:
                    raise ImmutabilityViolationError(
                        f"Corporate action {old_action_id!r} is already inactive/superseded"
                    )
                expected_rev = int(old_row["revision_seq"]) + 1
                if revised_record.revision_seq != expected_rev:
                    raise SchemaValidationError(
                        f"Expected revision_seq={expected_rev} for revision of {old_action_id!r}, "
                        f"got {revised_record.revision_seq}"
                    )

                # Step 1: Deactivate prior active revision (unblocks partial unique active index)
                conn.execute(
                    """
                    UPDATE corporate_actions_events
                       SET is_active = 0,
                           review_status = ?
                     WHERE action_id = ?
                    """,
                    (CAReviewStatus.SUPERSEDED.value, old_action_id),
                )

                # Step 2: Insert active replacement revision
                conn.execute(
                    """
                    INSERT INTO corporate_actions_events (
                        action_id, canonical_isin, raw_isin_reported, ex_date, action_type,
                        seq, revision_seq, is_active, superseded_by_action_id, symbol_at_ex,
                        series_at_ex, cum_date, record_date, bc_start_date, bc_end_date,
                        payout_date, ratio_num, ratio_den, multiplier_k, cash_dividend_inr,
                        is_extraordinary_adj, parent_cost_alloc_pct, resulting_isin,
                        purpose_raw, review_status, identity_resolution_status,
                        circular_ref, artifact_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        revised_record.action_id,
                        canon_isin,
                        raw_isin,
                        ex_iso,
                        revised_record.action_type.value,
                        revised_record.seq,
                        revised_record.revision_seq,
                        1,
                        revised_record.superseded_by_action_id,
                        revised_record.symbol_at_ex.strip().upper(),
                        revised_record.series_at_ex.strip().upper(),
                        revised_record.cum_date,
                        revised_record.record_date,
                        revised_record.bc_start_date,
                        revised_record.bc_end_date,
                        revised_record.payout_date,
                        revised_record.ratio_num,
                        revised_record.ratio_den,
                        revised_record.multiplier_k,
                        revised_record.cash_dividend_inr,
                        1 if revised_record.is_extraordinary_adj else 0,
                        revised_record.parent_cost_alloc_pct,
                        res_isin,
                        revised_record.purpose_raw,
                        revised_record.review_status.value,
                        revised_record.identity_resolution_status.value,
                        revised_record.circular_ref,
                        revised_record.artifact_id,
                    ),
                )

                # Step 3: Link superseded_by_action_id now that new row satisfies FK
                conn.execute(
                    """
                    UPDATE corporate_actions_events
                       SET superseded_by_action_id = ?
                     WHERE action_id = ?
                    """,
                    (revised_record.action_id, old_action_id),
                )

    def list_corporate_actions(
        self,
        *,
        canonical_isin: Optional[str] = None,
        ex_date: Optional[date | str] = None,
        review_status: Optional[CAReviewStatus] = None,
        active_only: bool = False,
    ) -> List[CorporateActionRecord]:
        """List corporate actions deterministically ordered by ex_date, seq, revision_seq."""
        clauses: List[str] = []
        params: List[object] = []
        if canonical_isin is not None:
            clauses.append("canonical_isin = ?")
            params.append(validate_isin(canonical_isin))
        if ex_date is not None:
            clauses.append("ex_date = ?")
            params.append(parse_source_date(ex_date).isoformat())
        if review_status is not None:
            clauses.append("review_status = ?")
            params.append(review_status.value)
        if active_only:
            clauses.append("is_active = 1")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM corporate_actions_events
            {where_sql}
            ORDER BY ex_date ASC, seq ASC, revision_seq ASC, action_id ASC
        """
        with self.db.connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()

        return [
            CorporateActionRecord(
                action_id=str(r["action_id"]),
                canonical_isin=r["canonical_isin"],
                raw_isin_reported=str(r["raw_isin_reported"]),
                ex_date=str(r["ex_date"]),
                action_type=CorporateActionType(str(r["action_type"])),
                seq=int(r["seq"]),
                revision_seq=int(r["revision_seq"]),
                is_active=bool(int(r["is_active"])),
                superseded_by_action_id=r["superseded_by_action_id"],
                symbol_at_ex=str(r["symbol_at_ex"]),
                series_at_ex=str(r["series_at_ex"]),
                cum_date=r["cum_date"],
                record_date=r["record_date"],
                bc_start_date=r["bc_start_date"],
                bc_end_date=r["bc_end_date"],
                payout_date=r["payout_date"],
                ratio_num=float(r["ratio_num"]),
                ratio_den=float(r["ratio_den"]),
                multiplier_k=float(r["multiplier_k"]),
                cash_dividend_inr=float(r["cash_dividend_inr"]),
                is_extraordinary_adj=bool(int(r["is_extraordinary_adj"])),
                parent_cost_alloc_pct=float(r["parent_cost_alloc_pct"]) if r["parent_cost_alloc_pct"] is not None else None,
                resulting_isin=r["resulting_isin"],
                purpose_raw=str(r["purpose_raw"]),
                review_status=CAReviewStatus(str(r["review_status"])),
                identity_resolution_status=MappingResolutionStatus(str(r["identity_resolution_status"])),
                circular_ref=r["circular_ref"],
                artifact_id=str(r["artifact_id"]),
            )
            for r in rows
        ]

    def insert_ca_source_ledger(self, record: CorporateActionSourceLedgerRecord) -> None:
        """Persist raw source identity/fields & reconciliation audit metadata for a CA action_id."""
        canon = validate_isin(record.canonical_isin) if record.canonical_isin else None
        raw_isin = record.raw_isin_reported.strip().upper()
        if not raw_isin:
            raise SchemaValidationError("raw_isin_reported must be non-empty")
        knowable_iso = parse_source_date(record.knowable_date, field_name="knowable_date").isoformat()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO corporate_action_source_ledger (
                    ledger_id, action_id, raw_record_sha256, raw_isin_reported,
                    raw_symbol_reported, raw_series_reported, raw_comp_name, raw_subject,
                    raw_ex_date, raw_rec_date, raw_bc_start_date, raw_bc_end_date,
                    raw_nd_start_date, raw_nd_end_date, raw_broadcast_date, raw_face_val,
                    canonical_isin, resolved_symbol_at_ex, reconciliation_method,
                    knowable_date, manual_review_reason, artifact_id, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.ledger_id,
                    record.action_id,
                    record.raw_record_sha256,
                    raw_isin,
                    record.raw_symbol_reported.strip().upper(),
                    record.raw_series_reported.strip().upper(),
                    record.raw_comp_name.strip(),
                    record.raw_subject,
                    record.raw_ex_date,
                    record.raw_rec_date,
                    record.raw_bc_start_date,
                    record.raw_bc_end_date,
                    record.raw_nd_start_date,
                    record.raw_nd_end_date,
                    record.raw_broadcast_date,
                    record.raw_face_val,
                    canon,
                    record.resolved_symbol_at_ex.strip().upper() if record.resolved_symbol_at_ex else None,
                    record.reconciliation_method.value,
                    knowable_iso,
                    record.manual_review_reason,
                    record.artifact_id,
                    record.created_at_utc,
                ),
            )
            conn.commit()

    def list_ca_source_ledger(
        self,
        *,
        action_id: Optional[str] = None,
        canonical_isin: Optional[str] = None,
        reconciliation_method: Optional[CAReconciliationMethod] = None,
    ) -> List[CorporateActionSourceLedgerRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if action_id is not None:
            clauses.append("action_id = ?")
            params.append(action_id)
        if canonical_isin is not None:
            clauses.append("canonical_isin = ?")
            params.append(validate_isin(canonical_isin))
        if reconciliation_method is not None:
            clauses.append("reconciliation_method = ?")
            params.append(reconciliation_method.value)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM corporate_action_source_ledger {where_sql} ORDER BY raw_ex_date ASC, ledger_id ASC",
                tuple(params),
            ).fetchall()
        return [
            CorporateActionSourceLedgerRecord(
                ledger_id=str(r["ledger_id"]),
                action_id=str(r["action_id"]),
                raw_record_sha256=str(r["raw_record_sha256"]),
                raw_isin_reported=str(r["raw_isin_reported"]),
                raw_symbol_reported=str(r["raw_symbol_reported"]),
                raw_series_reported=str(r["raw_series_reported"]),
                raw_comp_name=str(r["raw_comp_name"]),
                raw_subject=str(r["raw_subject"]),
                raw_ex_date=str(r["raw_ex_date"]),
                reconciliation_method=CAReconciliationMethod(str(r["reconciliation_method"])),
                knowable_date=str(r["knowable_date"]),
                artifact_id=str(r["artifact_id"]),
                created_at_utc=str(r["created_at_utc"]),
                raw_rec_date=r["raw_rec_date"],
                raw_bc_start_date=r["raw_bc_start_date"],
                raw_bc_end_date=r["raw_bc_end_date"],
                raw_nd_start_date=r["raw_nd_start_date"],
                raw_nd_end_date=r["raw_nd_end_date"],
                raw_broadcast_date=r["raw_broadcast_date"],
                raw_face_val=r["raw_face_val"],
                canonical_isin=r["canonical_isin"],
                resolved_symbol_at_ex=r["resolved_symbol_at_ex"],
                manual_review_reason=r["manual_review_reason"],
            )
            for r in rows
        ]

    def upsert_dividend_entitlement(self, record: DividendEntitlementRecord) -> None:
        """Persist or update idempotent 3-stage cash dividend entitlement record."""
        validate_dividend_entitlement_record(record)
        canon = validate_isin(record.canonical_isin)
        ex_iso = parse_source_date(record.ex_date, field_name="ex_date").isoformat()
        cum_iso = parse_source_date(record.cum_date, field_name="cum_date").isoformat() if record.cum_date else None
        rec_iso = parse_source_date(record.record_date, field_name="record_date").isoformat() if record.record_date else None
        pay_iso = parse_source_date(record.payout_date, field_name="payout_date").isoformat() if record.payout_date else None
        settled_dt = (
            parse_source_date(record.payout_settled_date, field_name="payout_settled_date").isoformat()
            if record.payout_settled_date
            else None
        )
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO dividend_entitlement_ledger (
                    entitlement_id, account_id, action_id, canonical_isin, symbol_at_ex,
                    cum_date, ex_date, record_date, payout_date, cum_date_settled_shares,
                    ex_date_eligible, record_date_entitled_shares, dividend_per_share_inr,
                    gross_cash_entitlement_inr, settlement_status, settled_cash_inr,
                    payout_settled_date, audit_notes, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, action_id) DO UPDATE SET
                    cum_date                    = excluded.cum_date,
                    record_date                 = excluded.record_date,
                    payout_date                 = excluded.payout_date,
                    cum_date_settled_shares     = excluded.cum_date_settled_shares,
                    ex_date_eligible            = excluded.ex_date_eligible,
                    record_date_entitled_shares = excluded.record_date_entitled_shares,
                    gross_cash_entitlement_inr  = excluded.gross_cash_entitlement_inr,
                    settlement_status           = excluded.settlement_status,
                    settled_cash_inr            = excluded.settled_cash_inr,
                    payout_settled_date         = excluded.payout_settled_date,
                    audit_notes                 = excluded.audit_notes
                """,
                (
                    record.entitlement_id,
                    record.account_id.strip(),
                    record.action_id,
                    canon,
                    record.symbol_at_ex.strip().upper(),
                    cum_iso,
                    ex_iso,
                    rec_iso,
                    pay_iso,
                    float(record.cum_date_settled_shares),
                    1 if record.ex_date_eligible else 0,
                    float(record.record_date_entitled_shares),
                    float(record.dividend_per_share_inr),
                    float(record.gross_cash_entitlement_inr),
                    record.settlement_status.value,
                    float(record.settled_cash_inr),
                    settled_dt,
                    record.audit_notes,
                    record.created_at_utc,
                ),
            )
            conn.commit()

    def list_dividend_entitlements(
        self,
        *,
        account_id: Optional[str] = None,
        canonical_isin: Optional[str] = None,
    ) -> List[DividendEntitlementRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id.strip())
        if canonical_isin is not None:
            clauses.append("canonical_isin = ?")
            params.append(validate_isin(canonical_isin))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM dividend_entitlement_ledger {where_sql} ORDER BY ex_date ASC, entitlement_id ASC",
                tuple(params),
            ).fetchall()
        return [
            DividendEntitlementRecord(
                entitlement_id=str(r["entitlement_id"]),
                account_id=str(r["account_id"]),
                action_id=str(r["action_id"]),
                canonical_isin=str(r["canonical_isin"]),
                symbol_at_ex=str(r["symbol_at_ex"]),
                ex_date=str(r["ex_date"]),
                cum_date_settled_shares=float(r["cum_date_settled_shares"]),
                ex_date_eligible=bool(int(r["ex_date_eligible"])),
                record_date_entitled_shares=float(r["record_date_entitled_shares"]),
                dividend_per_share_inr=float(r["dividend_per_share_inr"]),
                gross_cash_entitlement_inr=float(r["gross_cash_entitlement_inr"]),
                settlement_status=DividendSettlementStatus(str(r["settlement_status"])),
                created_at_utc=str(r["created_at_utc"]),
                cum_date=r["cum_date"],
                record_date=r["record_date"],
                payout_date=r["payout_date"],
                settled_cash_inr=float(r["settled_cash_inr"]),
                payout_settled_date=r["payout_settled_date"],
                audit_notes=r["audit_notes"],
            )
            for r in rows
        ]

    def insert_circuit_band(self, record: CircuitBandRecord) -> str:
        """Persist a validated circuit band row separating EXPLICIT_NO_BAND from MISSING_CIRCUIT_DATA."""
        validate_circuit_band_record(record)
        band_id = f"cb_{uuid.uuid4().hex}"
        trade_iso = parse_source_date(record.trade_date, field_name="trade_date").isoformat()
        canon_isin = validate_isin(record.canonical_isin) if record.canonical_isin else None

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO daily_circuit_bands (
                    band_id, canonical_isin, trade_date, series, symbol_at_date,
                    band_kind, band_pct, is_no_band, upper_limit, lower_limit,
                    remarks, source_status, identity_resolution_status, artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    band_id,
                    canon_isin,
                    trade_iso,
                    record.series.strip().upper(),
                    record.symbol_at_date.strip().upper(),
                    record.band_kind.value,
                    float(record.band_pct) if record.band_pct is not None else None,
                    1 if record.is_no_band else 0,
                    float(record.upper_limit) if record.upper_limit is not None else None,
                    float(record.lower_limit) if record.lower_limit is not None else None,
                    record.remarks,
                    record.source_status,
                    record.identity_resolution_status.value,
                    record.artifact_id,
                ),
            )
            conn.commit()
        return band_id

    def evaluate_circuit_eligibility(
        self,
        canonical_isin: str,
        trade_date: date | str,
        series: str = "EQ",
    ) -> Tuple[CircuitEligibilityResult, str]:
        """
        Look up stored daily circuit record and evaluate fail-closed eligibility.

        When no record exists on `trade_date`, NEVER assumes `No Band` or passes silently.
        """
        canon = validate_isin(canonical_isin)
        iso_dt = parse_source_date(trade_date, field_name="trade_date").isoformat()
        clean_series = series.strip().upper()

        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM daily_circuit_bands
                 WHERE canonical_isin = ? AND trade_date = ? AND series = ?
                """,
                (canon, iso_dt, clean_series),
            ).fetchone()

        if row is None:
            return CircuitEligibilityResult.FAIL_MISSING_DATA, "CIRCUIT_RECORD_MISSING_FAIL_CLOSED"

        rec = CircuitBandRecord(
            canonical_isin=row["canonical_isin"],
            trade_date=str(row["trade_date"]),
            series=str(row["series"]),
            symbol_at_date=str(row["symbol_at_date"]),
            band_kind=CircuitBandKind(str(row["band_kind"])),
            artifact_id=str(row["artifact_id"]),
            band_pct=float(row["band_pct"]) if row["band_pct"] is not None else None,
            is_no_band=bool(int(row["is_no_band"])),
            upper_limit=float(row["upper_limit"]) if row["upper_limit"] is not None else None,
            lower_limit=float(row["lower_limit"]) if row["lower_limit"] is not None else None,
            remarks=row["remarks"],
            source_status=str(row["source_status"]),
            identity_resolution_status=MappingResolutionStatus(str(row["identity_resolution_status"])),
        )
        return rec.evaluate_eligibility()

    def insert_circuit_bands_batch(self, records: Iterable[CircuitBandRecord]) -> int:
        """Persist a validated batch of daily circuit bands cleanly."""
        batch = list(records)
        if not batch:
            return 0
        validate_no_duplicate_keys(
            batch,
            lambda r: (
                r.symbol_at_date.strip().upper(),
                r.series.strip().upper(),
                parse_source_date(r.trade_date, field_name="trade_date").isoformat(),
            ),
            context="daily_circuit_bands(symbol,series,trade_date)",
        )
        rows_to_insert: List[tuple] = []
        for rec in batch:
            validate_circuit_band_record(rec)
            trade_iso = parse_source_date(rec.trade_date, field_name="trade_date").isoformat()
            canon_isin = validate_isin(rec.canonical_isin) if rec.canonical_isin else None
            band_id = f"cb_{uuid.uuid4().hex}"
            rows_to_insert.append(
                (
                    band_id,
                    canon_isin,
                    trade_iso,
                    rec.series.strip().upper(),
                    rec.symbol_at_date.strip().upper(),
                    rec.band_kind.value,
                    float(rec.band_pct) if rec.band_pct is not None else None,
                    1 if rec.is_no_band else 0,
                    float(rec.upper_limit) if rec.upper_limit is not None else None,
                    float(rec.lower_limit) if rec.lower_limit is not None else None,
                    rec.remarks,
                    rec.source_status,
                    rec.identity_resolution_status.value,
                    rec.artifact_id,
                )
            )
        with self.db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO daily_circuit_bands (
                    band_id, canonical_isin, trade_date, series, symbol_at_date,
                    band_kind, band_pct, is_no_band, upper_limit, lower_limit,
                    remarks, source_status, identity_resolution_status, artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            conn.commit()
        return len(rows_to_insert)

    def get_circuit_band_record(
        self,
        canonical_isin: str,
        trade_date: date | str,
        series: str = "EQ",
    ) -> Optional[CircuitBandRecord]:
        canon = validate_isin(canonical_isin)
        iso_dt = parse_source_date(trade_date, field_name="trade_date").isoformat()
        clean_series = series.strip().upper()
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM daily_circuit_bands
                 WHERE canonical_isin = ? AND trade_date = ? AND series = ?
                """,
                (canon, iso_dt, clean_series),
            ).fetchone()
        if row is None:
            return None
        return CircuitBandRecord(
            canonical_isin=row["canonical_isin"],
            trade_date=str(row["trade_date"]),
            series=str(row["series"]),
            symbol_at_date=str(row["symbol_at_date"]),
            band_kind=CircuitBandKind(str(row["band_kind"])),
            artifact_id=str(row["artifact_id"]),
            band_pct=float(row["band_pct"]) if row["band_pct"] is not None else None,
            is_no_band=bool(int(row["is_no_band"])),
            upper_limit=float(row["upper_limit"]) if row["upper_limit"] is not None else None,
            lower_limit=float(row["lower_limit"]) if row["lower_limit"] is not None else None,
            remarks=row["remarks"],
            source_status=str(row["source_status"]),
            identity_resolution_status=MappingResolutionStatus(str(row["identity_resolution_status"])),
        )

    def has_circuit_bands_for_date(self, trade_date: date | str) -> bool:
        iso_dt = parse_source_date(trade_date, field_name="trade_date").isoformat()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM daily_circuit_bands WHERE trade_date = ? LIMIT 1",
                (iso_dt,),
            ).fetchone()
        return row is not None

    def has_eq_band_changes_for_date(self, trade_date: date | str) -> bool:
        iso_dt = parse_source_date(trade_date, field_name="trade_date").isoformat()
        with self.db.connect() as conn:
            cov = conn.execute(
                "SELECT 1 FROM circuit_daily_coverage WHERE trade_date = ? AND dataset_family = 'EQ_BAND_CHANGES' AND source_status IN ('INGESTED', 'EMPTY_0_ROWS') LIMIT 1",
                (iso_dt,),
            ).fetchone()
        return cov is not None

    def insert_eq_band_changes_batch(self, records: Iterable[EqBandChangeRecord]) -> int:
        batch = list(records)
        if not batch:
            return 0
        with self.db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO eq_band_change_events (
                    change_id, trade_date, symbol, series, security_name,
                    canonical_isin, identity_resolution_status, band_from, band_to,
                    remarks, reconciliation_status, artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, series, trade_date, band_from, band_to) DO UPDATE SET
                    reconciliation_status = excluded.reconciliation_status,
                    canonical_isin = COALESCE(excluded.canonical_isin, eq_band_change_events.canonical_isin)
                """,
                [
                    (
                        r.change_id,
                        parse_source_date(r.trade_date, field_name="trade_date").isoformat(),
                        r.symbol.strip().upper(),
                        r.series.strip().upper(),
                        r.security_name.strip(),
                        validate_isin(r.canonical_isin) if r.canonical_isin else None,
                        r.identity_resolution_status.value,
                        r.band_from.strip(),
                        r.band_to.strip(),
                        r.remarks,
                        r.reconciliation_status,
                        r.artifact_id,
                    )
                    for r in batch
                ],
            )
            conn.commit()
        return len(batch)

    def upsert_circuit_daily_coverage(self, record: CircuitDailyCoverageRecord) -> None:
        iso_dt = parse_source_date(record.trade_date, field_name="trade_date").isoformat()
        updated = record.updated_at_utc or datetime.now(timezone.utc).isoformat()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO circuit_daily_coverage (
                    trade_date, dataset_family, expected_day_status, source_status,
                    http_status, artifact_id, total_rows, fixed_band_rows, no_band_rows,
                    unresolved_identity_rows, ambiguous_identity_rows, conflicting_rows,
                    reconciled_band_changes, error_message, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date, dataset_family) DO UPDATE SET
                    expected_day_status      = excluded.expected_day_status,
                    source_status            = excluded.source_status,
                    http_status              = COALESCE(excluded.http_status, circuit_daily_coverage.http_status),
                    artifact_id              = COALESCE(excluded.artifact_id, circuit_daily_coverage.artifact_id),
                    total_rows               = excluded.total_rows,
                    fixed_band_rows          = excluded.fixed_band_rows,
                    no_band_rows             = excluded.no_band_rows,
                    unresolved_identity_rows = excluded.unresolved_identity_rows,
                    ambiguous_identity_rows  = excluded.ambiguous_identity_rows,
                    conflicting_rows         = excluded.conflicting_rows,
                    reconciled_band_changes  = excluded.reconciled_band_changes,
                    error_message            = excluded.error_message,
                    updated_at_utc           = excluded.updated_at_utc
                """,
                (
                    iso_dt,
                    record.dataset_family.strip().upper(),
                    record.expected_day_status.strip(),
                    record.source_status.strip().upper(),
                    record.http_status,
                    record.artifact_id,
                    int(record.total_rows),
                    int(record.fixed_band_rows),
                    int(record.no_band_rows),
                    int(record.unresolved_identity_rows),
                    int(record.ambiguous_identity_rows),
                    int(record.conflicting_rows),
                    int(record.reconciled_band_changes),
                    record.error_message,
                    updated,
                ),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Phase 5: Benchmark OHLC/TRI & Reconciliation
    # ------------------------------------------------------------------

    def upsert_benchmark_bar(
        self,
        record: BenchmarkDailyOHLCVRecord,
        *,
        ohlc_tolerance: float = 0.05,
    ) -> str:
        """
        Idempotently insert a benchmark bar or enrich supplementary metrics
        (`volume`, `turnover_inr`, `pe`, `pb`, `div_yield`, `tri_close`, `ntr_close`)
        if existing OHLC matches within `ohlc_tolerance`.

        Raises ImmutabilityViolationError if OHLC conflicts with already-stored values.
        Returns one of: 'inserted', 'enriched', 'unchanged'.
        """
        idx_id = record.index_id.strip().upper()
        iso_dt = parse_source_date(record.trade_date, field_name="trade_date").isoformat()
        o, h, l, c = float(record.open), float(record.high), float(record.low), float(record.close)
        if min(o, h, l, c) <= 0 or h < max(o, c) or l > min(o, c) or h < l:
            raise SchemaValidationError(
                f"Invalid benchmark OHLC geometry for {idx_id} {iso_dt}: O={o} H={h} L={l} C={c}"
            )
        if record.tri_close is not None and float(record.tri_close) <= 0:
            raise SchemaValidationError(f"Invalid positive tri_close={record.tri_close} for {idx_id} {iso_dt}")
        if record.ntr_close is not None and float(record.ntr_close) <= 0:
            raise SchemaValidationError(f"Invalid positive ntr_close={record.ntr_close} for {idx_id} {iso_dt}")

        with self.db.connect() as conn:
            existing = conn.execute(
                """
                SELECT open, high, low, close, volume, turnover_inr, pe, pb, div_yield, tri_close, ntr_close, artifact_id
                  FROM benchmark_daily_ohlcv
                 WHERE index_id = ? AND trade_date = ?
                """,
                (idx_id, iso_dt),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO benchmark_daily_ohlcv (
                        index_id, trade_date, open, high, low, close,
                        volume, turnover_inr, pe, pb, div_yield, tri_close, ntr_close, artifact_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idx_id,
                        iso_dt,
                        o,
                        h,
                        l,
                        c,
                        record.volume,
                        record.turnover_inr,
                        record.pe,
                        record.pb,
                        record.div_yield,
                        record.tri_close,
                        record.ntr_close,
                        record.artifact_id,
                    ),
                )
                conn.commit()
                return "inserted"

            diffs = (
                abs(float(existing["open"]) - o),
                abs(float(existing["high"]) - h),
                abs(float(existing["low"]) - l),
                abs(float(existing["close"]) - c),
            )
            if max(diffs) > ohlc_tolerance:
                raise ImmutabilityViolationError(
                    f"Conflicting OHLC rewrite rejected for benchmark {idx_id} {iso_dt}: "
                    f"existing=({existing['open']},{existing['high']},{existing['low']},{existing['close']}) "
                    f"new=({o},{h},{l},{c})"
                )

            merged = {
                "volume": existing["volume"] if existing["volume"] is not None else record.volume,
                "turnover_inr": existing["turnover_inr"] if existing["turnover_inr"] is not None else record.turnover_inr,
                "pe": existing["pe"] if existing["pe"] is not None else record.pe,
                "pb": existing["pb"] if existing["pb"] is not None else record.pb,
                "div_yield": existing["div_yield"] if existing["div_yield"] is not None else record.div_yield,
                "tri_close": existing["tri_close"] if existing["tri_close"] is not None else record.tri_close,
                "ntr_close": existing["ntr_close"] if existing["ntr_close"] is not None else record.ntr_close,
            }
            changed = any(merged[k] != existing[k] for k in merged)
            if not changed:
                return "unchanged"

            conn.execute(
                """
                UPDATE benchmark_daily_ohlcv
                   SET volume = ?, turnover_inr = ?, pe = ?, pb = ?, div_yield = ?, tri_close = ?, ntr_close = ?
                 WHERE index_id = ? AND trade_date = ?
                """,
                (
                    merged["volume"],
                    merged["turnover_inr"],
                    merged["pe"],
                    merged["pb"],
                    merged["div_yield"],
                    merged["tri_close"],
                    merged["ntr_close"],
                    idx_id,
                    iso_dt,
                ),
            )
            conn.commit()
            return "enriched"

    def get_benchmark_bars(
        self,
        index_id: str,
        *,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[BenchmarkDailyOHLCVRecord]:
        idx_id = index_id.strip().upper()
        clauses = ["index_id = ?"]
        params: List[object] = [idx_id]
        if start_date is not None:
            clauses.append("trade_date >= ?")
            params.append(parse_source_date(start_date, field_name="start_date").isoformat())
        if end_date is not None:
            clauses.append("trade_date <= ?")
            params.append(parse_source_date(end_date, field_name="end_date").isoformat())
        where_sql = " AND ".join(clauses)
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT index_id, trade_date, open, high, low, close,
                       volume, turnover_inr, pe, pb, div_yield, tri_close, ntr_close, artifact_id
                  FROM benchmark_daily_ohlcv
                 WHERE {where_sql}
                 ORDER BY trade_date ASC
                """,
                tuple(params),
            ).fetchall()
        return [
            BenchmarkDailyOHLCVRecord(
                index_id=str(r["index_id"]),
                trade_date=str(r["trade_date"]),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=int(r["volume"]) if r["volume"] is not None else None,
                turnover_inr=float(r["turnover_inr"]) if r["turnover_inr"] is not None else None,
                pe=float(r["pe"]) if r["pe"] is not None else None,
                pb=float(r["pb"]) if r["pb"] is not None else None,
                div_yield=float(r["div_yield"]) if r["div_yield"] is not None else None,
                tri_close=float(r["tri_close"]) if r["tri_close"] is not None else None,
                ntr_close=float(r["ntr_close"]) if r["ntr_close"] is not None else None,
                artifact_id=str(r["artifact_id"]),
            )
            for r in rows
        ]

    def upsert_benchmark_reconciliation(self, record: BenchmarkReconciliationRecord) -> None:
        self.upsert_benchmark_reconciliations([record])

    def upsert_benchmark_reconciliations(self, records: Iterable[BenchmarkReconciliationRecord]) -> int:
        batch = list(records)
        if not batch:
            return 0
        default_ts = datetime.now(timezone.utc).isoformat()
        params = [
            (
                r.index_id.strip().upper(),
                parse_source_date(r.trade_date, field_name="trade_date").isoformat(),
                r.calendar_status,
                int(bool(r.nifty_ohlc_present)),
                int(bool(r.tri_present)),
                int(bool(r.ntr_present)),
                int(bool(r.ind_close_all_present)),
                int(bool(r.equity_session_present)),
                r.max_ohlc_abs_diff,
                r.reconciliation_status,
                r.notes,
                r.ohlc_artifact_id,
                r.tri_artifact_id,
                r.ind_close_artifact_id,
                r.updated_at_utc or default_ts,
            )
            for r in batch
        ]
        with self.db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO benchmark_reconciliation_log (
                    index_id, trade_date, calendar_status, nifty_ohlc_present, tri_present,
                    ntr_present, ind_close_all_present, equity_session_present,
                    max_ohlc_abs_diff, reconciliation_status, notes,
                    ohlc_artifact_id, tri_artifact_id, ind_close_artifact_id, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(index_id, trade_date) DO UPDATE SET
                    calendar_status       = excluded.calendar_status,
                    nifty_ohlc_present    = MAX(benchmark_reconciliation_log.nifty_ohlc_present, excluded.nifty_ohlc_present),
                    tri_present           = MAX(benchmark_reconciliation_log.tri_present, excluded.tri_present),
                    ntr_present           = MAX(benchmark_reconciliation_log.ntr_present, excluded.ntr_present),
                    ind_close_all_present = MAX(benchmark_reconciliation_log.ind_close_all_present, excluded.ind_close_all_present),
                    equity_session_present = excluded.equity_session_present,
                    max_ohlc_abs_diff     = COALESCE(excluded.max_ohlc_abs_diff, benchmark_reconciliation_log.max_ohlc_abs_diff),
                    reconciliation_status = excluded.reconciliation_status,
                    notes                 = excluded.notes,
                    ohlc_artifact_id      = COALESCE(excluded.ohlc_artifact_id, benchmark_reconciliation_log.ohlc_artifact_id),
                    tri_artifact_id       = COALESCE(excluded.tri_artifact_id, benchmark_reconciliation_log.tri_artifact_id),
                    ind_close_artifact_id = COALESCE(excluded.ind_close_artifact_id, benchmark_reconciliation_log.ind_close_artifact_id),
                    updated_at_utc        = excluded.updated_at_utc
                """,
                params,
            )
            conn.commit()
        return len(batch)

    def list_benchmark_reconciliations(
        self,
        *,
        index_id: Optional[str] = None,
    ) -> List[BenchmarkReconciliationRecord]:
        clauses = []
        params: List[object] = []
        if index_id is not None:
            clauses.append("index_id = ?")
            params.append(index_id.strip().upper())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM benchmark_reconciliation_log
                {where_sql}
                ORDER BY trade_date ASC, index_id ASC
                """,
                tuple(params),
            ).fetchall()
        return [
            BenchmarkReconciliationRecord(
                index_id=str(r["index_id"]),
                trade_date=str(r["trade_date"]),
                calendar_status=str(r["calendar_status"]),
                reconciliation_status=str(r["reconciliation_status"]),
                updated_at_utc=str(r["updated_at_utc"]),
                nifty_ohlc_present=bool(r["nifty_ohlc_present"]),
                tri_present=bool(r["tri_present"]),
                ntr_present=bool(r["ntr_present"]),
                ind_close_all_present=bool(r["ind_close_all_present"]),
                equity_session_present=bool(r["equity_session_present"]),
                max_ohlc_abs_diff=float(r["max_ohlc_abs_diff"]) if r["max_ohlc_abs_diff"] is not None else None,
                notes=r["notes"],
                ohlc_artifact_id=r["ohlc_artifact_id"],
                tri_artifact_id=r["tri_artifact_id"],
                ind_close_artifact_id=r["ind_close_artifact_id"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Phase 5B: PIT Constituents Snapshots, Event Ledger & Intervals
    # ------------------------------------------------------------------

    def upsert_pit_snapshot(self, record: PITConstituentSnapshotRecord) -> None:
        iso_dt = parse_source_date(record.snapshot_date, field_name="snapshot_date").isoformat()
        created = record.created_at_utc or datetime.now(timezone.utc).isoformat()
        canon = validate_isin(record.canonical_isin) if record.canonical_isin else None
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO pit_constituent_snapshots (
                    snapshot_id, index_name, snapshot_date, snapshot_role, symbol, series,
                    company_name, industry, canonical_isin, reported_isin, identity_status,
                    weight_pct, source_artifact_id, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(index_name, snapshot_date, snapshot_role, symbol, canonical_isin) DO UPDATE SET
                    series             = COALESCE(excluded.series, pit_constituent_snapshots.series),
                    company_name       = excluded.company_name,
                    industry           = COALESCE(excluded.industry, pit_constituent_snapshots.industry),
                    reported_isin      = COALESCE(excluded.reported_isin, pit_constituent_snapshots.reported_isin),
                    identity_status    = excluded.identity_status,
                    weight_pct         = COALESCE(excluded.weight_pct, pit_constituent_snapshots.weight_pct),
                    source_artifact_id = excluded.source_artifact_id
                """,
                (
                    record.snapshot_id,
                    record.index_name.strip().upper(),
                    iso_dt,
                    record.snapshot_role.strip().upper(),
                    record.symbol.strip().upper(),
                    record.series.strip().upper() if record.series else None,
                    record.company_name.strip(),
                    record.industry.strip() if record.industry else None,
                    canon,
                    record.reported_isin.strip().upper() if record.reported_isin else None,
                    record.identity_status.strip().upper(),
                    record.weight_pct,
                    record.source_artifact_id,
                    created,
                ),
            )
            conn.commit()

    def list_pit_snapshots(
        self,
        *,
        index_name: Optional[str] = None,
        snapshot_role: Optional[str] = None,
        snapshot_date: Optional[str] = None,
    ) -> List[PITConstituentSnapshotRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if index_name is not None:
            clauses.append("index_name = ?")
            params.append(index_name.strip().upper())
        if snapshot_role is not None:
            clauses.append("snapshot_role = ?")
            params.append(snapshot_role.strip().upper())
        if snapshot_date is not None:
            clauses.append("snapshot_date = ?")
            params.append(parse_source_date(snapshot_date, field_name="snapshot_date").isoformat())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM pit_constituent_snapshots {where_sql} ORDER BY snapshot_date ASC, index_name ASC, symbol ASC",
                tuple(params),
            ).fetchall()
        return [
            PITConstituentSnapshotRecord(
                snapshot_id=str(r["snapshot_id"]),
                index_name=str(r["index_name"]),
                snapshot_date=str(r["snapshot_date"]),
                snapshot_role=str(r["snapshot_role"]),
                symbol=str(r["symbol"]),
                company_name=str(r["company_name"]),
                identity_status=str(r["identity_status"]),
                source_artifact_id=str(r["source_artifact_id"]),
                created_at_utc=str(r["created_at_utc"]),
                series=r["series"],
                industry=r["industry"],
                canonical_isin=r["canonical_isin"],
                reported_isin=r["reported_isin"],
                weight_pct=float(r["weight_pct"]) if r["weight_pct"] is not None else None,
            )
            for r in rows
        ]

    def insert_pit_membership_event(self, record: PITMembershipEventRecord) -> None:
        iso_dt = parse_source_date(record.effective_date, field_name="effective_date").isoformat()
        created = record.created_at_utc or datetime.now(timezone.utc).isoformat()
        canon = validate_isin(record.canonical_isin) if record.canonical_isin else None
        rep_isin = validate_isin(record.replacement_for_isin) if record.replacement_for_isin else None
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO pit_membership_events (
                    event_id, index_name, effective_date, event_type, canonical_isin,
                    symbol, company_name, replacement_for_isin, circular_ref,
                    verification_status, source_artifact_id, notes, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO UPDATE SET
                    verification_status = excluded.verification_status,
                    notes               = COALESCE(excluded.notes, pit_membership_events.notes)
                """,
                (
                    record.event_id,
                    record.index_name.strip().upper(),
                    iso_dt,
                    record.event_type.strip().upper(),
                    canon,
                    record.symbol.strip().upper(),
                    record.company_name.strip() if record.company_name else None,
                    rep_isin,
                    record.circular_ref.strip(),
                    record.verification_status.strip().upper(),
                    record.source_artifact_id,
                    record.notes,
                    created,
                ),
            )
            conn.commit()

    def list_pit_membership_events(self, *, index_name: Optional[str] = None) -> List[PITMembershipEventRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if index_name is not None:
            clauses.append("index_name = ?")
            params.append(index_name.strip().upper())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM pit_membership_events {where_sql} ORDER BY effective_date ASC, index_name ASC, event_id ASC",
                tuple(params),
            ).fetchall()
        return [
            PITMembershipEventRecord(
                event_id=str(r["event_id"]),
                index_name=str(r["index_name"]),
                effective_date=str(r["effective_date"]),
                event_type=str(r["event_type"]),
                symbol=str(r["symbol"]),
                circular_ref=str(r["circular_ref"]),
                verification_status=str(r["verification_status"]),
                created_at_utc=str(r["created_at_utc"]),
                canonical_isin=r["canonical_isin"],
                company_name=r["company_name"],
                replacement_for_isin=r["replacement_for_isin"],
                source_artifact_id=r["source_artifact_id"],
                notes=r["notes"],
            )
            for r in rows
        ]

    def upsert_pit_index_interval(self, record: PITIndexIntervalRecord) -> None:
        entry_iso = parse_source_date(record.entry_date, field_name="entry_date").isoformat()
        exit_iso = parse_source_date(record.exit_date, field_name="exit_date").isoformat() if record.exit_date else None
        canon = validate_isin(record.canonical_isin)
        if exit_iso is not None and exit_iso <= entry_iso:
            raise SchemaValidationError(f"exit_date ({exit_iso}) must be > entry_date ({entry_iso})")
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO pit_index_intervals (
                    index_name, canonical_isin, symbol_at_entry, entry_date, exit_date,
                    verification_method, circular_ref, source_artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(index_name, canonical_isin, entry_date) DO UPDATE SET
                    exit_date           = excluded.exit_date,
                    symbol_at_entry     = excluded.symbol_at_entry,
                    verification_method = excluded.verification_method,
                    circular_ref        = excluded.circular_ref,
                    source_artifact_id  = excluded.source_artifact_id
                """,
                (
                    record.index_name.strip().upper(),
                    canon,
                    record.symbol_at_entry.strip().upper(),
                    entry_iso,
                    exit_iso,
                    record.verification_method.strip(),
                    record.circular_ref.strip(),
                    record.source_artifact_id,
                ),
            )
            conn.commit()

    def clear_pit_index_intervals(self, index_name: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "DELETE FROM pit_index_intervals WHERE index_name = ?",
                (index_name.strip().upper(),),
            )
            conn.commit()

    def list_pit_index_intervals(self, *, index_name: Optional[str] = None) -> List[PITIndexIntervalRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if index_name is not None:
            clauses.append("index_name = ?")
            params.append(index_name.strip().upper())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM pit_index_intervals {where_sql} ORDER BY index_name ASC, entry_date ASC, canonical_isin ASC",
                tuple(params),
            ).fetchall()
        return [
            PITIndexIntervalRecord(
                index_name=str(r["index_name"]),
                canonical_isin=str(r["canonical_isin"]),
                symbol_at_entry=str(r["symbol_at_entry"]),
                entry_date=str(r["entry_date"]),
                exit_date=r["exit_date"],
                verification_method=str(r["verification_method"]),
                circular_ref=str(r["circular_ref"]),
                source_artifact_id=str(r["source_artifact_id"]),
            )
            for r in rows
        ]

    def record_pit_exception(self, record: PITMembershipExceptionRecord) -> None:
        ex_dt = parse_source_date(record.exception_date, field_name="exception_date").isoformat() if record.exception_date else None
        created = record.created_at_utc or datetime.now(timezone.utc).isoformat()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO pit_membership_exceptions (
                    exception_id, index_name, exception_date, exception_code, severity,
                    symbol, canonical_isin, expected_count, observed_count,
                    details, source_artifact_id, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exception_id) DO UPDATE SET
                    details = excluded.details,
                    severity = excluded.severity,
                    observed_count = excluded.observed_count,
                    expected_count = excluded.expected_count
                """,
                (
                    record.exception_id,
                    record.index_name.strip().upper(),
                    ex_dt,
                    record.exception_code.strip().upper(),
                    record.severity.strip().upper(),
                    record.symbol.strip().upper() if record.symbol else None,
                    record.canonical_isin.strip().upper() if record.canonical_isin else None,
                    record.expected_count,
                    record.observed_count,
                    record.details,
                    record.source_artifact_id,
                    created,
                ),
            )
            conn.commit()

    def clear_pit_exceptions(self, *, index_name: Optional[str] = None) -> None:
        with self.db.connect() as conn:
            if index_name is not None:
                conn.execute("DELETE FROM pit_membership_exceptions WHERE index_name = ?", (index_name.strip().upper(),))
            else:
                conn.execute("DELETE FROM pit_membership_exceptions")
            conn.commit()

    def list_pit_exceptions(self, *, index_name: Optional[str] = None) -> List[PITMembershipExceptionRecord]:
        clauses: List[str] = []
        params: List[object] = []
        if index_name is not None:
            clauses.append("index_name = ?")
            params.append(index_name.strip().upper())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM pit_membership_exceptions {where_sql} ORDER BY severity ASC, index_name ASC, exception_id ASC",
                tuple(params),
            ).fetchall()
        return [
            PITMembershipExceptionRecord(
                exception_id=str(r["exception_id"]),
                index_name=str(r["index_name"]),
                exception_code=str(r["exception_code"]),
                severity=str(r["severity"]),
                details=str(r["details"]),
                created_at_utc=str(r["created_at_utc"]),
                exception_date=r["exception_date"],
                symbol=r["symbol"],
                canonical_isin=r["canonical_isin"],
                expected_count=int(r["expected_count"]) if r["expected_count"] is not None else None,
                observed_count=int(r["observed_count"]) if r["observed_count"] is not None else None,
                source_artifact_id=r["source_artifact_id"],
            )
            for r in rows
        ]

    def upsert_checkpoint(self, checkpoint: IngestionCheckpointRecord) -> None:
        """Idempotently record ingestion progress checkpoint."""
        updated = checkpoint.updated_at_utc or datetime.now(timezone.utc).isoformat()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO ingestion_checkpoints (
                    pipeline_name, partition_key, status, last_completed_date,
                    attempt_count, last_error, checkpoint_meta_json, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(pipeline_name, partition_key) DO UPDATE SET
                    status               = excluded.status,
                    last_completed_date  = excluded.last_completed_date,
                    attempt_count        = excluded.attempt_count,
                    last_error           = excluded.last_error,
                    checkpoint_meta_json = excluded.checkpoint_meta_json,
                    updated_at_utc       = excluded.updated_at_utc
                """,
                (
                    checkpoint.pipeline_name.strip(),
                    checkpoint.partition_key.strip(),
                    checkpoint.status.value,
                    checkpoint.last_completed_date,
                    int(checkpoint.attempt_count),
                    checkpoint.last_error,
                    checkpoint.checkpoint_meta_json,
                    updated,
                ),
            )
            conn.commit()

    def get_checkpoint(self, pipeline_name: str, partition_key: str) -> Optional[IngestionCheckpointRecord]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM ingestion_checkpoints WHERE pipeline_name = ? AND partition_key = ?",
                (pipeline_name.strip(), partition_key.strip()),
            ).fetchone()
        if row is None:
            return None
        return IngestionCheckpointRecord(
            pipeline_name=str(row["pipeline_name"]),
            partition_key=str(row["partition_key"]),
            status=CheckpointStatus(str(row["status"])),
            last_completed_date=row["last_completed_date"],
            attempt_count=int(row["attempt_count"]),
            last_error=row["last_error"],
            checkpoint_meta_json=str(row["checkpoint_meta_json"]),
            updated_at_utc=str(row["updated_at_utc"]),
        )

    def insert_quality_report(self, report: DatasetQualityReportRecord) -> None:
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO dataset_quality_reports (
                    report_id, validation_tier, generated_at_utc, coverage_start,
                    coverage_end, overall_status, composite_score, per_dataset_json,
                    blocking_failures_json, warnings_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.report_id,
                    report.validation_tier.value,
                    report.generated_at_utc,
                    report.coverage_start,
                    report.coverage_end,
                    report.overall_status,
                    float(report.composite_score),
                    report.per_dataset_json,
                    report.blocking_failures_json,
                    report.warnings_json,
                ),
            )
            conn.commit()

    def get_quality_report(self, report_id: str) -> Optional[DatasetQualityReportRecord]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM dataset_quality_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
        if row is None:
            return None
        from swing_automate.data_foundation.models import ValidationTier

        return DatasetQualityReportRecord(
            report_id=str(row["report_id"]),
            validation_tier=ValidationTier(str(row["validation_tier"])),
            generated_at_utc=str(row["generated_at_utc"]),
            coverage_start=str(row["coverage_start"]),
            coverage_end=str(row["coverage_end"]),
            overall_status=str(row["overall_status"]),
            composite_score=float(row["composite_score"]),
            per_dataset_json=str(row["per_dataset_json"]),
            blocking_failures_json=str(row["blocking_failures_json"]),
            warnings_json=str(row["warnings_json"]),
        )

