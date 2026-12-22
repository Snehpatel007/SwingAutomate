"""Versioned, checksum-verified SQLite schema migrations for Historical Data Foundation."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Tuple


@dataclass(frozen=True)
class Migration:
    """Single deterministic DDL migration step."""

    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        """SHA-256 checksum of normalized SQL statements for drift detection."""
        normalized = "\n".join(line.rstrip() for line in self.sql.strip().splitlines())
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


MIGRATION_001_SQL = """
-- 1. Immutable Raw Artifact Provenance
CREATE TABLE IF NOT EXISTS raw_artifact_manifest (
    artifact_id             TEXT PRIMARY KEY,
    source_name             TEXT NOT NULL,
    dataset_type            TEXT NOT NULL,
    logical_date            TEXT,
    source_url              TEXT NOT NULL,
    local_relpath           TEXT NOT NULL UNIQUE,
    sha256                  TEXT NOT NULL UNIQUE,
    file_size_bytes         INTEGER NOT NULL CHECK (file_size_bytes >= 0),
    http_status             INTEGER,
    download_timestamp_utc  TEXT NOT NULL,
    ingestion_status        TEXT NOT NULL CHECK (
        ingestion_status IN (
            'STORED_RAW', 'VALIDATED', 'INGESTED',
            'REJECTED_VALIDATION', 'QUARANTINED', 'SUPERSEDED'
        )
    ),
    schema_version          TEXT NOT NULL,
    parser_version          TEXT NOT NULL,
    notes                   TEXT,
    is_active               INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    superseded_artifact_id  TEXT REFERENCES raw_artifact_manifest(artifact_id)
);
CREATE INDEX IF NOT EXISTS idx_manifest_source_dt ON raw_artifact_manifest (source_name, logical_date);

-- 2. Security Master (Canonical ISIN Backbone)
CREATE TABLE IF NOT EXISTS security_master (
    canonical_isin       TEXT PRIMARY KEY,
    fin_instrm_id        TEXT,
    current_symbol       TEXT NOT NULL,
    company_name         TEXT NOT NULL,
    primary_series       TEXT NOT NULL,
    isin_status          TEXT NOT NULL CHECK (
        isin_status IN ('ACTIVE', 'MIGRATED_SUPERSEDED', 'MERGED_EXTINCT', 'DELISTED_EXTINCT')
    ),
    listing_date         TEXT,
    delisting_date       TEXT,
    delisting_reason     TEXT,
    successor_isin       TEXT REFERENCES security_master(canonical_isin),
    is_etf               INTEGER NOT NULL DEFAULT 0 CHECK (is_etf IN (0, 1)),
    first_seen_bhav_date TEXT,
    last_seen_bhav_date  TEXT,
    source_artifact_id   TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id)
);
CREATE INDEX IF NOT EXISTS idx_sec_master_sym ON security_master (current_symbol);

-- 3. Effective-Dated ISIN Alias / Migration / Merger Lineage (Zero Prefix Matching)
CREATE TABLE IF NOT EXISTS isin_lineage (
    lineage_id          TEXT PRIMARY KEY,
    old_isin            TEXT NOT NULL,
    canonical_isin      TEXT NOT NULL REFERENCES security_master(canonical_isin),
    lineage_type        TEXT NOT NULL CHECK (
        lineage_type IN ('ISIN_ALIAS', 'ISIN_MIGRATION', 'MERGER_ABSORPTION', 'DEMERGER_SPINOFF')
    ),
    effective_from      TEXT NOT NULL,
    effective_to        TEXT,
    circular_ref        TEXT,
    mapping_status      TEXT NOT NULL CHECK (
        mapping_status IN ('RESOLVED', 'AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW')
    ),
    notes               TEXT,
    source_artifact_id  TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    CHECK (effective_to IS NULL OR effective_to > effective_from),
    UNIQUE (old_isin, canonical_isin, effective_from)
);
CREATE INDEX IF NOT EXISTS idx_isin_lineage_old ON isin_lineage (old_isin, effective_from, effective_to);

-- 4. Effective-Dated Symbol & Series History [effective_from, effective_to)
CREATE TABLE IF NOT EXISTS symbol_history (
    history_id          TEXT PRIMARY KEY,
    canonical_isin      TEXT NOT NULL REFERENCES security_master(canonical_isin),
    symbol              TEXT NOT NULL,
    series              TEXT NOT NULL,
    effective_from      TEXT NOT NULL,
    effective_to        TEXT,
    change_reason       TEXT NOT NULL,
    circular_ref        TEXT,
    mapping_status      TEXT NOT NULL CHECK (
        mapping_status IN ('RESOLVED', 'AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW')
    ),
    source_artifact_id  TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    CHECK (effective_to IS NULL OR effective_to > effective_from),
    UNIQUE (canonical_isin, symbol, series, effective_from)
);
CREATE INDEX IF NOT EXISTS idx_symbol_history_lookup ON symbol_history (symbol, series, effective_from, effective_to);

-- 5. Trading Calendar (Never Assumes Missing Dates Are Holidays)
CREATE TABLE IF NOT EXISTS trading_calendar (
    session_date       TEXT PRIMARY KEY,
    session_status     TEXT NOT NULL CHECK (
        session_status IN ('CONFIRMED_TRADING', 'CONFIRMED_HOLIDAY', 'EXCEPTIONAL_TRADING', 'UNCONFIRMED_UNKNOWN')
    ),
    is_trading_day     INTEGER NOT NULL CHECK (is_trading_day IN (0, 1)),
    is_confirmed       INTEGER NOT NULL CHECK (is_confirmed IN (0, 1)),
    session_kind       TEXT NOT NULL,
    windows_json       TEXT NOT NULL,
    holiday_name       TEXT,
    evidence_source    TEXT NOT NULL,
    circular_ref       TEXT,
    source_artifact_id TEXT REFERENCES raw_artifact_manifest(artifact_id),
    CHECK (
        session_status != 'CONFIRMED_HOLIDAY' OR (is_trading_day = 0 AND evidence_source != '')
    )
);

