"""Comprehensive verification suite for V9 Index-Regime & Capital-Aware Backtest System."""

from __future__ import annotations

import csv
from datetime import date, timedelta
import json
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from swing_automate.backtest_engine.execution_sim import AdaptedCandidate, OrderType
from swing_automate.backtest_engine.models import OrderClass
from swing_automate.data_foundation.models import CircuitBandKind
from swing_automate.research_backtest import (
    BacktestVariant,
    CapTier,
    CommonEquityUniverseEvaluator,
    ControlledRiskEnvelope,
    HistoricalFoundationDataLoader,
    Index20DMARegimeConfig,
    IsolatedStrategySimulator,
    TierIndexRegime,
    TierIndexRegimeTable,
    TrailingStopMethod,
    V8QualityEvaluator,
    V9QualityConfig,
    V9Reporter,
    V9_SYSTEM_VERSION,
    build_v9_rule_audit_rows,
    compute_v7_indicators,
    evaluate_v9_uptrend_relaxed,
    resolve_cap_tier,
)
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    Level1DailyRegime,
    SignalScanResult,
)
from swing_automate.research_backtest.universe_cleanup import MarketCapRecord
from swing_automate.scoring_engine.models import EligibilityStatus, ScoredCandidate
from swing_automate.setup_engine.models import SetupPatternType
from tests.unit.test_research_backtest_harness import _seed_synthetic_foundation_db


def _make_df(n: int = 80, base_close: float = 200.0, amplitude: float = 0.025) -> pd.DataFrame:
    dates = pd.bdate_range("2024-01-01", periods=n)
    closes = np.linspace(base_close * 0.96, base_close, n)
    rng_arr = np.full(n, amplitude * 2.0)
    # Bullish closes near top of range so upper wick is negligible
    highs = closes * (1.0 + rng_arr * 0.05)
    lows = closes * (1.0 - rng_arr * 0.95)
    opens = lows * 1.001
    vols = np.full(n, 200_000.0)
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols},
        index=dates,
    )


def _uniform_regime_table(
    dates: list[date],
    regime: TierIndexRegime,
) -> TierIndexRegimeTable:
    n = len(dates)
    idx = pd.to_datetime(dates)
    if regime == TierIndexRegime.UPTREND:
        closes = np.linspace(10000.0, 12000.0, n)
    elif regime == TierIndexRegime.DOWNTREND:
        closes = np.linspace(12000.0, 9000.0, n)
    else:
        closes = np.full(n, 10000.0)
    df = pd.DataFrame({"Close": closes}, index=idx)
    return TierIndexRegimeTable(
        {"CNX_SMALLCAP": df.copy(), "CNX_MIDCAP": df.copy(), "NIFTY_500": df.copy()},
        Index20DMARegimeConfig(),
    )


def test_cap_tier_routing_and_strict_causality() -> None:
    cfg = Index20DMARegimeConfig()
    assert resolve_cap_tier(500.0, cfg) == (CapTier.SMALLCAP, "CNX_SMALLCAP")
    assert resolve_cap_tier(5_000.0, cfg) == (CapTier.SMALLCAP, "CNX_SMALLCAP")
    assert resolve_cap_tier(5_000.01, cfg) == (CapTier.MIDCAP, "CNX_MIDCAP")
    assert resolve_cap_tier(20_000.0, cfg) == (CapTier.MIDCAP, "CNX_MIDCAP")
    assert resolve_cap_tier(20_000.01, cfg) == (CapTier.LARGECAP, "NIFTY_500")
    assert resolve_cap_tier(None, cfg) == (CapTier.UNKNOWN, "NIFTY_500")

    d0 = date(2024, 1, 1)
    dts_pre = pd.bdate_range(d0, periods=30)
    dts_full = pd.bdate_range(d0, periods=35)
    df_pre = pd.DataFrame({"Close": [1000.0 + i * 15.0 for i in range(30)]}, index=dts_pre)
    df_full = pd.DataFrame(
        {"Close": [1000.0 + i * 15.0 for i in range(30)] + [400.0] * 5},
        index=dts_full,
    )

    snaps_pre = TierIndexRegimeTable._build_index_snapshots("CNX_SMALLCAP", df_pre, cfg)
    snaps_full = TierIndexRegimeTable._build_index_snapshots("CNX_SMALLCAP", df_full, cfg)
    target_dt = dts_pre[-1].date()
    assert snaps_pre[target_dt].regime == TierIndexRegime.UPTREND
    assert snaps_full[target_dt] == snaps_pre[target_dt]
    assert snaps_full[dts_full[-1].date()].regime == TierIndexRegime.DOWNTREND


