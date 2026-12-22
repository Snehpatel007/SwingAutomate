"""Comprehensive verification suite for V10 Yearly PIT Market-Cap & SEBI Rank Tier Routing."""

from __future__ import annotations

from datetime import date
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
    ControlledRiskEnvelope,
    HistoricalFoundationDataLoader,
    Index20DMARegimeConfig,
    IsolatedStrategySimulator,
    PitAnnualMarketCapProvider,
    PitMarketCapRecord,
    TierIndexRegimeTable,
    TrailingStopMethod,
    V10Reporter,
    V10_STRATEGIES,
    V10_SYSTEM_VERSION,
    V9SizingConfig,
    resolve_sebi_cap_tier,
)
from swing_automate.research_backtest.pit_mcap_provider import DEFAULT_AMFI_PIT_DIR
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    Level1DailyRegime,
    SignalScanResult,
)
from swing_automate.scoring_engine.models import EligibilityStatus, ScoredCandidate
from swing_automate.setup_engine.models import SetupPatternType
from tests.unit.test_research_backtest_harness import _seed_synthetic_foundation_db


def _uniform_uptrend_table(dates: list[date]) -> TierIndexRegimeTable:
    n = len(dates)
    idx = pd.to_datetime(dates)
    df = pd.DataFrame({"Close": np.linspace(10000.0, 12500.0, n)}, index=idx)
    return TierIndexRegimeTable(
        {"CNX_SMALLCAP": df.copy(), "CNX_MIDCAP": df.copy(), "NIFTY_500": df.copy()},
        Index20DMARegimeConfig(),
    )


def _set_target_and_ema_exit(df: pd.DataFrame, eval_i: int) -> pd.DataFrame:
    df_b = df.copy()
    for i in range(max(0, eval_i - 30), eval_i + 1):
        df_b.iloc[i, df_b.columns.get_loc("Open")] = 99.9
        df_b.iloc[i, df_b.columns.get_loc("High")] = 100.4
        df_b.iloc[i, df_b.columns.get_loc("Low")] = 99.6
        df_b.iloc[i, df_b.columns.get_loc("Close")] = 100.0
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("Open")] = 101.0
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("High")] = 102.0
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("Low")] = 100.8
    df_b.iloc[eval_i + 1, df_b.columns.get_loc("Close")] = 101.8
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("Open")] = 102.0
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("High")] = 136.0
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("Low")] = 101.5
    df_b.iloc[eval_i + 2, df_b.columns.get_loc("Close")] = 134.0
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("Open")] = 134.0
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("High")] = 139.0
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("Low")] = 133.0
    df_b.iloc[eval_i + 3, df_b.columns.get_loc("Close")] = 138.0
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("Open")] = 137.0
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("High")] = 137.5
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("Low")] = 103.5
    df_b.iloc[eval_i + 4, df_b.columns.get_loc("Close")] = 104.0
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("Open")] = 104.2
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("High")] = 105.0
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("Low")] = 103.8
    df_b.iloc[eval_i + 5, df_b.columns.get_loc("Close")] = 104.5
    return df_b


def test_sebi_rank_resolution() -> None:
    assert resolve_sebi_cap_tier("Large Cap", 50) == (CapTier.LARGECAP, "NIFTY_500", "SEBI_LARGECAP_1_100")
    assert resolve_sebi_cap_tier("Mid Cap", 150) == (CapTier.MIDCAP, "CNX_MIDCAP", "SEBI_MIDCAP_101_250")
    assert resolve_sebi_cap_tier("Small Cap", 320) == (CapTier.SMALLCAP, "CNX_SMALLCAP", "SEBI_SMALLCAP_251PLUS")
    assert resolve_sebi_cap_tier("", 101) == (CapTier.MIDCAP, "CNX_MIDCAP", "SEBI_MIDCAP_101_250")
    assert resolve_sebi_cap_tier("", 251) == (CapTier.SMALLCAP, "CNX_SMALLCAP", "SEBI_SMALLCAP_251PLUS")


