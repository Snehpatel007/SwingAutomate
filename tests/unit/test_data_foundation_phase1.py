"""Unit tests for Phase 1 — Historical Security Master, Identity Lineage & Trading Calendar."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import stat
import zipfile

import pytest

from swing_automate.data_foundation import (
    BarSessionClassifier,
    CumulativeSecurityMasterBuilder,
    DataFoundationConfig,
    HistoricalFoundationRepository,
    ISINLineageRecord,
    ISINStatus,
    MappingResolutionStatus,
    MissingDataClassification,
    Phase1QualityReporter,
    SessionStatus,
    SourceDateValidationError,
    SourceName,
    SymbolHistoryRecord,
    TradingCalendarBuilder,
    VerifiedHolidayCircular,
    ExchangeSpecialSessionRecord,
)


def _zip_csv(member_name: str, csv_body: str) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member_name, csv_body.encode("utf-8"))
    return buf.getvalue()


def _legacy_bhav_csv(timestamp_str: str, rows: list[tuple[str, str, str, str]]) -> str:
    """Build valid Pre-UDiFF Bhavcopy CSV (including trailing comma quirk observed in Phase 0B)."""
    header = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
    body = []
    for sym, ser, close_px, isin in rows:
        body.append(
            f"{sym},{ser},{close_px},{close_px},{close_px},{close_px},{close_px},{close_px},1000,100000,{timestamp_str},10,{isin},"
        )
    return header + "\n".join(body) + "\n"


def _udiff_bhav_csv(trad_dt: str, rows: list[tuple[str, str, str, str, str, str]]) -> str:
    """Build valid UDiFF CM Bhavcopy CSV matching Phase 0B 34-column structure."""
    cols = [
        "TradDt", "BizDt", "Sgmt", "Src", "FinInstrmTp", "FinInstrmId", "ISIN", "TckrSymb",
        "SctySrs", "XpryDt", "FininstrmActlXpryDt", "StrkPric", "OptnTp", "FinInstrmNm",
        "OpnPric", "HghPric", "LwPric", "ClsPric", "LastPric", "PrvsClsgPric",
        "UndrlygPric", "SttlmPric", "OpnIntrst", "ChngInOpnIntrst", "TtlTradgVol",
        "TtlTrfVal", "TtlNbOfTxsExctd", "SsnId", "NewBrdLotQty", "Rmks",
        "Rsvd1", "Rsvd2", "Rsvd3", "Rsvd4",
    ]
    lines = [",".join(cols)]
    for sym, ser, close_px, isin, fin_id, nm in rows:
        vals = [
            trad_dt, trad_dt, "CM", "NSE", "STK", fin_id, isin, sym,
            ser, "", "", "", "", nm,
            close_px, close_px, close_px, close_px, close_px, close_px,
            "", close_px, "", "", "1000",
            "100000.00", "10", "F1", "1", "",
            "", "", "", "",
        ]
        lines.append(",".join(vals))
    return "\n".join(lines) + "\n"


def _make_cfg(tmp_path: Path) -> DataFoundationConfig:
    return DataFoundationConfig(
        vault_root=tmp_path / "vault",
        db_path=tmp_path / "historical_foundation.db",
    )


def test_phase1_cumulative_security_master_mergers_and_symbol_lineage(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    repo = HistoricalFoundationRepository(cfg)
    builder = CumulativeSecurityMasterBuilder(repo)

    # 1. Pre-UDiFF 2022-01-03: HDFC, HDFCBANK, IDFC, IDFCFIRSTB, MINDTREE, LTI
    bhav_2022 = _zip_csv(
        "cm03JAN2022bhav.csv",
        _legacy_bhav_csv(
            "03-JAN-2022",
            [
                ("HDFC", "EQ", "2636.4", "INE001A01036"),
                ("HDFCBANK", "EQ", "1519.65", "INE040A01034"),
                ("IDFC", "EQ", "63.85", "INE043D01016"),
                ("IDFCFIRSTB", "EQ", "49.65", "INE092T01019"),
                ("MINDTREE", "EQ", "4842.05", "INE018I01017"),
                ("LTI", "EQ", "7532.85", "INE214T01019"),
            ],
        ),
    )
    s1 = builder.ingest_bhavcopy_bytes(
        raw_bytes=bhav_2022,
        logical_date="2022-01-03",
        filename="cm03JAN2022bhav.csv.zip",
        source_url="https://nsearchives.nseindia.com/content/historical/EQUITIES/2022/JAN/cm03JAN2022bhav.csv.zip",
    )
    assert s1.unique_isins == 6

    # 2. Pre-UDiFF 2023-06-15: MINDTREE merged/gone, LTI -> LTIM, HDFC & IDFC still present
    bhav_2023 = _zip_csv(
        "cm15JUN2023bhav.csv",
        _legacy_bhav_csv(
            "15-JUN-2023",
            [
                ("HDFC", "EQ", "2620.15", "INE001A01036"),
                ("HDFCBANK", "EQ", "1582.05", "INE040A01034"),
                ("IDFC", "EQ", "105.6", "INE043D01016"),
                ("IDFCFIRSTB", "EQ", "79.0", "INE092T01019"),
                ("LTIM", "EQ", "4971.15", "INE214T01019"),
            ],
        ),
    )
    builder.ingest_bhavcopy_bytes(
        raw_bytes=bhav_2023,
        logical_date="2023-06-15",
        filename="cm15JUN2023bhav.csv.zip",
        source_url="https://nsearchives.nseindia.com/content/historical/EQUITIES/2023/JUN/cm15JUN2023bhav.csv.zip",
    )

    # 3. UDiFF 2024-07-08: HDFC merged/gone, IDFC still trading
    bhav_2024 = _zip_csv(
        "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv",
        _udiff_bhav_csv(
            "2024-07-08",
            [
                ("HDFCBANK", "EQ", "1635.35", "INE040A01034", "1333", "HDFC BANK LTD"),
                ("IDFC", "EQ", "119.20", "INE043D01016", "11957", "IDFC LTD"),
                ("IDFCFIRSTB", "EQ", "79.76", "INE092T01019", "11184", "IDFC FIRST BANK LTD"),
                ("LTIM", "EQ", "5389.70", "INE214T01019", "17818", "LTIMINDTREE LTD"),
            ],
        ),
    )
    builder.ingest_bhavcopy_bytes(
        raw_bytes=bhav_2024,
        logical_date="2024-07-08",
        filename="BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip",
        source_url="https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip",
    )

    # 4. UDiFF 2026-11-27: IDFC gone, LTIM renamed -> LTM
    bhav_2026 = _zip_csv(
        "BhavCopy_NSE_CM_0_0_0_20261127_F_0000.csv",
        _udiff_bhav_csv(
            "2026-11-27",
            [
                ("HDFCBANK", "EQ", "857.25", "INE040A01034", "1333", "HDFC BANK LTD"),
                ("IDFCFIRSTB", "EQ", "86.80", "INE092T01019", "11184", "IDFC FIRST BANK LTD"),
                ("LTM", "EQ", "4320.00", "INE214T01019", "17818", "LTM LTD"),
            ],
        ),
    )
    builder.ingest_bhavcopy_bytes(
        raw_bytes=bhav_2026,
        logical_date="2026-11-27",
        filename="BhavCopy_NSE_CM_0_0_0_20261127_F_0000.csv.zip",
        source_url="https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261127_F_0000.csv.zip",
    )

    # Phase 1 strict boundary: raw_daily_ohlcv MUST remain untouched (0 rows)
    with repo.db.connect() as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM raw_daily_ohlcv").fetchone()[0]) == 0

    # 5. EQUITY_L.csv omits merged/delisted securities; MUST NOT delete HDFC, IDFC, MINDTREE!
    equity_l_bytes = (
        "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
        "HDFCBANK,HDFC Bank Limited,EQ,08-NOV-1995,1,1,INE040A01034,1\n"
        "IDFCFIRSTB,IDFC First Bank Limited,EQ,06-NOV-2015,10,1,INE092T01019,10\n"
        "LTM,LTM Limited,EQ,21-JUL-2016,1,1,INE214T01019,1\n"
    ).encode("utf-8")
    _, eq_cnt = builder.ingest_equity_l_bytes(raw_bytes=equity_l_bytes, logical_date="2026-11-27")
    assert eq_cnt == 3
    assert repo.get_security_master("INE001A01036") is not None  # HDFC preserved
    assert repo.get_security_master("INE043D01016") is not None  # IDFC preserved
    assert repo.get_security_master("INE018I01017") is not None  # MINDTREE preserved

    # 6. symbolchange.csv processed as supporting evidence ONLY
    symchg_bytes = (
        "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
        "LTIMindtree Limited,LTI,LTIM,05-DEC-2022\n"
        "LTM Limited,LTIM,LTM,27-FEB-2026\n"
        "IDFC First Bank Limited,IDFCBANK,IDFCFIRSTB,16-JAN-2019\n"
        "Unmatched Debt Security,780LTFL30,799LTFL30,19-FEB-2025\n"
    ).encode("utf-8")
    sc_sum = builder.ingest_symbolchange_bytes(raw_bytes=symchg_bytes, logical_date="2026-11-27")
    assert sc_sum.corroborated_transitions == 2
    assert sc_sum.pre_coverage_corroborated == 1
    assert sc_sum.unresolved_rows == 1  # 780LTFL30 never fabricated!

    # Effective-dated symbol resolution on LTI -> LTIM -> LTM transitions
    assert repo.identity.resolve_symbol("LTI", "EQ", "2022-12-04").canonical_isin == "INE214T01019"
    assert repo.identity.resolve_symbol("LTI", "EQ", "2022-12-05").status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW
    assert repo.identity.resolve_symbol("LTIM", "EQ", "2022-12-05").canonical_isin == "INE214T01019"
    assert repo.identity.resolve_symbol("LTIM", "EQ", "2026-02-26").canonical_isin == "INE214T01019"
    assert repo.identity.resolve_symbol("LTIM", "EQ", "2026-02-27").status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW
    assert repo.identity.resolve_symbol("LTM", "EQ", "2026-02-27").canonical_isin == "INE214T01019"

    # Unmatched symbolchange row recorded explicitly in identity_resolution_exceptions
    unmatched = repo.list_identity_exceptions(resolution_status="UNRESOLVED", exception_kind="SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER")
    assert len(unmatched) == 1
    assert unmatched[0].symbol == "780LTFL30->799LTFL30"

    # 7. Audit unexplained exits BEFORE verified merger circulars -> flags HDFC, IDFC, MINDTREE transparently
    exits = builder.audit_unexplained_equity_exits(latest_bhav_date="2026-11-27")
    assert exits == 3

    # 8. delisted.csv CP1252 decoding & no ISIN fabrication for legacy pre-coverage delistings
    delisted_bytes = (
        "Symbol,Company,Delisted Date,Type of Delisting,,,,,\n"
        "HEXAWARE,Hexaware\xa0Technologies Limited,09-Nov-20,Voluntary Delisting ,,,,,\n"
    ).encode("cp1252")
    del_sum = builder.ingest_delisted_bytes(raw_bytes=delisted_bytes, logical_date="2026-11-27")
    assert del_sum.matched_delisted == 0
    assert del_sum.unmatched_informational_rows == 1

    # 9. Apply verified merger transition (HDFC -> HDFCBANK) & verify pre/post merger lookups
    art_id = s1.artifact_id
    builder.apply_verified_merger_or_delisting(
        extinct_isin="INE001A01036",
        effective_exit_date="2023-07-13",
        exit_reason="MERGER",
        successor_isin="INE040A01034",
        circular_ref="HDFC_HDFCBANK_MERGER_2023",
        artifact_id=art_id,
    )
    hdfc = repo.get_security_master("INE001A01036")
    assert hdfc is not None
    assert hdfc.isin_status == ISINStatus.MERGED_EXTINCT
    assert hdfc.successor_isin == "INE040A01034"
    assert repo.identity.resolve_symbol("HDFC", "EQ", "2023-07-12").canonical_isin == "INE001A01036"
    assert repo.identity.resolve_symbol("HDFC", "EQ", "2023-07-13").status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW

    # Repeat ingestion of same files MUST be strictly idempotent & keep vault read-only
    s1_repeat = builder.ingest_bhavcopy_bytes(
        raw_bytes=bhav_2022,
        logical_date="2022-01-03",
        filename="cm03JAN2022bhav.csv.zip",
        source_url="https://nsearchives.nseindia.com/content/historical/EQUITIES/2022/JAN/cm03JAN2022bhav.csv.zip",
    )
    assert s1_repeat.artifact_id == s1.artifact_id
    manifest = repo.vault.get_manifest(s1.artifact_id)
    assert stat.S_IMODE(repo.vault.resolve_path(manifest).stat().st_mode) == 0o444


def test_phase1_overlapping_ambiguous_identity_claims_and_corrupted_bhavcopy_quarantine(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    repo = HistoricalFoundationRepository(cfg)
    builder = CumulativeSecurityMasterBuilder(repo)

    # Bhavcopy whose internal TIMESTAMP mismatches logical_date MUST be quarantined & fail closed
    stale_bhav = _zip_csv(
        "cm26JAN2022bhav.csv",
        _legacy_bhav_csv("25-JAN-2022", [("HDFCBANK", "EQ", "1500.0", "INE040A01034")]),
    )
    with pytest.raises(SourceDateValidationError):
        builder.ingest_bhavcopy_bytes(
            raw_bytes=stale_bhav,
            logical_date="2022-01-26",
            filename="cm26JAN2022bhav.csv.zip",
            source_url="https://example.com/cm26JAN2022bhav.csv.zip",
        )
    # Quarantine artifact recorded, security_master stays empty
    with repo.db.connect() as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0]) == 0
        assert int(conn.execute("SELECT COUNT(*) FROM raw_artifact_manifest WHERE ingestion_status = 'QUARANTINED'").fetchone()[0]) == 1

    # Conflicting two distinct ISINs claiming identical symbol 'HDFCBANK' EQ on same date
    conflicting_bhav = _zip_csv(
        "cm03JAN2022bhav.csv",
        _legacy_bhav_csv(
            "03-JAN-2022",
            [
                ("HDFCBANK", "EQ", "1519.65", "INE040A01034"),
                ("HDFCBANK", "EQ", "1519.65", "INE001A01036"),
            ],
        ),
    )
    summary = builder.ingest_bhavcopy_bytes(
        raw_bytes=conflicting_bhav,
        logical_date="2022-01-03",
        filename="cm03JAN2022bhav.csv.zip",
        source_url="https://example.com/cm03JAN2022bhav.csv.zip",
    )
    assert summary.ambiguous_symbol_claims >= 1
    ambig = repo.identity.resolve_symbol("HDFCBANK", "EQ", "2022-01-03")
    assert ambig.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW
    assert ambig.canonical_isin is None


def test_phase1_trading_calendar_classification_and_missing_honesty(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    repo = HistoricalFoundationRepository(cfg)
    sec_builder = CumulativeSecurityMasterBuilder(repo)

    # Seed HDFCBANK (listed 1995) and IDFC (merged 2024-10-01)
    bhav = _zip_csv(
        "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv",
        _udiff_bhav_csv(
            "2024-07-08",
            [
                ("HDFCBANK", "EQ", "1635.35", "INE040A01034", "1333", "HDFC BANK LTD"),
                ("IDFC", "EQ", "119.20", "INE043D01016", "11957", "IDFC LTD"),
            ],
        ),
    )
    s_bhav = sec_builder.ingest_bhavcopy_bytes(
        raw_bytes=bhav,
        logical_date="2024-07-08",
        filename="BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip",
        source_url="https://example.com/20240708.zip",
    )
    sec_builder.apply_verified_merger_or_delisting(
        extinct_isin="INE043D01016",
        effective_exit_date="2024-10-01",
        exit_reason="MERGER",
        successor_isin=None,
        circular_ref="IDFC_MERGER_2024",
        artifact_id=s_bhav.artifact_id,
    )

    cal_builder = TradingCalendarBuilder(repo)
    # Index evidence proves 2026-02-16 TRADED and 2026-02-01 (Sun) held special session,
    # while 2026-01-15 (Thu) and 2022-03-01 (Tue) are absent from trading evidence.
    index_json = json.dumps([
        {"HistoricalDate": "08 Jul 2024", "CLOSE": "24320.55"},
        {"HistoricalDate": "09 Jul 2024", "CLOSE": "24433.20"},
        {"HistoricalDate": "01 Feb 2026", "CLOSE": "25000.00"},
        {"HistoricalDate": "16 Feb 2026", "CLOSE": "25200.00"},
    ]).encode("utf-8")
    cal_builder.ingest_nifty_index_sessions_json(
        raw_bytes=index_json,
        logical_date="2026-02-16",
    )

    holiday_master = json.dumps({
        "CM": [
            {"Sr_no": 1, "tradingDate": "15-Jan-2026", "description": "Municipal Corporation Election - Maharashtra"},
            {"Sr_no": 2, "tradingDate": "26-Jan-2026", "description": "Republic Day"},
            {"Sr_no": 3, "tradingDate": "15-Feb-2026", "description": "Mahashivratri"},
        ]
    }).encode("utf-8")
    cal_builder.ingest_nse_holiday_master_json(raw_bytes=holiday_master, logical_date="2026-02-16")

    # Deliberately supply a stale circular claiming 2026-02-16 was a holiday -> trading proof must win!
    cal_builder.register_verified_holiday_circulars([
        VerifiedHolidayCircular(
            holiday_date="2026-02-16",
            holiday_name="Stale Static Mahashivratri",
            evidence_source="M1_STALE_CALENDAR",
            circular_ref="M1_STATIC",
        )
    ])

    summary = cal_builder.build_calendar(start_date="2024-07-08", end_date="2026-02-16")
    assert summary.exceptional_trading == 1  # 2026-02-01 (Sun)
    assert len(summary.discrepancy_warnings) == 1  # 2026-02-16 trading proof superseded M1 stale holiday
    assert (
        summary.confirmed_trading
        + summary.exceptional_trading
        + summary.confirmed_holidays
        + summary.weekends
        + summary.unconfirmed_unknown_weekdays
        == summary.total_days
    )

    # Repeat build_calendar MUST be strictly idempotent including NULL-ISIN exchange_special_sessions
    summary_repeat = cal_builder.build_calendar(start_date="2024-07-08", end_date="2026-02-16")
    assert summary_repeat == summary

    assert repo.get_calendar_session("2026-02-16").session_status == SessionStatus.CONFIRMED_TRADING
    assert repo.get_calendar_session("2026-01-15").session_status == SessionStatus.CONFIRMED_HOLIDAY
    # Weekday 2024-07-10 lacks BOTH trading evidence AND holiday circular -> MUST stay UNCONFIRMED_UNKNOWN
    unconf = repo.get_calendar_session("2024-07-10")
    assert unconf is not None
    assert unconf.session_status == SessionStatus.UNCONFIRMED_UNKNOWN
    assert unconf.is_confirmed is False

    # Classify sessions strictly without fabricating halts or holidays
    classifier = BarSessionClassifier(repo)
    assert classifier.classify_security_session(
        canonical_isin="INE040A01034",
        target_date="2026-01-15",
        has_exchange_bhavcopy_for_date=False,
    ) == MissingDataClassification.EXCHANGE_HOLIDAY

    assert classifier.classify_security_session(
        canonical_isin="INE043D01016",
        target_date="2026-02-16",
        has_exchange_bhavcopy_for_date=True,
    ) == MissingDataClassification.OUTSIDE_LISTING_SPAN  # IDFC post-2024-10-01 merger

    assert classifier.classify_security_session(
        canonical_isin="INE040A01034",
        target_date="2024-07-08",
        has_exchange_bhavcopy_for_date=True,
        bhavcopy_row_volume=1000,
    ) == MissingDataClassification.TRADED_PRESENT

    # Missing row on confirmed trading day without halt circular -> MISSING_EXCHANGE_SOURCE (NEVER zero-trade!)
    assert classifier.classify_security_session(
        canonical_isin="INE040A01034",
        target_date="2024-07-09",
        has_exchange_bhavcopy_for_date=True,
        bhavcopy_row_volume=None,
    ) == MissingDataClassification.MISSING_EXCHANGE_SOURCE

    # Same confirmed trading day WITH verified suspension circular -> VERIFIED_ZERO_TRADE_OR_HALT
    repo.upsert_special_session(
        ExchangeSpecialSessionRecord(
            session_id="halt_20240709_hdfcbank",
            canonical_isin="INE040A01034",
            session_date="2024-07-09",
            event_type="SUSPENSION_CIRCULAR",
            halt_reason="Verified exchange trading halt",
            circular_ref="NSE_CIRC_TEST_01",
            artifact_id=s_bhav.artifact_id,
        )
    )
    assert classifier.classify_security_session(
        canonical_isin="INE040A01034",
        target_date="2024-07-09",
        has_exchange_bhavcopy_for_date=True,
        bhavcopy_row_volume=None,
    ) == MissingDataClassification.VERIFIED_ZERO_TRADE_OR_HALT

    # Missing weekday (UNCONFIRMED_UNKNOWN calendar) NEVER classifies as EXCHANGE_HOLIDAY
    assert classifier.classify_security_session(
        canonical_isin="INE040A01034",
        target_date="2024-07-10",
        has_exchange_bhavcopy_for_date=False,
    ) == MissingDataClassification.UNEXPLAINED_MISSING

    # Phase 1 Quality Report records counts + unresolved exceptions transparently
    md_path = tmp_path / "p1_report.md"
    json_path = tmp_path / "p1_report.json"
    reporter = Phase1QualityReporter(repo)
    qres = reporter.generate_report(
        coverage_start="2024-07-08",
        coverage_end="2026-02-16",
        markdown_output_path=md_path,
        json_output_path=json_path,
    )
    assert qres.report_record.overall_status == "PASS"
    assert "2024-07-10" in qres.unresolved_calendar_dates
    assert md_path.is_file() and json_path.is_file()


def test_phase1_sequential_isin_migration_closes_old_interval_cleanly(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    repo = HistoricalFoundationRepository(cfg)
    builder = CumulativeSecurityMasterBuilder(repo)

    # First Bhavcopy: AMIORG EQ under pre-split ISIN INE00FF01017
    b1 = _zip_csv(
        "cm05JUL2024bhav.csv",
        _legacy_bhav_csv("05-JUL-2024", [("AMIORG", "EQ", "1300.0", "INE00FF01017")]),
    )
    builder.ingest_bhavcopy_bytes(
        raw_bytes=b1,
        logical_date="2024-07-05",
        filename="cm05JUL2024bhav.csv.zip",
        source_url="https://example.com/20240705.zip",
    )

    # Later Bhavcopy: AMIORG EQ migrated cleanly to INE00FF01025
    b2 = _zip_csv(
        "BhavCopy_NSE_CM_0_0_0_20250515_F_0000.csv",
        _udiff_bhav_csv("2025-05-15", [("AMIORG", "EQ", "1100.0", "INE00FF01025", "9999", "AMI ORGANICS LTD")]),
    )
    s2 = builder.ingest_bhavcopy_bytes(
        raw_bytes=b2,
        logical_date="2025-05-15",
        filename="BhavCopy_NSE_CM_0_0_0_20250515_F_0000.csv.zip",
        source_url="https://example.com/20250515.zip",
    )
    assert s2.ambiguous_symbol_claims == 0

    assert repo.identity.resolve_symbol("AMIORG", "EQ", "2025-05-14").canonical_isin == "INE00FF01017"
    assert repo.identity.resolve_symbol("AMIORG", "EQ", "2025-05-15").canonical_isin == "INE00FF01025"

    old_sec = repo.get_security_master("INE00FF01017")
    assert old_sec is not None
    assert old_sec.isin_status == ISINStatus.MIGRATED_SUPERSEDED
    assert old_sec.successor_isin == "INE00FF01025"

    qres = Phase1QualityReporter(repo).generate_report(
        coverage_start="2024-07-05",
        coverage_end="2025-05-15",
    )
    assert qres.summary["security_master"]["overlapping_symbol_series_conflicts"] == 0
    assert qres.report_record.overall_status == "PASS"
