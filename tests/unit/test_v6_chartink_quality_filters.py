"""Unit and integration tests for v6 Chartink-inspired setup quality filters."""

from __future__ import annotations

import csv
from datetime import date, timedelta
import json
from typing import Dict

import numpy as np
import pandas as pd

from swing_automate.backtest_engine.data_universe import PITCorporateActionAdjuster
from swing_automate.research_backtest import (
    BacktestVariant,
    CausalSignalScanner,
    ChartinkQualityEvaluator,
    ControlledRiskEnvelope,
    ControlledRiskReporter,
    HistoricalFoundationDataLoader,
    IsolatedStrategySimulator,
    compute_chartink_indicators,
)
from tests.unit.test_research_backtest_harness import _seed_synthetic_foundation_db


def _base_passing_common_row() -> Dict[str, float]:
    """Synthetic fully-compliant row satisfying Ultimate Setups GOD Common + Group 1."""
    return {
        "Close": 220.0,
        "High": 222.0,
        "Low": 218.0,
        "Volume": 80_000.0,
        "EMA20": 210.0,
        "EMA50": 195.0,
        "EMA100": 180.0,
        "SMA50": 196.0,
        "SMA150": 175.0,
        "SMA200": 160.0,
        "SMA220": 155.0,
        "RSI14": 68.0,
        "VOL_MAX30": 300_000.0,
        "VOL_SMA5": 70_000.0,
        "VOL_SMA10": 85_000.0,
        "VOL_SMA20": 100_000.0,
        "VOL_SMA60": 120_000.0,
        "MAX10_H": 224.0,
        "MIN10_L": 210.0,  # (224-210)=14 < 22.4 (10%)
        "MAX20_H": 230.0,
        "MIN20_L": 190.0,  # fails G2 range
        "MAX30_H": 228.0,  # (228-220)=8 < 22.8 (10%)
        "MIN30_L": 195.0,  # range30=33 > range10=14
        "MAX40_H": 245.0,
        "MIN40_L": 180.0,  # fails G3 range
        "MAX60_H": 250.0,  # fails G3 prox
        "MAX260_H": 240.0,  # 220 >= 192 (80%)
        "ATR7": 3.5,
        "ATR14": 5.0,
        "ROC60": 28.0,
        "ROC63": 26.0,
        "ROC120": 10.0,  # fails G3 ROC120
        "CLOSE_10D_AGO": 205.0,
        "CLOSE_60D_AGO": float("nan"),
    }