def test_real_amfi_pit_vault_2021_2026_if_available() -> None:
    if not DEFAULT_AMFI_PIT_DIR.is_dir():
        pytest.skip("AMFI PIT archive directory not present")
    prov = PitAnnualMarketCapProvider.from_amfi_vault(DEFAULT_AMFI_PIT_DIR)
    summaries = prov.build_yearly_summaries()
    assert [s.effective_year for s in summaries] == [2021, 2022, 2023, 2024, 2025, 2026]
    for s in summaries:
        assert s.eligible_count > 400
        assert (s.smallcap_eligible_count + s.midcap_eligible_count) == s.eligible_count
        assert s.largecap_eligible_count == 0
        assert s.excluded_largecap_count > 0
        assert s.nse_midcap_min_cr is not None and s.nse_midcap_max_cr is not None
        assert s.nse_smallcap_min_cr is not None and s.nse_smallcap_max_cr is not None
        assert s.nse_smallcap_max_cr <= s.nse_midcap_min_cr
    # Verify 2025/2026 Midcaps above old 70k Cr cap are NOW eligible and route to CNX_MIDCAP!
    rec_2026_mid_high = [
        r for r in prov.eligible_records_for_year(2026)
        if r.cap_tier == CapTier.MIDCAP and r.market_cap_cr > 70_000.0
    ]
    assert len(rec_2026_mid_high) > 0
    for r in rec_2026_mid_high[:5]:
        assert r.tier_index_key == "CNX_MIDCAP"
    # Verify INF* exclusion
    ok_inf, reas_inf, _, _, _ = prov.check_isin_for_year("INF204KB14I2", 2024)
    assert ok_inf is False and reas_inf == "EXCLUDED_ISIN_PREFIX_INF"


