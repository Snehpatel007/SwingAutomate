"""Phase 2 unit & adversarial tests for Historical Raw OHLCV & Delivery Ingestion."""

from __future__ import annotations

from datetime import date
import io
from pathlib import Path
import sqlite3
import zipfile

import pytest

from swing_automate.data_foundation import (
    DataFoundationConfig,
    DeliveryStatus,
    HistoricalFoundationRepository,
    ISINLineageRecord,
    ISINStatus,
    ImmutabilityViolationError,
    MappingResolutionStatus,
    MissingDataClassification,
    NseArchiveHttpFetcher,
    Phase2BackfillRunner,
    Phase2QualityReporter,
    RawOHLCVAndDeliveryIngestor,
    SecurityMasterRecord,
    SessionStatus,
    SourceName,
    SymbolHistoryRecord,
    TradingCalendarRecord,
    build_cm_bhavcopy_url,
    build_sec_bhavdata_full_url,
)
from swing_automate.data_foundation.nse_http_fetcher import HttpFetchResponse


def _make_repo(tmp_path: Path) -> HistoricalFoundationRepository:
    cfg = DataFoundationConfig(
        db_path=tmp_path / "db" / "historical_foundation.db",
        vault_root=tmp_path / "vault",
    )
    return HistoricalFoundationRepository(cfg)


def _zip_csv(csv_name: str, csv_body: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(csv_name, csv_body.encode("utf-8"))
    return buf.getvalue()


def _seed_calendar(repo: HistoricalFoundationRepository) -> None:
    rows = [
        TradingCalendarRecord(
            session_date="2022-01-25",
            session_status=SessionStatus.CONFIRMED_TRADING,
            is_trading_day=True,
            is_confirmed=True,
            session_kind="REGULAR",
            windows_json="[]",
            evidence_source="NIFTY50_INDEX_OHLC",
        ),
        TradingCalendarRecord(
            session_date="2022-01-26",
            session_status=SessionStatus.CONFIRMED_HOLIDAY,
            is_trading_day=False,
            is_confirmed=True,
            session_kind="HOLIDAY",
            windows_json="[]",
            holiday_name="Republic Day",
            evidence_source="NSE_HOLIDAY_MASTER",
        ),
        TradingCalendarRecord(
            session_date="2022-01-27",
            session_status=SessionStatus.CONFIRMED_TRADING,
            is_trading_day=True,
            is_confirmed=True,
            session_kind="REGULAR",
            windows_json="[]",
            evidence_source="NIFTY50_INDEX_OHLC",
        ),
        TradingCalendarRecord(
            session_date="2024-07-08",
            session_status=SessionStatus.CONFIRMED_TRADING,
            is_trading_day=True,
            is_confirmed=True,
            session_kind="REGULAR",
            windows_json="[]",
            evidence_source="NIFTY50_INDEX_OHLC",
        ),
        TradingCalendarRecord(
            session_date="2024-07-09",
            session_status=SessionStatus.CONFIRMED_TRADING,
            is_trading_day=True,
            is_confirmed=True,
            session_kind="REGULAR",
            windows_json="[]",
            evidence_source="NIFTY50_INDEX_OHLC",
        ),
    ]
    for r in rows:
        repo.upsert_calendar_session(r)


def _seed_two_securities(repo: HistoricalFoundationRepository) -> str:
    seed_manifest = repo.vault.store_raw_artifact(
        source_name=SourceName.NSE_EQUITY_L,
        dataset_type="test_seed",
        logical_date="2022-01-01",
        filename="seed_equities.csv",
        raw_bytes=b"SYMBOL\nRELIANCE\nINFY\n",
        source_url="https://example.local/seed_equities.csv",
        schema_version="equity_l_v1",
        parser_version="test_seed",
        on_duplicate="return_existing",
    )
    art_id = seed_manifest.artifact_id
    repo.upsert_security_master(
        SecurityMasterRecord(
            canonical_isin="INE002A01018",
            current_symbol="RELIANCE",
            company_name="Reliance Industries Limited",
            primary_series="EQ",
            source_artifact_id=art_id,
            isin_status=ISINStatus.ACTIVE,
            first_seen_bhav_date="2022-01-03",
            last_seen_bhav_date="2024-07-08",
        )
    )
    repo.upsert_security_master(
        SecurityMasterRecord(
            canonical_isin="INE009A01021",
            current_symbol="INFY",
            company_name="Infosys Limited",
            primary_series="EQ",
            source_artifact_id=art_id,
            isin_status=ISINStatus.ACTIVE,
            first_seen_bhav_date="2022-01-03",
            last_seen_bhav_date="2024-07-08",
        )
    )
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_rel_eq",
            canonical_isin="INE002A01018",
            symbol="RELIANCE",
            series="EQ",
            effective_from="2022-01-01",
            effective_to=None,
            mapping_status=MappingResolutionStatus.RESOLVED,
            change_reason="SEED",
            source_artifact_id=art_id,
        )
    )
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_infy_be",
            canonical_isin="INE009A01021",
            symbol="INFY",
            series="BE",
            effective_from="2022-01-01",
            effective_to=None,
            mapping_status=MappingResolutionStatus.RESOLVED,
            change_reason="SEED",
            source_artifact_id=art_id,
        )
    )
    return art_id