def test_ultimate_common_every_condition_and_or_groups() -> None:
    for strat in ("POLE_AND_FLAG", "FLAT_BASE_SHELF", "CONVENTIONAL_CONSOLIDATION"):
        row = _base_passing_common_row()
        res = ChartinkQualityEvaluator.evaluate_row(row, strat)
        assert res.passed is True
        assert res.passed_common_groups == ("ULTIMATE_GROUP_1",)
        assert "DEFERRED_ULTIMATE_MARKET_CAP_500_TO_50000_UNAVAILABLE" in res.deferred_conditions

    # Single-rule failure checks on Common conditions
    mutations = [
        ("Close", 209.0, "ULT_CLOSE_GT_EMA20"),
        ("RSI14", 50.0, "ULT_RSI14_50_90"),
        ("RSI14", 90.0, "ULT_RSI14_50_90"),
        ("Volume", 10_000.0, "ULT_VOL_GT_10000"),
        ("VOL_MAX30", 240_000.0, "ULT_MAXVOL30_GT_2X_SMAVOL60"),
        ("VOL_SMA5", 100_000.0, "ULT_SMAVOL5_LT_SMAVOL20"),
        ("EMA20", 195.0, "ULT_EMA20_GT_EMA50"),
        ("EMA50", 180.0, "ULT_EMA50_GT_EMA100"),
    ]
    for k, bad_v, expected_code in mutations:
        bad = _base_passing_common_row()
        bad[k] = bad_v
        if k == "EMA20":
            bad["Close"] = 220.0
        res = ChartinkQualityEvaluator.evaluate_row(bad, "FLAT_BASE_SHELF")
        assert res.passed is False
        assert expected_code in res.failed_conditions

    # OR-group isolation: Group 2 alone passes, Group 3 alone passes, mixed partial fails
    g2_only = _base_passing_common_row()
    g2_only.update(
        {
            "MIN10_L": 195.0,   # breaks G1 range10
            "ROC60": 22.0,      # breaks G1 (>25), passes G2 (>20)
            "MAX20_H": 228.0,
            "MIN20_L": 205.0,   # 23 < 27.36 (12%)
            "MAX40_H": 235.0,   # 235-220=15 < 23.5 (10%)
            "MIN40_L": 180.0,   # breaks G3 range40
        }
    )
    res_g2 = ChartinkQualityEvaluator.evaluate_row(g2_only, "POLE_AND_FLAG")
    assert res_g2.passed is True
    assert res_g2.passed_common_groups == ("ULTIMATE_GROUP_2",)

    g3_only = _base_passing_common_row()
    g3_only.update(
        {
            "MIN10_L": 195.0,   # breaks G1
            "ROC60": 18.0,      # breaks G1 and G2
            "MAX40_H": 230.0,
            "MIN40_L": 200.0,   # 30 < 34.5 (15%)
            "MAX60_H": 235.0,   # 235-220=15 < 23.5 (10%)
            "ROC120": 16.0,     # passes G3 (>15)
        }
    )
    res_g3 = ChartinkQualityEvaluator.evaluate_row(g3_only, "CONVENTIONAL_CONSOLIDATION")
    assert res_g3.passed is True
    assert res_g3.passed_common_groups == ("ULTIMATE_GROUP_3",)

    # Mixed partial conditions across groups (1 from G1, 1 from G2, 1 from G3) must FAIL
    mixed_fail = _base_passing_common_row()
    mixed_fail.update(
        {
            "ROC60": 19.0,      # kills G1 and G2
            "ROC120": 10.0,     # kills G3
            "MAX40_H": 230.0,
            "MIN40_L": 200.0,   # passes G3 range only
            "MAX60_H": 235.0,   # passes G3 prox only
        }
    )
    res_mix = ChartinkQualityEvaluator.evaluate_row(mixed_fail, "POLE_AND_FLAG")
    assert res_mix.passed is False
    assert "ULT_CONTRACTION_MOMENTUM_OR_GROUPS" in res_mix.failed_conditions


def test_vcp_specific_conditions_and_strategy_scoping() -> None:
    # A row satisfying Ultimate Common ONLY must pass POLE_AND_FLAG / FLAT_BASE / CONV
    # even when it violates VCP GOD rules (`ATR7 > ATR14`, `Volume > SMA(Vol,20)`, `SMA150 < SMA200`).
    row_common_only = _base_passing_common_row()
    row_common_only["ATR7"] = 8.0
    row_common_only["ATR14"] = 5.0
    row_common_only["Volume"] = 120_000.0
    row_common_only["VOL_SMA20"] = 90_000.0
    row_common_only["VOL_SMA5"] = 80_000.0
    row_common_only["SMA50"] = 150.0
    row_common_only["SMA150"] = 160.0
    row_common_only["SMA200"] = 170.0
    row_common_only["SMA220"] = 175.0
    for s in ("POLE_AND_FLAG", "FLAT_BASE_SHELF", "CONVENTIONAL_CONSOLIDATION"):
        assert ChartinkQualityEvaluator.evaluate_row(row_common_only, s).passed is True
    # But VCP must fail on all violated VCP GOD conditions
    vcp_fail = ChartinkQualityEvaluator.evaluate_row(row_common_only, "VCP")
    assert vcp_fail.passed is False
    assert "VCP_ATR7_LT_ATR14" in vcp_fail.failed_conditions
    assert "VCP_VOL_LT_SMAVOL20" in vcp_fail.failed_conditions
    assert "VCP_SMA50_GT_SMA150" in vcp_fail.failed_conditions
    assert "VCP_SMA150_GT_SMA200" in vcp_fail.failed_conditions
    assert "VCP_SMA200_GT_SMA220" in vcp_fail.failed_conditions

    # Base VCP row passes both Common and VCP GOD
    base_vcp = _base_passing_common_row()
    res_ok = ChartinkQualityEvaluator.evaluate_row(base_vcp, "VCP")
    assert res_ok.passed is True
    assert "DEFERRED_VCP_MARKET_CAP_2000_TO_20000_UNAVAILABLE" in res_ok.deferred_conditions

    # Every individual VCP GOD rule fails when breached
    vcp_mutations = [
        ("ATR7", 5.0, "VCP_ATR7_LT_ATR14"),
        ("MIN10_L", 190.0, "VCP_RANGE10_LT_RANGE30"),   # range10=34 >= range30=33
        ("Volume", 100_000.0, "VCP_VOL_LT_SMAVOL20"),
        ("VOL_SMA5", 85_000.0, "VCP_SMAVOL5_LT_SMAVOL10"),
        ("Close", 195.0, "VCP_CLOSE_GT_SMA50"),
        ("SMA50", 175.0, "VCP_SMA50_GT_SMA150"),
        ("SMA150", 160.0, "VCP_SMA150_GT_SMA200"),
        ("MAX260_H", 280.0, "VCP_CLOSE_GE_80PCT_MAX260H"),  # 220 < 224
        ("Volume", 50_000.0, "VCP_VOL_GT_50000"),
        ("RSI14", 55.0, "VCP_RSI14_55_85"),
        ("RSI14", 85.0, "VCP_RSI14_55_85"),
        ("ROC63", 10.0, "VCP_ROC63_GT_10"),
        ("SMA200", 155.0, "VCP_SMA200_GT_SMA220"),
    ]
    for k, bad_v, expected_code in vcp_mutations:
        bad = _base_passing_common_row()
        bad[k] = bad_v
        res = ChartinkQualityEvaluator.evaluate_row(bad, "VCP")
        assert res.passed is False
        assert expected_code in res.failed_conditions


