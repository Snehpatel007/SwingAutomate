"""Unit & integration tests for isolated Phase 2024-2026 research backtest harness."""

from __future__ import annotations

import csv
from datetime import date, timedelta
import json
from pathlib import Path
from typing import List

import pytest

from swing_automate.data_foundation import (
    BenchmarkDailyOHLCVRecord,
    CAReviewStatus,
    CircuitBandKind,
    CircuitBandRecord,
    CorporateActionRecord,
    CorporateActionType,
    DataFoundationConfig,
    HistoricalFoundationRepository,
    ISINStatus,
    MappingResolutionStatus,
    RawDailyOHLCVRecord,
    SecurityMasterRecord,
    SessionStatus,
    SourceName,
    SymbolHistoryRecord,
    TradingCalendarRecord,
)
from swing_automate.research_backtest import (
    CausalSignalScanner,
    HistoricalFoundationDataLoader,
    IsolatedStrategySimulator,
    ResearchBacktestReporter,
    STRATEGY_NAMES,
)


def _seed_synthetic_foundation_db(tmp_path: Path) -> Path:
    cfg = DataFoundationConfig(
        db_path=tmp_path / "hf.db",
        vault_root=tmp_path / "vault",
    )
    repo = HistoricalFoundationRepository(cfg)
    art_id = repo.vault.store_raw_artifact(
        source_name=SourceName.NSE_EQUITY_L,
        dataset_type="seed",
        logical_date="2022-01-01",
        filename="seed.csv",
        raw_bytes=b"SEED\n",
        source_url="https://example.local/seed.csv",
        schema_version="equity_l_v1",
        parser_version="test_seed",
        on_duplicate="return_existing",
    ).artifact_id

    # Build 260 trading sessions from 2022-12-01 onward covering warmup + Jan-Mar 2024
    days: List[date] = []
    cur = date(2022, 12, 1)
    while len(days) < 310:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)

    for d in days:
        repo.upsert_calendar_session(
            TradingCalendarRecord(
                session_date=d.isoformat(),
                session_status=SessionStatus.CONFIRMED_TRADING,
                is_trading_day=True,
                is_confirmed=True,
                session_kind="REGULAR",
                windows_json="[]",
                evidence_source="SEED",
                source_artifact_id=art_id,
            )
        )

    # Seed benchmark bars (steady constructive uptrend across all days)
    bench_bars = []
    for idx_id in ("NIFTY_50", "NIFTY_500"):
        for i, d in enumerate(days):
            px = 18000.0 + i * 10.0
            bench_bars.append(
                BenchmarkDailyOHLCVRecord(
                    index_id=idx_id,
                    trade_date=d.isoformat(),
                    open=px - 10.0,
                    high=px + 25.0,
                    low=px - 20.0,
                    close=px,
                    volume=250_000_000,
                    tri_close=px * 1.3,
                    artifact_id=art_id,
                )
            )
    repo.insert_benchmark_bars(bench_bars)

    # 3 securities:
    # 1) INE040A01034 (LEADCO) - mature leader forming tight shelf + breakout in Jan 2024 with EXPLICIT_NO_BAND
    # 2) INE002A01018 (YOUNGIPO) - verified listing_date = late 2023 (< 150d in early 2024)
    # 3) INE009A01021 (NOLISTDT) - missing listing_date, starts appearing late 2023 -> MUST BE EXCLUDED from IPO_BASE
    for isin, sym, name, ldt, fs_dt in (
        ("INE040A01034", "LEADCO", "Leader Co Ltd", "2010-01-01", days[0].isoformat()),
        ("INE002A01018", "YOUNGIPO", "Young IPO Ltd", days[220].isoformat(), days[220].isoformat()),
        ("INE009A01021", "NOLISTDT", "Missing ListDate Ltd", None, days[250].isoformat()),
    ):
        repo.upsert_security_master(
            SecurityMasterRecord(
                canonical_isin=isin,
                current_symbol=sym,
                company_name=name,
                primary_series="EQ",
                isin_status=ISINStatus.ACTIVE,
                listing_date=ldt,
                first_seen_bhav_date=fs_dt,
                last_seen_bhav_date=days[-1].isoformat(),
                source_artifact_id=art_id,
            )
        )
        repo.register_symbol_history(
            SymbolHistoryRecord(
                history_id=f"sh_{sym}",
                canonical_isin=isin,
                symbol=sym,
                series="EQ",
                effective_from=ldt or days[0].isoformat(),
                effective_to=None,
                change_reason="SEED",
                source_artifact_id=art_id,
            )
        )

    ohlcv_rows = []
    # LEADCO across all 310 days: uptrend -> 20d tight consolidation [280..300] -> big volume breakout day idx=301
    for i, d in enumerate(days):
        if i < 280:
            px = 200.0 + i * 0.8
            vol = 500_000
            hi = px + 2.0
            lo = px - 2.0
        elif i < 301:
            # Tight flat base between 420 and 432
            px = 428.0 + ((i % 3) - 1) * 2.0
            hi = 432.0
            lo = 422.0
            vol = 200_000
        elif i == 301:
            # Breakout on >= 2.0x volume and high CRP
            px = 445.0
            hi = 446.0
            lo = 430.0
            vol = 1_500_000
        else:
            # Post-breakout rally hitting +2R cleanly
            px = 445.0 + (i - 301) * 6.0
            hi = px + 3.0
            lo = px - 2.0
            vol = 600_000
        ohlcv_rows.append(
            RawDailyOHLCVRecord(
                canonical_isin="INE040A01034",
                series="EQ",
                trade_date=d.isoformat(),
                symbol_at_date="LEADCO",
                open=round(px - 1.0, 2),
                high=round(hi, 2),
                low=round(lo, 2),
                close=round(px, 2),
                prev_close=round(px - 1.0, 2),
                volume=vol,
                turnover_inr=float(px * vol),
                artifact_id=art_id,
            )
        )

    # YOUNGIPO only on last 90 days (idx 220..309) forming IPO consolidation [275..295] + breakout at idx=296
    for i, d in enumerate(days[220:], start=220):
        rel = i - 220
        if rel == 0:
            px, hi, lo, vol = 100.0, 108.0, 96.0, 2_000_000
        elif rel < 55:
            px, hi, lo, vol = 100.0 + rel * 0.5, 102.0 + rel * 0.5, 98.0 + rel * 0.5, 600_000
        elif rel < 76:
            px, hi, lo, vol = 122.0, 126.0, 114.0, 300_000
        elif rel == 76:
            px, hi, lo, vol = 132.0, 133.0, 123.0, 1_800_000
        else:
            px, hi, lo, vol = 135.0 + (rel - 76) * 2.0, 137.0 + (rel - 76) * 2.0, 133.0 + (rel - 76) * 2.0, 500_000
        ohlcv_rows.append(
            RawDailyOHLCVRecord(
                canonical_isin="INE002A01018",
                series="EQ",
                trade_date=d.isoformat(),
                symbol_at_date="YOUNGIPO",
                open=round(px - 0.5, 2),
                high=round(hi, 2),
                low=round(lo, 2),
                close=round(px, 2),
                volume=vol,
                turnover_inr=float(px * vol),
                artifact_id=art_id,
            )
        )

    # NOLISTDT only last 60 days (must be excluded from IPO_BASE because listing_date is None!)
    for i, d in enumerate(days[250:], start=250):
        ohlcv_rows.append(
            RawDailyOHLCVRecord(
                canonical_isin="INE009A01021",
                series="EQ",
                trade_date=d.isoformat(),
                symbol_at_date="NOLISTDT",
                open=200.0,
                high=205.0,
                low=198.0,
                close=202.0,
                volume=500_000,
                turnover_inr=100_000_000.0,
                artifact_id=art_id,
            )
        )

    repo.insert_raw_ohlcv_bars(ohlcv_rows)

    # Circuit bands in eval period (LEADCO = EXPLICIT_NO_BAND, YOUNGIPO = FIXED 20%)
    eval_days = [d for d in days if d >= date(2024, 1, 1)]
    cb_rows = []
    for d in eval_days:
        cb_rows.append(
            CircuitBandRecord(
                canonical_isin="INE040A01034",
                series="EQ",
                trade_date=d.isoformat(),
                symbol_at_date="LEADCO",
                band_kind=CircuitBandKind.EXPLICIT_NO_BAND,
                band_pct=None,
                is_no_band=True,
                artifact_id=art_id,
            )
        )
        cb_rows.append(
            CircuitBandRecord(
                canonical_isin="INE002A01018",
                series="EQ",
                trade_date=d.isoformat(),
                symbol_at_date="YOUNGIPO",
                band_kind=CircuitBandKind.FIXED_BAND,
                band_pct=20.0,
                is_no_band=False,
                artifact_id=art_id,
            )
        )
    repo.insert_circuit_bands_batch(cb_rows)

    # Add a pending Rights event on NOLISTDT to verify CA audit capture
    repo.insert_corporate_action(
        CorporateActionRecord(
            action_id="ca_rights_nolist",
            canonical_isin="INE009A01021",
            raw_isin_reported="INE009A01021",
            ex_date=eval_days[5].isoformat(),
            action_type=CorporateActionType.RIGHTS,
            symbol_at_ex="NOLISTDT",
            series_at_ex="EQ",
            purpose_raw="Rights 1:5 @ Premium Rs 100/-",
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            identity_resolution_status=MappingResolutionStatus.RESOLVED,
            artifact_id=art_id,
        )
    )
    return cfg.db_path


