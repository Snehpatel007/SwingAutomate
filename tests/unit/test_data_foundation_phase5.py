"""Phase 5 unit & integration tests for Workstream A (Benchmarks) and Workstream B (PIT Constituents)."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Dict, List

import pytest

from swing_automate.data_foundation import (
    BenchmarkIngestor,
    DataFoundationConfig,
    DuplicateKeyError,
    HistoricalFoundationRepository,
    ISINStatus,
    ImmutabilityViolationError,
    BenchmarkDailyOHLCVRecord,
    PITUniverseBuilder,
    Phase5BenchmarkReporter,
    Phase5PITReporter,
    RawDailyOHLCVRecord,
    SecurityMasterRecord,
    SessionStatus,
    SourceDateValidationError,
    SourceName,
    SymbolHistoryRecord,
    TradingCalendarRecord,
    build_ind_close_all_url,
    normalize_benchmark_index_id,
)


def _make_test_isin(idx: int) -> str:
    """Construct a valid ISO-6166 ISIN with proper Luhn check digit for COMP{idx:02d}."""
    base = f"INE900A{idx:04d}"
    digits = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in base)
    # Append placeholder '0' position shifted left by 1
    total = 0
    for pos, ch in enumerate(reversed(digits + "0")):
        if pos == 0:
            continue
        d = int(ch)
        if pos % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    check = (10 - (total % 10)) % 10
    return f"{base}{check}"


COMP_ISINS: Dict[int, str] = {i: _make_test_isin(i) for i in range(1, 51)}


def _make_repo(tmp_path: Path) -> HistoricalFoundationRepository:
    cfg = DataFoundationConfig(
        db_path=tmp_path / "db" / "historical_foundation.db",
        vault_root=tmp_path / "vault",
    )
    return HistoricalFoundationRepository(cfg)


def _seed_calendar_and_securities(repo: HistoricalFoundationRepository) -> str:
    art_id = repo.vault.store_raw_artifact(
        source_name=SourceName.NSE_EQUITY_L,
        dataset_type="test_seed",
        logical_date="2022-01-01",
        filename="seed.csv",
        raw_bytes=b"SEED\n",
        source_url="https://example.local/seed.csv",
        schema_version="equity_l_v1",
        parser_version="test_seed",
        on_duplicate="return_existing",
    ).artifact_id

    for d_iso, st in (
        ("2022-01-03", SessionStatus.CONFIRMED_TRADING),
        ("2022-01-04", SessionStatus.CONFIRMED_TRADING),
        ("2022-01-26", SessionStatus.CONFIRMED_HOLIDAY),
        ("2023-07-13", SessionStatus.CONFIRMED_TRADING),
        ("2024-10-10", SessionStatus.CONFIRMED_TRADING),
        ("2026-12-08", SessionStatus.CONFIRMED_TRADING),
    ):
        repo.upsert_calendar_session(
            TradingCalendarRecord(
                session_date=d_iso,
                session_status=st,
                is_trading_day=(st == SessionStatus.CONFIRMED_TRADING),
                is_confirmed=True,
                session_kind="HOLIDAY" if st == SessionStatus.CONFIRMED_HOLIDAY else "REGULAR",
                windows_json="[]",
                holiday_name="Republic Day" if st == SessionStatus.CONFIRMED_HOLIDAY else None,
                evidence_source="SEED_CAL",
                source_artifact_id=art_id,
            )
        )

    seeded: List[tuple] = [
        ("INE001A01036", "HDFC", "Housing Development Finance Corporation Ltd", ISINStatus.MERGED_EXTINCT, "2000-01-01", "2023-07-12"),
        ("INE040A01034", "HDFCBANK", "HDFC Bank Ltd", ISINStatus.ACTIVE, "1995-11-08", None),
        ("INE043D01016", "IDFC", "IDFC Ltd", ISINStatus.MERGED_EXTINCT, "2005-08-12", "2024-10-09"),
        ("INE092T01019", "IDFCFIRSTB", "IDFC First Bank Ltd", ISINStatus.ACTIVE, "2015-11-06", None),
        ("INE018I01017", "MINDTREE", "Mindtree Ltd", ISINStatus.MERGED_EXTINCT, "2007-03-07", "2022-11-22"),
        ("INE214T01019", "LTIM", "LTIMindtree Ltd", ISINStatus.ACTIVE, "2016-07-21", None),
    ]
    for i in range(1, 51):
        seeded.append(
            (COMP_ISINS[i], f"COMP{i:02d}", f"Company {i:02d} Ltd", ISINStatus.ACTIVE, "2010-01-01", None)
        )

    for isin, sym, name, st, ldt, ddt in seeded:
        repo.upsert_security_master(
            SecurityMasterRecord(
                canonical_isin=isin,
                current_symbol=sym,
                company_name=name,
                primary_series="EQ",
                isin_status=st,
                listing_date=ldt,
                delisting_date=ddt,
                first_seen_bhav_date="2022-01-03",
                last_seen_bhav_date=ddt or "2026-12-08",
                source_artifact_id=art_id,
            )
        )
        if isin == "INE214T01019":
            for hid, hs, ef, et, src in (
                ("sh_lti", "LTI", "2016-07-21", "2022-11-24", "NSE_BHAVCOPY_LEGACY"),
                ("sh_ltim", "LTIM", "2022-11-24", "2026-01-01", "NSE_SYMBOLCHANGE"),
                ("sh_ltm", "LTM", "2026-01-01", None, "NSE_SYMBOLCHANGE"),
            ):
                repo.register_symbol_history(
                    SymbolHistoryRecord(
                        history_id=hid,
                        canonical_isin=isin,
                        symbol=hs,
                        series="EQ",
                        effective_from=ef,
                        effective_to=et,
                        change_reason=src,
                        source_artifact_id=art_id,
                    )
                )
        else:
            repo.register_symbol_history(
                SymbolHistoryRecord(
                    history_id=f"sh_{sym}_{isin}",
                    canonical_isin=isin,
                    symbol=sym,
                    series="EQ",
                    effective_from=ldt,
                    effective_to=ddt,
                    change_reason="SEED",
                    source_artifact_id=art_id,
                )
            )

    ohlcv_rows = []
    for d_iso in ("2022-01-03", "2022-01-04", "2023-07-13", "2024-10-10", "2026-12-08"):
        ohlcv_rows.append(
            RawDailyOHLCVRecord(
                canonical_isin="INE040A01034",
                series="EQ",
                trade_date=d_iso,
                symbol_at_date="HDFCBANK",
                open=1500.0,
                high=1520.0,
                low=1490.0,
                close=1510.0,
                prev_close=1500.0,
                volume=1000000,
                turnover_inr=1.5e9,
                artifact_id=art_id,
            )
        )
    repo.insert_raw_ohlcv_bars(ohlcv_rows)
    return art_id


def _make_nifty_ohlc_payload(index_display: str, rows: List[Dict[str, str]]) -> bytes:
    inner = [
        {
            "RequestNumber": "0",
            "Index Name": index_display,
            "INDEX_NAME": index_display,
            "HistoricalDate": r["date"],
            "OPEN": r["open"],
            "HIGH": r["high"],
            "LOW": r["low"],
            "CLOSE": r["close"],
        }
        for r in rows
    ]
    return json.dumps({"d": json.dumps(inner)}).encode("utf-8")


def _make_nifty_tri_payload(index_display: str, rows: List[Dict[str, str]]) -> bytes:
    inner = [
        {
            "RequestNumber": "0",
            "Index Name": index_display,
            "Date": r["date"],
            "TotalReturnsIndex": r["tri"],
            "NTR_Value": r["ntr"],
        }
        for r in rows
    ]
    return json.dumps({"d": json.dumps(inner)}).encode("utf-8")


def _make_ind_close_all_csv(index_date_str: str, n50: tuple, n500: tuple) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Index Name",
            "Index Date",
            "Open Index Value",
            "High Index Value",
            "Low Index Value",
            "Closing Index Value",
            "Points Change",
            "Change(%)",
            "Volume",
            "Turnover (Rs. Cr.)",
            "P/E",
            "P/B",
            "Div Yield",
        ]
    )
    writer.writerow(["Nifty 50", index_date_str, n50[0], n50[1], n50[2], n50[3], "10", "0.5", "250000000", "25000.50", "22.1", "3.5", "1.2"])
    writer.writerow(["Nifty 500", index_date_str, n500[0], n500[1], n500[2], n500[3], "12", "0.6", "1500000000", "85000.00", "24.2", "3.8", "1.1"])
    return buf.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# Workstream A Tests — Benchmarks (OHLC, TRI/NTR, ind_close_all, Calendar)
# ---------------------------------------------------------------------------


def test_benchmark_url_and_index_normalization() -> None:
    url, name = build_ind_close_all_url("2026-12-08")
    assert name == "ind_close_all_08122026.csv"
    assert url == "https://nsearchives.nseindia.com/content/indices/ind_close_all_08122026.csv"
    assert normalize_benchmark_index_id("Nifty 50") == "NIFTY_50"
    assert normalize_benchmark_index_id("NIFTY 500") == "NIFTY_500"


def test_benchmark_ingestion_ohlc_tri_ind_close_and_calendar_reconciliation(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar_and_securities(repo)
    ingestor = BenchmarkIngestor(repo)

    trading_days = [
        ("03 Jan 2022", "03-01-2022", ("17387.15", "17646.65", "17383.30", "17625.70"), ("15100.0", "15320.0", "15080.0", "15300.0")),
        ("04 Jan 2022", "04-01-2022", ("17681.40", "17827.60", "17593.55", "17805.25"), ("15330.0", "15450.0", "15290.0", "15430.0")),
        ("13 Jul 2023", "13-07-2023", ("19495.20", "19567.00", "19385.80", "19413.75"), ("16600.0", "16680.0", "16540.0", "16575.0")),
        ("10 Oct 2024", "10-10-2024", ("25067.05", "25134.05", "24979.40", "24998.45"), ("23100.0", "23200.0", "23050.0", "23080.0")),
        ("08 Dec 2026", "08-12-2026", ("25867.10", "25923.65", "25728.00", "25839.65"), ("23400.0", "23450.0", "23310.0", "23360.0")),
    ]

    for idx_disp, idx_id, pos in (("NIFTY 50", "NIFTY_50", 2), ("NIFTY 500", "NIFTY_500", 3)):
        ohlc_bytes = _make_nifty_ohlc_payload(
            idx_disp,
            [
                {"date": d_str, "open": vals[0], "high": vals[1], "low": vals[2], "close": vals[3]}
                for d_str, _, n50, n500 in trading_days
                for vals in ([n50] if pos == 2 else [n500])
            ],
        )
        tri_bytes = _make_nifty_tri_payload(
            idx_disp,
            [
                {"date": d_str, "tri": str(24000.0 + i * 100), "ntr": str(23000.0 + i * 95)}
                for i, (d_str, _, _, _) in enumerate(trading_days)
            ],
        )
        res_ohlc = ingestor.ingest_nifty_ohlc_json_bytes(
            index_id=idx_id,
            raw_bytes=ohlc_bytes,
            logical_end_date="2026-12-08",
        )
        assert res_ohlc.inserted_rows == 5
        res_tri = ingestor.ingest_nifty_tri_json_bytes(
            index_id=idx_id,
            raw_bytes=tri_bytes,
            logical_end_date="2026-12-08",
        )
        assert res_tri.enriched_rows == 5
        assert res_tri.orphan_rows == 0

    for _, d_csv, n50, n500 in trading_days:
        iso_dt = f"{d_csv[6:10]}-{d_csv[3:5]}-{d_csv[0:2]}"
        csv_bytes = _make_ind_close_all_csv(d_csv, n50, n500)
        ind_res = ingestor.ingest_ind_close_all_csv_bytes(logical_date=iso_dt, raw_bytes=csv_bytes)
        assert ind_res.matched_indices == ("NIFTY_50", "NIFTY_500")
        assert ind_res.mismatch_indices == ()
        assert ind_res.enriched_rows == 2

    recon = ingestor.reconcile_calendar_and_sessions(start_date="2022-01-01", end_date="2026-12-08")
    assert recon.confirmed_trading_days == 5
    assert recon.reconciled_by_index["NIFTY_50"]["RECONCILED_OK"] == 5
    assert recon.reconciled_by_index["NIFTY_500"]["RECONCILED_OK"] == 5

    n50_bars = repo.get_benchmark_bars("NIFTY_50")
    assert len(n50_bars) == 5
    assert n50_bars[0].turnover_inr == pytest.approx(25000.50 * 1e7)
    assert n50_bars[0].tri_close == pytest.approx(24000.0)
    assert n50_bars[0].ntr_close == pytest.approx(23000.0)
    assert n50_bars[0].pe == pytest.approx(22.1)

    rep = Phase5BenchmarkReporter(repo).generate_report(
        coverage_start="2022-01-01",
        coverage_end="2026-12-08",
        markdown_output_path=tmp_path / "bench.md",
        json_output_path=tmp_path / "bench.json",
    )
    assert rep.report_record.overall_status == "PASS"
    assert rep.report_record.composite_score == 100.0
    assert rep.summary["status"] == "PASS"
    assert rep.checksum_failures == ()
    assert (tmp_path / "bench.md").is_file()


def test_benchmark_rejects_stale_ind_close_duplicate_dates_and_ohlc_conflicts(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar_and_securities(repo)
    ingestor = BenchmarkIngestor(repo)

    dup_bytes = _make_nifty_ohlc_payload(
        "NIFTY 50",
        [
            {"date": "03 Jan 2022", "open": "17387.15", "high": "17646.65", "low": "17383.30", "close": "17625.70"},
            {"date": "03 Jan 2022", "open": "17387.15", "high": "17646.65", "low": "17383.30", "close": "17625.70"},
        ],
    )
    with pytest.raises(DuplicateKeyError):
        ingestor.ingest_nifty_ohlc_json_bytes(
            index_id="NIFTY_50",
            raw_bytes=dup_bytes,
            logical_end_date="2022-01-03",
            filename="nifty_50_dup_test.json",
        )

    stale_csv = _make_ind_close_all_csv("25-01-2022", ("17000", "17100", "16900", "17050"), ("15000", "15100", "14900", "15050"))
    with pytest.raises(SourceDateValidationError):
        ingestor.ingest_ind_close_all_csv_bytes(logical_date="2022-01-26", raw_bytes=stale_csv)

    valid_bytes = _make_nifty_ohlc_payload(
        "NIFTY 50",
        [{"date": "03 Jan 2022", "open": "17387.15", "high": "17646.65", "low": "17383.30", "close": "17625.70"}],
    )
    ingestor.ingest_nifty_ohlc_json_bytes(
        index_id="NIFTY_50",
        raw_bytes=valid_bytes,
        logical_end_date="2022-01-03",
        filename="nifty_50_valid_test.json",
    )
    mismatch_csv = _make_ind_close_all_csv("03-01-2022", ("17999.0", "18000.0", "17900.0", "17950.0"), ("15000", "15100", "14900", "15050"))
    res = ingestor.ingest_ind_close_all_csv_bytes(logical_date="2022-01-03", raw_bytes=mismatch_csv)
    assert res.mismatch_indices == ("NIFTY_50",)
    assert res.max_abs_diff_by_index["NIFTY_50"] > 100.0

    with pytest.raises(ImmutabilityViolationError):
        repo.upsert_benchmark_bar(
            BenchmarkDailyOHLCVRecord(
                index_id="NIFTY_50",
                trade_date="2022-01-03",
                open=18000.0,
                high=18100.0,
                low=17900.0,
                close=18050.0,
                artifact_id=repo.get_benchmark_bars("NIFTY_50")[0].artifact_id,
            )
        )


def test_benchmark_holiday_conflict_detection(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar_and_securities(repo)
    ingestor = BenchmarkIngestor(repo)

    ohlc_bytes = _make_nifty_ohlc_payload(
        "NIFTY 50",
        [{"date": "26 Jan 2022", "open": "17300", "high": "17400", "low": "17200", "close": "17350"}],
    )
    ingestor.ingest_nifty_ohlc_json_bytes(index_id="NIFTY_50", raw_bytes=ohlc_bytes, logical_end_date="2022-01-26")
    recon = ingestor.reconcile_calendar_and_sessions(start_date="2022-01-01", end_date="2022-01-31")
    assert recon.reconciled_by_index["NIFTY_50"]["CALENDAR_HOLIDAY_CONFLICT"] == 1


# ---------------------------------------------------------------------------
# Workstream B Tests — PIT Constituents & Fail-Closed Acceptance Verification
# ---------------------------------------------------------------------------


def _build_anchor_csv(rows: List[tuple]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Company Name", "Industry", "Symbol", "Series", "ISIN Code"])
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode("utf-8")


def _build_baseline_csv(rows: List[tuple]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Symbol", "Company Name", "Industry", "Weightage (%)"])
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode("utf-8")


def test_pit_fails_closed_when_vendor_and_baseline_missing(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar_and_securities(repo)
    builder = PITUniverseBuilder(repo)

    proc = builder.inspect_procured_vendor_sources()
    assert proc.available is False
    assert proc.status == "UNAVAILABLE_PROCUREMENT_REQUIRED"

    anchor50 = _build_anchor_csv(
        [(f"Company {i:02d} Ltd", "Financial Services", f"COMP{i:02d}", "EQ", COMP_ISINS[i]) for i in range(1, 51)]
    )
    anch_res = builder.ingest_current_anchor_csv_bytes(index_name="NIFTY_50", raw_bytes=anchor50, anchor_date="2026-12-08")
    assert anch_res.count_matches_expected is True
    assert anch_res.resolved_count == 50

    pit_rep = Phase5PITReporter(repo).generate_report(
        coverage_start="2022-01-01",
        coverage_end="2026-12-08",
        markdown_output_path=tmp_path / "pit.md",
        json_output_path=tmp_path / "pit.json",
        exceptions_output_path=tmp_path / "pit_exc.json",
    )
    assert pit_rep.report_record.overall_status == "FAIL"
    assert pit_rep.summary["status"] == "PARTIAL"
    assert pit_rep.summary["pit_membership_complete"] is False
    assert pit_rep.validation_results["NIFTY_50"].status == "INCOMPLETE_PROCUREMENT_OR_MANUAL_AUDIT_REQUIRED"
    assert pit_rep.validation_results["NIFTY_50"].intervals_reconstructed == 0
    assert pit_rep.validation_results["NIFTY_500"].status == "INCOMPLETE_PROCUREMENT_OR_MANUAL_AUDIT_REQUIRED"

    pkt = builder.generate_manual_reconstruction_packet()
    assert Path(pkt["workflow_md"]).is_file()
    assert Path(pkt["nifty500_baseline_template_csv"]).is_file()


def test_pit_complete_event_sourced_reconstruction_with_mergers_and_symbol_renames(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_calendar_and_securities(repo)
    builder = PITUniverseBuilder(repo)

    base_members = [
        ("HDFC", "HDFC Ltd", "Financial Services", "6.10"),
        ("IDFC", "IDFC Ltd", "Financial Services", "0.40"),
        ("MINDTREE", "Mindtree Ltd", "IT", "0.55"),
        ("LTI", "Larsen & Toubro Infotech Ltd", "IT", "1.10"),
    ] + [(f"COMP{i:02d}", f"Company {i:02d} Ltd", "General", "1.80") for i in range(1, 47)]
    assert len(base_members) == 50

    base_res = builder.ingest_jan2022_baseline_csv_bytes(
        index_name="NIFTY_50",
        raw_bytes=_build_baseline_csv(base_members),
        baseline_date="2022-01-03",
    )
    assert base_res.row_count == 50
    assert base_res.resolved_count == 50
    assert base_res.unresolved_count == 0
    assert base_res.baseline_events_created == 50

    events_buf = io.StringIO()
    w = csv.writer(events_buf)
    w.writerow(["index_name", "effective_date", "event_type", "symbol", "isin", "company_name", "replacement_for_isin", "circular_ref", "verification_status", "notes"])
    w.writerow(["NIFTY_50", "2022-11-23", "MERGER_EXIT", "MINDTREE", "INE018I01017", "Mindtree Ltd", "", "IISL/2022/MERGER_MINDTREE", "VERIFIED_OFFICIAL", "Merged into LTIM"])
    w.writerow(["NIFTY_50", "2022-11-23", "INCLUSION", "COMP47", COMP_ISINS[47], "Company 47 Ltd", "INE018I01017", "IISL/2022/MERGER_MINDTREE", "VERIFIED_OFFICIAL", "Replacement"])
    w.writerow(["NIFTY_50", "2023-07-13", "MERGER_EXIT", "HDFC", "INE001A01036", "HDFC Ltd", "", "IISL/2023/MERGER_HDFC", "VERIFIED_OFFICIAL", "Merged into HDFCBANK"])
    w.writerow(["NIFTY_50", "2023-07-13", "INCLUSION", "HDFCBANK", "INE040A01034", "HDFC Bank Ltd", "INE001A01036", "IISL/2023/MERGER_HDFC", "VERIFIED_OFFICIAL", "Replacement"])
    w.writerow(["NIFTY_50", "2024-10-10", "MERGER_EXIT", "IDFC", "INE043D01016", "IDFC Ltd", "", "IISL/2024/MERGER_IDFC", "VERIFIED_OFFICIAL", "Merged into IDFCFIRSTB"])
    w.writerow(["NIFTY_50", "2024-10-10", "INCLUSION", "IDFCFIRSTB", "INE092T01019", "IDFC First Bank Ltd", "INE043D01016", "IISL/2024/MERGER_IDFC", "VERIFIED_OFFICIAL", "Replacement"])

    evt_res = builder.ingest_membership_events_csv_bytes(
        raw_bytes=events_buf.getvalue().encode("utf-8"),
        logical_date="2026-12-08",
    )
    assert evt_res.events_ingested == 6
    assert evt_res.unresolved_identity_events == 0

    anchor_rows = [
        ("LTIMindtree Ltd", "IT", "LTM", "EQ", "INE214T01019"),
        ("HDFC Bank Ltd", "Financial Services", "HDFCBANK", "EQ", "INE040A01034"),
        ("IDFC First Bank Ltd", "Financial Services", "IDFCFIRSTB", "EQ", "INE092T01019"),
    ] + [(f"Company {i:02d} Ltd", "General", f"COMP{i:02d}", "EQ", COMP_ISINS[i]) for i in range(1, 48)]
    assert len(anchor_rows) == 50

    builder.ingest_current_anchor_csv_bytes(
        index_name="NIFTY_50",
        raw_bytes=_build_anchor_csv(anchor_rows),
        anchor_date="2026-12-08",
    )

    val = builder.reconstruct_and_validate_pit(
        index_name="NIFTY_50",
        start_date="2022-01-03",
        end_date="2026-12-08",
    )
    assert val.is_pit_complete is True
    assert val.status == "PIT_COMPLETE_VALIDATED"
    assert val.anchor_parity_ok is True
    assert val.trading_dates_matching_exact_count == val.trading_dates_evaluated
    assert val.blocker_exceptions_count == 0
    assert "CLOSED_OK" in val.merger_checks["HDFC"]
    assert "CLOSED_OK" in val.merger_checks["IDFC"]
    assert "CLOSED_OK" in val.merger_checks["MINDTREE"]


def test_backfill_runner_checkpointed_ind_close_all_and_404_skip(tmp_path: Path) -> None:
    from swing_automate.data_foundation import Phase5BenchmarkBackfillRunner
    from swing_automate.data_foundation.nse_http_fetcher import HttpFetchResponse

    repo = _make_repo(tmp_path)
    _seed_calendar_and_securities(repo)

    class _StubFetcher:
        def fetch_historical_ohlc(self, index_id: str, start_date: str, end_date: str) -> HttpFetchResponse:
            disp = "NIFTY 50" if index_id == "NIFTY_50" else "NIFTY 500"
            raw = _make_nifty_ohlc_payload(
                disp,
                [
                    {"date": "03 Jan 2022", "open": "17387.15", "high": "17646.65", "low": "17383.30", "close": "17625.70"},
                    {"date": "04 Jan 2022", "open": "17681.40", "high": "17827.60", "low": "17593.55", "close": "17805.25"},
                ],
            )
            return HttpFetchResponse(
                url="https://example.local/ohlc",
                filename=f"{index_id.lower()}_ohlc_{start_date}_{end_date}.json",
                http_status=200,
                raw_bytes=raw,
            )

        def fetch_total_return_index(self, index_id: str, start_date: str, end_date: str) -> HttpFetchResponse:
            disp = "NIFTY 50" if index_id == "NIFTY_50" else "NIFTY 500"
            raw = _make_nifty_tri_payload(
                disp,
                [
                    {"date": "03 Jan 2022", "tri": "24000", "ntr": "23000"},
                    {"date": "04 Jan 2022", "tri": "24100", "ntr": "23100"},
                ],
            )
            return HttpFetchResponse(
                url="https://example.local/tri",
                filename=f"{index_id.lower()}_tri_{start_date}_{end_date}.json",
                http_status=200,
                raw_bytes=raw,
            )

        def fetch_ind_close_all(self, trade_date: object) -> HttpFetchResponse:
            iso = str(trade_date)
            if iso == "2022-01-03":
                return HttpFetchResponse(
                    url="https://example.local/ind03",
                    filename="ind_close_all_03012022.csv",
                    http_status=200,
                    raw_bytes=_make_ind_close_all_csv(
                        "03-01-2022",
                        ("17387.15", "17646.65", "17383.30", "17625.70"),
                        ("17387.15", "17646.65", "17383.30", "17625.70"),
                    ),
                )
            return HttpFetchResponse(
                url="https://example.local/ind404",
                filename=f"ind_close_all_{iso}.csv",
                http_status=404,
                raw_bytes=None,
                error_message="HTTP 404 Not Found",
            )

    runner = Phase5BenchmarkBackfillRunner(repo, _StubFetcher())
    s1 = runner.run_backfill(start_date="2022-01-01", end_date="2022-01-10", include_ind_close_all=True)
    assert s1.ind_close_ingested_dates == 1
    assert s1.ind_close_missing_404_dates == ("2022-01-04",)
    assert s1.calendar_recon.reconciled_by_index["NIFTY_50"]["RECONCILED_OK"] == 1
    assert s1.calendar_recon.reconciled_by_index["NIFTY_50"]["RECONCILED_NO_IND_CLOSE_ALL"] == 1

    # Resumed re-run reuses cached OHLC/TRI artifacts and skips already-done ind_close_all date
    s2 = runner.run_backfill(start_date="2022-01-01", end_date="2022-01-10", include_ind_close_all=True)
    assert s2.ohlc_results["NIFTY_50"].artifact_id == "cached"
    assert s2.ind_close_ingested_dates == 0