def test_ipo_base_god_rules_and_no_cross_contamination() -> None:
    # Young IPO row: has 30 bars (NaN EMA100 / VOL_SMA60 / ROC60 / ROC120 / CLOSE_60D_AGO)
    # Must PASS IPO_BASE without needing Common's 60-120 bar warmups!
    ipo_row = {
        "Close": 100.0,
        "High": 102.0,
        "Low": 97.0,
        "Volume": 75_000.0,
        "MAX10_H": 105.0,
        "MIN10_L": 88.0,  # range=17 < 21 (20%), Close 100 > 94.5 (90%)
        "VOL_SMA5": 65_000.0,
        "VOL_SMA10": 90_000.0,
        "CLOSE_10D_AGO": 92.0,
        "CLOSE_60D_AGO": float("nan"),
        "EMA20": float("nan"),
        "EMA100": float("nan"),
        "VOL_SMA60": float("nan"),
        "ROC60": float("nan"),
        "ROC120": float("nan"),
    }
    res_ipo = ChartinkQualityEvaluator.evaluate_row(ipo_row, "IPO_BASE")
    assert res_ipo.passed is True
    assert res_ipo.rule_family == "IPO_BASE_GOD_ONLY"
    assert res_ipo.deferred_conditions == ("DEFERRED_IPO_MARKET_CAP_300_TO_50000_UNAVAILABLE",)

    ipo_mutations = [
        ("CLOSE_10D_AGO", float("nan"), "IPO_CLOSE_10D_AGO_GT_0"),
        ("CLOSE_10D_AGO", 0.0, "IPO_CLOSE_10D_AGO_GT_0"),
        ("CLOSE_60D_AGO", 80.0, "IPO_CLOSE_60D_AGO_NOT_GT_0"),  # "fails all" violated
        ("Volume", 50_000.0, "IPO_VOL_GT_50000"),
        ("MIN10_L", 83.0, "IPO_RANGE10_LT_20PCT_MAX10H"),      # 105-83=22 >= 21
        ("Close", 94.5, "IPO_CLOSE_GT_90PCT_MAX10H"),
        ("VOL_SMA5", 90_000.0, "IPO_SMAVOL5_LT_SMAVOL10"),
    ]
    for k, bad_v, expected_code in ipo_mutations:
        bad = dict(ipo_row)
        bad[k] = bad_v
        res = ChartinkQualityEvaluator.evaluate_row(bad, "IPO_BASE")
        assert res.passed is False
        assert expected_code in res.failed_conditions

    # Mature strategies must NOT apply IPO_CLOSE_60D_AGO_NOT_GT_0 when CLOSE_60D_AGO > 0
    mature_row = _base_passing_common_row()
    mature_row["CLOSE_60D_AGO"] = 120.0
    assert ChartinkQualityEvaluator.evaluate_row(mature_row, "POLE_AND_FLAG").passed is True
    assert ChartinkQualityEvaluator.evaluate_row(mature_row, "VCP").passed is True
    assert ChartinkQualityEvaluator.evaluate_row(mature_row, "IPO_BASE").passed is False