def test_readonly_loader_scanner_simulator_and_reports(tmp_path: Path) -> None:
    db_path = _seed_synthetic_foundation_db(tmp_path)
    loader = HistoricalFoundationDataLoader(db_path=db_path)
    bundle = loader.load(
        warmup_start=date(2022, 12, 1),
        eval_start=date(2024, 1, 1),
        eval_end=date(2024, 3, 15),
    )

    assert "INE040A01034" in bundle.raw_bars_by_isin
    assert len(bundle.missing_listing_date_young_equities) == 1
    assert bundle.missing_listing_date_young_equities[0]["current_symbol"] == "NOLISTDT"
    assert any(p.action_type == "RIGHTS" and p.symbol_at_ex == "NOLISTDT" for p in bundle.pending_ca_assessments)

    scanner = CausalSignalScanner(bundle)
    scan = scanner.scan(eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15), progress_every=0)

    # Verify MAPPED_NO_BAND_100PCT never claims 100.0% in reported BreakoutSignalRecord.circuit_observed_pct
    for bo in scan.breakout_signals:
        if bo.circuit_band_kind == "EXPLICIT_NO_BAND":
            assert bo.circuit_observed_pct is None

    # Verify NOLISTDT was excluded from IPO_BASE detections cleanly
    assert not any(s.symbol == "NOLISTDT" for s in scan.setup_detections)

    # Verify YOUNGIPO Gate 1 is NOT silently bypassed: any IPO_BASE breakout fails Gate 1 cleanly
    ipo_bos = [b for b in scan.breakout_signals if b.strategy == "IPO_BASE"]
    for ib in ipo_bos:
        assert ib.signal_status == "REJECTED"
        assert any(fg.startswith("G1:") for fg in ib.failed_gates)

    sim = IsolatedStrategySimulator(bundle, scan, initial_equity=500_000.0)
    results = sim.run_all_strategies()
    assert set(results.keys()) == set(STRATEGY_NAMES)
    assert len(results["IPO_BASE"].trades) == 0  # Fail-closed at M5 Gate 1

    out_dir = tmp_path / "backtest_out"
    paths = ResearchBacktestReporter(bundle, scan, results, output_root=out_dir).generate_all()

    assert paths["stock_breakouts_csv"].is_file()
    assert paths["audit_json"].is_file()
    audit_data = json.loads(paths["audit_json"].read_text(encoding="utf-8"))
    assert audit_data["ipo_base_isolation_and_gate1_audit"]["m5_gate1_bypassed"] is False
    assert audit_data["corporate_actions_fail_closed_audit"]["unresolved_rights_count"] == 1

    # Verify monthly Breakout Count == listed Breakout Stocks count across all 5 strategy CSVs
    for strat in STRATEGY_NAMES:
        with open(paths[f"monthly_csv_{strat}"], "r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 36
        for row in rows:
            bc = int(row["Breakout Count"])
            stocks_txt = row["Breakout Stocks (Date)"]
            if bc == 0:
                assert stocks_txt == "—"
            else:
                assert len([x.strip() for x in stocks_txt.split(",") if x.strip()]) == bc