def test_pre_udiff_and_udiff_normalize_and_preserve_raw_prices(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar(repo)
    ingestor = RawOHLCVAndDeliveryIngestor(repo)

    # Pre-UDiFF CSV with trailing comma quirk + one zero-volume row
    pre_csv = (
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
        "RELIANCE,EQ,2400.0,2450.0,2390.0,2440.5,2441.0,2395.0,1500000,3660000000.0,25-JAN-2022,95000,INE002A01018,\n"
        "INFY,BE,0.0,0.0,0.0,0.0,,1750.0,0,0.0,25-JAN-2022,0,INE009A01021,\n"
    )
    pre_zip = _zip_csv("cm25JAN2022bhav.csv", pre_csv)
    url_pre, fname_pre = build_cm_bhavcopy_url("2022-01-25")

    res_pre = ingestor.ingest_cm_bhavcopy_bytes(
        pre_zip,
        expected_trade_date="2022-01-25",
        filename=fname_pre,
        source_url=url_pre,
        allow_new_security_discovery=True,
    )
    assert res_pre.status == "INGESTED"
    assert res_pre.schema_version == "pre_udiff_v1"
    assert res_pre.accepted_rows == 2
    assert res_pre.discovered_new_isins == 2
    assert res_pre.rejected_rows == 0

    # Post-UDiFF CSV with empty LastPric (real quirk on 2024-07-08)
    udiff_csv = (
        "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
        "OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,FinInstrmNm\n"
        "2024-07-08,2024-07-08,CM,NSE,STK,2885,INE002A01018,RELIANCE,EQ,"
        "3180.0,3210.0,3160.0,3201.5,,3175.0,4200000,13440000000.0,210000,RELIANCE INDUSTRIES LTD\n"
    )
    url_udiff, fname_udiff = build_cm_bhavcopy_url("2024-07-08")
    udiff_zip = _zip_csv("BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv", udiff_csv)

    res_udiff = ingestor.ingest_cm_bhavcopy_bytes(
        udiff_zip,
        expected_trade_date="2024-07-08",
        filename=fname_udiff,
        source_url=url_udiff,
        allow_new_security_discovery=True,
    )
    assert res_udiff.status == "INGESTED"
    assert res_udiff.schema_version == "udiff_v1"
    assert res_udiff.accepted_rows == 1

    with repo.db.connect() as conn:
        rows = conn.execute(
            "SELECT canonical_isin, series, trade_date, symbol_at_date, fin_instrm_id, "
            "open, high, low, close, prev_close, last_price, volume, turnover_inr, total_trades, bar_classification "
            "FROM raw_daily_ohlcv ORDER BY trade_date ASC, canonical_isin ASC"
        ).fetchall()
    assert len(rows) == 3
    assert dict(rows[0])["close"] == 2440.5
    assert dict(rows[0])["bar_classification"] == MissingDataClassification.TRADED_PRESENT.value
    assert dict(rows[1])["volume"] == 0
    assert dict(rows[1])["bar_classification"] == MissingDataClassification.VERIFIED_ZERO_TRADE_OR_HALT.value
    assert dict(rows[2])["fin_instrm_id"] == "2885"
    assert dict(rows[2])["last_price"] is None
    assert dict(rows[2])["close"] == 3201.5


def test_sec_bhavdata_full_delivery_whitespace_dash_and_stale_holiday_rejection(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar(repo)
    _seed_two_securities(repo)
    ingestor = RawOHLCVAndDeliveryIngestor(repo)

    # Real-style sec_bhavdata_full with leading spaces and '-' T2T delivery columns + unresolved debt row
    deliv_csv = (
        "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, "
        "AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
        " RELIANCE, EQ, 25-Jan-2022, 2395.0, 2400.0, 2450.0, 2390.0, 2441.0, 2440.5, 2425.10, 1500000, 36600.00, 95000, 825000, 55.00\n"
        " INFY, BE, 25-Jan-2022, 1750.0, 1760.0, 1780.0, 1740.0, 1775.0, 1772.0, 1761.00, 50000, 880.50, 1200, -, -\n"
        " UNKNOWNBOND, N1, 25-Jan-2022, 1000.0, 1000.0, 1005.0, 999.0, 1002.0, 1002.0, 1001.0, 100, 1.00, 2, 100, 100.00\n"
    ).encode("utf-8")

    url, fname = build_sec_bhavdata_full_url("2022-01-25")
    res = ingestor.ingest_sec_bhavdata_full_bytes(
        deliv_csv,
        expected_trade_date="2022-01-25",
        filename=fname,
        source_url=url,
        http_status=200,
    )
    assert res.status == "INGESTED"
    assert res.accepted_rows == 2
    assert res.t2t_dash_rows == 1
    assert res.unresolved_identity_rows == 1
    assert res.rejected_rows == 1

    with repo.db.connect() as conn:
        d_rows = conn.execute(
            "SELECT canonical_isin, series, deliv_qty, deliv_per, avg_price, delivery_status "
            "FROM raw_daily_delivery ORDER BY canonical_isin ASC"
        ).fetchall()
    assert len(d_rows) == 2
    assert dict(d_rows[0])["delivery_status"] == DeliveryStatus.DELIVERY_AVAILABLE.value
    assert dict(d_rows[0])["deliv_qty"] == 825000
    assert dict(d_rows[0])["deliv_per"] == 55.0
    assert dict(d_rows[0])["avg_price"] == 2425.10
    assert dict(d_rows[1])["delivery_status"] == DeliveryStatus.NOT_APPLICABLE_T2T_DASH.value
    assert dict(d_rows[1])["deliv_qty"] is None
    assert dict(d_rows[1])["deliv_per"] is None

    # Critical Phase 0B quirk: holiday 2022-01-26 HTTP 200 serves stale 25-Jan-2022 payload -> REJECT
    stale_url, stale_fname = build_sec_bhavdata_full_url("2022-01-26")
    stale_res = ingestor.ingest_sec_bhavdata_full_bytes(
        deliv_csv,
        expected_trade_date="2022-01-26",
        filename=stale_fname,
        source_url=stale_url,
        http_status=200,
    )
    assert stale_res.status == "REJECTED_STALE_DATE"
    assert stale_res.accepted_rows == 0
    assert not repo.has_delivery_for_date("2022-01-26")

    # Standalone distinct stale payload is also quarantined on disk with QUARANTINED status
    distinct_stale_csv = deliv_csv.decode("utf-8").replace("25-Jan-2022", "24-Jan-2022").encode("utf-8")
    stale_res2 = ingestor.ingest_sec_bhavdata_full_bytes(
        distinct_stale_csv,
        expected_trade_date="2022-01-27",
        filename="sec_bhavdata_full_27012022.csv",
        source_url="https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_27012022.csv",
        http_status=200,
    )
    assert stale_res2.status == "REJECTED_STALE_DATE"
    assert stale_res2.artifact_id is not None
    assert repo.vault.get_manifest(stale_res2.artifact_id).ingestion_status.value == "QUARANTINED"

    cov_stale = repo.list_daily_coverage(dataset_family="SEC_BHAVDATA_FULL", start_date="2022-01-26", end_date="2022-01-26")
    assert len(cov_stale) == 1
    assert cov_stale[0].source_status == "REJECTED_STALE_DATE"
    assert cov_stale[0].http_status == 200


def test_duplicate_download_idempotency_and_unknown_or_ambiguous_identity_rejection(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar(repo)
    art_id = _seed_two_securities(repo)
    ingestor = RawOHLCVAndDeliveryIngestor(repo)

    # Mark an ISIN alias AMBIGUOUS_MANUAL_REVIEW (using valid ISO-6166 Luhn ISIN INE001A01036)
    repo.register_isin_lineage(
        ISINLineageRecord(
            lineage_id="lin_ambig_1",
            canonical_isin="INE002A01018",
            old_isin="INE001A01036",
            lineage_type="ISIN_ALIAS",
            effective_from="2020-01-01",
            effective_to=None,
            source_artifact_id=art_id,
            mapping_status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
            notes="CONFLICTING_MERGER_CLAIM",
        )
    )

    csv_body = (
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
        "RELIANCE,EQ,2400.0,2450.0,2390.0,2440.5,2441.0,2395.0,1000,2440500.0,25-JAN-2022,50,INE002A01018,\n"
        "NEWCO,EQ,100.0,105.0,99.0,102.0,102.0,100.0,500,51000.0,25-JAN-2022,10,INE040A01034,\n"
        "AMBIGCO,EQ,50.0,52.0,49.0,51.0,51.0,50.0,200,10200.0,25-JAN-2022,5,INE001A01036,\n"
    )
    zip_bytes = _zip_csv("cm25JAN2022bhav.csv", csv_body)
    url, fname = build_cm_bhavcopy_url("2022-01-25")

    # Strict mode: allow_new_security_discovery=False rejects INE040A01034 (unknown) & INE999A01010 (ambiguous)
    r1 = ingestor.ingest_cm_bhavcopy_bytes(
        zip_bytes,
        expected_trade_date="2022-01-25",
        filename=fname,
        source_url=url,
        allow_new_security_discovery=False,
    )
    assert r1.status == "INGESTED"
    assert r1.accepted_rows == 1
    assert r1.unresolved_identity_rows == 2
    assert r1.rejected_rows == 2
    assert r1.was_duplicate is False

    # Repeat download/ingest of identical bytes -> idempotent short-circuit without duplicating bars or throwing
    r2 = ingestor.ingest_cm_bhavcopy_bytes(
        zip_bytes,
        expected_trade_date="2022-01-25",
        filename=fname,
        source_url=url,
        allow_new_security_discovery=False,
    )
    assert r2.status == "INGESTED"
    assert r2.was_duplicate is True
    assert r2.accepted_rows == 0


def test_malformed_numbers_non_finite_and_invalid_ohlc_geometry_rejected(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar(repo)
    _seed_two_securities(repo)
    ingestor = RawOHLCVAndDeliveryIngestor(repo)

    bad_csv = (
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
        "RELIANCE,EQ,NaN,2450.0,2390.0,2440.5,2441.0,2395.0,1000,2440500.0,25-JAN-2022,50,INE002A01018,\n"
        "INFY,BE,1700.0,1650.0,1690.0,1710.0,1710.0,1700.0,500,855000.0,25-JAN-2022,10,INE009A01021,\n"
    )
    url, fname = build_cm_bhavcopy_url("2022-01-25")
    res = ingestor.ingest_cm_bhavcopy_bytes(
        _zip_csv("cm25JAN2022bhav.csv", bad_csv),
        expected_trade_date="2022-01-25",
        filename=fname,
        source_url=url,
        allow_new_security_discovery=False,
    )
    assert res.status == "REJECTED_SCHEMA"
    assert res.accepted_rows == 0
    assert res.rejected_rows == 2
    assert not repo.has_ohlcv_for_date("2022-01-25")


def test_backfill_runner_404_vs_holiday_vs_stale_checkpoint_and_reporter_immutability(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar(repo)
    _seed_two_securities(repo)

    class StubFetcher:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def fetch_cm_bhavcopy(self, trade_date: date) -> HttpFetchResponse:
            iso = trade_date.isoformat()
            self.calls.append(("BHAV", iso))
            url, fname = build_cm_bhavcopy_url(iso)
            if iso == "2022-01-25":
                body = (
                    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
                    "RELIANCE,EQ,2400.0,2450.0,2390.0,2440.5,2441.0,2395.0,1000,2440500.0,25-JAN-2022,50,INE002A01018,\n"
                )
                return HttpFetchResponse(url=url, filename=fname, http_status=200, raw_bytes=_zip_csv("cm25JAN2022bhav.csv", body))
            return HttpFetchResponse(url=url, filename=fname, http_status=404, raw_bytes=None, error_message="HTTP 404")

        def fetch_sec_bhavdata_full(self, trade_date: date) -> HttpFetchResponse:
            iso = trade_date.isoformat()
            self.calls.append(("DELIV", iso))
            url, fname = build_sec_bhavdata_full_url(iso)
            if iso in ("2022-01-25", "2022-01-26"):
                body = (
                    "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, "
                    "AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
                    " RELIANCE, EQ, 25-Jan-2022, 2395.0, 2400.0, 2450.0, 2390.0, 2441.0, 2440.5, 2425.10, 1000, 24.40, 50, 600, 60.00\n"
                ).encode("utf-8")
                return HttpFetchResponse(url=url, filename=fname, http_status=200, raw_bytes=body)
            return HttpFetchResponse(url=url, filename=fname, http_status=404, raw_bytes=None, error_message="HTTP 404")

    fetcher = StubFetcher()
    runner = Phase2BackfillRunner(repo, fetcher)
    summary = runner.run(
        "2022-01-25",
        "2022-01-27",
        probe_holiday_dates=("2022-01-26",),
        partition_key="test_win",
    )
    assert summary.bhavcopy_ingested_dates == 1
    assert summary.delivery_ingested_dates == 1
    assert summary.delivery_rejected_dates == 1
    assert "2022-01-27" in summary.missing_confirmed_trading_dates
    assert not repo.has_ohlcv_for_date("2022-01-27")  # never fabricated on 404

    # Normal run skips CONFIRMED_HOLIDAY 2022-01-26 cleanly without HTTP probe
    fetcher_calls_before = len(fetcher.calls)
    summary2 = runner.run("2022-01-25", "2022-01-26", partition_key="test_win_2")
    assert summary2.holiday_or_weekend_skipped == 1
    assert len(fetcher.calls) == fetcher_calls_before  # 2022-01-25 already in DB & 2022-01-26 skipped as holiday!

    # SQLite immutability enforcement on raw_daily_delivery and raw_daily_ohlcv
    with repo.db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute("UPDATE raw_daily_delivery SET deliv_qty = 999")
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            conn.execute("DELETE FROM raw_daily_delivery")
        with pytest.raises(sqlite3.IntegrityError, match="cannot be overwritten"):
            conn.execute(
                "INSERT OR REPLACE INTO raw_daily_delivery (canonical_isin, series, trade_date, symbol_at_date, "
                "ttl_trd_qnty, turnover_lacs, delivery_status, is_raw_immutable, artifact_id) "
                "SELECT canonical_isin, series, trade_date, symbol_at_date, ttl_trd_qnty, turnover_lacs, "
                "delivery_status, is_raw_immutable, artifact_id FROM raw_daily_delivery LIMIT 1"
            )

    reporter = Phase2QualityReporter(repo)
    md_out = tmp_path / "phase2_report.md"
    json_out = tmp_path / "phase2_report.json"
    qres = reporter.generate_report(
        coverage_start="2022-01-25",
        coverage_end="2022-01-27",
        markdown_output_path=md_out,
        json_output_path=json_out,
        verify_checksums=True,
    )
    assert qres.report_record.overall_status == "PASS"
    assert qres.checksum_failures == ()
    assert "2022-01-27" in qres.missing_confirmed_bhav_dates
    assert md_out.is_file() and json_out.is_file()
    assert repo.get_quality_report(qres.report_record.report_id) is not None