-- 6. Immutable Raw Exchange Daily OHLCV
CREATE TABLE IF NOT EXISTS raw_daily_ohlcv (
    canonical_isin     TEXT NOT NULL REFERENCES security_master(canonical_isin),
    series             TEXT NOT NULL,
    trade_date         TEXT NOT NULL,
    symbol_at_date     TEXT NOT NULL,
    fin_instrm_id      TEXT,
    open               REAL NOT NULL CHECK (open >= 0),
    high               REAL NOT NULL CHECK (high >= 0),
    low                REAL NOT NULL CHECK (low >= 0),
    close              REAL NOT NULL CHECK (close >= 0),
    prev_close         REAL,
    last_price         REAL,
    avg_price          REAL,
    volume             INTEGER NOT NULL CHECK (volume >= 0),
    turnover_inr       REAL NOT NULL CHECK (turnover_inr >= 0),
    total_trades       INTEGER,
    deliv_qty          INTEGER,
    deliv_per          REAL,
    bar_classification TEXT NOT NULL CHECK (
        bar_classification IN (
            'TRADED_PRESENT', 'EXCHANGE_HOLIDAY', 'OUTSIDE_LISTING_SPAN',
            'VERIFIED_ZERO_TRADE_OR_HALT', 'MISSING_EXCHANGE_SOURCE',
            'UNEXPLAINED_MISSING', 'PENDING_VERIFICATION'
        )
    ),
    is_raw_immutable   INTEGER NOT NULL DEFAULT 1 CHECK (is_raw_immutable = 1),
    artifact_id        TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    PRIMARY KEY (canonical_isin, series, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_raw_ohlcv_sym_dt ON raw_daily_ohlcv (symbol_at_date, trade_date);
CREATE INDEX IF NOT EXISTS idx_raw_ohlcv_dt ON raw_daily_ohlcv (trade_date);

-- 7. Benchmark Daily OHLCV + Total Returns Index
CREATE TABLE IF NOT EXISTS benchmark_daily_ohlcv (
    index_id     TEXT NOT NULL,
    trade_date   TEXT NOT NULL,
    open         REAL NOT NULL CHECK (open > 0),
    high         REAL NOT NULL CHECK (high > 0),
    low          REAL NOT NULL CHECK (low > 0),
    close        REAL NOT NULL CHECK (close > 0),
    volume       INTEGER,
    turnover_inr REAL,
    pe           REAL,
    pb           REAL,
    div_yield    REAL,
    tri_close    REAL,
    ntr_close    REAL,
    artifact_id  TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    PRIMARY KEY (index_id, trade_date)
);

-- 8. Corporate Actions Store (Multiple Events per Security & Ex-Date + Review State)
CREATE TABLE IF NOT EXISTS corporate_actions_events (
    action_id                  TEXT PRIMARY KEY,
    canonical_isin             TEXT REFERENCES security_master(canonical_isin),
    raw_isin_reported          TEXT NOT NULL,
    ex_date                    TEXT NOT NULL,
    action_type                TEXT NOT NULL CHECK (
        action_type IN (
            'SPLIT', 'REVERSE_SPLIT', 'BONUS', 'CASH_DIVIDEND', 'EXTRAORDINARY_DIVIDEND',
            'RIGHTS', 'DEMERGER', 'MERGER', 'CAPITAL_REDUCTION', 'AGM_INFO',
            'OTHER', 'UNSUPPORTED_RESTRUCTURING'
        )
    ),
    seq                        INTEGER NOT NULL DEFAULT 1 CHECK (seq >= 1),
    revision_seq               INTEGER NOT NULL DEFAULT 1 CHECK (revision_seq >= 1),
    is_active                  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    superseded_by_action_id    TEXT REFERENCES corporate_actions_events(action_id),
    symbol_at_ex               TEXT NOT NULL,
    series_at_ex               TEXT NOT NULL,
    cum_date                   TEXT,
    record_date                TEXT,
    bc_start_date              TEXT,
    bc_end_date                TEXT,
    payout_date                TEXT,
    ratio_num                  REAL NOT NULL DEFAULT 1.0 CHECK (ratio_num > 0),
    ratio_den                  REAL NOT NULL DEFAULT 1.0 CHECK (ratio_den > 0),
    multiplier_k               REAL NOT NULL DEFAULT 1.0 CHECK (multiplier_k > 0),
    cash_dividend_inr          REAL NOT NULL DEFAULT 0.0 CHECK (cash_dividend_inr >= 0),
    is_extraordinary_adj       INTEGER NOT NULL DEFAULT 0 CHECK (is_extraordinary_adj IN (0, 1)),
    parent_cost_alloc_pct      REAL,
    resulting_isin             TEXT REFERENCES security_master(canonical_isin),
    purpose_raw                TEXT NOT NULL,
    review_status              TEXT NOT NULL CHECK (
        review_status IN (
            'PARSED_AUTO', 'VERIFIED_MANUAL', 'PENDING_MANUAL_REVIEW',
            'REJECTED_DUPLICATE', 'SUPERSEDED'
        )
    ),
    identity_resolution_status TEXT NOT NULL CHECK (
        identity_resolution_status IN ('RESOLVED', 'AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW')
    ),
    circular_ref               TEXT,
    artifact_id                TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    CHECK (
        (canonical_isin IS NOT NULL AND identity_resolution_status = 'RESOLVED')
        OR (canonical_isin IS NULL AND identity_resolution_status IN ('AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW') AND review_status = 'PENDING_MANUAL_REVIEW')
    ),
    CHECK (
        action_type != 'CASH_DIVIDEND' OR multiplier_k = 1.0
    ),
    UNIQUE (canonical_isin, ex_date, action_type, seq, revision_seq),
    UNIQUE (raw_isin_reported, ex_date, action_type, seq, revision_seq)
);
CREATE INDEX IF NOT EXISTS idx_ca_isin_ex ON corporate_actions_events (canonical_isin, ex_date);
CREATE INDEX IF NOT EXISTS idx_ca_review ON corporate_actions_events (review_status);

-- 9. Daily Circuit Bands (Explicit No Band vs Missing Data Separation)
CREATE TABLE IF NOT EXISTS daily_circuit_bands (
    band_id                    TEXT PRIMARY KEY,
    canonical_isin             TEXT REFERENCES security_master(canonical_isin),
    trade_date                 TEXT NOT NULL,
    series                     TEXT NOT NULL,
    symbol_at_date             TEXT NOT NULL,
    band_kind                  TEXT NOT NULL CHECK (
        band_kind IN ('FIXED_BAND', 'EXPLICIT_NO_BAND', 'MISSING_CIRCUIT_DATA', 'AMBIGUOUS_IDENTITY', 'CORRUPTED_SOURCE')
    ),
    band_pct                   REAL,
    is_no_band                 INTEGER NOT NULL DEFAULT 0 CHECK (is_no_band IN (0, 1)),
    upper_limit                REAL,
    lower_limit                REAL,
    remarks                    TEXT,
    source_status              TEXT NOT NULL,
    identity_resolution_status TEXT NOT NULL CHECK (
        identity_resolution_status IN ('RESOLVED', 'AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW')
    ),
    artifact_id                TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    CHECK (
        (band_kind = 'EXPLICIT_NO_BAND' AND is_no_band = 1 AND band_pct IS NULL)
        OR (band_kind = 'FIXED_BAND' AND is_no_band = 0 AND band_pct IS NOT NULL AND band_pct > 0)
        OR (band_kind IN ('MISSING_CIRCUIT_DATA', 'AMBIGUOUS_IDENTITY', 'CORRUPTED_SOURCE') AND is_no_band = 0)
    ),
    UNIQUE (canonical_isin, trade_date, series),
    UNIQUE (symbol_at_date, series, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_circuits_dt ON daily_circuit_bands (trade_date, band_kind);

-- 10. Point-in-Time Index Intervals (Schema Ready for Phase 3/5 PIT Reconstruction)
CREATE TABLE IF NOT EXISTS pit_index_intervals (
    index_name           TEXT NOT NULL,
    canonical_isin       TEXT NOT NULL REFERENCES security_master(canonical_isin),
    symbol_at_entry      TEXT NOT NULL,
    entry_date           TEXT NOT NULL,
    exit_date            TEXT,
    verification_method  TEXT NOT NULL,
    circular_ref         TEXT NOT NULL,
    source_artifact_id   TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    CHECK (exit_date IS NULL OR exit_date > entry_date),
    PRIMARY KEY (index_name, canonical_isin, entry_date)
);

-- 11. Idempotent Ingestion Checkpoints
CREATE TABLE IF NOT EXISTS ingestion_checkpoints (
    pipeline_name        TEXT NOT NULL,
    partition_key        TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('PENDING', 'IN_PROGRESS', 'COMPLETED', 'FAILED')),
    last_completed_date  TEXT,
    attempt_count        INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error           TEXT,
    checkpoint_meta_json TEXT NOT NULL DEFAULT '{}',
    updated_at_utc       TEXT NOT NULL,
    PRIMARY KEY (pipeline_name, partition_key)
);

-- 12. Dataset Quality Reports
CREATE TABLE IF NOT EXISTS dataset_quality_reports (
    report_id              TEXT PRIMARY KEY,
    validation_tier        TEXT NOT NULL CHECK (
        validation_tier IN ('TIER0_SETUP', 'TIER1_DEGRADED_CIRCUIT', 'TIER2_FULL_STRATEGY', 'TIER3_L1L2')
    ),
    generated_at_utc       TEXT NOT NULL,
    coverage_start         TEXT NOT NULL,
    coverage_end           TEXT NOT NULL,
    overall_status         TEXT NOT NULL CHECK (overall_status IN ('PASS', 'FAIL', 'INIT_ONLY')),
    composite_score        REAL NOT NULL CHECK (composite_score >= 0.0 AND composite_score <= 100.0),
    per_dataset_json       TEXT NOT NULL,
    blocking_failures_json TEXT NOT NULL,
    warnings_json          TEXT NOT NULL
);
"""

MIGRATION_002_SQL = """
-- Enforce strict immutability of stored raw artifact provenance & raw unadjusted OHLCV at SQLite level.
CREATE TRIGGER IF NOT EXISTS trg_manifest_immutable_fields
BEFORE UPDATE ON raw_artifact_manifest
WHEN NEW.artifact_id != OLD.artifact_id
  OR NEW.source_name != OLD.source_name
  OR NEW.dataset_type != OLD.dataset_type
  OR IFNULL(NEW.logical_date, '') != IFNULL(OLD.logical_date, '')
  OR NEW.source_url != OLD.source_url
  OR NEW.local_relpath != OLD.local_relpath
  OR NEW.sha256 != OLD.sha256
  OR NEW.file_size_bytes != OLD.file_size_bytes
  OR NEW.download_timestamp_utc != OLD.download_timestamp_utc
  OR NEW.schema_version != OLD.schema_version
  OR NEW.parser_version != OLD.parser_version
BEGIN
    SELECT RAISE(ABORT, 'Immutable raw_artifact_manifest provenance fields cannot be modified');
END;

CREATE TRIGGER IF NOT EXISTS trg_manifest_no_delete
BEFORE DELETE ON raw_artifact_manifest
BEGIN
    SELECT RAISE(ABORT, 'Immutable raw_artifact_manifest records cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS trg_raw_ohlcv_no_price_overwrite
BEFORE UPDATE ON raw_daily_ohlcv
WHEN NEW.canonical_isin != OLD.canonical_isin
  OR NEW.series != OLD.series
  OR NEW.trade_date != OLD.trade_date
  OR NEW.symbol_at_date != OLD.symbol_at_date
  OR NEW.open != OLD.open
  OR NEW.high != OLD.high
  OR NEW.low != OLD.low
  OR NEW.close != OLD.close
  OR IFNULL(NEW.prev_close, -1.0) != IFNULL(OLD.prev_close, -1.0)
  OR IFNULL(NEW.last_price, -1.0) != IFNULL(OLD.last_price, -1.0)
  OR NEW.volume != OLD.volume
  OR NEW.turnover_inr != OLD.turnover_inr
  OR NEW.artifact_id != OLD.artifact_id
BEGIN
    SELECT RAISE(ABORT, 'Raw exchange OHLCV prices are immutable and cannot be overwritten');
END;

CREATE TRIGGER IF NOT EXISTS trg_raw_ohlcv_no_delete
BEFORE DELETE ON raw_daily_ohlcv
BEGIN
    SELECT RAISE(ABORT, 'Raw exchange OHLCV bars cannot be deleted');
END;
"""

MIGRATION_003_SQL = """
-- 1. Block SQLite INSERT OR REPLACE (REPLACE conflict resolution) on immutable tables.
-- In SQLite, INSERT OR REPLACE deletes conflicting rows internally and can bypass BEFORE DELETE
-- when recursive_triggers is OFF; BEFORE INSERT triggers block REPLACE deterministically.
CREATE TRIGGER IF NOT EXISTS trg_manifest_no_replace
BEFORE INSERT ON raw_artifact_manifest
WHEN EXISTS (
    SELECT 1 FROM raw_artifact_manifest
     WHERE artifact_id = NEW.artifact_id
        OR local_relpath = NEW.local_relpath
        OR sha256 = NEW.sha256
)
BEGIN
    SELECT RAISE(ABORT, 'Immutable raw_artifact_manifest cannot be overwritten via INSERT OR REPLACE');
END;

CREATE TRIGGER IF NOT EXISTS trg_raw_ohlcv_no_replace
BEFORE INSERT ON raw_daily_ohlcv
WHEN EXISTS (
    SELECT 1 FROM raw_daily_ohlcv
     WHERE canonical_isin = NEW.canonical_isin
       AND series = NEW.series
       AND trade_date = NEW.trade_date
)
BEGIN
    SELECT RAISE(ABORT, 'Immutable raw_daily_ohlcv cannot be overwritten via INSERT OR REPLACE');
END;

-- 2. Exchange Special Sessions (Exchange-wide DR/Muhurat/Budget + security-level SPOS/PCAS/CAS/Halt evidence)
CREATE TABLE IF NOT EXISTS exchange_special_sessions (
    session_id        TEXT PRIMARY KEY,
    canonical_isin    TEXT REFERENCES security_master(canonical_isin),
    session_date      TEXT NOT NULL,
    event_type        TEXT NOT NULL CHECK (
        event_type IN (
            'SPOS', 'PCAS', 'CAS', 'SUSPENSION_CIRCULAR',
            'VERIFIED_ZERO_TRADE_EVIDENCE', 'DR_SESSION', 'MUHURAT_SESSION', 'BUDGET_SESSION'
        )
    ),
    spos_category     TEXT,
    pcas_batches_json TEXT,
    cas_eligible      INTEGER NOT NULL DEFAULT 0 CHECK (cas_eligible IN (0, 1)),
    cas_ref_price     REAL,
    cas_eq_price      REAL,
    halt_reason       TEXT,
    circular_ref      TEXT,
    artifact_id       TEXT REFERENCES raw_artifact_manifest(artifact_id),
    UNIQUE (canonical_isin, session_date, event_type)
);
CREATE INDEX IF NOT EXISTS idx_special_sessions_dt ON exchange_special_sessions (session_date, event_type);

-- 3. Corporate Entity Lineage (Symbol changes, mergers, demergers, series transitions)
CREATE TABLE IF NOT EXISTS entity_lineage (
    lineage_id            TEXT PRIMARY KEY,
    parent_isin           TEXT NOT NULL REFERENCES security_master(canonical_isin),
    child_isin            TEXT NOT NULL REFERENCES security_master(canonical_isin),
    lineage_type          TEXT NOT NULL CHECK (
        lineage_type IN ('SYMBOL_CHANGE', 'ISIN_MIGRATION', 'MERGER_ABSORPTION', 'DEMERGER_SPINOFF', 'SERIES_MIGRATION')
    ),
    old_symbol            TEXT,
    new_symbol            TEXT,
    effective_date        TEXT NOT NULL,
    ratio_parent_to_child REAL,
    cost_allocation_pct   REAL,
    circular_ref          TEXT,
    source_artifact_id    TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    UNIQUE (parent_isin, child_isin, lineage_type, effective_date, old_symbol, new_symbol)
);
CREATE INDEX IF NOT EXISTS idx_entity_lineage_parent ON entity_lineage (parent_isin, effective_date);

-- 4. Unresolved Identity & Calendar Audit Exceptions
CREATE TABLE IF NOT EXISTS identity_resolution_exceptions (
    exception_id      TEXT PRIMARY KEY,
    exception_kind    TEXT NOT NULL,
    source_name       TEXT NOT NULL,
    logical_date      TEXT,
    symbol            TEXT,
    series            TEXT,
    reported_isin     TEXT,
    company_name      TEXT,
    details_json      TEXT NOT NULL,
    resolution_status TEXT NOT NULL DEFAULT 'UNRESOLVED' CHECK (
        resolution_status IN ('UNRESOLVED', 'AMBIGUOUS', 'RESOLVED_MANUAL', 'INFORMATIONAL')
    ),
    resolved_isin     TEXT REFERENCES security_master(canonical_isin),
    artifact_id       TEXT REFERENCES raw_artifact_manifest(artifact_id),
    created_at_utc    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_identity_exc_kind ON identity_resolution_exceptions (exception_kind, resolution_status);

-- 5. Rebuild corporate_actions_events to support superseding unresolved rows & enforce <=1 active revision
CREATE TABLE IF NOT EXISTS corporate_actions_events_v3 (
    action_id                  TEXT PRIMARY KEY,
    canonical_isin             TEXT REFERENCES security_master(canonical_isin),
    raw_isin_reported          TEXT NOT NULL,
    ex_date                    TEXT NOT NULL,
    action_type                TEXT NOT NULL CHECK (
        action_type IN (
            'SPLIT', 'REVERSE_SPLIT', 'BONUS', 'CASH_DIVIDEND', 'EXTRAORDINARY_DIVIDEND',
            'RIGHTS', 'DEMERGER', 'MERGER', 'CAPITAL_REDUCTION', 'AGM_INFO',
            'OTHER', 'UNSUPPORTED_RESTRUCTURING'
        )
    ),
    seq                        INTEGER NOT NULL DEFAULT 1 CHECK (seq >= 1),
    revision_seq               INTEGER NOT NULL DEFAULT 1 CHECK (revision_seq >= 1),
    is_active                  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    superseded_by_action_id    TEXT REFERENCES corporate_actions_events_v3(action_id),
    symbol_at_ex               TEXT NOT NULL,
    series_at_ex               TEXT NOT NULL,
    cum_date                   TEXT,
    record_date                TEXT,
    bc_start_date              TEXT,
    bc_end_date                TEXT,
    payout_date                TEXT,
    ratio_num                  REAL NOT NULL DEFAULT 1.0 CHECK (ratio_num > 0),
    ratio_den                  REAL NOT NULL DEFAULT 1.0 CHECK (ratio_den > 0),
    multiplier_k               REAL NOT NULL DEFAULT 1.0 CHECK (multiplier_k > 0),
    cash_dividend_inr          REAL NOT NULL DEFAULT 0.0 CHECK (cash_dividend_inr >= 0),
    is_extraordinary_adj       INTEGER NOT NULL DEFAULT 0 CHECK (is_extraordinary_adj IN (0, 1)),
    parent_cost_alloc_pct      REAL,
    resulting_isin             TEXT REFERENCES security_master(canonical_isin),
    purpose_raw                TEXT NOT NULL,
    review_status              TEXT NOT NULL CHECK (
        review_status IN (
            'PARSED_AUTO', 'VERIFIED_MANUAL', 'PENDING_MANUAL_REVIEW',
            'REJECTED_DUPLICATE', 'SUPERSEDED'
        )
    ),
    identity_resolution_status TEXT NOT NULL CHECK (
        identity_resolution_status IN ('RESOLVED', 'AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW')
    ),
    circular_ref               TEXT,
    artifact_id                TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    CHECK (
        (canonical_isin IS NOT NULL AND identity_resolution_status = 'RESOLVED')
        OR (
            canonical_isin IS NULL
            AND identity_resolution_status IN ('AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW')
            AND review_status IN ('PENDING_MANUAL_REVIEW', 'SUPERSEDED', 'REJECTED_DUPLICATE')
        )
    ),
    CHECK (
        review_status NOT IN ('SUPERSEDED', 'REJECTED_DUPLICATE') OR is_active = 0
    ),
    CHECK (
        action_type != 'CASH_DIVIDEND' OR multiplier_k = 1.0
    ),
    UNIQUE (canonical_isin, ex_date, action_type, seq, revision_seq),
    UNIQUE (raw_isin_reported, ex_date, action_type, seq, revision_seq)
);

INSERT INTO corporate_actions_events_v3 (
    action_id, canonical_isin, raw_isin_reported, ex_date, action_type,
    seq, revision_seq, is_active, superseded_by_action_id, symbol_at_ex,
    series_at_ex, cum_date, record_date, bc_start_date, bc_end_date,
    payout_date, ratio_num, ratio_den, multiplier_k, cash_dividend_inr,
    is_extraordinary_adj, parent_cost_alloc_pct, resulting_isin,
    purpose_raw, review_status, identity_resolution_status, circular_ref, artifact_id
)
SELECT
    action_id, canonical_isin, raw_isin_reported, ex_date, action_type,
    seq, revision_seq, is_active, superseded_by_action_id, symbol_at_ex,
    series_at_ex, cum_date, record_date, bc_start_date, bc_end_date,
    payout_date, ratio_num, ratio_den, multiplier_k, cash_dividend_inr,
    is_extraordinary_adj, parent_cost_alloc_pct, resulting_isin,
    purpose_raw, review_status, identity_resolution_status, circular_ref, artifact_id
FROM corporate_actions_events;

DROP TABLE corporate_actions_events;
ALTER TABLE corporate_actions_events_v3 RENAME TO corporate_actions_events;

CREATE INDEX IF NOT EXISTS idx_ca_isin_ex ON corporate_actions_events (canonical_isin, ex_date);
CREATE INDEX IF NOT EXISTS idx_ca_review ON corporate_actions_events (review_status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ca_single_active_canon
    ON corporate_actions_events (canonical_isin, ex_date, action_type, seq)
    WHERE is_active = 1 AND canonical_isin IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_ca_single_active_raw
    ON corporate_actions_events (raw_isin_reported, ex_date, action_type, seq)
    WHERE is_active = 1;
"""

MIGRATION_004_SQL = """
-- 1. Separate Immutable Raw Delivery Table (sec_bhavdata_full)
CREATE TABLE IF NOT EXISTS raw_daily_delivery (
    canonical_isin   TEXT NOT NULL REFERENCES security_master(canonical_isin),
    series           TEXT NOT NULL,
    trade_date       TEXT NOT NULL,
    symbol_at_date   TEXT NOT NULL,
    avg_price        REAL CHECK (avg_price IS NULL OR avg_price >= 0),
    ttl_trd_qnty     INTEGER NOT NULL CHECK (ttl_trd_qnty >= 0),
    turnover_lacs    REAL NOT NULL CHECK (turnover_lacs >= 0),
    no_of_trades     INTEGER CHECK (no_of_trades IS NULL OR no_of_trades >= 0),
    deliv_qty        INTEGER CHECK (deliv_qty IS NULL OR deliv_qty >= 0),
    deliv_per        REAL CHECK (deliv_per IS NULL OR (deliv_per >= 0 AND deliv_per <= 100.0)),
    delivery_status  TEXT NOT NULL CHECK (
        delivery_status IN ('DELIVERY_AVAILABLE', 'NOT_APPLICABLE_T2T_DASH', 'MISSING_DELIVERY_FIELDS')
    ),
    is_raw_immutable INTEGER NOT NULL DEFAULT 1 CHECK (is_raw_immutable = 1),
    artifact_id      TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    PRIMARY KEY (canonical_isin, series, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_raw_deliv_sym_dt ON raw_daily_delivery (symbol_at_date, trade_date);
CREATE INDEX IF NOT EXISTS idx_raw_deliv_dt ON raw_daily_delivery (trade_date);

CREATE TRIGGER IF NOT EXISTS trg_raw_delivery_no_replace
BEFORE INSERT ON raw_daily_delivery
WHEN EXISTS (
    SELECT 1 FROM raw_daily_delivery
     WHERE canonical_isin = NEW.canonical_isin
       AND series = NEW.series
       AND trade_date = NEW.trade_date
)
BEGIN
    SELECT RAISE(ABORT, 'Immutable raw_daily_delivery cannot be overwritten via INSERT OR REPLACE');
END;

CREATE TRIGGER IF NOT EXISTS trg_raw_delivery_no_update
BEFORE UPDATE ON raw_daily_delivery
BEGIN
    SELECT RAISE(ABORT, 'Raw exchange delivery rows are immutable and cannot be updated');
END;

CREATE TRIGGER IF NOT EXISTS trg_raw_delivery_no_delete
BEFORE DELETE ON raw_daily_delivery
BEGIN
    SELECT RAISE(ABORT, 'Raw exchange delivery rows cannot be deleted');
END;

-- 2. Per-Day Source Coverage & Ingestion Audit Log
CREATE TABLE IF NOT EXISTS daily_ingestion_coverage (
    trade_date               TEXT NOT NULL,
    dataset_family           TEXT NOT NULL CHECK (dataset_family IN ('CM_BHAVCOPY', 'SEC_BHAVDATA_FULL')),
    expected_day_status      TEXT NOT NULL,
    source_status            TEXT NOT NULL CHECK (
        source_status IN (
            'INGESTED', 'HOLIDAY_SKIPPED', 'MISSING_SOURCE_404',
            'REJECTED_STALE_DATE', 'REJECTED_SCHEMA', 'HTTP_ERROR', 'PENDING'
        )
    ),
    http_status              INTEGER,
    artifact_id              TEXT REFERENCES raw_artifact_manifest(artifact_id),
    total_rows               INTEGER NOT NULL DEFAULT 0,
    accepted_rows            INTEGER NOT NULL DEFAULT 0,
    rejected_rows            INTEGER NOT NULL DEFAULT 0,
    unresolved_identity_rows INTEGER NOT NULL DEFAULT 0,
    discovered_new_isins     INTEGER NOT NULL DEFAULT 0,
    error_message            TEXT,
    updated_at_utc           TEXT NOT NULL,
    PRIMARY KEY (trade_date, dataset_family)
);
CREATE INDEX IF NOT EXISTS idx_daily_cov_status ON daily_ingestion_coverage (dataset_family, source_status);
"""

MIGRATION_005_SQL = """
-- Phase 3: Corporate Action Source Ledger (separate raw vs canonical identity + knowable_date)
-- and Dividend Entitlement Accounting Ledger (ex-date eligibility, record-date entitlement, payout settlement).

CREATE TABLE IF NOT EXISTS corporate_action_source_ledger (
    ledger_id              TEXT PRIMARY KEY,
    action_id              TEXT NOT NULL UNIQUE REFERENCES corporate_actions_events(action_id),
    raw_record_sha256      TEXT NOT NULL,
    raw_isin_reported      TEXT NOT NULL,
    raw_symbol_reported    TEXT NOT NULL,
    raw_series_reported    TEXT NOT NULL,
    raw_comp_name          TEXT NOT NULL,
    raw_subject            TEXT NOT NULL,
    raw_ex_date            TEXT NOT NULL,
    raw_rec_date           TEXT,
    raw_bc_start_date      TEXT,
    raw_bc_end_date        TEXT,
    raw_nd_start_date      TEXT,
    raw_nd_end_date        TEXT,
    raw_broadcast_date     TEXT,
    raw_face_val           TEXT,
    canonical_isin         TEXT REFERENCES security_master(canonical_isin),
    resolved_symbol_at_ex  TEXT,
    reconciliation_method  TEXT NOT NULL CHECK (
        reconciliation_method IN (
            'EXACT_ISIN',
            'EXPLICIT_ISIN_LINEAGE',
            'SYMBOL_HISTORY_EX_DATE_CORROBORATED',
            'MANUAL_VERIFIED',
            'AMBIGUOUS',
            'UNRESOLVED'
        )
    ),
    knowable_date          TEXT NOT NULL,
    manual_review_reason   TEXT,
    artifact_id            TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    created_at_utc         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ca_ledger_canon_ex ON corporate_action_source_ledger (canonical_isin, raw_ex_date);
CREATE INDEX IF NOT EXISTS idx_ca_ledger_method ON corporate_action_source_ledger (reconciliation_method);

CREATE TABLE IF NOT EXISTS dividend_entitlement_ledger (
    entitlement_id               TEXT PRIMARY KEY,
    account_id                   TEXT NOT NULL,
    action_id                    TEXT NOT NULL REFERENCES corporate_actions_events(action_id),
    canonical_isin               TEXT NOT NULL REFERENCES security_master(canonical_isin),
    symbol_at_ex                 TEXT NOT NULL,
    cum_date                     TEXT,
    ex_date                      TEXT NOT NULL,
    record_date                  TEXT,
    payout_date                  TEXT,
    cum_date_settled_shares      REAL NOT NULL CHECK (cum_date_settled_shares >= 0.0),
    ex_date_eligible             INTEGER NOT NULL CHECK (ex_date_eligible IN (0, 1)),
    record_date_entitled_shares  REAL NOT NULL CHECK (record_date_entitled_shares >= 0.0),
    dividend_per_share_inr       REAL NOT NULL CHECK (dividend_per_share_inr >= 0.0),
    gross_cash_entitlement_inr   REAL NOT NULL CHECK (gross_cash_entitlement_inr >= 0.0),
    settlement_status            TEXT NOT NULL CHECK (
        settlement_status IN (
            'EX_ELIGIBLE_ACCRUED',
            'RECORD_CONFIRMED',
            'SETTLED_CASH',
            'PAYOUT_DATE_MISSING_PENDING',
            'NOT_ELIGIBLE'
        )
    ),
    settled_cash_inr             REAL NOT NULL DEFAULT 0.0 CHECK (settled_cash_inr >= 0.0),
    payout_settled_date          TEXT,
    audit_notes                  TEXT,
    created_at_utc               TEXT NOT NULL,
    UNIQUE (account_id, action_id)
);
CREATE INDEX IF NOT EXISTS idx_div_ledger_acct_isin ON dividend_entitlement_ledger (account_id, canonical_isin, ex_date);
"""

MIGRATION_006_SQL = """
-- Phase 4: Historical Circuit Band Changes Supporting Evidence & Daily Circuit Coverage

CREATE TABLE IF NOT EXISTS eq_band_change_events (
    change_id                  TEXT PRIMARY KEY,
    trade_date                 TEXT NOT NULL,
    symbol                     TEXT NOT NULL,
    series                     TEXT NOT NULL,
    security_name              TEXT NOT NULL,
    canonical_isin             TEXT REFERENCES security_master(canonical_isin),
    identity_resolution_status TEXT NOT NULL CHECK (
        identity_resolution_status IN ('RESOLVED', 'AMBIGUOUS_MANUAL_REVIEW', 'UNRESOLVED_PENDING_REVIEW')
    ),
    band_from                  TEXT NOT NULL,
    band_to                    TEXT NOT NULL,
    remarks                    TEXT,
    reconciliation_status      TEXT NOT NULL CHECK (
        reconciliation_status IN (
            'MATCHED_SEC_LIST',
            'CONFLICTING_WITH_SEC_LIST',
            'ABSENT_FROM_SEC_LIST',
            'UNRESOLVED_IDENTITY',
            'PENDING_SEC_LIST'
        )
    ),
    artifact_id                TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    UNIQUE (symbol, series, trade_date, band_from, band_to)
);
CREATE INDEX IF NOT EXISTS idx_eq_band_chg_dt ON eq_band_change_events (trade_date);
CREATE INDEX IF NOT EXISTS idx_eq_band_chg_isin ON eq_band_change_events (canonical_isin, trade_date);

CREATE TABLE IF NOT EXISTS circuit_daily_coverage (
    trade_date               TEXT NOT NULL,
    dataset_family           TEXT NOT NULL CHECK (dataset_family IN ('SEC_LIST', 'EQ_BAND_CHANGES')),
    expected_day_status      TEXT NOT NULL,
    source_status            TEXT NOT NULL CHECK (
        source_status IN (
            'INGESTED', 'HOLIDAY_SKIPPED', 'MISSING_SOURCE_404',
            'REJECTED_SCHEMA', 'HTTP_ERROR', 'EMPTY_0_ROWS', 'PENDING'
        )
    ),
    http_status              INTEGER,
    artifact_id              TEXT REFERENCES raw_artifact_manifest(artifact_id),
    total_rows               INTEGER NOT NULL DEFAULT 0,
    fixed_band_rows          INTEGER NOT NULL DEFAULT 0,
    no_band_rows             INTEGER NOT NULL DEFAULT 0,
    unresolved_identity_rows INTEGER NOT NULL DEFAULT 0,
    ambiguous_identity_rows  INTEGER NOT NULL DEFAULT 0,
    conflicting_rows         INTEGER NOT NULL DEFAULT 0,
    reconciled_band_changes  INTEGER NOT NULL DEFAULT 0,
    error_message            TEXT,
    updated_at_utc           TEXT NOT NULL,
    PRIMARY KEY (trade_date, dataset_family)
);
CREATE INDEX IF NOT EXISTS idx_circuit_cov_status ON circuit_daily_coverage (dataset_family, source_status);
"""


MIGRATION_007_SQL = """
-- Phase 5: Benchmark Reconciliation Log & PIT Index Constituent Event Ledger

CREATE TABLE IF NOT EXISTS benchmark_reconciliation_log (
    index_id              TEXT NOT NULL CHECK (index_id IN ('NIFTY_50', 'NIFTY_500')),
    trade_date            TEXT NOT NULL,
    calendar_status       TEXT NOT NULL,
    nifty_ohlc_present    INTEGER NOT NULL DEFAULT 0 CHECK (nifty_ohlc_present IN (0, 1)),
    tri_present           INTEGER NOT NULL DEFAULT 0 CHECK (tri_present IN (0, 1)),
    ntr_present           INTEGER NOT NULL DEFAULT 0 CHECK (ntr_present IN (0, 1)),
    ind_close_all_present INTEGER NOT NULL DEFAULT 0 CHECK (ind_close_all_present IN (0, 1)),
    equity_session_present INTEGER NOT NULL DEFAULT 0 CHECK (equity_session_present IN (0, 1)),
    max_ohlc_abs_diff     REAL,
    reconciliation_status TEXT NOT NULL,
    notes                 TEXT,
    ohlc_artifact_id      TEXT REFERENCES raw_artifact_manifest(artifact_id),
    tri_artifact_id       TEXT REFERENCES raw_artifact_manifest(artifact_id),
    ind_close_artifact_id TEXT REFERENCES raw_artifact_manifest(artifact_id),
    updated_at_utc        TEXT NOT NULL,
    PRIMARY KEY (index_id, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_bench_recon_status ON benchmark_reconciliation_log (reconciliation_status, index_id);

CREATE TABLE IF NOT EXISTS pit_constituent_snapshots (
    snapshot_id          TEXT PRIMARY KEY,
    index_name           TEXT NOT NULL CHECK (index_name IN ('NIFTY_50', 'NIFTY_500')),
    snapshot_date        TEXT NOT NULL,
    snapshot_role        TEXT NOT NULL CHECK (snapshot_role IN ('CURRENT_ANCHOR', 'JAN_2022_BASELINE', 'VENDOR_EOD_SNAPSHOT', 'CIRCULAR_RECONSTITUTION_SNAPSHOT')),
    symbol               TEXT NOT NULL,
    series               TEXT,
    company_name         TEXT NOT NULL,
    industry             TEXT,
    canonical_isin       TEXT REFERENCES security_master(canonical_isin),
    reported_isin        TEXT,
    identity_status      TEXT NOT NULL,
    weight_pct           REAL,
    source_artifact_id   TEXT NOT NULL REFERENCES raw_artifact_manifest(artifact_id),
    created_at_utc       TEXT NOT NULL,
    UNIQUE (index_name, snapshot_date, snapshot_role, symbol, canonical_isin)
);
CREATE INDEX IF NOT EXISTS idx_pit_snap_idx_date ON pit_constituent_snapshots (index_name, snapshot_date, snapshot_role);

CREATE TABLE IF NOT EXISTS pit_membership_events (
    event_id             TEXT PRIMARY KEY,
    index_name           TEXT NOT NULL CHECK (index_name IN ('NIFTY_50', 'NIFTY_500')),
    effective_date       TEXT NOT NULL,
    event_type           TEXT NOT NULL CHECK (event_type IN ('BASELINE_MEMBER', 'INCLUSION', 'EXCLUSION', 'MERGER_EXIT', 'SYMBOL_CHANGE')),
    canonical_isin       TEXT REFERENCES security_master(canonical_isin),
    symbol               TEXT NOT NULL,
    company_name         TEXT,
    replacement_for_isin TEXT REFERENCES security_master(canonical_isin),
    circular_ref         TEXT NOT NULL,
    verification_status  TEXT NOT NULL CHECK (verification_status IN ('VERIFIED_OFFICIAL', 'VERIFIED_MANUAL', 'PENDING_MANUAL_REVIEW', 'UNRESOLVED_PROCUREMENT_GAP')),
    source_artifact_id   TEXT REFERENCES raw_artifact_manifest(artifact_id),
    notes                TEXT,
    created_at_utc       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pit_events_idx_date ON pit_membership_events (index_name, effective_date, event_type);

CREATE TABLE IF NOT EXISTS pit_membership_exceptions (
    exception_id         TEXT PRIMARY KEY,
    index_name           TEXT NOT NULL CHECK (index_name IN ('NIFTY_50', 'NIFTY_500', 'ALL')),
    exception_date       TEXT,
    exception_code       TEXT NOT NULL,
    severity             TEXT NOT NULL CHECK (severity IN ('BLOCKER', 'WARNING', 'INFO')),
    symbol               TEXT,
    canonical_isin       TEXT,
    expected_count       INTEGER,
    observed_count       INTEGER,
    details              TEXT NOT NULL,
    source_artifact_id   TEXT REFERENCES raw_artifact_manifest(artifact_id),
    created_at_utc       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pit_exc_idx ON pit_membership_exceptions (index_name, severity, exception_code);
"""


SCHEMA_MIGRATIONS: Tuple[Migration, ...] = (
    Migration(
        version=1,
        name="001_initial_foundation_schema",
        sql=MIGRATION_001_SQL,
    ),
    Migration(
        version=2,
        name="002_immutability_triggers",
        sql=MIGRATION_002_SQL,
    ),
    Migration(
        version=3,
        name="003_phase1_hardening_special_sessions_and_ca_revisions",
        sql=MIGRATION_003_SQL,
    ),
    Migration(
        version=4,
        name="004_phase2_raw_delivery_and_daily_coverage",
        sql=MIGRATION_004_SQL,
    ),
    Migration(
        version=5,
        name="005_phase3_ca_ledger_adjustments_and_dividends",
        sql=MIGRATION_005_SQL,
    ),
    Migration(
        version=6,
        name="006_phase4_circuit_changes_and_coverage",
        sql=MIGRATION_006_SQL,
    ),
    Migration(
        version=7,
        name="007_phase5_benchmark_recon_and_pit_ledger",
        sql=MIGRATION_007_SQL,
    ),
)