def test_v10_pit_sebi_rank_routing_over_rupee_cutoffs_and_reporting(tmp_path: Path) -> None:
    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path).load(
        warmup_start=date(2022, 12, 1),
        eval_start=date(2023, 12, 15),
        eval_end=date(2024, 3, 29),
    )
    dates = bundle.all_trading_dates
    isins = [k for k in sorted(bundle.securities.keys()) if k.startswith("INE")][:3]
    assert len(isins) == 3

    idx_2024 = next(i for i, d in enumerate(dates) if d >= date(2024, 1, 10))
    base_df = bundle.raw_bars_by_isin["INE040A01034"].copy()
    for isin in isins:
        df_b = _set_target_and_ema_exit(base_df, idx_2024)
        bundle.raw_bars_by_isin[isin] = df_b
        if hasattr(bundle, "adj_bars_by_isin") and isinstance(bundle.adj_bars_by_isin, dict):
            bundle.adj_bars_by_isin[isin] = df_b.copy()

    # Test progressive yearly floor X (2023>=3k, 2024>=4k), zero upper ceiling (85k Midcap!), & Largecap exclusion:
    # - isins[0]: 2023 = 2,500 Cr (<3k excluded), 2024 = 24,000 Cr (Smallcap Rank 265 >= 4k -> CNX_SMALLCAP!)
    # - isins[1]: 2023 = 18,000 Cr, 2024 = 85,000 Cr (Midcap Rank 110 >= 4k, NO upper cap -> CNX_MIDCAP!)
    # - isins[2]: 2023 = 55,000 Cr, 2024 = 90,000 Cr (Largecap Rank 60 -> EXCLUDED by MID+SMALL filter!)
    cfg_reg = Index20DMARegimeConfig()
    recs_by_year = {
        2023: {
            isins[0]: PitMarketCapRecord(2023, "Jul-Dec 2022", isins[0], "SYM0", "Co0", 2_500.0, "Small Cap", CapTier.SMALLCAP, "CNX_SMALLCAP", 520, "SEBI_SMALLCAP_251PLUS"),
            isins[1]: PitMarketCapRecord(2023, "Jul-Dec 2022", isins[1], "SYM1", "Co1", 18_000.0, "Mid Cap", CapTier.MIDCAP, "CNX_MIDCAP", 190, "SEBI_MIDCAP_101_250"),
            isins[2]: PitMarketCapRecord(2023, "Jul-Dec 2022", isins[2], "SYM2", "Co2", 55_000.0, "Large Cap", CapTier.LARGECAP, "NIFTY_500", 85, "SEBI_LARGECAP_1_100"),
        },
        2024: {
            isins[0]: PitMarketCapRecord(2024, "Jul-Dec 2023", isins[0], "SYM0", "Co0", 24_000.0, "Small Cap", CapTier.SMALLCAP, "CNX_SMALLCAP", 265, "SEBI_SMALLCAP_251PLUS"),
            isins[1]: PitMarketCapRecord(2024, "Jul-Dec 2023", isins[1], "SYM1", "Co1", 85_000.0, "Mid Cap", CapTier.MIDCAP, "CNX_MIDCAP", 110, "SEBI_MIDCAP_101_250"),
            isins[2]: PitMarketCapRecord(2024, "Jul-Dec 2023", isins[2], "SYM2", "Co2", 90_000.0, "Large Cap", CapTier.LARGECAP, "NIFTY_500", 60, "SEBI_LARGECAP_1_100"),
        },
    }
    pit_prov = PitAnnualMarketCapProvider(
        recs_by_year,
        min_market_cap_cr_by_year={2023: 3_000.0, 2024: 4_000.0},
        max_market_cap_cr=None,
        allowed_sebi_tiers=(CapTier.MIDCAP, CapTier.SMALLCAP),
        regime_config=cfg_reg,
    )

    assert pit_prov.check_isin_for_year(isins[0], 2023)[0] is False
    ok0, _, m0, t0, idx0 = pit_prov.check_isin_for_year(isins[0], 2024)
    assert ok0 is True and m0 == 24_000.0 and t0 == CapTier.SMALLCAP and idx0 == "CNX_SMALLCAP"
    ok1, _, m1, t1, idx1 = pit_prov.check_isin_for_year(isins[1], 2024)
    assert ok1 is True and m1 == 85_000.0 and t1 == CapTier.MIDCAP and idx1 == "CNX_MIDCAP"
    assert pit_prov.check_isin_for_year(isins[2], 2024)[0] is False

    bo_d, dec_d, det_d = dates[idx_2024 + 1], dates[idx_2024], dates[idx_2024 - 1]

    def _mk(i_idx: int, isin: str, strat: str, score: float) -> BreakoutSignalRecord:
        dummy_sc = MagicMock(spec=ScoredCandidate)
        ac = AdaptedCandidate(
            original_candidate=dummy_sc, symbol=isin, setup_id=f"S_{strat}_{i_idx}",
            order_class=OrderClass.CLASS_A_STOP_LIMIT, order_type=OrderType.BUY_MARKETABLE_LIMIT,
            tick_size=0.05, trigger_price=101.0, sim_entry=101.20, stop_loss=93.0,
            risk_pct=8.10, net_score=score, sort_key=(score, i_idx), sector="General", industry="General",
            adto_20=80_000_000.0, circuit_band_pct=20.0, base_stage=1, quality_tier="Q1",
            pattern_type=(SetupPatternType.POLE_AND_FLAG if strat == "POLE_AND_FLAG" else SetupPatternType.CONVENTIONAL_CONSOLIDATION),
            eligibility=EligibilityStatus.BUY_ELIGIBLE, is_exceptional=False,
        )
        return BreakoutSignalRecord(
            signal_id=f"V10_{strat}_{i_idx}", canonical_isin=isin,
            symbol=bundle.securities[isin].current_symbol, company_name=isin, strategy=strat,
            setup_id=f"S_{strat}_{i_idx}", base_id=f"B_{strat}_{i_idx}",
            setup_detection_date=det_d, breakout_date=bo_d, next_session_date=bo_d,
            year=bo_d.year, month=bo_d.month, pivot_price=100.0, entry_reference=101.0,
            sim_entry_price=101.20, initial_stop_loss=93.0, risk_per_share=8.20,
            signal_status="BUY_ELIGIBLE", failed_gates=(), restricted_gates=(),
            circuit_band_kind=CircuitBandKind.FIXED_BAND, circuit_observed_pct=20.0,
            level1_regime_at_breakout="L1_CONFIRMED_UPTREND", is_young_ipo_isolated_path=False,
            sector="General", industry="General", adto20_inr=80_000_000.0,
            adapted_candidate=ac, scored_candidate=dummy_sc, trade_execution_status="ELIGIBLE_AWAITING_SIM",
            signal_mode="PRE_BREAKOUT_STOP_LIMIT", signal_decision_date=dec_d,
            trigger_price=101.0, max_chase_limit=104.0, chartink_passed=True,
            v7_passed=False, v8_passed=True, v9_uptrend_passed=True,
        )

    sigs = [
        _mk(0, isins[0], "POLE_AND_FLAG", 95.0),
        _mk(1, isins[1], "POLE_AND_FLAG", 92.0),
        _mk(2, isins[2], "POLE_AND_FLAG", 88.0),
        _mk(3, isins[0], "CONVENTIONAL_CONSOLIDATION", 94.0),
    ]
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
    tbl = _uniform_uptrend_table(list(dates))

    with pytest.raises(ValueError):
        IsolatedStrategySimulator(
            bundle, scan, variant=BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
            v9_tier_regime_table=tbl, v10_pit_mcap_provider=pit_prov,
            trailing_method_override=TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1,
        )

    sim = IsolatedStrategySimulator(
        bundle, scan, initial_equity=1_000_000.0,
        variant=BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        controlled_risk_envelope=ControlledRiskEnvelope(),
        v9_tier_regime_table=tbl,
        v10_pit_mcap_provider=pit_prov,
    )
    res_map = sim.run_all_strategies(strategies=V10_STRATEGIES)
    assert set(res_map.keys()) == {"POLE_AND_FLAG", "CONVENTIONAL_CONSOLIDATION"}
    pf_res = res_map["POLE_AND_FLAG"]
    assert len(pf_res.trades) == 2
    assert pf_res.skipped_universe_count == 1
    assert any(
        "V9_INDEX=CNX_SMALLCAP" in t.execution_tags
        and "V9_CAP_TIER=SEBI_SMALLCAP_251PLUS" in t.execution_tags
        and "V9_SEBI_RANK=265" in t.execution_tags
        for t in pf_res.trades
    )
    assert any(
        "V9_INDEX=CNX_MIDCAP" in t.execution_tags
        and "V9_CAP_TIER=SEBI_MIDCAP_101_250" in t.execution_tags
        and "V9_SEBI_RANK=110" in t.execution_tags
        for t in pf_res.trades
    )

    out_dir = tmp_path / "v10_out"
    paths = V10Reporter(
        bundle=bundle, scan_result=scan, v10_results=res_map,
        v8_same_universe_results=None, pit_provider=pit_prov,
        tier_regime_table=tbl, controlled_envelope=ControlledRiskEnvelope(),
        output_root=out_dir, hf_db_path=db_path,
    ).generate_all()
    audit = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    assert audit["system_version"] == V10_SYSTEM_VERSION
    assert audit["reconciliation"]["passed"] is True
    assert audit["reconciliation"]["mismatches"] == 0
    assert audit["reconciliation"]["pit_mcap_violations"] == []
    assert paths["v10_yearly_cagr_summary_csv"].is_file()
    assert paths["v10_final_report_md"].is_file()