def test_real_vault_tier_indices_if_available() -> None:
    vault_root = Path("evaluations/historical_vault_2019_2026")
    if not (vault_root / "benchmarks" / "ind_close_all").is_dir():
        pytest.skip("2019-2026 vault directory not present in test environment")
    tbl = TierIndexRegimeTable.from_vault(
        vault_root,
        start_date=date(2021, 1, 1),
        end_date=date(2021, 3, 31),
    )
    for k in ("CNX_SMALLCAP", "CNX_MIDCAP", "NIFTY_500"):
        assert any(s.index_key == k for s in tbl.all_snapshots())
        assert (
            tbl.resolve_for_stock(
                2500.0 if k == "CNX_SMALLCAP" else (10000.0 if k == "CNX_MIDCAP" else 35000.0),
                date(2021, 2, 15),
            )[1]
            == k
        )


def test_v9_uptrend_relaxed_quality_thresholds_and_causality() -> None:
    # Wide prior volatility (~9% bars before D-5) settling into ~4.6% bars at D-4..D -> Range5 ~9.5% (>8% V8, <=12% V9)
    df = _make_df(n=80, base_close=200.0, amplitude=0.045)
    d_list = [idx.date() for idx in df.index]
    eval_pos = 75
    df_mod = df.copy()
    c0 = float(df_mod.iloc[eval_pos]["Close"])
    for idx_off, k in enumerate(range(eval_pos - 4, eval_pos + 1)):
        hi = c0 * (1.005 if idx_off < 4 else 1.015)
        lo = c0 * (0.918 if idx_off == 0 else 0.965)
        df_mod.iloc[k, df_mod.columns.get_loc("High")] = hi
        df_mod.iloc[k, df_mod.columns.get_loc("Low")] = lo
        df_mod.iloc[k, df_mod.columns.get_loc("Close")] = hi * 0.996
        df_mod.iloc[k, df_mod.columns.get_loc("Open")] = lo * 1.004
    v7_df = compute_v7_indicators(df_mod)
    strict_res = V8QualityEvaluator.evaluate_at(v7_df, d_list, eval_pos)
    up_res = evaluate_v9_uptrend_relaxed(v7_df, d_list, eval_pos, V9QualityConfig())
    assert strict_res.passed is False
    assert "V8_RANGE5_GT_8PCT" in strict_res.failed_conditions
    assert up_res.passed is True

    # Mutating day D+1 (breakout day) must NOT affect eval_at(eval_pos) which stops at D-1
    df_future = df_mod.copy()
    df_future.iloc[eval_pos + 1, df_future.columns.get_loc("Low")] = 50.0
    df_future.iloc[eval_pos + 1, df_future.columns.get_loc("High")] = 350.0
    up_res_future = evaluate_v9_uptrend_relaxed(compute_v7_indicators(df_future), d_list, eval_pos, V9QualityConfig())
    assert up_res_future == up_res


def _seed_v9_bundle(tmp_path: Path, eval_start: date = date(2024, 1, 1)):
    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path).load(
        warmup_start=date(2022, 12, 1),
        eval_start=eval_start,
        eval_end=date(2024, 3, 29),
    )
    isins = [k for k in sorted(bundle.securities.keys()) if k.startswith("INE")][:3]
    assert len(isins) == 3
    return db_path, bundle, isins