def test_warmup_missing_data_no_lookahead_and_causal_split() -> None:
    dates = pd.bdate_range("2023-01-02", periods=280)
    close = np.linspace(100.0, 260.0, len(dates))
    vol = np.full(len(dates), 80_000.0)
    vol[-45:-15] = 350_000.0  # prior volume spike within last 30 sessions
    vol[-10:] = 60_000.0      # recent drying below SMA20 / SMA10
    df = pd.DataFrame(
        {
            "Open": close * 0.995,
            "High": close * 1.008,
            "Low": close * 0.990,
            "Close": close,
            "Volume": vol,
        },
        index=dates,
    )
    ci = compute_chartink_indicators(df)

    # Warm-up enforcement: bar 10 (only 11 sessions) cannot silently pass Common or VCP
    res_early = ChartinkQualityEvaluator.evaluate_df_at(ci, 10, "POLE_AND_FLAG")
    assert res_early.passed is False
    assert "ULT_EMA20_GT_EMA50" in res_early.failed_conditions
    assert "ULT_EMA50_GT_EMA100" in res_early.failed_conditions
    assert "ULT_MAXVOL30_GT_2X_SMAVOL60" in res_early.failed_conditions

    # Point-in-time no-lookahead test at eval_pos = 265:
    # Future crashes at indices > 265 must NOT alter result at 265.
    eval_pos = 265
    res_orig = ChartinkQualityEvaluator.evaluate_df_at(ci, eval_pos, "VCP")
    df_fut = df.copy()
    df_fut.iloc[eval_pos + 1 :, df_fut.columns.get_loc("Close")] = 1.0
    df_fut.iloc[eval_pos + 1 :, df_fut.columns.get_loc("High")] = 2.0
    df_fut.iloc[eval_pos + 1 :, df_fut.columns.get_loc("Low")] = 0.5
    df_fut.iloc[eval_pos + 1 :, df_fut.columns.get_loc("Volume")] = 1.0
    ci_fut = compute_chartink_indicators(df_fut)
    res_fut = ChartinkQualityEvaluator.evaluate_df_at(ci_fut, eval_pos, "VCP")
    assert res_orig == res_fut

    # Missing NaN Close fails closed cleanly
    df_nan = df.copy()
    df_nan.iloc[eval_pos, df_nan.columns.get_loc("Close")] = np.nan
    ci_nan = compute_chartink_indicators(df_nan)
    res_nan = ChartinkQualityEvaluator.evaluate_df_at(ci_nan, eval_pos, "FLAT_BASE_SHELF")
    assert res_nan.passed is False
    assert "ULT_CLOSE_GT_EMA20" in res_nan.failed_conditions

    # Causal split consistency: on ex_date, adjusting historical df by 2:1 preserves ROC and Close/EMA20 ratio
    ex_dt = dates[270].date()
    df_pre_ca = df.iloc[:271].copy()
    ci_pre = compute_chartink_indicators(df_pre_ca)
    df_adj = PITCorporateActionAdjuster.apply_ex_date_adjustment(df_pre_ca, ex_dt, 2.0)
    ci_adj = compute_chartink_indicators(df_adj)
    # Ratios at ex_dt stay consistent after split adjustment
    assert np.isclose(
        ci_adj.iloc[270]["ROC63"],
        ((df_pre_ca.iloc[270]["Close"] - (df_pre_ca.iloc[207]["Close"] / 2.0)) / (df_pre_ca.iloc[207]["Close"] / 2.0)) * 100.0,
    )
    assert ci_pre.iloc[265]["Close"] == df_pre_ca.iloc[265]["Close"]