def test_v10_compound_capital_scales_subsequent_position_size(tmp_path: Path) -> None:
    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path).load(
        warmup_start=date(2022, 12, 1),
        eval_start=date(2023, 12, 15),
        eval_end=date(2024, 3, 29),
    )
    dates = bundle.all_trading_dates
    isins = [k for k in sorted(bundle.securities.keys()) if k.startswith("INE")][:2]
    idx_1 = next(i for i, d in enumerate(dates) if d >= date(2024, 1, 5))
    idx_2 = idx_1 + 10
    base_df = bundle.raw_bars_by_isin["INE040A01034"].copy()
    for isin, i_pos in ((isins[0], idx_1), (isins[1], idx_2)):
        df_b = _set_target_and_ema_exit(base_df, i_pos)
        bundle.raw_bars_by_isin[isin] = df_b
        if hasattr(bundle, "adj_bars_by_isin") and isinstance(bundle.adj_bars_by_isin, dict):
            bundle.adj_bars_by_isin[isin] = df_b.copy()

    pit_prov = PitAnnualMarketCapProvider(
        {
            2024: {
                isins[0]: PitMarketCapRecord(2024, "Jul-Dec 2023", isins[0], "SYM0", "Co0", 12_000.0, "Small Cap", CapTier.SMALLCAP, "CNX_SMALLCAP", 300, "SEBI_SMALLCAP_251PLUS"),
                isins[1]: PitMarketCapRecord(2024, "Jul-Dec 2023", isins[1], "SYM1", "Co1", 15_000.0, "Small Cap", CapTier.SMALLCAP, "CNX_SMALLCAP", 280, "SEBI_SMALLCAP_251PLUS"),
            }
        },
        min_market_cap_cr_by_year={2024: 4_000.0},
        max_market_cap_cr=None,
        allowed_sebi_tiers=(CapTier.MIDCAP, CapTier.SMALLCAP),
    )

    def _mk_sig(idx_s: int, isin: str, i_pos: int) -> BreakoutSignalRecord:
        dummy_sc = MagicMock(spec=ScoredCandidate)
        bo_d, dec_d, det_d = dates[i_pos + 1], dates[i_pos], dates[i_pos - 1]
        ac = AdaptedCandidate(
            original_candidate=dummy_sc, symbol=isin, setup_id=f"SC_{idx_s}",
            order_class=OrderClass.CLASS_A_STOP_LIMIT, order_type=OrderType.BUY_MARKETABLE_LIMIT,
            tick_size=0.05, trigger_price=101.0, sim_entry=101.20, stop_loss=93.0,
            risk_pct=8.10, net_score=95.0, sort_key=(95.0, idx_s), sector="General", industry="General",
            adto_20=80_000_000.0, circuit_band_pct=20.0, base_stage=1, quality_tier="Q1",
            pattern_type=SetupPatternType.CONVENTIONAL_CONSOLIDATION,
            eligibility=EligibilityStatus.BUY_ELIGIBLE, is_exceptional=False,
        )
        return BreakoutSignalRecord(
            signal_id=f"CMP_{idx_s}", canonical_isin=isin,
            symbol=bundle.securities[isin].current_symbol, company_name=isin,
            strategy="CONVENTIONAL_CONSOLIDATION", setup_id=f"SC_{idx_s}", base_id=f"BC_{idx_s}",
            setup_detection_date=det_d, breakout_date=bo_d, next_session_date=bo_d,
            year=bo_d.year, month=bo_d.month, pivot_price=100.0, entry_reference=101.0,
            sim_entry_price=101.20, initial_stop_loss=93.0, risk_per_share=8.20,
            signal_status="BUY_ELIGIBLE", failed_gates=(), restricted_gates=(),
            circuit_band_kind=CircuitBandKind.FIXED_BAND, circuit_observed_pct=20.0,
            level1_regime_at_breakout="L1_CONFIRMED_UPTREND", is_young_ipo_isolated_path=False,
            sector="General", industry="General", adto20_inr=80_000_000.0,
            adapted_candidate=ac, scored_candidate=dummy_sc, trade_execution_status="ELIGIBLE_AWAITING_SIM",
            signal_mode="PRE_BREAKOUT_STOP_LIMIT", signal_decision_date=dec_d,
            trigger_price=101.0, max_chase_limit=104.0, chartink_passed=True,
            v7_passed=False, v8_passed=True, v9_uptrend_passed=True,
        )

    sigs = [_mk_sig(0, isins[0], idx_1), _mk_sig(1, isins[1], idx_2)]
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
    tbl = _uniform_uptrend_table(list(dates))

    res_fixed = IsolatedStrategySimulator(
        bundle, scan, initial_equity=1_000_000.0,
        variant=BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        controlled_risk_envelope=ControlledRiskEnvelope(),
        v9_tier_regime_table=tbl,
        v9_sizing_config=V9SizingConfig(fixed_capital_inr=1_000_000.0, compound_capital=False),
        v10_pit_mcap_provider=pit_prov,
    ).run_strategy("CONVENTIONAL_CONSOLIDATION")

    res_comp = IsolatedStrategySimulator(
        bundle, scan, initial_equity=1_000_000.0,
        variant=BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        controlled_risk_envelope=ControlledRiskEnvelope(),
        v9_tier_regime_table=tbl,
        v9_sizing_config=V9SizingConfig(fixed_capital_inr=1_000_000.0, compound_capital=True),
        v10_pit_mcap_provider=pit_prov,
    ).run_strategy("CONVENTIONAL_CONSOLIDATION")

    assert len(res_fixed.trades) == 2 and len(res_comp.trades) == 2
    assert res_comp.trades[0].initial_shares == res_fixed.trades[0].initial_shares
    # Trade 1 realized profit increases equity -> compounded Trade 2 buys strictly MORE shares!
    assert res_comp.trades[1].initial_shares > res_fixed.trades[1].initial_shares
