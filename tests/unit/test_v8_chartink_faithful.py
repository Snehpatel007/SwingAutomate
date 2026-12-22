"""Comprehensive 18-point verification suite for V8 Chartink-Faithful Backtest System."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import tempfile
from unittest.mock import MagicMock
import zoneinfo

import numpy as np
import pandas as pd
import pytest

from swing_automate.backtest_engine.execution_sim import AdaptedCandidate, OrderType
from swing_automate.backtest_engine.models import OrderClass
from swing_automate.data_foundation.models import CircuitBandKind
from swing_automate.research_backtest import (
    BacktestVariant,
    ChartinkQualityEvaluator,
    CommonEquityUniverseEvaluator,
    ControlledRiskEnvelope,
    HistoricalFoundationDataLoader,
    IsolatedStrategySimulator,
    TrailingStopMethod,
    V8QualityConfig,
    V8QualityEvaluator,
    V8Reporter,
    V8_APPROVED_CONDITION_LABELS,
    V8_SYSTEM_VERSION,
    build_v8_rule_audit_rows,
    compute_chartink_indicators,
    compute_v7_indicators,
)
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    Level1DailyRegime,
    STRATEGY_NAMES,
    SignalScanResult,
)
from swing_automate.research_backtest.universe_cleanup import MarketCapRecord
from swing_automate.scoring_engine.models import EligibilityStatus, ScoredCandidate
from swing_automate.setup_engine.models import SetupPatternType
from tests.unit.test_research_backtest_harness import _seed_synthetic_foundation_db

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def _make_clean_df(n: int = 80, base_close: float = 200.0) -> pd.DataFrame:
    dates = pd.bdate_range("2024-01-01", periods=n)
    closes = np.linspace(base_close * 0.96, base_close, n)
    half_rng = np.full(n, 0.012)
    half_rng[-12:] = 0.004
    highs = closes * (1.0 + half_rng)
    lows = closes * (1.0 - half_rng)
    opens = closes * (1.0 - half_rng * 0.25)
    vols = np.full(n, 100_000.0)
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols},
        index=dates,
    )


def test_v8_chartink_ipo_standalone_and_no_common_stacking() -> None:
    # Young IPO with only 35 bars: Close(10d ago) > 0, Close(60d ago) NaN/absent -> IPO_BASE_GOD passes standalone!
    n = 35
    dates = pd.bdate_range("2024-01-01", periods=n)
    closes = np.linspace(100.0, 105.0, n)
    highs = closes * 1.01
    lows = closes * 0.99
    vols = np.full(n, 80_000.0)
    vols[-5:] = 60_000.0
    vols[-10:-5] = 95_000.0
    df = pd.DataFrame({"Open": closes, "High": highs, "Low": lows, "Close": closes, "Volume": vols}, index=dates)
    ci_df = compute_chartink_indicators(df)
    res_ipo = ChartinkQualityEvaluator.evaluate_df_at(ci_df, n - 1, "IPO_BASE")
    assert res_ipo.passed is True
    assert res_ipo.rule_family == "IPO_BASE_GOD_ONLY"
    # Same bar must fail Common Ultimate (lacks 100-day EMA / 60-day SMAVol warmups)
    res_flat = ChartinkQualityEvaluator.evaluate_df_at(ci_df, n - 1, "FLAT_BASE_SHELF")
    assert res_flat.passed is False


def test_v8_approved_additional_checks_and_no_lookahead() -> None:
    df = _make_clean_df(n=80, base_close=200.0)
    d_list = [idx.date() for idx in df.index]
    eval_pos = 75
    v7_df = compute_v7_indicators(df)

    # Clean setup passes V8 approved checks
    res_ok = V8QualityEvaluator.evaluate_at(v7_df, d_list, eval_pos)
    assert res_ok.passed is True
    assert res_ok.failed_conditions == ()
    assert set(V8_APPROVED_CONDITION_LABELS.keys()) == {
        "V8_ATR5_NOT_LT_ATR14",
        "V8_RANGE5_GT_8PCT",
        "V8_RANGE10_GT_11_5PCT",
        "V8_ANTISHOCK_DROP_LT_NEG5_5PCT",
        "V8_ANTISHOCK_BAR_RNG_GT_12PCT",
        "V8_UPPER_WICK_SINGLE_GT_4PCT",
        "V8_UPPER_WICK_REPEATED_4PLUS",
    }

    # Test 18: No lookahead bias — future crash at eval_pos+1 must NOT alter eval_pos
    df_fut = df.copy()
    df_fut.iloc[eval_pos + 1, df_fut.columns.get_loc("Low")] = 50.0
    df_fut.iloc[eval_pos + 1, df_fut.columns.get_loc("Close")] = 60.0
    df_fut.iloc[eval_pos + 1, df_fut.columns.get_loc("High")] = 260.0
    v7_fut = compute_v7_indicators(df_fut)
    res_fut = V8QualityEvaluator.evaluate_at(v7_fut, [idx.date() for idx in df_fut.index], eval_pos)
    assert res_fut == res_ok

    # Test 4: ATR5 < ATR14 enforced
    df_atr = df.copy()
    for ka in range(eval_pos - 4, eval_pos + 1):
        ca = float(df_atr.iloc[ka]["Close"])
        df_atr.iloc[ka, df_atr.columns.get_loc("High")] = ca * 1.035
        df_atr.iloc[ka, df_atr.columns.get_loc("Low")] = ca * 0.965
    r_atr = V8QualityEvaluator.evaluate_at(compute_v7_indicators(df_atr), d_list, eval_pos)
    assert "V8_ATR5_NOT_LT_ATR14" in r_atr.failed_conditions

    # Test 5: 5d and 10d range contraction enforced
    df_r5 = df.copy()
    df_r5.iloc[eval_pos - 2, df_r5.columns.get_loc("High")] = df_r5.iloc[eval_pos - 2]["Close"] * 1.095
    assert "V8_RANGE5_GT_8PCT" in V8QualityEvaluator.evaluate_at(compute_v7_indicators(df_r5), d_list, eval_pos).failed_conditions

    df_r10 = df.copy()
    df_r10.iloc[eval_pos - 7, df_r10.columns.get_loc("Low")] = df_r10.iloc[eval_pos - 7]["Close"] * 0.88
    assert "V8_RANGE10_GT_11_5PCT" in V8QualityEvaluator.evaluate_at(compute_v7_indicators(df_r10), d_list, eval_pos).failed_conditions

    # Test 6: Upper-wick rejection (single severe > 4% AND repeated >= 4)
    df_uw1 = df.copy()
    c_u = float(df_uw1.iloc[eval_pos - 1]["Close"])
    df_uw1.iloc[eval_pos - 1, df_uw1.columns.get_loc("Open")] = c_u * 0.995
    df_uw1.iloc[eval_pos - 1, df_uw1.columns.get_loc("High")] = c_u * 1.045
    assert "V8_UPPER_WICK_SINGLE_GT_4PCT" in V8QualityEvaluator.evaluate_at(compute_v7_indicators(df_uw1), d_list, eval_pos).failed_conditions

    df_uw4 = df.copy()
    for ku in range(eval_pos - 4, eval_pos):
        cu = float(df_uw4.iloc[ku]["Close"])
        df_uw4.iloc[ku, df_uw4.columns.get_loc("Low")] = cu * 0.985
        df_uw4.iloc[ku, df_uw4.columns.get_loc("Open")] = cu * 0.992
        df_uw4.iloc[ku, df_uw4.columns.get_loc("High")] = cu * 1.015  # <= 4%, high ratio >= 0.40, rng >= 1.5%
    assert "V8_UPPER_WICK_REPEATED_4PLUS" in V8QualityEvaluator.evaluate_at(compute_v7_indicators(df_uw4), d_list, eval_pos).failed_conditions

    # Test 7: Anti-shock (-5.5% 1d drop & >12% 1d bar range)
    df_sh = df.copy()
    df_sh.iloc[eval_pos - 6, df_sh.columns.get_loc("Close")] = df_sh.iloc[eval_pos - 7]["Close"] * 0.93
    assert "V8_ANTISHOCK_DROP_LT_NEG5_5PCT" in V8QualityEvaluator.evaluate_at(compute_v7_indicators(df_sh), d_list, eval_pos).failed_conditions

    df_br = df.copy()
    c_br = float(df_br.iloc[eval_pos - 8]["Close"])
    df_br.iloc[eval_pos - 8, df_br.columns.get_loc("High")] = c_br * 1.07
    df_br.iloc[eval_pos - 8, df_br.columns.get_loc("Low")] = c_br * 0.94
    assert "V8_ANTISHOCK_BAR_RNG_GT_12PCT" in V8QualityEvaluator.evaluate_at(compute_v7_indicators(df_br), d_list, eval_pos).failed_conditions


def test_v8_removed_v7_filters_cannot_reject_and_guards_prevent_v6_v7_leakage() -> None:
    # Build mock bundle & scan where removed V7 flags are False (v7_passed=False) while v8_passed=True!
    # Also include 3 concurrent signals to verify M6 max_positions = 2 AND SL > 8% admission AND orig early anchor!
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_p = _seed_synthetic_foundation_db(tmp_path)
        bundle = HistoricalFoundationDataLoader(db_p).load(
            warmup_start=date(2022, 12, 1), eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 29)
        )
        dates = bundle.all_trading_dates
        eval_i = dates.index(bundle.eval_trading_dates[0])
        isins = [k for k in bundle.securities.keys() if k.startswith("INE")][:3]
        assert len(isins) == 3

        # Configure bar sequence on first equity:
        # eval_i+1 triggers entry @ ~101.20; eval_i+2 hits +2.0R net (SL=91.50 -> ~9.58% > 8%! -> target ~121);
        # eval_i+4 closes below EMA20 -> eval_i+5 opens exit!
        for k_idx, isin in enumerate(isins):
            df_b = bundle.raw_bars_by_isin["INE040A01034"].copy()
            for i in range(eval_i + 1):
                df_b.iloc[i, df_b.columns.get_loc("Open")] = 100.0
                df_b.iloc[i, df_b.columns.get_loc("High")] = 100.4
                df_b.iloc[i, df_b.columns.get_loc("Low")] = 99.6
                df_b.iloc[i, df_b.columns.get_loc("Close")] = 100.0
            df_b.iloc[eval_i + 1, df_b.columns.get_loc("Open")] = 101.0
            df_b.iloc[eval_i + 1, df_b.columns.get_loc("High")] = 102.0
            df_b.iloc[eval_i + 1, df_b.columns.get_loc("Low")] = 100.8
            df_b.iloc[eval_i + 1, df_b.columns.get_loc("Close")] = 101.8
            df_b.iloc[eval_i + 2, df_b.columns.get_loc("Open")] = 102.0
            df_b.iloc[eval_i + 2, df_b.columns.get_loc("High")] = 126.0  # hits +2.0R net even with 9.58% SL (~121)
            df_b.iloc[eval_i + 2, df_b.columns.get_loc("Low")] = 101.5
            df_b.iloc[eval_i + 2, df_b.columns.get_loc("Close")] = 125.0
            df_b.iloc[eval_i + 3, df_b.columns.get_loc("Open")] = 125.0
            df_b.iloc[eval_i + 3, df_b.columns.get_loc("High")] = 135.0
            df_b.iloc[eval_i + 3, df_b.columns.get_loc("Low")] = 124.0
            df_b.iloc[eval_i + 3, df_b.columns.get_loc("Close")] = 134.0
            df_b.iloc[eval_i + 4, df_b.columns.get_loc("Open")] = 134.0
            df_b.iloc[eval_i + 4, df_b.columns.get_loc("High")] = 134.5
            df_b.iloc[eval_i + 4, df_b.columns.get_loc("Low")] = 103.2  # safely > S_net_be (~101.55)
            df_b.iloc[eval_i + 4, df_b.columns.get_loc("Close")] = 103.5  # < EMA20 (~105.3)
            df_b.iloc[eval_i + 5, df_b.columns.get_loc("Open")] = 103.5
            df_b.iloc[eval_i + 5, df_b.columns.get_loc("High")] = 104.5
            df_b.iloc[eval_i + 5, df_b.columns.get_loc("Low")] = 103.0
            df_b.iloc[eval_i + 5, df_b.columns.get_loc("Close")] = 104.0
            bundle.raw_bars_by_isin[isin] = df_b
            if hasattr(bundle, "adj_bars_by_isin") and isinstance(bundle.adj_bars_by_isin, dict):
                bundle.adj_bars_by_isin[isin] = df_b.copy()

        bo_d = dates[eval_i + 1]
        dec_d = dates[eval_i]
        det_d = dates[eval_i - 1]

        def _mk_sig(idx_s: int, isin: str, score: float) -> BreakoutSignalRecord:
            sym = bundle.securities[isin].current_symbol
            dummy_sc = MagicMock(spec=ScoredCandidate)
            # SL=91.50 on sim_entry=101.20 -> 9.58% initial SL (> 8.00%!) AND fails all removed V7 checks
            ac = AdaptedCandidate(
                original_candidate=dummy_sc,
                symbol=isin,
                setup_id=f"STP_{idx_s}",
                order_class=OrderClass.CLASS_A_STOP_LIMIT,
                order_type=OrderType.BUY_MARKETABLE_LIMIT,
                tick_size=0.05,
                trigger_price=101.0,
                sim_entry=101.20,
                stop_loss=91.50,
                risk_pct=9.58,
                net_score=score,
                sort_key=(score, idx_s),
                sector="General",
                industry="General",
                adto_20=50_000_000.0,
                circuit_band_pct=20.0,
                base_stage=1,
                quality_tier="Q1",
                pattern_type=SetupPatternType.FLAT_BASE_SHELF,
                eligibility=EligibilityStatus.BUY_ELIGIBLE,
                is_exceptional=False,
            )
            return BreakoutSignalRecord(
                signal_id=f"ORIG_EARLY_{idx_s}",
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
                pivot_price=100.0,
                entry_reference=101.0,
                sim_entry_price=101.20,
                initial_stop_loss=91.50,
                risk_per_share=9.70,
                signal_status="BUY_ELIGIBLE",
                failed_gates=(),
                restricted_gates=(),
                circuit_band_kind=CircuitBandKind.FIXED_BAND,
                circuit_observed_pct=20.0,
                level1_regime_at_breakout="L1_CONFIRMED_UPTREND",
                is_young_ipo_isolated_path=False,
                sector="General",
                industry="General",
                adto20_inr=50_000_000.0,
                adapted_candidate=ac,
                scored_candidate=dummy_sc,
                trade_execution_status="ELIGIBLE_AWAITING_SIM",
                signal_mode="PRE_BREAKOUT_STOP_LIMIT",
                signal_decision_date=dec_d,
                trigger_price=101.0,
                max_chase_limit=102.0,
                chartink_passed=True,
                # Mark ALL removed V7 filters as failed (tests #8, #9, #10!) while V8 passes!
                v7_passed=False,
                v7_failed_conditions=(
                    "V7_INITIAL_SL_GT_8PCT",
                    "V7_BREAKOUT_PROXIMITY_GT_4_5PCT",
                    "V7_OP_CIRCUIT_DOWNGRADE",
                    "V7_OP_CHRONIC_WHIPSAW",
                    "V7_OP_LOW_DELIVERY_COMBO",
                ),
                v8_passed=True,
                v8_failed_conditions=(),
            )

        sigs = [_mk_sig(0, isins[0], 95.0), _mk_sig(1, isins[1], 90.0), _mk_sig(2, isins[2], 85.0)]
        mcap_map = {
            bundle.securities[i].current_symbol.upper(): MarketCapRecord(
                "18 DEC 2026", bundle.securities[i].current_symbol.upper(), "EQ", "Test Stock", "Listed", 5e10, 5_000.0
            )
            for i in isins
        }
        u_eval = CommonEquityUniverseEvaluator(mcap_by_symbol=mcap_map, etf_symbols=set(), latest_symbol_by_isin={})
        l1 = {
            dt: Level1DailyRegime(
                session_date=dt, n50_posture="CONFIRMED_UPTREND", n500_posture="CONFIRMED_UPTREND",
                n50_ftd="NONE", n500_ftd="NONE", n50_dd25=0, n500_dd25=0, combined_l1_regime="L1_CONFIRMED_UPTREND",
            )
            for dt in dates
        }
        # Put signals ONLY in early_breakout_signals (leaving v7_early_breakout_signals EMPTY) to prove Test #9 (orig anchor!)
        scan = SignalScanResult(
            level1_regimes=l1,
            setup_detections=[],
            breakout_signals=[],
            circuit_audit_records=[],
            ca_blocked_evaluations=[],
            ipo_gate1_incompatibility_count=0,
            early_breakout_signals=sigs,
            v7_early_breakout_signals=[],
        )
        env = ControlledRiskEnvelope()

        # Test 16: V6/V7 exit or target override CANNOT leak into V8
        with pytest.raises(ValueError):
            IsolatedStrategySimulator(
                bundle, scan, variant=BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
                trailing_method_override=TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1,
            )
        with pytest.raises(ValueError):
            IsolatedStrategySimulator(
                bundle, scan, variant=BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
                partial_target_r_override=2.5,
            )

        res_v8 = IsolatedStrategySimulator(
            bundle,
            scan,
            initial_equity=500_000.0,
            variant=BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
            controlled_risk_envelope=env,
            universe_cleanup_evaluator=u_eval,
        ).run_strategy("FLAT_BASE_SHELF")

        # Tests 8, 9, 10, 17: SL > 8% (9.58%) & removed V7 flags did NOT reject; M6 max_positions=2 capped 3rd signal!
        assert res_v8.skipped_v7_quality_count == 0
        assert res_v8.skipped_v7_sl_fill_count == 0
        assert res_v8.skipped_v8_quality_count == 0
        assert len(res_v8.trades) == 2
        assert sum(1 for b in res_v8.linked_breakouts if b.trade_execution_status == "SKIPPED_M6_MAX_POSITIONS_REACHED") == 1

        # Tests 11, 12, 13, 14, 15: +2.0R partial booking, S_net_be stop lock, EMA20 runner next-open exit, NO trailing, NO 2nd target
        for t in res_v8.trades:
            assert t.partial_exit_reason == "TARGET_2.0R_PARTIAL"
            assert t.partial_qty_booked > 0
            assert t.s_net_be_price is not None and t.stop_after_partial is not None
            assert t.stop_after_partial >= t.s_net_be_price - 0.05
            assert len(t.stop_adjustments) == 1  # Single breakeven lock only; ZERO trailing stop!
            assert t.final_exit_reason == "EMA20_RUNNER_EXIT"
            assert t.final_exit_date == dates[eval_i + 5]
            assert t.final_exit_price == 103.5
            assert len(t.tranches) == 2  # Exactly 1 partial + 1 runner exit (no 2nd target)

        # Verify pre-backtest V8 rule audit matrix covers all 5 strategies cleanly
        rows = build_v8_rule_audit_rows()
        assert {r["Strategy"] for r in rows} == set(STRATEGY_NAMES)
        out_audit = V8Reporter.write_pre_backtest_rule_audit(tmp_path / "v8_audit")
        assert out_audit["v8_rule_audit_csv"].is_file()
        assert V8_SYSTEM_VERSION in out_audit["v8_rule_audit_md"].read_text(encoding="utf-8")