def _build_sig(
    *,
    idx_s: int,
    isin: str,
    sym: str,
    bo_d: date,
    dec_d: date,
    det_d: date,
    pivot: float = 100.0,
    trig: float = 101.0,
    stop: float = 92.0,
    strict_m5_pass: bool = True,
    v8_pass: bool = True,
    v9_up_pass: bool = True,
    score: float = 90.0,
) -> BreakoutSignalRecord:
    dummy_sc = MagicMock(spec=ScoredCandidate)
    risk_pct = round((101.20 - stop) / 101.20 * 100.0, 2)
    ac_obj = AdaptedCandidate(
        original_candidate=dummy_sc,
        symbol=isin,
        setup_id=f"STP_{idx_s}",
        order_class=OrderClass.CLASS_A_STOP_LIMIT,
        order_type=OrderType.BUY_MARKETABLE_LIMIT,
        tick_size=0.05,
        trigger_price=trig,
        sim_entry=101.20,
        stop_loss=stop,
        risk_pct=risk_pct,
        net_score=score,
        sort_key=(score, idx_s),
        sector="General",
        industry="General",
        adto_20=80_000_000.0,
        circuit_band_pct=20.0,
        base_stage=1,
        quality_tier="Q1",
        pattern_type=SetupPatternType.FLAT_BASE_SHELF,
        eligibility=EligibilityStatus.BUY_ELIGIBLE,
        is_exceptional=False,
    )
    return BreakoutSignalRecord(
        signal_id=f"V9_SIG_{idx_s}",
        canonical_isin=isin,
        symbol=sym,
        company_name=sym,
        strategy="FLAT_BASE_SHELF",
        setup_id=f"STP_{idx_s}",
        base_id=f"BASE_{idx_s}",
        setup_detection_date=det_d,
        breakout_date=bo_d,
        next_session_date=bo_d,
        year=bo_d.year,
        month=bo_d.month,
        pivot_price=pivot,
        entry_reference=trig,
        sim_entry_price=101.20,
        initial_stop_loss=stop,
        risk_per_share=round(101.20 - stop, 4),
        signal_status="BUY_ELIGIBLE" if strict_m5_pass else "REJECTED",
        failed_gates=() if strict_m5_pass else ("G6_RISK_CEILING",),
        restricted_gates=(),
        circuit_band_kind=CircuitBandKind.FIXED_BAND,
        circuit_observed_pct=20.0,
        level1_regime_at_breakout="L1_CONFIRMED_UPTREND",
        is_young_ipo_isolated_path=False,
        sector="General",
        industry="General",
        adto20_inr=80_000_000.0,
        adapted_candidate=ac_obj if strict_m5_pass else None,
        scored_candidate=dummy_sc,
        trade_execution_status="ELIGIBLE_AWAITING_SIM" if strict_m5_pass else "REJECTED_M5_GATES",
        signal_mode="PRE_BREAKOUT_STOP_LIMIT",
        signal_decision_date=dec_d,
        trigger_price=trig,
        max_chase_limit=round(pivot * 1.04, 2),
        chartink_passed=True,
        v7_passed=False,
        v8_passed=v8_pass,
        v8_failed_conditions=() if v8_pass else ("V8_RANGE5_GT_8PCT",),
        v9_uptrend_passed=v9_up_pass,
        v9_uptrend_failed_conditions=() if v9_up_pass else ("V9_UP_RANGE5_GT_12PCT",),
        v9_relaxed_adapted_candidate=None if strict_m5_pass else ac_obj,
    )


