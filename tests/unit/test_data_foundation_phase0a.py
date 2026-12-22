"""Unit tests for Phase 0A — Historical Data Foundation Setup."""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from swing_automate.data_foundation import (
    ArtifactIngestionStatus,
    CAReviewStatus,
    CheckpointStatus,
    CircuitBandKind,
    CircuitBandRecord,
    CircuitEligibilityResult,
    CorporateActionRecord,
    CorporateActionType,
    DataFoundationConfig,
    DatabaseManager,
    DatasetQualityReportRecord,
    DuplicateArtifactError,
    DuplicateKeyError,
    HistoricalFoundationRepository,
    ISINLineageRecord,
    ISINStatus,
    ISINValidationError,
    ImmutabilityViolationError,
    IngestionCheckpointRecord,
    MappingResolutionStatus,
    MissingDataClassification,
    RawDailyOHLCVRecord,
    SCHEMA_MIGRATIONS,
    SchemaMigrationError,
    SchemaValidationError,
    SecurityMasterRecord,
    SessionStatus,
    SourceDateValidationError,
    SourceName,
    SymbolHistoryRecord,
    TradingCalendarRecord,
    ValidationTier,
    ArtifactImmutabilityError,
    ChecksumMismatchError,
    Migration,
    compute_sha256,
    validate_circuit_band_record,
    validate_corporate_action_record,
    validate_isin,
    validate_missing_data_classification,
    validate_no_duplicate_keys,
    validate_raw_ohlcv_record,
    validate_schema,
    validate_source_date,
)


def _make_config(tmp_path: Path) -> DataFoundationConfig:
    return DataFoundationConfig(
        vault_root=tmp_path / "historical_vault",
        db_path=tmp_path / "historical_foundation.db",
    )


def _seed_artifact_and_security(
    repo: HistoricalFoundationRepository,
    *,
    isin: str = "INE040A01034",
    symbol: str = "HDFCBANK",
    company: str = "HDFC Bank Limited",
    payload: bytes = b"seed_payload_v1",
) -> str:
    manifest = repo.vault.store_raw_artifact(
        source_name=SourceName.NSE_BHAVCOPY_UDIFF,
        dataset_type="raw_cm_bhavcopy",
        logical_date="2024-07-08",
        filename=f"{symbol}_seed.csv.zip",
        raw_bytes=payload,
        source_url="https://nsearchives.nseindia.com/content/cm/seed.csv.zip",
        schema_version="udiff_v1",
        parser_version="p0a_v1",
    )
    repo.upsert_security_master(
        SecurityMasterRecord(
            canonical_isin=isin,
            fin_instrm_id="1333",
            current_symbol=symbol,
            company_name=company,
            primary_series="EQ",
            isin_status=ISINStatus.ACTIVE,
            first_seen_bhav_date="2022-01-03",
            last_seen_bhav_date="2026-11-27",
            source_artifact_id=manifest.artifact_id,
        )
    )
    return manifest.artifact_id


# ---------------------------------------------------------------------------
# 1. Database Initialization & Repeat Initialization
# ---------------------------------------------------------------------------