def test_v6_chartink_end_to_end_pipeline_and_reconciliation(tmp_path) -> None:
    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path=db_path).load(
        warmup_start=date(2022, 12, 1), eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15)
    )
    scan = CausalSignalScanner(bundle).scan(eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15), progress_every=0)
    env = ControlledRiskEnvelope()

    # Check every evaluated signal carries Chartink metadata
    for sig in scan.breakout_signals + scan.early_breakout_signals:
        assert isinstance(sig.chartink_passed, bool)
        assert isinstance(sig.chartink_failed_conditions, tuple)
        assert len(sig.chartink_deferred_conditions) >= 1

    # Also test Close <= EMA20 exclusion end-to-end when synthetic signal has chartink_passed=False
    v5_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1,
        controlled_risk_envelope=env,
    ).run_all_strategies()
    v6_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    out_dir = tmp_path / "v6_out"
    paths = ControlledRiskReporter(
        bundle=bundle,
        scan_result=scan,
        variant_results={
            BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1.value: v5_res,
            BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL.value: v6_res,
        },
        trailing_comparison_results={},
        controlled_envelope=env,
        output_root=out_dir,
    ).generate_all()

    assert paths["v6_chartink_filter_funnel_csv"].is_file()
    assert paths["v6_chartink_condition_rejections_csv"].is_file()
    assert paths["v6_excluded_v5_trades_csv"].is_file()
    assert paths["v6_chartink_quality_comparison_md"].is_file()

    audit_payload = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    assert audit_payload["reconciliation"]["passed"] is True
    assert audit_payload["reconciliation"]["mismatches"] == 0
    assert audit_payload["reconciliation"]["tranche_mismatches"] == 0

    with open(paths["stock_level_breakouts_csv"], "r", encoding="utf-8") as fh:
        bo_cols = next(csv.reader(fh))
    for c in ("Chartink Passed", "Chartink Failed Conditions", "Close At Signal", "EMA20 At Signal"):
        assert c in bo_cols

    # Now mark one executed v5 signal as Close <= EMA20 failure and verify v6 excludes it cleanly
    all_v5_trade_sig_ids = {t.signal_id for smap in v5_res.values() for t in smap.trades}
    if all_v5_trade_sig_ids:
        target_sig_id = next(iter(all_v5_trade_sig_ids))
        from dataclasses import replace as dc_replace
        mut_early = []
        for b in scan.early_breakout_signals:
            if b.signal_id == target_sig_id:
                mut_early.append(
                    dc_replace(
                        b,
                        chartink_passed=False,
                        chartink_failed_conditions=("ULT_CLOSE_GT_EMA20",),
                        chartink_close_at_signal=195.0,
                        chartink_ema20_at_signal=200.0,
                    )
                )
            else:
                mut_early.append(b)
        mut_post = []
        for b in scan.breakout_signals:
            if b.signal_id == target_sig_id:
                mut_post.append(
                    dc_replace(
                        b,
                        chartink_passed=False,
                        chartink_failed_conditions=("ULT_CLOSE_GT_EMA20",),
                        chartink_close_at_signal=195.0,
                        chartink_ema20_at_signal=200.0,
                    )
                )
            else:
                mut_post.append(b)
        scan_mut = dc_replace(scan, breakout_signals=mut_post, early_breakout_signals=mut_early)
        v5_mut = IsolatedStrategySimulator(
            bundle, scan_mut, initial_equity=500_000.0,
            variant=BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1, controlled_risk_envelope=env,
        ).run_all_strategies()
        v6_mut = IsolatedStrategySimulator(
            bundle, scan_mut, initial_equity=500_000.0,
            variant=BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL, controlled_risk_envelope=env,
        ).run_all_strategies()
        assert target_sig_id not in {t.signal_id for smap in v6_mut.values() for t in smap.trades}
        out_mut = tmp_path / "v6_mut_out"
        mut_paths = ControlledRiskReporter(
            bundle=bundle,
            scan_result=scan_mut,
            variant_results={
                BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1.value: v5_mut,
                BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL.value: v6_mut,
            },
            trailing_comparison_results={},
            controlled_envelope=env,
            output_root=out_mut,
        ).generate_all()
        excl_rows = list(csv.DictReader(open(mut_paths["v6_excluded_v5_trades_csv"], encoding="utf-8")))
        assert any(r["Signal ID"] == target_sig_id and r["Close <= EMA20"] == "True" for r in excl_rows)