def _set_flat_then_target_and_ema_exit(df: pd.DataFrame, eval_i: int) -> pd.DataFrame:
    df_b = df.copy()
    for i in range(max(0, eval_i - 30), eval_i + 1):
        df_b.iloc[i, df_b.columns.get_loc("Open")] = 99.9
        df_b.iloc[i, df_b.columns.get_loc("High")] = 100.4
        df_b.iloc[i, df_b.columns.get_loc("Low")] = 99.6
        df_b.iloc[i, df_b.columns.get_loc("Close")] = 100.0
    # eval_i + 1: breakout fill @ ~101.0
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("Open")] = 101.0
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("High")] = 102.0
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("Low")] = 100.8
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("Close")] = 101.8
    # eval_i + 2: strong rally hitting +2.0R net even on ~14.6% SL (target ~132 -> High=136)
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("Open")] = 102.0
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("High")] = 136.0
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("Low")] = 101.5
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("Close")] = 134.0
    # eval_i + 3: runner push
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("Open")] = 134.0
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("High")] = 140.0
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("Low")] = 133.0
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("Close")] = 138.0
    # eval_i + 4: close drops < EMA20 while Low > S_net_be
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("Open")] = 137.0
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("High")] = 137.5
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("Low")] = 103.5
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("Close")] = 104.0
    # eval_i + 5: next-open EMA20 runner exit @ 104.2
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("Open")] = 104.2
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("High")] = 105.0
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("Low")] = 103.8
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("Close")] = 104.5
    return df_b