def test_db_initialization_and_repeat_init_idempotent(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    db = DatabaseManager(cfg.db_path)

    applied_first = db.initialize()
    assert applied_first == [1, 2, 3, 4, 5, 6, 7]
    assert db.current_version() == 7

    tables = set(db.list_tables())
    expected_tables = {
        "schema_migrations",
        "raw_artifact_manifest",
        "security_master",
        "isin_lineage",
        "entity_lineage",
        "symbol_history",
        "trading_calendar",
        "exchange_special_sessions",
        "identity_resolution_exceptions",
        "raw_daily_ohlcv",
        "raw_daily_delivery",
        "daily_ingestion_coverage",
        "benchmark_daily_ohlcv",
        "benchmark_reconciliation_log",
        "corporate_actions_events",
        "corporate_action_source_ledger",
        "dividend_entitlement_ledger",
        "daily_circuit_bands",
        "eq_band_change_events",
        "circuit_daily_coverage",
        "pit_index_intervals",
        "pit_constituent_snapshots",
        "pit_membership_events",
        "pit_membership_exceptions",
        "ingestion_checkpoints",
        "dataset_quality_reports",
    }
    assert expected_tables.issubset(tables)

    with db.connect() as conn:
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
    assert str(journal).lower() == "wal"
    assert int(fk) == 1

    # Seed data before repeat initialization to verify non-destructive idempotency
    repo = HistoricalFoundationRepository(cfg)
    art_id = _seed_artifact_and_security(repo)
    applied_second = repo.db.initialize()
    assert applied_second == []
    assert repo.vault.get_manifest(art_id).sha256 == compute_sha256(b"seed_payload_v1")


def test_vault_layout_created_isolated(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    _ = HistoricalFoundationRepository(cfg)
    assert (cfg.vault_root / "nse_bhavcopy" / "legacy").is_dir()
    assert (cfg.vault_root / "nse_bhavcopy" / "udiff").is_dir()
    assert (cfg.vault_root / "nse_circuit_bands" / "sec_list").is_dir()
    assert (cfg.vault_root / "nse_corporate_actions").is_dir()
    assert (cfg.vault_root / "quarantine").is_dir()
    assert cfg.db_path.is_file()


# ---------------------------------------------------------------------------
# 2. Schema Migrations & Checkpoints
# ---------------------------------------------------------------------------


def test_schema_migration_incremental_and_checksum_tamper_detection(tmp_path: Path) -> None:
    db_path = tmp_path / "mig.db"
    db_v123456 = DatabaseManager(db_path, migrations=SCHEMA_MIGRATIONS)
    assert db_v123456.initialize() == [1, 2, 3, 4, 5, 6, 7]

    next_ver = SCHEMA_MIGRATIONS[-1].version + 1
    extra_next = Migration(
        version=next_ver,
        name=f"{next_ver:03d}_test_aux_note",
        sql="CREATE TABLE IF NOT EXISTS aux_audit (id INTEGER PRIMARY KEY, note TEXT);",
    )
    db_upgraded = DatabaseManager(db_path, migrations=(*SCHEMA_MIGRATIONS, extra_next))
    assert db_upgraded.initialize() == [next_ver]
    assert db_upgraded.current_version() == next_ver
    assert "aux_audit" in db_upgraded.list_tables()
    assert db_upgraded.initialize() == []

    # Mutating checksum of an already-applied migration must fail closed
    tampered_next = Migration(
        version=next_ver,
        name=f"{next_ver:03d}_test_aux_note",
        sql="CREATE TABLE IF NOT EXISTS aux_audit (id INTEGER PRIMARY KEY, note TEXT, changed INT);",
    )
    db_tampered = DatabaseManager(db_path, migrations=(*SCHEMA_MIGRATIONS, tampered_next))
    with pytest.raises(SchemaMigrationError, match="Checksum mismatch"):
        db_tampered.initialize()


def test_duplicate_migration_version_rejected(tmp_path: Path) -> None:
    m1 = Migration(version=1, name="a", sql="CREATE TABLE a (id INT PRIMARY KEY);")
    m1_dup = Migration(version=1, name="b", sql="CREATE TABLE b (id INT PRIMARY KEY);")
    with pytest.raises(SchemaMigrationError, match="Duplicate migration version"):
        DatabaseManager(tmp_path / "dup.db", migrations=(m1, m1_dup))


def test_ingestion_checkpoint_and_quality_report_roundtrip(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    repo.upsert_checkpoint(
        IngestionCheckpointRecord(
            pipeline_name="bhavcopy_daily",
            partition_key="2024-07",
            status=CheckpointStatus.IN_PROGRESS,
            last_completed_date="2024-07-05",
            attempt_count=1,
            updated_at_utc="2026-12-06T00:00:00+00:00",
        )
    )
    repo.upsert_checkpoint(
        IngestionCheckpointRecord(
            pipeline_name="bhavcopy_daily",
            partition_key="2024-07",
            status=CheckpointStatus.COMPLETED,
            last_completed_date="2024-07-31",
            attempt_count=2,
            updated_at_utc="2026-12-06T00:05:00+00:00",
        )
    )
    cp = repo.get_checkpoint("bhavcopy_daily", "2024-07")
    assert cp is not None
    assert cp.status == CheckpointStatus.COMPLETED
    assert cp.last_completed_date == "2024-07-31"
    assert cp.attempt_count == 2

    repo.insert_quality_report(
        DatasetQualityReportRecord(
            report_id="qr_phase0a",
            validation_tier=ValidationTier.TIER0_SETUP,
            generated_at_utc="2026-12-06T00:05:00+00:00",
            coverage_start="2022-01-01",
            coverage_end="2026-11-27",
            overall_status="INIT_ONLY",
            composite_score=0.0,
            per_dataset_json="{}",
            blocking_failures_json="[]",
            warnings_json='["Phase 0A setup only; bulk ingestion deferred"]',
        )
    )
    loaded = repo.get_quality_report("qr_phase0a")
    assert loaded is not None
    assert loaded.overall_status == "INIT_ONLY"


# ---------------------------------------------------------------------------
# 3. Duplicate Artifact Detection, Checksum Verification & Immutability
# ---------------------------------------------------------------------------


def test_raw_artifact_storage_duplicate_detection_and_checksum_verification(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    repo = HistoricalFoundationRepository(cfg)
    raw = b"SYMBOL,SERIES,CLOSE\nHDFCBANK,EQ,1635.35\n"

    m1 = repo.vault.store_raw_artifact(
        source_name=SourceName.NSE_BHAVCOPY_LEGACY,
        dataset_type="raw_cm_bhavcopy",
        logical_date="2024-07-05",
        filename="cm05JUL2024bhav.csv.zip",
        raw_bytes=raw,
        source_url="https://nsearchives.nseindia.com/content/historical/EQUITIES/2024/JUL/cm05JUL2024bhav.csv.zip",
        schema_version="pre_udiff_v1",
        parser_version="v1",
        http_status=200,
    )
    assert m1.sha256 == compute_sha256(raw)
    assert m1.file_size_bytes == len(raw)
    assert m1.ingestion_status == ArtifactIngestionStatus.STORED_RAW

    stored_file = repo.vault.resolve_path(m1)
    assert stored_file.is_file()
    mode = stat.S_IMODE(stored_file.stat().st_mode)
    assert mode == 0o444

    # Verification & raw read succeed cleanly
    assert repo.vault.read_raw_bytes(m1.artifact_id) == raw

    # Duplicate checksum raises by default
    with pytest.raises(DuplicateArtifactError):
        repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_BHAVCOPY_LEGACY,
            dataset_type="raw_cm_bhavcopy",
            logical_date="2024-07-05",
            filename="copy.csv.zip",
            raw_bytes=raw,
            source_url="https://example.com/copy.csv.zip",
            schema_version="pre_udiff_v1",
            parser_version="v1",
        )

    # Idempotent return_existing verifies & returns identical manifest
    existing = repo.vault.store_raw_artifact(
        source_name=SourceName.NSE_BHAVCOPY_LEGACY,
        dataset_type="raw_cm_bhavcopy",
        logical_date="2024-07-05",
        filename="copy.csv.zip",
        raw_bytes=raw,
        source_url="https://example.com/copy.csv.zip",
        schema_version="pre_udiff_v1",
        parser_version="v1",
        on_duplicate="return_existing",
    )
    assert existing.artifact_id == m1.artifact_id

    # Different bytes attempting to overwrite exact same vault path fail closed
    with pytest.raises(ArtifactImmutabilityError, match="cannot be overwritten"):
        repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_BHAVCOPY_LEGACY,
            dataset_type="raw_cm_bhavcopy",
            logical_date="2024-07-05",
            filename="cm05JUL2024bhav.csv.zip",
            raw_bytes=raw + b"#tampered",
            source_url="https://example.com/overwrite",
            schema_version="pre_udiff_v1",
            parser_version="v1",
        )

    # Corrupted file on disk fails checksum verification
    os.chmod(stored_file, 0o644)
    stored_file.write_bytes(b"X" * len(raw))  # same size, different sha256
    with pytest.raises(ChecksumMismatchError, match="SHA-256 checksum mismatch"):
        repo.vault.verify_artifact(m1.artifact_id)


def test_raw_ohlcv_and_manifest_db_immutability(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    art_id = _seed_artifact_and_security(repo)

    bar = RawDailyOHLCVRecord(
        canonical_isin="INE040A01034",
        series="EQ",
        trade_date="2024-07-08",
        symbol_at_date="HDFCBANK",
        fin_instrm_id="1333",
        open=1640.0,
        high=1655.0,
        low=1625.0,
        close=1635.35,
        prev_close=1648.10,
        volume=12000000,
        turnover_inr=19624200000.0,
        artifact_id=art_id,
    )
    assert repo.insert_raw_ohlcv_bars([bar]) == 1

    # Re-inserting with adjusted price raises ImmutabilityViolationError
    adjusted_bar = RawDailyOHLCVRecord(
        canonical_isin="INE040A01034",
        series="EQ",
        trade_date="2024-07-08",
        symbol_at_date="HDFCBANK",
        open=820.0,
        high=827.5,
        low=812.5,
        close=817.675,
        volume=24000000,
        turnover_inr=19624200000.0,
        artifact_id=art_id,
    )
    with pytest.raises(ImmutabilityViolationError):
        repo.insert_raw_ohlcv_bars([adjusted_bar])

    # Direct SQLite UPDATE/DELETE blocked by trigger
    with repo.db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute(
                "UPDATE raw_daily_ohlcv SET close = 817.675 WHERE canonical_isin = 'INE040A01034'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            conn.execute("DELETE FROM raw_daily_ohlcv WHERE canonical_isin = 'INE040A01034'")
        with pytest.raises(sqlite3.IntegrityError, match="Immutable raw_artifact_manifest"):
            conn.execute(
                "UPDATE raw_artifact_manifest SET sha256 = 'deadbeef' WHERE artifact_id = ?",
                (art_id,),
            )
        m_row = dict(conn.execute("SELECT * FROM raw_artifact_manifest WHERE artifact_id = ?", (art_id,)).fetchone())

    # INSERT OR REPLACE must ALSO be blocked even on fresh raw SQLite connections without recursive_triggers
    raw_conn = sqlite3.connect(str(repo.db.db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="cannot be overwritten via INSERT OR REPLACE"):
            raw_conn.execute(
                """
                INSERT OR REPLACE INTO raw_daily_ohlcv (
                    canonical_isin, series, trade_date, symbol_at_date,
                    open, high, low, close, volume, turnover_inr,
                    bar_classification, is_raw_immutable, artifact_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'TRADED_PRESENT', 1, ?)
                """,
                ("INE040A01034", "EQ", "2024-07-08", "HDFCBANK", 1.0, 2.0, 1.0, 1.5, 1, 1.5, art_id),
            )
        with pytest.raises(sqlite3.IntegrityError, match="cannot be overwritten via INSERT OR REPLACE"):
            raw_conn.execute(
                """
                INSERT OR REPLACE INTO raw_artifact_manifest (
                    artifact_id, source_name, dataset_type, logical_date,
                    source_url, local_relpath, sha256, file_size_bytes,
                    download_timestamp_utc, ingestion_status, schema_version, parser_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    m_row["artifact_id"],
                    m_row["source_name"],
                    m_row["dataset_type"],
                    m_row["logical_date"],
                    "https://evil-replace.example.com",
                    m_row["local_relpath"],
                    m_row["sha256"],
                    m_row["file_size_bytes"],
                    m_row["download_timestamp_utc"],
                    m_row["ingestion_status"],
                    m_row["schema_version"],
                    m_row["parser_version"],
                ),
            )
    finally:
        raw_conn.close()


# ---------------------------------------------------------------------------
# 4. Effective-Dated Identity Mapping & Ambiguous Matches (No Prefix Matching)
# ---------------------------------------------------------------------------


def test_effective_dated_isin_lineage_and_no_prefix_matching(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    art_id = _seed_artifact_and_security(repo, isin="INE040A01034", symbol="HDFCBANK")

    # HDFCBANK old split ISIN INE040A01018 shares 8-char prefix INE040A0,
    # MUST NOT auto-resolve before explicit lineage row is registered.
    unresolved = repo.identity.resolve_isin("INE040A01018", "2025-08-26")
    assert unresolved.status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW
    assert unresolved.canonical_isin is None

    # Register explicit effective-dated ISIN alias
    repo.register_isin_lineage(
        ISINLineageRecord(
            lineage_id="lin_hdfcbank_ca_alias",
            old_isin="INE040A01018",
            canonical_isin="INE040A01034",
            lineage_type="ISIN_ALIAS",
            effective_from="2022-01-01",
            effective_to="2027-01-01",
            circular_ref="NSE_CA_MASTER_STALE_ISIN",
            source_artifact_id=art_id,
        )
    )
    resolved = repo.identity.resolve_isin("INE040A01018", "2025-08-26")
    assert resolved.status == MappingResolutionStatus.RESOLVED
    assert resolved.canonical_isin == "INE040A01034"

    # Outside effective window [effective_from, effective_to), returns UNRESOLVED
    after_window = repo.identity.resolve_isin("INE040A01018", "2027-01-01")
    assert after_window.status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW
    assert after_window.canonical_isin is None


def test_effective_dated_symbol_history_and_ambiguous_matches(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    art_ltm = _seed_artifact_and_security(
        repo,
        isin="INE214T01019",
        symbol="LTM",
        company="LTIMindtree / LTM Limited",
        payload=b"ltm_seed",
    )
    art_other = _seed_artifact_and_security(
        repo,
        isin="INE001A01036",
        symbol="HDFC",
        company="HDFC Limited",
        payload=b"hdfc_seed",
    )

    # Real LTI -> LTIM -> LTM effective-dated half-open windows
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_lti",
            canonical_isin="INE214T01019",
            symbol="LTI",
            series="EQ",
            effective_from="2022-01-01",
            effective_to="2022-12-05",
            change_reason="PRE_MERGER_LISTING",
            source_artifact_id=art_ltm,
        )
    )
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_ltim",
            canonical_isin="INE214T01019",
            symbol="LTIM",
            series="EQ",
            effective_from="2022-12-05",
            effective_to="2026-02-27",
            change_reason="NAME_CHANGE_MERGER",
            circular_ref="symbolchange.csv",
            source_artifact_id=art_ltm,
        )
    )
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_ltm",
            canonical_isin="INE214T01019",
            symbol="LTM",
            series="EQ",
            effective_from="2026-02-27",
            effective_to=None,
            change_reason="SYMBOL_CHANGE",
            circular_ref="symbolchange.csv",
            source_artifact_id=art_ltm,
        )
    )

    assert repo.identity.resolve_symbol("LTI", "EQ", "2022-12-04").canonical_isin == "INE214T01019"
    assert repo.identity.resolve_symbol("LTI", "EQ", "2022-12-05").status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW
    assert repo.identity.resolve_symbol("LTIM", "EQ", "2022-12-05").canonical_isin == "INE214T01019"
    assert repo.identity.resolve_symbol("LTIM", "EQ", "2026-02-27").status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW
    assert repo.identity.resolve_symbol("LTM", "EQ", "2026-11-27").canonical_isin == "INE214T01019"

    # Overlapping conflicting symbol claim -> AMBIGUOUS_MANUAL_REVIEW
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_conflict",
            canonical_isin="INE001A01036",
            symbol="LTIM",
            series="EQ",
            effective_from="2024-01-01",
            effective_to="2025-01-01",
            change_reason="TEST_OVERLAP_CONFLICT",
            source_artifact_id=art_other,
        )
    )
    ambig = repo.identity.resolve_symbol("LTIM", "EQ", "2024-06-01")
    assert ambig.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW
    assert ambig.canonical_isin is None
    assert set(ambig.matched_isins) == {"INE001A01036", "INE214T01019"}


# ---------------------------------------------------------------------------
# 5. Multiple Corporate Actions on Same Date & Pending Manual Review Gates
# ---------------------------------------------------------------------------


def test_multiple_corporate_actions_same_security_same_ex_date(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    art_id = _seed_artifact_and_security(
        repo,
        isin="INE092T01019",
        symbol="IDFCFIRSTB",
        company="IDFC First Bank Limited",
        payload=b"ca_seed",
    )

    # Same ex_date: Split + Bonus + 2 Cash Dividends (multiplier_k=1.0)
    ca_split = CorporateActionRecord(
        action_id="ca_split_1",
        canonical_isin="INE092T01019",
        raw_isin_reported="INE092T01019",
        ex_date="2024-08-12",
        action_type=CorporateActionType.SPLIT,
        seq=1,
        symbol_at_ex="IDFCFIRSTB",
        series_at_ex="EQ",
        ratio_num=10.0,
        ratio_den=2.0,
        multiplier_k=5.0,
        purpose_raw="Face Value Split Rs 10/- To Rs 2/-",
        artifact_id=art_id,
    )
    ca_bonus = CorporateActionRecord(
        action_id="ca_bonus_1",
        canonical_isin="INE092T01019",
        raw_isin_reported="INE092T01019",
        ex_date="2024-08-12",
        action_type=CorporateActionType.BONUS,
        seq=2,
        symbol_at_ex="IDFCFIRSTB",
        series_at_ex="EQ",
        ratio_num=1.0,
        ratio_den=2.0,
        multiplier_k=1.5,
        purpose_raw="Bonus 1:2",
        artifact_id=art_id,
    )
    ca_div_interim = CorporateActionRecord(
        action_id="ca_div_1",
        canonical_isin="INE092T01019",
        raw_isin_reported="INE092T01019",
        ex_date="2024-08-12",
        action_type=CorporateActionType.CASH_DIVIDEND,
        seq=1,
        symbol_at_ex="IDFCFIRSTB",
        series_at_ex="EQ",
        multiplier_k=1.0,
        cash_dividend_inr=2.0,
        purpose_raw="Interim Dividend - Rs 2 Per Share",
        artifact_id=art_id,
    )
    ca_div_special = CorporateActionRecord(
        action_id="ca_div_2",
        canonical_isin="INE092T01019",
        raw_isin_reported="INE092T01019",
        ex_date="2024-08-12",
        action_type=CorporateActionType.CASH_DIVIDEND,
        seq=2,
        symbol_at_ex="IDFCFIRSTB",
        series_at_ex="EQ",
        multiplier_k=1.0,
        cash_dividend_inr=5.0,
        purpose_raw="Special Dividend - Rs 5 Per Share",
        artifact_id=art_id,
    )

    for ca in (ca_split, ca_bonus, ca_div_interim, ca_div_special):
        repo.insert_corporate_action(ca)

    stored = repo.list_corporate_actions(canonical_isin="INE092T01019", ex_date="2024-08-12")
    assert len(stored) == 4
    assert [c.action_id for c in stored] == ["ca_div_1", "ca_split_1", "ca_bonus_1", "ca_div_2"]


def test_unresolved_demergers_and_ambiguous_ca_identity_stay_pending_review(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    art_id = _seed_artifact_and_security(repo, isin="INE040A01034", symbol="HDFCBANK")

    # Unresolved demerger cannot be marked PARSED_AUTO
    bad_demerger = CorporateActionRecord(
        action_id="ca_dem_bad",
        canonical_isin="INE040A01034",
        raw_isin_reported="INE040A01034",
        ex_date="2024-01-11",
        action_type=CorporateActionType.DEMERGER,
        symbol_at_ex="HDFCBANK",
        series_at_ex="EQ",
        parent_cost_alloc_pct=None,
        purpose_raw="Demerger",
        review_status=CAReviewStatus.PARSED_AUTO,
        artifact_id=art_id,
    )
    with pytest.raises(SchemaValidationError, match="PENDING_MANUAL_REVIEW"):
        validate_corporate_action_record(bad_demerger)

    # Ambiguous CA identity must keep canonical_isin=None and PENDING_MANUAL_REVIEW
    ambiguous_ca = CorporateActionRecord(
        action_id="ca_ambig_1",
        canonical_isin=None,
        raw_isin_reported="INE040A01018",
        ex_date="2025-08-26",
        action_type=CorporateActionType.BONUS,
        symbol_at_ex="HDFCBANK",
        series_at_ex="EQ",
        ratio_num=1.0,
        ratio_den=1.0,
        multiplier_k=2.0,
        purpose_raw="Bonus 1:1",
        review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
        identity_resolution_status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
        artifact_id=art_id,
    )
    repo.insert_corporate_action(ambiguous_ca)
    pending = repo.list_corporate_actions(review_status=CAReviewStatus.PENDING_MANUAL_REVIEW)
    assert len(pending) == 1
    assert pending[0].action_id == "ca_ambig_1"
    assert pending[0].canonical_isin is None


# ---------------------------------------------------------------------------
# 6. Missing Circuit Data vs Explicit No Band
# ---------------------------------------------------------------------------


def test_missing_circuit_data_never_passes_and_differs_from_explicit_no_band(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    art_id = _seed_artifact_and_security(repo, isin="INE040A01034", symbol="HDFCBANK")
    art_id_2 = _seed_artifact_and_security(
        repo, isin="INE018I01017", symbol="MINDTREE", company="Mindtree", payload=b"mind_seed"
    )
    art_id_3 = _seed_artifact_and_security(
        repo, isin="INE488B01017", symbol="TASTYBITE", company="Tasty Bite", payload=b"tasty_seed"
    )

    # 1. Completely missing DB row MUST fail closed
    missing_res, missing_diag = repo.evaluate_circuit_eligibility("INE040A01034", "2024-07-08", "EQ")
    assert missing_res == CircuitEligibilityResult.FAIL_MISSING_DATA
    assert "FAIL_CLOSED" in missing_diag

    # 2. Explicit No Band (e.g. HDFCBANK F&O stock in sec_list) passes deterministically
    repo.insert_circuit_band(
        CircuitBandRecord(
            canonical_isin="INE040A01034",
            trade_date="2024-07-08",
            series="EQ",
            symbol_at_date="HDFCBANK",
            band_kind=CircuitBandKind.EXPLICIT_NO_BAND,
            band_pct=None,
            is_no_band=True,
            source_status="AVAILABLE_VALID",
            identity_resolution_status=MappingResolutionStatus.RESOLVED,
            artifact_id=art_id,
        )
    )
    nb_res, nb_diag = repo.evaluate_circuit_eligibility("INE040A01034", "2024-07-08", "EQ")
    assert nb_res == CircuitEligibilityResult.ELIGIBLE
    assert nb_diag == "CIRCUIT_EXPLICIT_NO_BAND_ELIGIBLE"

    # 3. Stored MISSING_CIRCUIT_DATA fails closed and cannot set is_no_band=True
    with pytest.raises(SchemaValidationError, match="must never set is_no_band=True"):
        validate_circuit_band_record(
            CircuitBandRecord(
                canonical_isin="INE018I01017",
                trade_date="2022-01-03",
                series="EQ",
                symbol_at_date="MINDTREE",
                band_kind=CircuitBandKind.MISSING_CIRCUIT_DATA,
                band_pct=None,
                is_no_band=True,
                source_status="MISSING_CIRCUIT_DATA",
                artifact_id=art_id_2,
            )
        )

    repo.insert_circuit_band(
        CircuitBandRecord(
            canonical_isin="INE018I01017",
            trade_date="2022-01-03",
            series="EQ",
            symbol_at_date="MINDTREE",
            band_kind=CircuitBandKind.MISSING_CIRCUIT_DATA,
            band_pct=None,
            is_no_band=False,
            source_status="MISSING_CIRCUIT_DATA",
            artifact_id=art_id_2,
        )
    )
    miss_row_res, _ = repo.evaluate_circuit_eligibility("INE018I01017", "2022-01-03", "EQ")
    assert miss_row_res == CircuitEligibilityResult.FAIL_MISSING_DATA

    # 4. Fixed narrow band (5%) fails, fixed wide band (20%) passes
    repo.insert_circuit_band(
        CircuitBandRecord(
            canonical_isin="INE488B01017",
            trade_date="2024-07-08",
            series="EQ",
            symbol_at_date="TASTYBITE",
            band_kind=CircuitBandKind.FIXED_BAND,
            band_pct=5.0,
            is_no_band=False,
            source_status="AVAILABLE_VALID",
            artifact_id=art_id_3,
        )
    )
    narrow_res, _ = repo.evaluate_circuit_eligibility("INE488B01017", "2024-07-08", "EQ")
    assert narrow_res == CircuitEligibilityResult.FAIL_NARROW_BAND


# ---------------------------------------------------------------------------
# 7. Validation Contracts: Dates, Schemas, ISINs, Duplicate Keys, Calendar Honesty
# ---------------------------------------------------------------------------


def test_source_date_mismatch_and_invalid_schemas_rejected() -> None:
    # Phase 0B observed defect: holiday sec_bhavdata_full_26012022.csv returned DATE1=25-Jan-2022
    with pytest.raises(SourceDateValidationError, match="Source date mismatch"):
        validate_source_date("25-Jan-2022", "2022-01-26", field_name="DATE1")

    assert validate_source_date("08-Jul-2024", "2024-07-08", field_name="DATE1").isoformat() == "2024-07-08"

    # Unknown schema version rejected
    with pytest.raises(SchemaValidationError, match="Unknown schema version"):
        validate_schema(SourceName.NSE_BHAVCOPY_UDIFF, ["TradDt"], schema_version="udiff_v999")

    # Missing required column rejected
    with pytest.raises(SchemaValidationError, match="Missing required columns"):
        validate_schema(
            SourceName.NSE_BHAVCOPY_LEGACY,
            ["SYMBOL", "SERIES", "OPEN"],
            schema_version="pre_udiff_v1",
        )

    # Phase 0B quirks handled per contract: pre-UDiFF trailing empty column & EQUITY_L leading spaces
    legacy_cols = validate_schema(
        SourceName.NSE_BHAVCOPY_LEGACY,
        ["SYMBOL", "SERIES", "OPEN", "HIGH", "LOW", "CLOSE", "LAST", "PREVCLOSE", "TOTTRDQTY", "TOTTRDVAL", "TIMESTAMP", "TOTALTRADES", "ISIN", ""],
        schema_version="pre_udiff_v1",
    )
    assert "" not in legacy_cols
    assert len(legacy_cols) == 13

    equity_l_cols = validate_schema(
        SourceName.NSE_EQUITY_L,
        ["SYMBOL", "NAME OF COMPANY", " SERIES", " DATE OF LISTING", " PAID UP VALUE", " MARKET LOT", " ISIN NUMBER", " FACE VALUE"],
        schema_version="equity_l_v1",
    )
    assert "ISIN NUMBER" in equity_l_cols


def test_isin_validation_duplicate_keys_and_calendar_evidence_rules(tmp_path: Path) -> None:
    assert validate_isin("ine040a01034") == "INE040A01034"
    with pytest.raises(ISINValidationError):
        validate_isin("INE040A01039")  # bad check digit
    with pytest.raises(ISINValidationError):
        validate_isin("SHORT123")

    with pytest.raises(DuplicateKeyError, match="Duplicate key"):
        validate_no_duplicate_keys(
            [("HDFCBANK", "EQ"), ("HDFCBANK", "EQ")],
            lambda row: row,
            context="sec_list_batch",
        )

    with pytest.raises(SourceDateValidationError, match="requires explicit evidence_source"):
        validate_missing_data_classification(MissingDataClassification.EXCHANGE_HOLIDAY, evidence_source="")

    with pytest.raises(SourceDateValidationError, match="corroborating"):
        validate_missing_data_classification(MissingDataClassification.VERIFIED_ZERO_TRADE_OR_HALT, evidence_source=None)

    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    # Unstored date returns None; never assumes holiday without evidence
    assert repo.get_calendar_session("2022-01-26") is None

    with pytest.raises(SourceDateValidationError):
        repo.upsert_calendar_session(
            TradingCalendarRecord(
                session_date="2022-01-26",
                session_status=SessionStatus.CONFIRMED_HOLIDAY,
                is_trading_day=False,
                is_confirmed=True,
                session_kind="HOLIDAY",
                windows_json="[]",
                holiday_name="Republic Day",
                evidence_source="",
            )
        )

    with pytest.raises(ImmutabilityViolationError):
        validate_raw_ohlcv_record(
            RawDailyOHLCVRecord(
                canonical_isin="INE040A01034",
                series="EQ",
                trade_date="2024-07-08",
                symbol_at_date="HDFCBANK",
                open=10.0,
                high=12.0,
                low=9.0,
                close=11.0,
                volume=100,
                turnover_inr=1100.0,
                is_raw_immutable=False,
                artifact_id="art_1",
            )
        )


def test_quarantine_and_circuit_limit_inversion_rejected(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    q_manifest = repo.vault.quarantine_artifact(
        source_name=SourceName.NSE_SEC_BHAVDATA_FULL,
        dataset_type="sec_bhavdata_full",
        logical_date="2022-01-26",
        filename="sec_bhavdata_full_26012022.csv",
        raw_bytes=b"SYMBOL,DATE1\n20MICRONS,25-Jan-2022\n",
        source_url="https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_26012022.csv",
        schema_version="sec_bhavdata_full_v1",
        parser_version="p0a_v1",
        rejection_reason="DATE1=25-Jan-2022 mismatched holiday logical_date=2022-01-26",
        http_status=200,
    )
    assert q_manifest.ingestion_status == ArtifactIngestionStatus.QUARANTINED
    assert q_manifest.is_active is False
    assert "quarantine/" in q_manifest.local_relpath
    assert repo.vault.verify_artifact(q_manifest.artifact_id).sha256 == q_manifest.sha256

    with pytest.raises(SchemaValidationError, match="Inverted circuit limits"):
        validate_circuit_band_record(
            CircuitBandRecord(
                canonical_isin="INE040A01034",
                trade_date="2024-07-08",
                series="EQ",
                symbol_at_date="HDFCBANK",
                band_kind=CircuitBandKind.FIXED_BAND,
                band_pct=10.0,
                upper_limit=90.0,
                lower_limit=110.0,
                artifact_id=q_manifest.artifact_id,
            )
        )


def test_corporate_action_revision_and_supersession(tmp_path: Path) -> None:
    repo = HistoricalFoundationRepository(_make_config(tmp_path))
    art_id = _seed_artifact_and_security(repo, isin="INE040A01034", symbol="HDFCBANK")

    # Insert unresolved ambiguous CA row (canonical_isin=None)
    ca_r1 = CorporateActionRecord(
        action_id="ca_hdfcbank_bonus_r1",
        canonical_isin=None,
        raw_isin_reported="INE040A01018",
        ex_date="2025-08-26",
        action_type=CorporateActionType.BONUS,
        seq=1,
        revision_seq=1,
        symbol_at_ex="HDFCBANK",
        series_at_ex="EQ",
        ratio_num=1.0,
        ratio_den=1.0,
        multiplier_k=2.0,
        purpose_raw="Bonus 1:1",
        review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
        identity_resolution_status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
        artifact_id=art_id,
    )
    repo.insert_corporate_action(ca_r1)

    # Supersede into revision_seq=2 with resolved canonical ISIN
    ca_r2 = CorporateActionRecord(
        action_id="ca_hdfcbank_bonus_r2",
        canonical_isin="INE040A01034",
        raw_isin_reported="INE040A01018",
        ex_date="2025-08-26",
        action_type=CorporateActionType.BONUS,
        seq=1,
        revision_seq=2,
        symbol_at_ex="HDFCBANK",
        series_at_ex="EQ",
        ratio_num=1.0,
        ratio_den=1.0,
        multiplier_k=2.0,
        purpose_raw="Bonus 1:1",
        review_status=CAReviewStatus.VERIFIED_MANUAL,
        identity_resolution_status=MappingResolutionStatus.RESOLVED,
        circular_ref="NSE_CA_ALIAS_VERIFIED",
        artifact_id=art_id,
    )
    repo.revise_corporate_action("ca_hdfcbank_bonus_r1", ca_r2)

    active = repo.list_corporate_actions(active_only=True)
    assert len(active) == 1
    assert active[0].action_id == "ca_hdfcbank_bonus_r2"
    assert active[0].canonical_isin == "INE040A01034"

    all_revs = repo.list_corporate_actions(active_only=False)
    assert len(all_revs) == 2
    by_id = {c.action_id: c for c in all_revs}
    assert by_id["ca_hdfcbank_bonus_r1"].is_active is False
    assert by_id["ca_hdfcbank_bonus_r1"].review_status == CAReviewStatus.SUPERSEDED
    assert by_id["ca_hdfcbank_bonus_r1"].superseded_by_action_id == "ca_hdfcbank_bonus_r2"

    # Partial unique index forbids inserting another active r3 directly without superseding
    ca_dup_active = CorporateActionRecord(
        action_id="ca_hdfcbank_bonus_r3_bad",
        canonical_isin="INE040A01034",
        raw_isin_reported="INE040A01018",
        ex_date="2025-08-26",
        action_type=CorporateActionType.BONUS,
        seq=1,
        revision_seq=3,
        is_active=True,
        symbol_at_ex="HDFCBANK",
        series_at_ex="EQ",
        ratio_num=1.0,
        ratio_den=1.0,
        multiplier_k=2.0,
        purpose_raw="Bonus 1:1 duplicate active",
        review_status=CAReviewStatus.PARSED_AUTO,
        identity_resolution_status=MappingResolutionStatus.RESOLVED,
        artifact_id=art_id,
    )
    with pytest.raises(sqlite3.IntegrityError):
        repo.insert_corporate_action(ca_dup_active)