def test_v9_downtrend_100pct_cash_and_uptrend_aggressive_deployment(tmp_path: Path) -> None:
    db_path, bundle, isins = _seed_v9_bundle(tmp_path)
    dates = bundle.all_trading_dates
    eval_i = dates.index(bundle.eval_trading_dates[0])
    base_df = bundle.raw_bars_by_isin["INE040A01034"].copy()
    for isin in isins:
        df_b = _set_flat_then_target_and_ema_exit(base_df, eval_i)
        bundle.raw_bars_by_isin[isin] = df_b
        if hasattr(bundle, "adj_bars_by_isin") and isinstance(bundle.adj_bars_by_isin, dict):
            bundle.adj_bars_by_isin[isin] = df_b.copy()

    bo_d, dec_d, det_d = dates[eval_i + 1], dates[eval_i], dates[eval_i - 1]
    sigs = [
        _build_sig(
            idx_s=0, isin=isins[0], sym=bundle.securities[isins[0]].current_symbol,
            bo_d=bo_d, dec_d=dec_d, det_d=det_d, stop=86.40,
            strict_m5_pass=False, v8_pass=False, v9_up_pass=True, score=95.0,
        ),
        _build_sig(
            idx_s=1, isin=isins[1], sym=bundle.securities[isins[1]].current_symbol,
            bo_d=bo_d, dec_d=dec_d, det_d=det_d, stop=93.00,
            strict_m5_pass=True, v8_pass=True, v9_up_pass=True, score=92.0,
        ),
        _build_sig(
            idx_s=2, isin=isins[2], sym=bundle.securities[isins[2]].current_symbol,
            bo_d=bo_d, dec_d=dec_d, det_d=det_d, stop=93.00,
            strict_m5_pass=True, v8_pass=True, v9_up_pass=True, score=88.0,
        ),
    ]
    mcaps = [2_500.0, 12_000.0, 45_000.0]
    mcap_map = {
        bundle.securities[i].current_symbol.upper(): MarketCapRecord(
            "18 DEC 2026", bundle.securities[i].current_symbol.upper(), "EQ", "Test Stock", "Listed", mcaps[idx] * 1e7, mcaps[idx]
        )
        for idx, i in enumerate(isins)
    }
    u_eval = CommonEquityUniverseEvaluator(mcap_by_symbol=mcap_map, etf_symbols=set(), latest_symbol_by_isin={})
    u_class, u_audit = u_eval.evaluate_all(bundle.securities.values())

    l1 = {
        dt: Level1DailyRegime(
            session_date=dt, n50_posture="CONFIRMED_UPTREND", n500_posture="CONFIRMED_UPTREND",
            n50_ftd="NONE", n500_ftd="NONE", n50_dd25=0, n500_dd25=0, combined_l1_regime="L1_CONFIRMED_UPTREND",
        )
        for dt in dates
    }
    scan = SignalScanResult(
        level1_regimes=l1, setup_detections=[], breakout_signals=[], circuit_audit_records=[],
        ca_blocked_evaluations=[], ipo_gate1_incompatibility_count=0,
        early_breakout_signals=sigs, v7_early_breakout_signals=[],
    )

    with pytest.raises(ValueError):
        IsolatedStrategySimulator(
            bundle, scan, variant=BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
            trailing_method_override=TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1,
        )
    with pytest.raises(ValueError):
        IsolatedStrategySimulator(
            bundle, scan, variant=BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
            partial_target_r_override=2.5,
        )

    # DOWNTREND -> 0 trades executed (100% cash preservation on new entries)
    tbl_down = _uniform_regime_table(list(dates), TierIndexRegime.DOWNTREND)
    res_down = IsolatedStrategySimulator(
        bundle, scan, initial_equity=1_000_000.0,
        variant=BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
        controlled_risk_envelope=ControlledRiskEnvelope(),
        universe_cleanup_evaluator=u_eval,
        v9_tier_regime_table=tbl_down,
    ).run_strategy("FLAT_BASE_SHELF")
    assert len(res_down.trades) == 0
    assert res_down.skipped_v9_downtrend_count >= 1

    # UPTREND -> all 3 simultaneous positions (> M6 max_positions=2!), including M5 G6-relaxed trade
    tbl_up = _uniform_regime_table(list(dates), TierIndexRegime.UPTREND)
    res_all_v9 = IsolatedStrategySimulator(
        bundle, scan, initial_equity=1_000_000.0,
        variant=BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
        controlled_risk_envelope=ControlledRiskEnvelope(),
        universe_cleanup_evaluator=u_eval,
        v9_tier_regime_table=tbl_up,
    ).run_all_strategies()
    res_up = res_all_v9["FLAT_BASE_SHELF"]
    assert len(res_up.trades) == 3
    assert sum(1 for t in res_up.trades if "V9_M5_G6G7_RELAXED=True" in t.execution_tags) == 1
    for t in res_up.trades:
        notional = t.entry_price * t.initial_shares
        assert 95_000.0 <= notional <= 152_000.0
        assert t.partial_exit_reason == "TARGET_2.0R_PARTIAL"
        assert t.final_exit_reason == "EMA20_RUNNER_EXIT"
        assert t.final_exit_price == 104.2

    out_dir = tmp_path / "v9_rep"
    paths = V9Reporter(
        bundle=bundle,
        scan_result=scan,
        v9_results=res_all_v9,
        comparison_results={V9_SYSTEM_VERSION: res_all_v9},
        controlled_envelope=ControlledRiskEnvelope(),
        output_root=out_dir,
        universe_classifications=u_class,
        universe_audit=u_audit,
        tier_regime_table=tbl_up,
        hf_db_path=db_path,
    ).generate_all()
    audit_json = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    assert audit_json["reconciliation"]["passed"] is True
    assert audit_json["reconciliation"]["mismatches"] == 0
    assert paths["v9_regime_performance_csv"].is_file()
    assert paths["v9_tier_index_timeline_csv"].is_file()
    assert paths["v9_final_report_md"].is_file()
    with open(paths["v9_regime_performance_csv"], "r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert any(r["Breakdown Type"] == "BY_REGIME" and r["Bucket"] == "UPTREND" and int(r["Executed Trades"]) == 3 for r in rows)


def test_v9_sideways_probe_to_moderate_step_up_and_cooldown(tmp_path: Path) -> None:
    db_path, bundle, isins = _seed_v9_bundle(tmp_path, eval_start=date(2023, 11, 1))
    dates = bundle.all_trading_dates
    e0 = dates.index(bundle.eval_trading_dates[0])
    mcap_map = {
        bundle.securities[i].current_symbol.upper(): MarketCapRecord(
            "18 DEC 2026", bundle.securities[i].current_symbol.upper(), "EQ", "Test Stock", "Listed", 3_000.0 * 1e7, 3_000.0
        )
        for i in isins
    }
    u_eval = CommonEquityUniverseEvaluator(mcap_by_symbol=mcap_map, etf_symbols=set(), latest_symbol_by_isin={})
    tbl_side = _uniform_regime_table(list(dates), TierIndexRegime.SIDEWAYS)
    l1 = {
        dt: Level1DailyRegime(
            session_date=dt, n50_posture="UPTREND_UNDER_PRESSURE", n500_posture="UPTREND_UNDER_PRESSURE",
            n50_ftd="NONE", n500_ftd="NONE", n50_dd25=0, n500_dd25=0, combined_l1_regime="L1_UNDER_PRESSURE",
        )
        for dt in dates
    }

    base_df = bundle.raw_bars_by_isin["INE040A01034"].copy()
    for idx_u, i_pos in enumerate((e0 + 5, e0 + 14, e0 + 25)):
        df_b = _set_flat_then_target_and_ema_exit(base_df, i_pos)
        isin = isins[idx_u]
        bundle.raw_bars_by_isin[isin] = df_b
        if hasattr(bundle, "adj_bars_by_isin") and isinstance(bundle.adj_bars_by_isin, dict):
            bundle.adj_bars_by_isin[isin] = df_b.copy()

    sigs = [
        _build_sig(
            idx_s=0, isin=isins[0], sym=bundle.securities[isins[0]].current_symbol,
            bo_d=dates[e0 + 6], dec_d=dates[e0 + 5], det_d=dates[e0 + 4], stop=93.0,
        ),
        _build_sig(
            idx_s=1, isin=isins[1], sym=bundle.securities[isins[1]].current_symbol,
            bo_d=dates[e0 + 7], dec_d=dates[e0 + 6], det_d=dates[e0 + 5], stop=93.0,
        ),
        _build_sig(
            idx_s=2, isin=isins[1], sym=bundle.securities[isins[1]].current_symbol,
            bo_d=dates[e0 + 15], dec_d=dates[e0 + 14], det_d=dates[e0 + 13], stop=93.0,
        ),
        _build_sig(
            idx_s=3, isin=isins[2], sym=bundle.securities[isins[2]].current_symbol,
            bo_d=dates[e0 + 26], dec_d=dates[e0 + 25], det_d=dates[e0 + 24], stop=93.0,
        ),
    ]
    scan = SignalScanResult(
        level1_regimes=l1, setup_detections=[], breakout_signals=[], circuit_audit_records=[],
        ca_blocked_evaluations=[], ipo_gate1_incompatibility_count=0,
        early_breakout_signals=sigs, v7_early_breakout_signals=[],
    )
    res_side = IsolatedStrategySimulator(
        bundle, scan, initial_equity=1_000_000.0,
        variant=BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
        controlled_risk_envelope=ControlledRiskEnvelope(),
        universe_cleanup_evaluator=u_eval,
        v9_tier_regime_table=tbl_side,
    ).run_strategy("FLAT_BASE_SHELF")

    assert res_side.skipped_v9_sideways_cooldown_count == 1
    assert len(res_side.trades) == 3
    assert res_side.trades[0].rolling_tier_at_entry == "V9_SIDEWAYS_PROBE_5.0%"
    assert res_side.trades[1].rolling_tier_at_entry == "V9_SIDEWAYS_PROBE_5.0%"
    assert res_side.trades[2].rolling_tier_at_entry == "V9_SIDEWAYS_MOD_8.0%"
    assert 48_000.0 <= res_side.trades[0].entry_price * res_side.trades[0].initial_shares <= 51_000.0
    assert 78_000.0 <= res_side.trades[2].entry_price * res_side.trades[2].initial_shares <= 81_000.0
    assert len(build_v9_rule_audit_rows()) >= 8
