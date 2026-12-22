"""M7 Planned Integration Tests 56–88 plus M5/M6 Adapter, Ledger Sync, CAS/SPOS/PCAS & E2E Tests."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import math
import zoneinfo

import numpy as np
import pandas as pd
import pytest

from swing_automate.backtest_engine import (
    AblationMode,
    BacktestConfig,
    BacktestEngine,
    BarIntegrityValidator,
    CASExitRouting,
    CausalAuditViolationError,
    DataIntegrityAbortError,
    ExecutionClassification,
    FourEraFeeEngine,
    IndependentCleanedCounterfactualLedger,
    InvalidEquityConfigurationError,
    M5M6ToM7CandidateAdapter,
    M7EffectiveCloseSeries,
    M7PortfolioLedger,
    M7SessionCalendar,
    MetricsCalculator,
    MicrostructureExecutionSimulator,
    Mode2AuditLogger,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    PITConstituentMetadata,
    PITUniverseManager,
    RatchetState,
    SPOSCategory,
    SessionMarketSnapshot,
    SimulatedOrder,
    SimulatedTrade,
    SimulationMode,
    TickSizeEngine,
    TradePnlState,
    UniverseScope,
)
from swing_automate.backtest_engine.models import DailyEquityRecord
from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from swing_automate.risk_engine.config import DEFAULT_RISK_CONFIG, RiskConfig
from swing_automate.risk_engine.engine import RiskEngine
from swing_automate.risk_engine.models import (
    BenchmarkData,
    BenchmarkPosture,
    FTDPhase,
    FTDStatus,
    MarketRegime,
    OrderType,
)
from swing_automate.scoring_engine.engine import ScoringEngine
from swing_automate.scoring_engine.models import CircuitBandContract
from swing_automate.setup_engine.models import (
    BaseGeometry,
    BaseLifecycleState,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


# =============================================================================
# 15.5 Three-Series Quarantine, PIT Universe, Audit & Metric Edge Cases (56–74)
# =============================================================================


def test_56_mode_b_fatal_abort_on_zero_vol_anomaly() -> None:
    d = date(2026, 9, 15)
    with pytest.raises(DataIntegrityAbortError):
        BarIntegrityValidator.validate_bar(
            "BAD", d, 100.0, 110.0, 99.0, 105.0, volume=0, mode=SimulationMode.MODE_B_FORWARD_CAUSAL
        )
    with pytest.raises(DataIntegrityAbortError):
        BarIntegrityValidator.validate_bar(
            "UNVER", d, 100.0, 100.0, 100.0, 100.0, volume=0, mode=SimulationMode.MODE_B_FORWARD_CAUSAL, has_exchange_halt_log=False
        )
    ok_halt = BarIntegrityValidator.validate_bar(
        "HALT", d, 100.0, 100.0, 100.0, 100.0, volume=0, mode=SimulationMode.MODE_B_FORWARD_CAUSAL, has_exchange_halt_log=True
    )
    assert ok_halt.is_valid and ok_halt.is_halt_bar


def test_57_dual_layer_pit_universe_nifty500_rotation_only_affects_m6() -> None:
    meta = {
        "ROTATEOUT": PITConstituentMetadata(
            symbol="ROTATEOUT",
            listing_date=date(2020, 1, 1),
            nifty500_intervals=[(date(2024, 1, 1), date(2025, 3, 31))],
        ),
    }
    uni = PITUniverseManager(meta, universe_scope=UniverseScope.ALL_NSE_EQ_PIT, has_pit_rebalance_logs=True)
    assert uni.is_in_nifty500("ROTATEOUT", date(2025, 3, 28))
    assert not uni.is_in_nifty500("ROTATEOUT", date(2025, 3, 31))
    assert uni.evaluate_candidate_eligibility("ROTATEOUT", date(2025, 3, 31)) == (True, "PIT_ELIGIBLE")


def test_58_pit_ipo_listing_gate_and_optional_nifty500_toggle() -> None:
    meta = {
        "ROTATEOUT": PITConstituentMetadata(
            symbol="ROTATEOUT",
            listing_date=date(2020, 1, 1),
            nifty500_intervals=[(date(2024, 1, 1), date(2025, 3, 31))],
        ),
        "NEWIPO": PITConstituentMetadata(symbol="NEWIPO", listing_date=date(2024, 9, 15)),
    }
    uni = PITUniverseManager(meta, universe_scope=UniverseScope.ALL_NSE_EQ_PIT, has_pit_rebalance_logs=True)
    assert uni.evaluate_candidate_eligibility("NEWIPO", date(2024, 9, 14)) == (False, "PRE_IPO_NOT_LISTED")
    assert uni.evaluate_candidate_eligibility("NEWIPO", date(2024, 9, 15)) == (True, "PIT_ELIGIBLE")
    uni_n500 = PITUniverseManager(meta, universe_scope=UniverseScope.NIFTY_500_PIT_ONLY, has_pit_rebalance_logs=True)
    assert uni_n500.evaluate_candidate_eligibility("ROTATEOUT", date(2025, 3, 31)) == (False, "OUTSIDE_NIFTY_500_PIT")


def test_59_static_constituents_survivorship_bias_warning() -> None:
    uni_static = PITUniverseManager(has_pit_rebalance_logs=False)
    assert any("SURVIVORSHIP_BIAS_WARNING" in w for w in uni_static.warnings)


def _run_five_day_quarantine_reconciliation() -> tuple[float, float]:
    cfg = BacktestConfig(initial_equity=1_000_000.0)
    fe = FourEraFeeEngine(brokerage_pct=0.0, dp_charge_total=0.0)
    eff = M7EffectiveCloseSeries()
    actual = M7PortfolioLedger(cfg, fe)
    cleaned = IndependentCleanedCounterfactualLedger(1_000_000.0)

    actual.free_cash = 800_000.0
    t_a = SimulatedTrade("TA", "A", "SA", "VCP", "CONFIRMED_UPTREND", date(2026, 3, 2), 1000, 1000, 100.0, 95.0, 95.0, 110.0, 5.0, 5000.0, 0.0, 100_000.0, 100_000.0, last_clean_mark_price=100.0)
    t_b = SimulatedTrade("TB", "B", "SB", "VCP", "CONFIRMED_UPTREND", date(2026, 3, 2), 1000, 1000, 100.0, 95.0, 95.0, 110.0, 5.0, 5000.0, 0.0, 100_000.0, 100_000.0, last_clean_mark_price=100.0)
    actual.open_trades["A"] = t_a
    actual.open_trades["B"] = t_b
    cleaned.buy("A", 1000, 100.0, 0.0)

    assert actual.compute_net_liquidation_equity(date(2026, 3, 2), {"A": 100.0, "B": 100.0}, eff) == 1_000_000.0
    assert cleaned.total_equity == 1_000_000.0

    cleaned.update_mark("A", 105.0)
    assert actual.compute_net_liquidation_equity(date(2026, 3, 3), {"A": 105.0, "B": 102.0}, eff) == 1_007_000.0
    assert cleaned.total_equity == 1_005_000.0

    actual.quarantine_position("B", date(2026, 3, 4), "ZERO_VOL_WIDE_RANGE_ANOMALY")
    cleaned.update_mark("A", 106.0)
    assert actual.compute_net_liquidation_equity(date(2026, 3, 4), {"A": 106.0, "B": 108.0}, eff) == 1_008_000.0
    assert cleaned.total_equity == 1_006_000.0

    cleaned.update_mark("A", 108.0)
    assert actual.compute_net_liquidation_equity(date(2026, 3, 5), {"A": 108.0, "B": 108.0}, eff) == 1_010_000.0
    assert cleaned.total_equity == 1_008_000.0

    actual.quarantined_holdings.pop("B")
    t_b.quarantined = False
    actual.free_cash += (110_000.0 - 160.0) + (95_000.0 - 150.0)
    actual.open_trades.clear()
    cleaned.sell("A", 1000, 110.0, 160.0)
    return (
        actual.compute_net_liquidation_equity(date(2026, 3, 6), {}, eff),
        cleaned.total_equity,
    )


def test_60_quarantine_three_series_accounting_and_net_liq_equality() -> None:
    e5_act, e5_cln = _run_five_day_quarantine_reconciliation()
    assert e5_act == 1_004_690.0
    assert e5_cln == 1_009_840.0


def test_61_independent_cleaned_counterfactual_divergence_exact_5150() -> None:
    e5_act, e5_cln = _run_five_day_quarantine_reconciliation()
    assert e5_act - e5_cln == -5_150.0


def test_62_mode2_audit_causal_timestamp_strict_ordering() -> None:
    aud = Mode2AuditLogger()
    d = date(2026, 9, 15)
    t_dec = datetime(2026, 9, 14, 16, 0, tzinfo=IST)
    t_sub = datetime(2026, 9, 15, 8, 45, tzinfo=IST)
    t_exec = datetime(2026, 9, 15, 9, 15, tzinfo=IST)
    e1 = aud.log_event(d, "O1", "T1", "INFY", OrderLifecycleStatus.FILLED, ExecutionClassification.ASSUMED_SIMULATION_FILL, 100, 100, 1500.0, t_dec, t_sub, t_exec, t_exec, "FILLED")
    assert e1.event_sequence_id == 1
    with pytest.raises(CausalAuditViolationError):
        aud.log_event(d, "BAD", "T1", "INFY", OrderLifecycleStatus.FILLED, ExecutionClassification.ASSUMED_SIMULATION_FILL, 100, 100, 1500.0, t_dec, t_dec, t_dec, t_dec, "EQ_TS")


def test_63_mode2_audit_pre_submission_rejected_nulls() -> None:
    aud = Mode2AuditLogger()
    d = date(2026, 9, 15)
    t_dec = datetime(2026, 9, 14, 16, 0, tzinfo=IST)
    e2 = aud.log_event(d, "O2", None, "INFY", OrderLifecycleStatus.REJECTED, ExecutionClassification.UNPROVEN_UNFILLED, 0, 0, None, t_dec, None, None, t_dec, "INVALID_POST_ROUNDING_HIERARCHY")
    assert e2.submission_timestamp is None and e2.execution_timestamp is None


def test_64_mode2_audit_cancelled_expired_null_execution_timestamp() -> None:
    aud = Mode2AuditLogger()
    d = date(2026, 9, 15)
    t_dec = datetime(2026, 9, 14, 16, 0, tzinfo=IST)
    t_sub = datetime(2026, 9, 15, 8, 45, tzinfo=IST)
    t_exec = datetime(2026, 9, 15, 9, 15, tzinfo=IST)
    e3 = aud.log_event(d, "O3", None, "TCS", OrderLifecycleStatus.CANCELLED, ExecutionClassification.UNPROVEN_UNFILLED, 100, 0, None, t_dec, t_sub, None, t_exec, "CAS_CUTOFF_STOP_PURGED")
    assert e3.execution_timestamp is None
    with pytest.raises(CausalAuditViolationError):
        aud.log_event(d, "O3_BAD", None, "TCS", OrderLifecycleStatus.EXPIRED, ExecutionClassification.UNPROVEN_UNFILLED, 100, 0, None, t_dec, t_sub, t_exec, t_exec, "BAD")


def test_65_mode2_audit_partial_fill_remainder_expired_sequence() -> None:
    aud = Mode2AuditLogger()
    d = date(2026, 9, 15)
    t_dec = datetime(2026, 9, 14, 16, 0, tzinfo=IST)
    t_sub = datetime(2026, 9, 15, 8, 45, tzinfo=IST)
    t_exec = datetime(2026, 9, 15, 9, 15, tzinfo=IST)
    e4 = aud.log_event(d, "O4", "T4", "TCS", OrderLifecycleStatus.PARTIALLY_FILLED, ExecutionClassification.ASSUMED_SIMULATION_FILL, 1000, 400, 100.0, t_dec, t_sub, t_exec, datetime(2026, 9, 15, 15, 15, tzinfo=IST), "PARTIAL_REMAINDER_EXPIRED")
    assert e4.filled_quantity == 400 and e4.event_sequence_id == 1


def _dummy_eq(vals):
    return [
        DailyEquityRecord(date(2026, 1, 1) + timedelta(days=i), v, 0.0, 0.0, 0.0, 0.0, 0.0, v, v, v, "CONFIRMED_UPTREND", 0, 0.0, 0.0)
        for i, v in enumerate(vals)
    ]


def _dummy_trd(tid, net_pnl, r_mult):
    from swing_automate.backtest_engine import TrancheRecord
    tr = SimulatedTrade(tid, "INFY", "S", "VCP", "CONFIRMED_UPTREND", date(2026, 1, 2), 10, 0, 100.0, 90.0, 90.0, 120.0, 10.0, abs(net_pnl / r_mult) if r_mult else 100.0, 0.0, 1000.0, 0.0)
    tr.exit_tranches.append(TrancheRecord(1, tid, "INFY", date(2026, 1, 5), date(2026, 1, 6), 10, 100.0 + net_pnl / 10.0, 1000.0 + net_pnl, 0.0, 0.0, 1000.0, net_pnl, r_mult, "TEST", ExecutionClassification.ASSUMED_SIMULATION_FILL))
    return tr


def test_66_metrics_all_breakeven_trades() -> None:
    s66 = MetricsCalculator.compute_summary("BE", _dummy_eq([100000.0, 100000.0]), [_dummy_trd(f"T{i}", 0.0, 0.0) for i in range(5)], 100000.0)
    assert (s66.win_rate_pct, s66.profit_factor, s66.expectancy_rupees, s66.expectancy_r) == (0.0, "N/A", 0.0, 0.0)


def test_67_metrics_zero_closed_trades() -> None:
    s67 = MetricsCalculator.compute_summary("ZERO", _dummy_eq([100000.0, 100000.0]), [], 100000.0)
    assert (s67.win_rate_pct, s67.profit_factor, s67.expectancy_rupees) == (None, "N/A", None)


def test_68_metrics_zero_or_negative_initial_equity_aborts() -> None:
    with pytest.raises(InvalidEquityConfigurationError):
        BacktestConfig(initial_equity=0.0)
    with pytest.raises(InvalidEquityConfigurationError):
        MetricsCalculator.compute_summary("RUIN0", _dummy_eq([0.0]), [], 0.0)


def test_69_metrics_ruin_terminal_equity_zero() -> None:
    s69 = MetricsCalculator.compute_summary("RUIN", _dummy_eq([100000.0, 0.0]), [], 100000.0)
    assert (s69.cagr_pct, s69.max_drawdown_pct) == (-100.0, 100.0)


def test_70_metrics_terminal_open_positions_mtm_included_in_equity_only() -> None:
    cfg = BacktestConfig(initial_equity=100000.0)
    ledger = M7PortfolioLedger(cfg, FourEraFeeEngine())
    ledger.open_trades["A"] = SimulatedTrade("TA", "A", "S", "VCP", "CONFIRMED_UPTREND", date(2026, 9, 1), 100, 100, 100.0, 90.0, 90.0, 120.0, 10.0, 1000.0, 0.0, 10000.0, 10000.0)
    ledger.free_cash = 90000.0
    assert ledger.compute_net_liquidation_equity(date(2026, 9, 5), {"A": 120.0}, M7EffectiveCloseSeries()) == 102000.0


def test_71_metrics_positive_loss_magnitude_expectancy() -> None:
    s71 = MetricsCalculator.compute_summary("EXP", _dummy_eq([100000.0, 101000.0]), [_dummy_trd("W", 2000.0, 2.0), _dummy_trd("L", -1000.0, -1.0)], 100000.0)
    assert (s71.expectancy_rupees, s71.expectancy_r) == (500.0, 0.5)


def test_72_sortino_rf_term_cancellation_and_zero_downside_inf() -> None:
    eq72 = _dummy_eq([101000.0, 103000.0])
    s72 = MetricsCalculator.compute_summary("SORT", eq72, [], 100000.0, risk_free_rate_annual=0.0650)
    assert s72.sortino_ratio == "INF"


def test_73_sharpe_uses_rf_and_win_only_profit_factor_inf() -> None:
    eq73 = _dummy_eq([101000.0, 103000.0])
    s73 = MetricsCalculator.compute_summary("SHARPE", eq73, [_dummy_trd("W1", 1000.0, 1.0)], 100000.0, risk_free_rate_annual=0.0650)
    assert s73.sharpe_ratio is not None and s73.profit_factor == "INF"


def test_74_causal_adv20_ceiling_invariance_under_3x_day_d_volume() -> None:
    sim = MicrostructureExecutionSimulator(BacktestConfig(), M7SessionCalendar(), TickSizeEngine(), FourEraFeeEngine())
    o_a = SimulatedOrder("O74", "INFY", "S", OrderSide.BUY, OrderClass.CLASS_B_BUY_LIMIT, OrderCustody.EXCHANGE_BOOK, 5000, 100.0, 100.0, 95.0, 110.0, 0.05, date(2026, 9, 14), datetime(2026, 9, 14, 16, 0, tzinfo=IST), datetime(2026, 9, 15, 8, 45, tzinfo=IST))
    b1 = SessionMarketSnapshot("INFY", date(2026, 9, 15), 98.0, 102.0, 97.0, 101.0, volume=100000, adv20_prev=100000)
    b2 = SessionMarketSnapshot("INFY", date(2026, 9, 15), 98.0, 102.0, 97.0, 101.0, volume=300000, adv20_prev=100000)
    assert sim.simulate_class_b_entry(o_a, b1).filled_shares == sim.simulate_class_b_entry(o_a, b2).filled_shares == 2000


# =============================================================================
# 15.6 Frozen M6 Integration, Ablations, Muhurat/PCAS/CAS/SPOS (75–88)
# =============================================================================


def test_75_native_frozen_m6_default_risk_config_caps() -> None:
    assert DEFAULT_RISK_CONFIG.base_trade_risk_confirmed_uptrend == 0.50
    assert DEFAULT_RISK_CONFIG.daily_risk_confirmed_uptrend == 1.20
    assert DEFAULT_RISK_CONFIG.heat_cap_confirmed_uptrend == 2.50
    assert DEFAULT_RISK_CONFIG.max_positions_confirmed_uptrend == 8
    assert DEFAULT_RISK_CONFIG.base_trade_risk_uptrend_under_pressure == 0.30
    assert DEFAULT_RISK_CONFIG.base_trade_risk_rally_attempt == 0.25
    assert DEFAULT_RISK_CONFIG.max_positions_market_in_correction == 0
    assert DEFAULT_RISK_CONFIG.cash_reserve_defensive_preservation == 100.0


def test_76_native_frozen_m6_rally_attempt_both_order_types() -> None:
    re = RiskEngine(config=DEFAULT_RISK_CONFIG)
    re.advance_trading_session(date(2026, 9, 15))
    c_lim = {
        "symbol": "INFY", "setup_id": "S1", "order_type": "BUY_LIMIT", "sim_entry": 100.0,
        "stop_loss": 95.0, "risk_pct": 5.0, "net_score": 85.0, "sort_key": (85.0, "INFY"),
        "quality_tier": "EXEMPLARY", "base_stage": 1, "sector": "IT", "industry": "IT Services",
        "adto_20": 500_000_000.0, "circuit_band_pct": 20.0,
    }
    c_mkt = {
        "symbol": "TCS", "setup_id": "S2", "order_type": "BUY_MARKETABLE_LIMIT", "sim_entry": 100.0,
        "stop_loss": 95.0, "risk_pct": 5.0, "net_score": 80.0, "sort_key": (80.0, "TCS"),
        "quality_tier": "EXEMPLARY", "base_stage": 1, "sector": "IT", "industry": "Software",
        "adto_20": 500_000_000.0, "circuit_band_pct": 20.0,
    }
    res_lim = re.allocate_candidates([c_lim], MarketRegime.RALLY_ATTEMPT, date(2026, 9, 15))
    assert res_lim[0].is_approved and res_lim[0].order_slip.order_type == OrderType.BUY_LIMIT

    re2 = RiskEngine(config=DEFAULT_RISK_CONFIG)
    re2.advance_trading_session(date(2026, 9, 15))
    res_mkt = re2.allocate_candidates([c_mkt], MarketRegime.RALLY_ATTEMPT, date(2026, 9, 15))
    assert res_mkt[0].is_approved and res_mkt[0].order_slip.order_type == OrderType.BUY_MARKETABLE_LIMIT


def test_77_ablation_capital_throttle_disabled_equalizes_sizing_only() -> None:
    e_cap = BacktestEngine(BacktestConfig(ablation_mode=AblationMode.CAPITAL_THROTTLE_DISABLED))
    assert e_cap.risk_config.base_trade_risk_uptrend_under_pressure == 0.50
    assert e_cap.risk_config.base_trade_risk_rally_attempt == 0.50
    assert e_cap.risk_config.max_positions_market_in_correction == 0


def test_78_ablation_regime_gate_disabled_zero_sizing_negative_control() -> None:
    e_zero = BacktestEngine(BacktestConfig(ablation_mode=AblationMode.REGIME_GATE_DISABLED_ZERO_SIZING))
    assert e_zero.risk_config.max_positions_market_in_correction == 0
    cand = {
        "symbol": "TCS", "setup_id": "S2", "order_type": "BUY_LIMIT", "sim_entry": 100.0,
        "stop_loss": 95.0, "risk_pct": 5.0, "net_score": 85.0, "sort_key": (85.0, "TCS"),
        "quality_tier": "EXEMPLARY", "base_stage": 1, "sector": "IT", "industry": "IT Services",
        "adto_20": 500_000_000.0, "circuit_band_pct": 20.0,
    }
    e_zero.risk_engine.advance_trading_session(date(2026, 9, 15))
    out_zero = e_zero.risk_engine.allocate_candidates([cand], MarketRegime.MARKET_IN_CORRECTION, date(2026, 9, 15))
    assert not out_zero[0].is_approved and out_zero[0].rejection_reason == "MAX_POSITIONS_REACHED"


def test_79_ablation_regime_gate_disabled_reduced_sizing_pilot() -> None:
    e_red = BacktestEngine(BacktestConfig(ablation_mode=AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING))
    assert e_red.risk_config.base_trade_risk_market_in_correction == 0.25
    assert e_red.risk_config.max_positions_market_in_correction == 2


def test_80_ablation_uptrend_locked_benchmark() -> None:
    e_up = BacktestEngine(BacktestConfig(ablation_mode=AblationMode.UPTREND_LOCKED_BENCHMARK))
    assert e_up.config.ablation_mode == AblationMode.UPTREND_LOCKED_BENCHMARK


def test_81_m5_m6_to_m7_adapter_and_full_11_stage_replay_pipeline() -> None:
    # Build deterministic synthetic 300-bar uptrend history + 2024-01..2024-03 replay verifying M1->M7
    cal = M7SessionCalendar()
    dates = pd.bdate_range("2023-01-02", "2024-03-15")
    # Remove calendar holidays
    trading_dates = [d.date() for d in dates if cal.is_trading_day(d.date())]
    n = len(trading_dates)
    idx = pd.DatetimeIndex(trading_dates)

    # Smooth monotonic benchmark uptrend (200+ sessions)
    b_prices = np.linspace(18000.0, 22500.0, n)
    b_df = pd.DataFrame(
        {"Open": b_prices * 0.999, "High": b_prices * 1.003, "Low": b_prices * 0.997, "Close": b_prices, "Volume": 100_000_000},
        index=idx,
    )

    # Synthetic stock forming base and breaking out cleanly in Feb 2024
    s_prices = np.linspace(150.0, 210.0, n)
    # Create tight shelf near end
    s_prices[-40:-15] = 205.0
    s_prices[-15:] = np.linspace(206.0, 225.0, 15)
    s_vols = np.full(n, 600_000)
    s_vols[-15:] = 1_400_000
    s_df = pd.DataFrame(
        {"Open": s_prices * 0.996, "High": s_prices * 1.01, "Low": s_prices * 0.992, "Close": s_prices, "Volume": s_vols},
        index=idx,
    )

    # Also verify M5M6ToM7CandidateAdapter directly on TICK_SIZE=0.05 -> ₹0.01/₹5.00 dynamic tick sync (B2 fix!)
    setup = SetupPatternResult(
        setup_id="SETUP_TEST_1", symbol="TESTEQ", archetype=SetupPatternType.FLAT_BASE_SHELF,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER, quality_tier=SetupQualityTier.EXEMPLARY,
        is_valid=True, cycle_number=1, base_id="B1", as_of_date=date(2025, 5, 2),
        pivot_price=22000.0, structural_invalidation_price=20900.0, trade_stop_reference=20900.0,
    )
    geom = BaseGeometry("B1", "TESTEQ", date(2025, 4, 1), 22000.0, 22000.0, 20900.0, 5.0, 25, 22000.0)
    scored = ScoringEngine.evaluate_candidate(
        symbol="TESTEQ", eval_date=date(2025, 5, 2), setup=setup, base_geometry=geom,
        ath_lifetime=22000.0, high_52w=22000.0, close_price=21900.0,
        base_lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING, base_stage=1,
        cycle_phase=CyclePhase.MARKUP, cycle_reset_status=CycleResetStatus.ACTIVE,
        stock_closes={0: 21900.0, 21: 20500.0, 63: 19000.0, 126: 17000.0, 252: 15000.0},
        benchmark_closes={0: 22500.0, 21: 22000.0, 63: 21000.0, 126: 20000.0, 252: 18500.0},
        ema20=21600.0, sma50=21000.0, sma200=19500.0, slope50="RISING", slope200="RISING",
        adto_cr=10.0, circuit_contract=CircuitBandContract(symbol="TESTEQ", trading_date=date(2025, 5, 2), status="SKIPPED_HISTORICAL_DATA_UNAVAILABLE"),
        is_replay=True,
    )
    adapter = M5M6ToM7CandidateAdapter(TickSizeEngine(cal))
    adapted, err = adapter.adapt_candidate(
        scored, date(2025, 5, 5), {date(2025, 4, 30): 21900.0}, adto_20=100_000_000.0
    )
    assert err is None and adapted is not None
    assert adapted.tick_size == 5.00  # Era 3 >₹20,000 tick
    assert round(adapted.stop_loss % 5.0, 6) == 0.0 and round(adapted.sim_entry % 5.0, 6) == 0.0
    re = RiskEngine(config=DEFAULT_RISK_CONFIG)
    re.advance_trading_session(date(2025, 5, 2))
    alloc = re.allocate_candidates([adapted], MarketRegime.CONFIRMED_UPTREND, date(2025, 5, 2))
    assert alloc[0].is_approved and alloc[0].order_slip.limit_price == adapted.sim_entry

    # Run full pipeline across Feb 2024 - Mar 2024
    engine = BacktestEngine(BacktestConfig(initial_equity=500000.0, simulation_mode=SimulationMode.MODE_A_EXPLORATORY), calendar=cal)
    res = engine.run({"SYNTH": s_df}, b_df, b_df, date(2024, 2, 1), date(2024, 3, 15))
    assert len(res.equity_curve) > 20 and res.overall_summary.initial_equity == 500000.0


def test_82_muhurat_2026_calendar_driven_phases_and_next_session_rollover() -> None:
    cal = M7SessionCalendar()
    assert cal.get_next_trading_day(date(2026, 11, 6)) == date(2026, 11, 8)
    assert cal.get_next_trading_day(date(2026, 11, 8)) == date(2026, 11, 9)
    assert cal.get_next_trading_day(date(2026, 11, 9)) == date(2026, 11, 11)  # Skips 2026-11-10 Diwali-Balipratipada!

    sched = cal.get_session_schedule(date(2026, 11, 8))
    assert sched is not None and sched.t_pre_market == time(13, 50) and sched.t_cont_open == time(14, 20)
    assert sched.t_eod == time(16, 0)


def test_83_pcas_actual_exchange_schedule_vs_six_session_fallback_and_no_stop() -> None:
    cal = M7SessionCalendar()
    # Actual Muhurat 2026 single batch
    p_muh = cal.get_pcas_schedule("ILLIQ", date(2026, 11, 8))
    assert len(p_muh.windows) == 1 and not p_muh.is_fallback_assumption
    # Actual SPOS overlap -> 5 batches from 10:30
    p_spos = cal.get_pcas_schedule("ILLIQ", date(2026, 9, 15), spos_overlap=True)
    assert len(p_spos.windows) == 5 and p_spos.windows[0].entry_start == time(10, 30)
    # Truncated DR Saturday -> suspended
    p_dr = cal.get_pcas_schedule("ILLIQ", date(2024, 5, 18))
    assert p_dr.is_suspended and len(p_dr.windows) == 0 and p_dr.warning_code == "PCAS_SUSPENDED"
    # Fallback regular day missing historical circular
    p_fb = cal.get_pcas_schedule("ILLIQ", date(2026, 9, 15))
    assert len(p_fb.windows) == 6 and p_fb.is_fallback_assumption and p_fb.warning_code == "PCAS_FALLBACK_SCHEDULE_ASSUMED"


def test_84_cas_three_windows_matching_finality_and_custody_separation() -> None:
    cal = M7SessionCalendar()
    c1 = cal.get_cas_schedule("INFY", date(2026, 9, 15), is_cas_eligible=True)
    assert (c1.t_cts_cutoff, c1.t_match_start, c1.t_match_end, c1.carry_forward_limits, c1.carry_forward_icebergs) == (
        time(15, 15), time(15, 30), time(15, 35), True, False
    )
    c2 = cal.get_cas_schedule("INFY", date(2026, 12, 15), is_cas_eligible=True)
    assert (c2.t_cts_cutoff, c2.t_entry_lim_only_end, c2.t_match_start, c2.t_match_end, c2.carry_forward_icebergs) == (
        time(15, 30), time(15, 40), time(15, 40), time(15, 45), False
    )
    c3 = cal.get_cas_schedule("INFY", date(2027, 2, 10), is_cas_eligible=True)
    assert (c3.t_cts_cutoff, c3.t_match_end, c3.carry_forward_limits, c3.carry_forward_icebergs) == (
        time(15, 30), time(15, 45), True, True
    )

    sim = MicrostructureExecutionSimulator(BacktestConfig(cas_exit_routing=CASExitRouting.ROUTE_CAS_AUCTION), cal, TickSizeEngine(cal), FourEraFeeEngine())
    bar = SessionMarketSnapshot("INFY", date(2026, 12, 15), 100.0, 102.0, 99.0, 101.0, 200000, 100000, is_cas_eligible=True, cas_ref_price=100.0, cas_equilibrium_price=101.0)
    # Pre-08-Feb-2027 Iceberg dropped
    q_ice, _, _, _, r_ice = sim.simulate_cas_sell_exit("INFY", 100, 100.0, False, bar, c2, is_iceberg=True, carried_from_cts=True)
    assert q_ice == 0 and r_ice == "CAS_CTS_ICEBERG_DROPPED_AT_CUTOFF"
    # Post-08-Feb-2027 Iceberg converted to visible Limit & executed
    bar3 = SessionMarketSnapshot("INFY", date(2027, 2, 10), 100.0, 102.0, 99.0, 101.0, 200000, 100000, is_cas_eligible=True, cas_ref_price=100.0, cas_equilibrium_price=101.0)
    q_ok, p_ok, _, _, r_ok = sim.simulate_cas_sell_exit("INFY", 100, 100.0, False, bar3, c3, is_iceberg=True, carried_from_cts=True)
    assert q_ok == 100 and p_ok == 101.0 and r_ok == "CAS_AUCTION_FILL"
    # Out-of-band >3% Limit Sell dropped
    q_oob, _, _, _, r_oob = sim.simulate_cas_sell_exit("INFY", 100, 104.0, False, bar3, c3)
    assert q_oob == 0 and r_oob == "CAS_OUT_OF_BAND_CANCELLED"


def test_85_spos_four_categories_no_equilibrium_and_held_fallbacks() -> None:
    cal = M7SessionCalendar()
    s_sched = cal.get_spos_schedule(date(2026, 9, 15), SPOSCategory.SPOS_IPO)
    assert (s_sched.t_entry_start, s_sched.t_entry_end, s_sched.t_match_start, s_sched.t_match_end, s_sched.t_cont_open) == (
        time(9, 0), time(9, 45), time(9, 45), time(9, 55), time(10, 0)
    )
    assert (s_sched.random_close_start, s_sched.random_close_end, s_sched.allows_market_orders) == (time(9, 35), time(9, 45), False)

    sim = MicrostructureExecutionSimulator(BacktestConfig(), cal, TickSizeEngine(cal), FourEraFeeEngine())
    assert sim.simulate_spos_session(SPOSCategory.SPOS_IPO, None, issue_base_price=180.0) == (True, 180.0, "SPOS_IPO_NO_EQ_ISSUE_BASE_OPEN", True)
    assert sim.simulate_spos_session(SPOSCategory.SPOS_RELISTED, None) == (False, None, "CA_SPOS_NO_EQUILIBRIUM_CANCELLED", False)
    assert sim.simulate_spos_session(SPOSCategory.SPOS_RESTRUCTURING, None) == (False, None, "CA_SPOS_NO_EQUILIBRIUM_CANCELLED", False)
    assert sim.simulate_spos_session(SPOSCategory.SPOS_IC_IHC, 150.0, unique_pan_buyers=4, unique_pan_sellers=5) == (False, None, "SPOS_IHC_AWAITING_DISCOVERY", False)
    assert sim.simulate_spos_session(SPOSCategory.SPOS_IC_IHC, 150.0, unique_pan_buyers=5, unique_pan_sellers=5) == (True, 150.0, "SPOS_IHC_EQUILIBRIUM_QUORUM_MET", True)


def test_86_cas_no_equilibrium_ref_close_fallback_and_zero_fabricated_fill() -> None:
    cal = M7SessionCalendar()
    c1 = cal.get_cas_schedule("INFY", date(2026, 9, 15), is_cas_eligible=True)
    sim = MicrostructureExecutionSimulator(BacktestConfig(cas_exit_routing=CASExitRouting.ROUTE_CAS_AUCTION), cal, TickSizeEngine(cal), FourEraFeeEngine())
    bar = SessionMarketSnapshot("INFY", date(2026, 9, 15), 100.0, 102.0, 99.0, 100.5, 100000, 100000, is_cas_eligible=True, cas_ref_price=100.5, cas_equilibrium_price=None)
    q_fill, p_fill, cls_t, ts_exec, reason = sim.simulate_cas_sell_exit("INFY", 100, None, True, bar, c1)
    assert q_fill == 0 and p_fill is None and ts_exec is None
    assert cls_t == ExecutionClassification.UNPROVEN_UNFILLED and reason == "CAS_NO_EQUILIBRIUM_REF_CLOSE"

    eff = M7EffectiveCloseSeries()
    rec = eff.record_cas_finality("INFY", date(2026, 9, 15), 100.5, "INTRADAY_LTP", None)
    assert not rec.equilibrium_matched and rec.official_close_price == 100.5


def test_87_cas_sebi_432_reference_price_hierarchy_and_ca_adjusted_prev_close() -> None:
    p1, t1 = M7EffectiveCloseSeries.compute_sebi_432_reference_price(
        final_15m_trades=[(410.0, 100), (412.0, 100)], earlier_continuous_ltp=405.0, prev_effective_close=400.0
    )
    assert (p1, t1) == (411.0, "FINAL_15M_VWAP")

    p2, t2 = M7EffectiveCloseSeries.compute_sebi_432_reference_price(
        final_15m_trades=[], earlier_continuous_ltp=412.50, prev_effective_close=400.0
    )
    assert (p2, t2) == (412.50, "INTRADAY_LTP")

    p3, t3 = M7EffectiveCloseSeries.compute_sebi_432_reference_price(
        final_15m_trades=[], earlier_continuous_ltp=None, prev_effective_close=400.0, ex_date_ca_multiplier=1.0
    )
    assert (p3, t3) == (400.0, "PREV_CLOSE_CA_ADJ")

    p4, t4 = M7EffectiveCloseSeries.compute_sebi_432_reference_price(
        final_15m_trades=[], earlier_continuous_ltp=None, prev_effective_close=315.0, ex_date_ca_multiplier=2.50
    )
    assert (p4, t4) == (126.0, "PREV_CLOSE_CA_ADJ")


def test_88_cas_exit_capacity_future_volume_invariance_and_m1_immutability() -> None:
    cal = M7SessionCalendar()
    c1 = cal.get_cas_schedule("INFY", date(2026, 9, 15), is_cas_eligible=True)
    sim = MicrostructureExecutionSimulator(BacktestConfig(cas_exit_routing=CASExitRouting.ROUTE_CAS_AUCTION), cal, TickSizeEngine(cal), FourEraFeeEngine())

    b_base = SessionMarketSnapshot("INFY", date(2026, 9, 15), 100.0, 102.0, 99.0, 101.0, volume=150000, adv20_prev=100000, is_cas_eligible=True, cas_ref_price=100.0, cas_equilibrium_price=101.0)
    b_3x = SessionMarketSnapshot("INFY", date(2026, 9, 15), 100.0, 102.0, 99.0, 101.0, volume=450000, adv20_prev=100000, is_cas_eligible=True, cas_ref_price=100.0, cas_equilibrium_price=101.0)

    q_base, *_ = sim.simulate_cas_sell_exit("INFY", 50000, None, True, b_base, c1)
    q_3x, *_ = sim.simulate_cas_sell_exit("INFY", 50000, None, True, b_3x, c1)
    assert q_base == q_3x == 10000

    # Verify M1 raw DataFrame Close remains completely immutable while projected copy updates cleanly
    raw_df = pd.DataFrame(
        {"Open": [100.0], "High": [102.0], "Low": [99.0], "Close": [100.5], "Volume": [100000]},
        index=pd.DatetimeIndex([pd.Timestamp("2026-09-15")]),
    )
    eff = M7EffectiveCloseSeries()
    eff.record_cas_finality("INFY", date(2026, 9, 15), 100.5, "FINAL_15M_VWAP", 101.25)
    proj = eff.project_dataframe("INFY", raw_df)
    assert float(raw_df["Close"].iloc[0]) == 100.5
    assert float(proj["Close"].iloc[0]) == 101.25


def test_89_unquarantine_on_clean_bar_resumption_and_capital_utilization() -> None:
    cfg = BacktestConfig(initial_equity=100_000.0)
    ledger = M7PortfolioLedger(cfg, FourEraFeeEngine())
    eff = M7EffectiveCloseSeries()
    ledger.free_cash = 80_000.0
    ledger.open_trades["BIRET"] = SimulatedTrade(
        "T89", "BIRET", "S89", "FLAT_BASE_SHELF", "UPTREND_UNDER_PRESSURE",
        date(2025, 9, 1), 100, 100, 200.0, 190.0, 190.0, 220.0, 10.0, 1000.0, 0.0, 20_000.0, 20_000.0,
        last_clean_mark_price=210.0,
    )
    ledger.quarantine_position("BIRET", date(2025, 9, 8), "UNVERIFIED_ZERO_VOLUME_BAR")
    assert ledger.open_trades["BIRET"].quarantined
    assert ledger.compute_net_liquidation_equity(date(2025, 9, 8), {"BIRET": 250.0}, eff) == 101_000.0

    # Clean bar with non-zero volume resumes on 2025-09-11
    ok = ledger.unquarantine_position("BIRET", date(2025, 9, 11), 215.0)
    assert ok and not ledger.open_trades["BIRET"].quarantined
    assert "BIRET" not in ledger.quarantined_holdings
    assert ledger.compute_net_liquidation_equity(date(2025, 9, 11), {"BIRET": 215.0}, eff) == 101_500.0

    # Capital utilization summary computation
    eq_rows = [
        DailyEquityRecord(date(2025, 9, 1), 80_000.0, 0.0, 0.0, 20_000.0, 0.0, 0.0, 100_000.0, 100_000.0, 100_000.0, "UPTREND_UNDER_PRESSURE", 1, 0.0, 0.0),
        DailyEquityRecord(date(2025, 9, 2), 100_000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 100_000.0, 100_000.0, 100_000.0, "DEFENSIVE_PRESERVATION", 0, 0.0, 0.0),
    ]
    summ = MetricsCalculator.compute_summary("UTIL", eq_rows, [], initial_equity_override=100_000.0)
    assert summ.avg_capital_utilization_pct == 10.0
    assert summ.max_capital_utilization_pct == 20.0
    assert summ.pct_days_invested == 50.0
    assert summ.avg_open_positions == 0.5


def test_90_export_backtest_artifacts_includes_run_config_and_year_reports(tmp_path) -> None:
    import json
    from swing_automate.backtest_engine.pipeline import export_backtest_artifacts
    from swing_automate.backtest_engine.models import BacktestResult

    cfg = BacktestConfig(initial_equity=500_000.0)
    eq_rows = [
        DailyEquityRecord(date(2025, 1, 2), 450_000.0, 0.0, 0.0, 50_000.0, 0.0, 0.0, 500_000.0, 500_000.0, 500_000.0, "CONFIRMED_UPTREND", 1, 0.0, 0.0)
    ]
    summ = MetricsCalculator.compute_summary("2025", eq_rows, [], initial_equity_override=500_000.0)
    res = BacktestResult(
        config=cfg,
        equity_curve=eq_rows,
        trades=[],
        audit_log=[],
        overall_summary=summ,
        period_summaries={"2025": summ},
        setup_attribution={},
        regime_attribution={},
        disclosures=[],
        warnings=[],
        cas_official_finalized_dates=[],
        ablation_label="NONE",
    )
    paths = export_backtest_artifacts(res, tmp_path)
    assert "summary" in paths and "report_2025" in paths
    payload = json.loads(paths["summary"].read_text())
    assert payload["run_config"]["broker_oms_ca_policy"] == "AUTO_CANCEL_EX_DATE"
    assert payload["overall"]["avg_capital_utilization_pct"] == 10.0
    assert paths["report_2025"].exists()


def _make_synthetic_uptrend_df(cal: M7SessionCalendar, start: str, end: str, start_p: float, end_p: float) -> Tuple[pd.DataFrame, List[date]]:
    dates = pd.bdate_range(start, end)
    tdates = [d.date() for d in dates if cal.is_trading_day(d.date())]
    idx = pd.DatetimeIndex(tdates)
    prices = np.linspace(start_p, end_p, len(tdates))
    df = pd.DataFrame(
        {"Open": prices * 0.997, "High": prices * 1.008, "Low": prices * 0.993, "Close": prices, "Volume": 1_000_000},
        index=idx,
    )
    return df, tdates


def test_91_raw_vs_adjusted_price_separation_and_sqlite_cache_isolation(tmp_path) -> None:
    from swing_automate.backtest_engine.data_universe import HistoricalBacktestDataLoader
    from swing_automate.backtest_engine.models import CorporateActionEvent, CorporateActionType, PriceBasisMode

    cal = M7SessionCalendar()
    b_df, tdates = _make_synthetic_uptrend_df(cal, "2023-01-02", "2024-02-20", 18000.0, 22500.0)
    raw_df, _ = _make_synthetic_uptrend_df(cal, "2023-01-02", "2024-02-20", 600.0, 1000.0)
    ex_d = date(2024, 2, 1)
    # On and after ex_date, raw market price splits 2:1 while volume doubles
    post_mask = raw_df.index.date >= ex_d
    raw_df.loc[post_mask, ["Open", "High", "Low", "Close"]] /= 2.0
    raw_df.loc[post_mask, "Volume"] *= 2
    raw_orig = raw_df.copy()

    # Verify M7 SQLite raw + CA cache round-trips without touching M1's cache path
    db_path = tmp_path / "m7_isolated_cache.db"
    loader = HistoricalBacktestDataLoader(db_path=db_path)
    loader.save_raw_symbol_df("SPLITCO", raw_df)
    ca_ev = CorporateActionEvent(symbol="SPLITCO", action_type=CorporateActionType.SPLIT, ex_date=ex_d, cum_date=date(2024, 1, 31), split_new=2.0, split_old=1.0)
    loader.save_corporate_actions([ca_ev])
    assert loader.has_raw_and_ca_cache()
    loaded_raw = loader.load_raw_symbol_df("SPLITCO", date(2023, 1, 1), date(2024, 2, 20))
    loaded_ca = loader.load_corporate_actions(date(2023, 1, 1), date(2024, 2, 20))
    assert float(loaded_raw.loc[pd.Timestamp("2024-01-31"), "Close"]) == pytest.approx(float(raw_orig.loc[pd.Timestamp("2024-01-31"), "Close"]))
    assert ("SPLITCO", ex_d) in loaded_ca

    uni = PITUniverseManager(
        metadata={"SPLITCO": PITConstituentMetadata(symbol="SPLITCO", listing_date=date(2020, 1, 1), nifty500_intervals=[(date(2020, 1, 1), None)])},
        has_pit_rebalance_logs=True,
        has_delisted_securities=True,
    )
    cfg = BacktestConfig(
        initial_equity=500_000.0,
        simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL,
        ablation_mode=AblationMode.UPTREND_LOCKED_BENCHMARK,
        universe_scope=UniverseScope.ALL_NSE_EQ_PIT,
    )
    engine = BacktestEngine(config=cfg, universe=uni, calendar=cal)
    res = engine.run(
        market_data={"SPLITCO": raw_df},
        benchmark_n50_df=b_df,
        benchmark_n500_df=b_df,
        start_date=date(2024, 1, 15),
        end_date=date(2024, 2, 15),
        corporate_actions={("SPLITCO", ex_d): ca_ev},
        raw_market_data={"SPLITCO": raw_orig},
    )
    # Input raw DataFrames must remain unmutated
    pd.testing.assert_frame_equal(raw_df, raw_orig)
    assert res.price_integrity["price_basis"] == PriceBasisMode.RAW_UNADJUSTED_WITH_PIT_CA.value
    assert res.price_integrity["has_raw_execution_bars"] is True
    assert res.price_integrity["is_retrospectively_adjusted"] is False
    assert res.event_path_coverage["ca_events_supplied"] == 1
    assert res.event_path_coverage["ca_events_executed"] == 1


def test_92_corporate_action_lifecycle_split_reverse_split_dividend_and_recon() -> None:
    from swing_automate.backtest_engine.models import CorporateActionEvent, CorporateActionType

    cal = M7SessionCalendar()
    fee = FourEraFeeEngine()
    tick = TickSizeEngine(cal)
    cfg = BacktestConfig(initial_equity=100_000.0, simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL)
    sim = MicrostructureExecutionSimulator(cfg, cal, tick, fee)
    ledger = M7PortfolioLedger(cfg, fee)
    eff = M7EffectiveCloseSeries()

    # Reserve and buy 5 shares at ₹1,000 -> total cost = 5,000 + fees
    buy_d = date(2025, 5, 5)
    t_dec = datetime(2025, 5, 2, 16, 0, tzinfo=IST)
    ord1 = SimulatedOrder(
        "O92", "CACO", "S92", OrderSide.BUY, OrderClass.CLASS_A_STOP_LIMIT, OrderCustody.BROKER_OMS,
        5, 1000.0, 1000.0, 950.0, 1100.0, 0.10, date(2025, 5, 2), t_dec,
    )
    est_f = fee.calculate_charges("CACO", buy_d, 5, 1000.0, "BUY", mutate_accumulators=False).total_charges
    ledger.reserve_for_order(ord1, est_f)
    trd = ledger.apply_entry_fill(ord1, 5, 1000.0, buy_d, 0.10)
    assert trd.remaining_shares == 5

    # 1) 3:1 Bonus (k=3) -> 15 shares, stop=950/3->316.65/316.70, target=1100/3
    ca_bonus = CorporateActionEvent("CACO", CorporateActionType.BONUS, date(2025, 5, 6), date(2025, 5, 5), bonus_x=2.0, bonus_y=1.0)
    sim.apply_corporate_action_to_holding(ledger, ca_bonus, t_cum_effective_close=1000.0, new_tick=tick.get_tick_size(date(2025, 5, 6), 1000.0 / 3.0))
    assert trd.remaining_shares == 15
    assert trd.entry_price == pytest.approx(1000.0 / 3.0, rel=1e-4)

    # 2) 1:2 Reverse split on odd 15 shares -> 7 whole shares + 0.5 fractional share receivable
    ca_rev = CorporateActionEvent("CACO", CorporateActionType.REVERSE_SPLIT, date(2025, 5, 8), date(2025, 5, 7), payout_date=date(2025, 5, 12), split_new=1.0, split_old=2.0)
    rec_frac = sim.apply_corporate_action_to_holding(ledger, ca_rev, t_cum_effective_close=340.0, new_tick=0.10)
    assert rec_frac is not None and rec_frac.fractional_shares == pytest.approx(0.5)
    assert trd.remaining_shares == 7

    # 3) Cash dividend ₹10/share on remaining 7 shares (payout 2025-05-12)
    ca_div = CorporateActionEvent("CACO", CorporateActionType.CASH_DIVIDEND, date(2025, 5, 9), date(2025, 5, 8), payout_date=date(2025, 5, 12), dividend_per_share=10.0)
    rec_div = sim.apply_corporate_action_to_holding(ledger, ca_div, t_cum_effective_close=680.0, new_tick=0.10)
    assert rec_div is not None and rec_div.current_mark_value == 70.0

    # Settle both receivables on payout_date = 2025-05-12 using raw close = 700.0
    settled_cash = sim.settle_due_receivables(ledger, date(2025, 5, 12), {"CACO": 700.0}, eff)
    expected_frac_cash = round(0.5 * 700.0, 2)
    assert settled_cash == pytest.approx(70.0 + expected_frac_cash, abs=0.01)

    # Exit all 7 remaining shares on 2025-05-13 at ₹710
    exit_d = date(2025, 5, 13)
    settle_d = cal.get_next_trading_day(exit_d)
    ledger.apply_exit_fill("CACO", 7, 710.0, exit_d, settle_d, "TARGET_EXIT", ExecutionClassification.ASSUMED_SIMULATION_FILL)
    sim.settle_due_receivables(ledger, exit_d, {"CACO": 710.0}, eff)

    # Full conservation check: free_cash == initial_equity + trade_net_pnl + settled_ca_cash_pnl
    expected_cash = 100_000.0 + trd.realized_net_pnl + ledger.settled_ca_cash_pnl
    assert abs(ledger.free_cash - expected_cash) <= 0.05


def test_93_pit_universe_no_fabrication_downgrade_and_effective_dated_csv(tmp_path) -> None:
    from swing_automate.backtest_engine.data_universe import HistoricalBacktestDataLoader
    from swing_automate.backtest_engine.runner import load_historical_execution_bundle

    # 1) Missing PIT logs -> strictly False for is_in_nifty500 & downgrade to CONSTRUCTED_RESEARCH_UNIVERSE
    uni_no_pit = PITUniverseManager(
        metadata={"INFY": PITConstituentMetadata(symbol="INFY")},
        universe_scope=UniverseScope.ALL_NSE_EQ_PIT,
        has_pit_rebalance_logs=False,
        has_delisted_securities=False,
    )
    assert not uni_no_pit.is_in_nifty500("INFY", date(2024, 6, 1))
    assert uni_no_pit.effective_universe_scope == UniverseScope.CONSTRUCTED_RESEARCH_UNIVERSE
    q_meta = uni_no_pit.get_universe_quality_metadata()
    assert q_meta["requested_scope"] == "ALL_NSE_EQ_PIT"
    assert q_meta["effective_scope"] == "CONSTRUCTED_RESEARCH_UNIVERSE"
    assert q_meta["has_pit_rebalance_logs"] is False

    # 2) Valid effective-dated listing/delisting + Nifty 500 interval CSVs
    listing_csv = tmp_path / "pit_listing.csv"
    listing_csv.write_text(
        "symbol,listing_date,delisting_date,is_etf,sector,industry\n"
        "DELISTED1,2015-01-01,2024-06-15,false,IT,Software\n"
        "NEWIPO,2025-03-10,,false,Financials,Banking\n",
        encoding="utf-8",
    )
    intervals_csv = tmp_path / "pit_intervals.csv"
    intervals_csv.write_text(
        "symbol,index_name,entry_date,exit_date\n"
        "DELISTED1,NIFTY500,2020-01-01,2024-06-15\n"
        "NEWIPO,NIFTY500,2025-09-29,\n",
        encoding="utf-8",
    )
    uni_pit = PITUniverseManager.from_effective_dated_csvs(listing_csv, intervals_csv, UniverseScope.ALL_NSE_EQ_PIT)
    assert uni_pit.effective_universe_scope == UniverseScope.ALL_NSE_EQ_PIT
    assert uni_pit.has_pit_rebalance_logs and uni_pit.has_delisted_securities
    assert uni_pit.is_in_nifty500("DELISTED1", date(2024, 6, 14))
    assert not uni_pit.is_in_nifty500("DELISTED1", date(2024, 6, 15))
    assert uni_pit.evaluate_candidate_eligibility("DELISTED1", date(2024, 6, 15)) == (False, "DELISTED_EXCLUDED")
    assert uni_pit.evaluate_candidate_eligibility("NEWIPO", date(2025, 3, 7)) == (False, "PRE_IPO_NOT_LISTED")
    assert uni_pit.evaluate_candidate_eligibility("NEWIPO", date(2025, 3, 10))[0] is True

    # 3) Runner loader with empty raw cache refuses Microcap backfill & reports missing PIT archives
    empty_db = tmp_path / "empty_runner.db"
    HistoricalBacktestDataLoader(db_path=empty_db)
    _, raw_opt, _, _, _, uni_run, p_basis = load_historical_execution_bundle(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 3, 1),
        offline_cache_only=True,
        cache_db_path=empty_db,
    )
    assert raw_opt is None
    assert p_basis.value == "RETROSPECTIVELY_ADJUSTED_OHLCV_EXPLORATORY"
    assert not uni_run.is_in_nifty500("RELIANCE", date(2024, 2, 1))
    assert uni_run.nifty500_source == "NONE_MISSING_PIT_REBALANCE_ARCHIVE"


def test_94_causal_non_lookahead_invariance_before_future_ex_date() -> None:
    from swing_automate.backtest_engine.models import CorporateActionEvent, CorporateActionType

    cal = M7SessionCalendar()
    b_full, _ = _make_synthetic_uptrend_df(cal, "2023-01-02", "2024-02-20", 18000.0, 22500.0)
    s_full, tdates = _make_synthetic_uptrend_df(cal, "2023-01-02", "2024-02-20", 150.0, 230.0)
    # Tight shelf & breakout inside Jan 2024 before Feb 5 split
    jan_idx = [i for i, d in enumerate(tdates) if date(2023, 12, 1) <= d <= date(2024, 1, 31)]
    mid = jan_idx[len(jan_idx) // 2]
    s_full.iloc[jan_idx[0] : mid, :4] = 205.0
    br_closes = np.linspace(206.0, 222.0, jan_idx[-1] + 1 - mid)
    s_full.iloc[mid : jan_idx[-1] + 1, 3] = br_closes
    s_full.iloc[mid : jan_idx[-1] + 1, 0] = br_closes * 0.998
    s_full.iloc[mid : jan_idx[-1] + 1, 1] = br_closes * 1.01
    s_full.iloc[mid : jan_idx[-1] + 1, 2] = br_closes * 0.99

    future_ex = date(2024, 2, 5)
    raw_full = s_full.copy()
    post_mask = raw_full.index.date >= future_ex
    raw_full.loc[post_mask, ["Open", "High", "Low", "Close"]] /= 5.0
    raw_full.loc[post_mask, "Volume"] *= 5

    cutoff = date(2024, 1, 31)
    s_trunc = raw_full.loc[: pd.Timestamp(cutoff)].copy()
    b_trunc = b_full.loc[: pd.Timestamp(cutoff)].copy()

    def _mk_cfg():
        return BacktestConfig(
            initial_equity=500_000.0,
            simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL,
            ablation_mode=AblationMode.UPTREND_LOCKED_BENCHMARK,
        )

    res_trunc = BacktestEngine(_mk_cfg(), calendar=cal).run(
        {"LOOK": s_trunc}, b_trunc, b_trunc, date(2024, 1, 2), cutoff, raw_market_data={"LOOK": s_trunc.copy()}
    )
    ca_future = {("LOOK", future_ex): CorporateActionEvent("LOOK", CorporateActionType.SPLIT, future_ex, date(2024, 2, 2), split_new=5.0, split_old=1.0)}
    res_future = BacktestEngine(_mk_cfg(), calendar=cal).run(
        {"LOOK": raw_full.copy()}, b_full, b_full, date(2024, 1, 2), date(2024, 2, 12), corporate_actions=ca_future, raw_market_data={"LOOK": raw_full.copy()}
    )

    eq_future_pre = [r for r in res_future.equity_curve if r.session_date <= cutoff]
    aud_future_pre = [e for e in res_future.audit_log if e.session_date <= cutoff]
    assert [(r.session_date, r.e_net_liquidation, r.free_cash) for r in res_trunc.equity_curve] == [
        (r.session_date, r.e_net_liquidation, r.free_cash) for r in eq_future_pre
    ]
    assert [(e.session_date, e.symbol, e.order_status, e.filled_quantity, e.execution_price) for e in res_trunc.audit_log] == [
        (e.session_date, e.symbol, e.order_status, e.filled_quantity, e.execution_price) for e in aud_future_pre
    ]


def test_95_engine_e2e_cas_pcas_spos_paths_and_l2_evidence_guard() -> None:
    cal = M7SessionCalendar()
    b_df, _ = _make_synthetic_uptrend_df(cal, "2025-06-02", "2026-09-25", 20000.0, 26000.0)
    s_df, tdates = _make_synthetic_uptrend_df(cal, "2025-06-02", "2026-09-25", 100.0, 140.0)
    # Force a break below EMA20 on 2026-09-11 (2026-09-14 is NSE Ganesh Chaturthi holiday) so pending_ema20_exits queues for 2026-09-15 CAS session
    d_drop = date(2026, 9, 11)
    d_cas_noeq = date(2026, 9, 15)
    d_cas_match = date(2026, 9, 16)
    d_pcas = date(2026, 9, 17)
    d_spos = date(2026, 9, 18)
    s_df.loc[pd.Timestamp(d_drop), ["Open", "High", "Low", "Close"]] = [105.0, 106.0, 99.0, 100.0]
    s_df.loc[pd.Timestamp(d_cas_noeq), ["Open", "High", "Low", "Close"]] = [100.5, 102.0, 98.0, 100.5]
    s_df.loc[pd.Timestamp(d_cas_match), ["Open", "High", "Low", "Close"]] = [100.5, 102.5, 99.0, 101.25]

    p_df, _ = _make_synthetic_uptrend_df(cal, "2025-06-02", "2026-09-25", 100.0, 140.0)

    meta = {
        "CASEQ": PITConstituentMetadata(
            symbol="CASEQ",
            listing_date=date(2020, 1, 1),
            cas_effective_date=date(2026, 9, 1),
            spos_events={d_spos: SPOSCategory.SPOS_IC_IHC.value},
            nifty500_intervals=[(date(2020, 1, 1), None)],
        ),
        "PCASEQ": PITConstituentMetadata(
            symbol="PCASEQ",
            listing_date=date(2020, 1, 1),
            pcas_dates={d_pcas},
            nifty500_intervals=[(date(2020, 1, 1), None)],
        ),
    }
    uni = PITUniverseManager(metadata=meta, has_pit_rebalance_logs=True, has_delisted_securities=True)
    cfg = BacktestConfig(
        initial_equity=500_000.0,
        simulation_mode=SimulationMode.MODE_A_EXPLORATORY,
        cas_exit_routing=CASExitRouting.ROUTE_CAS_AUCTION,
        ablation_mode=AblationMode.UPTREND_LOCKED_BENCHMARK,
        universe_scope=UniverseScope.ALL_NSE_EQ_PIT,
    )
    engine = BacktestEngine(config=cfg, universe=uni, calendar=cal)

    # Pre-seed post-+2R remainder open trade (stop=90 < 98/99 lows won't fire stop, forcing EMA20 exit into CAS)
    trd = SimulatedTrade(
        "TRD_CASEQ", "CASEQ", "S95", "VCP", "CONFIRMED_UPTREND",
        date(2026, 9, 4), 200, 200, 120.0, 90.0, 90.0, 180.0, 10.0, 6000.0, 20.0, 24_020.0, 24_020.0,
        ratchet_state=RatchetState.REMAINING_STOP_RATCHETED,
        last_clean_mark_price=125.0,
    )
    engine.ledger.free_cash = 500_000.0 - 24_020.0
    engine.ledger.open_trades["CASEQ"] = trd
    stop_pcas = SimulatedOrder(
        "STOP_PCASEQ", "PCASEQ", "S95P", OrderSide.SELL, OrderClass.CLASS_A_STOP_LIMIT, OrderCustody.BROKER_OMS,
        100, 110.0, 109.5, 110.0, 150.0, 0.05, date(2026, 9, 4), datetime(2026, 9, 4, 15, 45, tzinfo=IST),
        submission_timestamp=datetime(2026, 9, 4, 15, 46, tzinfo=IST),
        linked_position_id="TRD_PCASEQ",
    )
    engine.ledger.pending_orders["STOP_PCASEQ"] = stop_pcas

    cas_daily = {
        ("CASEQ", d_cas_noeq): {"cas_ref_price": 100.5, "cas_ref_tier": "INTRADAY_LTP", "cas_equilibrium_price": None},
        ("CASEQ", d_cas_match): {"cas_ref_price": 100.5, "cas_ref_tier": "FINAL_15M_VWAP", "cas_equilibrium_price": 101.25},
        ("CASEQ", d_spos): {"spos_category": SPOSCategory.SPOS_IC_IHC, "spos_equilibrium_price": None, "unique_pan_buyers": 2, "unique_pan_sellers": 3},
    }
    res = engine.run({"CASEQ": s_df, "PCASEQ": p_df}, b_df, b_df, date(2026, 9, 11), date(2026, 9, 21), cas_daily_info=cas_daily)

    assert res.event_path_coverage["cas_sessions_executed"] >= 2
    assert res.event_path_coverage["cas_zero_eq_sessions"] >= 1
    assert res.event_path_coverage["pcas_sessions_executed"] >= 1
    assert res.event_path_coverage["spos_sessions_executed"] >= 1
    assert res.event_path_coverage["spos_paused_sessions"] >= 1
    assert any(e.terminal_reason_code == "CAS_NO_EQUILIBRIUM_REF_CLOSE" for e in res.audit_log)
    assert any(e.terminal_reason_code == "CAS_AUCTION_FILL" for e in res.audit_log)
    assert any(e.terminal_reason_code == "PCAS_STOP_GTT_RESTRICTED" for e in res.audit_log)
    assert res.execution_quality["verified_fill_count"] == 0

    # Also verify direct intraday L2 stop/target exit guard: zero bid_qty must NEVER be marked VERIFIED_FILL
    from swing_automate.backtest_engine.execution_sim import IntradayTick
    fee_l2 = FourEraFeeEngine()
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fee_l2)
    l2_ledger = M7PortfolioLedger(cfg, fee_l2)
    l2_trd = SimulatedTrade("T_L2", "CASEQ", "S", "VCP", "CONFIRMED_UPTREND", date(2026, 9, 10), 10, 10, 120.0, 110.0, 110.0, 140.0, 1.0, 100.0, 0.0, 1200.0, 1200.0)
    l2_ledger.open_trades["CASEQ"] = l2_trd
    ticks = [IntradayTick(datetime(2026, 9, 15, 10, 0, tzinfo=IST), 109.0, 100, bid_qty=0, ask_qty_at_or_below_limit=50)]
    snap_zero_bid = SessionMarketSnapshot("CASEQ", d_cas_noeq, 112.0, 113.0, 108.0, 109.0, 100000, 100000, intraday_ticks=ticks, has_l2_orderbook=True)
    tranches_l2, _ = sim.evaluate_position_session_exits(l2_trd, snap_zero_bid, l2_ledger, 0.05)
    assert all(tr.execution_classification != ExecutionClassification.VERIFIED_FILL for tr in tranches_l2)


def test_96_annualized_sortino_consistency_and_non_double_counted_fees() -> None:
    # 1) Equity curve with negative downside returns + positive mean excess return
    vals = [100_000.0, 102_000.0, 100_500.0, 103_500.0, 102_500.0, 106_000.0]
    summ = MetricsCalculator.compute_summary(
        "SORTINO", _dummy_eq(vals), [_dummy_trd("T96", 6000.0, 2.0)], initial_equity_override=100_000.0
    )
    e_prev = 100_000.0
    rets = []
    for v in vals:
        rets.append((v - e_prev) / e_prev)
        e_prev = v
    rf_daily = (1.0 + 0.0650) ** (1.0 / 252.0) - 1.0
    excess = [r - rf_daily for r in rets]
    mean_ex = sum(excess) / len(excess)
    sigma_d = math.sqrt(sum(min(0.0, x) ** 2 for x in excess) / len(excess))
    expected_sortino = round((math.sqrt(252.0) * mean_ex) / sigma_d, 4)
    assert summ.sortino_ratio == f"{expected_sortino:.4f}"
    # Verify annualized Sortino is scaled comparably to annualized Sharpe (not ~15.87x smaller)
    assert abs(float(summ.sortino_ratio) - float(summ.sharpe_ratio)) < 20.0 and float(summ.sortino_ratio) > 5.0

    # 2) Zero downside + positive excess -> "INF"; flat zero-return -> "N/A"; genuine volatile negative -> finite < 0
    s_pos = MetricsCalculator.compute_summary("INF_CASE", _dummy_eq([101_000.0, 102_000.0, 103_000.0]), [], 100_000.0)
    assert s_pos.sortino_ratio == "INF"
    s_flat = MetricsCalculator.compute_summary("ZERO_CASE", _dummy_eq([100_000.0, 100_000.0, 100_000.0]), [], 100_000.0, risk_free_rate_annual=0.0)
    assert s_flat.sharpe_ratio is None and s_flat.sortino_ratio == "N/A"
    s_neg = MetricsCalculator.compute_summary("NEG_CASE", _dummy_eq([100_000.0, 99_200.0, 99_600.0, 98_000.0]), [], 100_000.0, risk_free_rate_annual=0.065)
    assert float(s_neg.sortino_ratio) < 0.0

    # 3) Fees breakdown never double counts DP charges
    trd_dp = _dummy_trd("T_DP", 500.0, 1.0)
    trd_dp.total_buy_fees = 12.00
    trd_dp.exit_tranches[0].sell_turnover_fee = 18.00
    trd_dp.exit_tranches[0].dp_fee_debited = 15.34
    s_fees = MetricsCalculator.compute_summary("FEES", _dummy_eq([100_000.0, 100_500.0]), [trd_dp], 100_000.0)
    assert s_fees.fees_include_dp_charges is True
    assert s_fees.total_dp_charges == 15.34
    assert s_fees.total_transaction_charges_excl_dp == 30.00
    assert s_fees.total_fees_paid == 45.34


def test_97_cross_year_boundary_trade_fee_and_carry_in_attribution() -> None:
    from swing_automate.backtest_engine.models import TrancheRecord

    cal = M7SessionCalendar()
    b_df, _ = _make_synthetic_uptrend_df(cal, "2024-12-20", "2025-01-15", 24000.0, 24500.0)
    eq_rows = [
        DailyEquityRecord(date(2024, 12, 30), 400_000.0, 0.0, 0.0, 100_000.0, 0.0, 0.0, 500_000.0, 500_000.0, 500_000.0, "CONFIRMED_UPTREND", 1, 0.0, 0.0),
        DailyEquityRecord(date(2024, 12, 31), 400_000.0, 0.0, 0.0, 102_000.0, 0.0, 0.0, 502_000.0, 502_000.0, 502_000.0, "CONFIRMED_UPTREND", 1, 0.004, 0.0),
        DailyEquityRecord(date(2025, 1, 2), 455_000.0, 0.0, 0.0, 50_000.0, 0.0, 0.0, 505_000.0, 505_000.0, 505_000.0, "CONFIRMED_UPTREND", 1, 0.005976, 0.0),
        DailyEquityRecord(date(2025, 1, 10), 510_000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 510_000.0, 510_000.0, 510_000.0, "CONFIRMED_UPTREND", 0, 0.009901, 0.0),
    ]
    # Simulate trade entered in Dec 2024, partial Tranche 1 exit in Dec 2024, final Tranche 2 exit in Jan 2025
    t_cross = SimulatedTrade(
        "T_CROSS", "INFY", "S_C", "VCP", "CONFIRMED_UPTREND",
        date(2024, 12, 26), 100, 0, 1000.0, 950.0, 950.0, 1100.0, 10.0, 5000.0, 25.00, 100_025.0, 0.0,
    )
    t_cross.exit_tranches = [
        TrancheRecord(1, "T_CROSS", "INFY", date(2024, 12, 30), date(2024, 12, 31), 50, 1100.0, 55_000.0, 14.00, 15.34, 50_012.50, 4958.16, 0.99, "+2R_TARGET", ExecutionClassification.ASSUMED_SIMULATION_FILL),
        TrancheRecord(2, "T_CROSS", "INFY", date(2025, 1, 10), date(2025, 1, 13), 50, 1120.0, 56_000.0, 16.00, 15.34, 50_012.50, 5956.16, 1.19, "EMA20_BREAK", ExecutionClassification.ASSUMED_SIMULATION_FILL),
    ]

    # Mirror pipeline per-year attribution logic on cross-year trade
    s_2024 = MetricsCalculator.compute_summary(
        "2024", [r for r in eq_rows if r.session_date.year == 2024], [],
        initial_equity_override=500_000.0, open_trades_at_end=1,
        override_fees_paid=25.00 + 14.00 + 15.34, override_dp_charges=15.34, cross_year_carry_in_trades=0,
    )
    s_2025 = MetricsCalculator.compute_summary(
        "2025", [r for r in eq_rows if r.session_date.year == 2025], [t_cross],
        initial_equity_override=502_000.0, open_trades_at_end=0,
        override_fees_paid=16.00 + 15.34, override_dp_charges=15.34, cross_year_carry_in_trades=1,
    )
    assert s_2024.open_trades_at_period_end == 1 and s_2024.cross_year_carry_in_trades == 0
    assert s_2024.total_fees_paid == pytest.approx(54.34)
    assert s_2025.open_trades_at_period_end == 0 and s_2025.cross_year_carry_in_trades == 1
    assert s_2025.total_fees_paid == pytest.approx(31.34)
    assert round(s_2024.total_fees_paid + s_2025.total_fees_paid, 2) == pytest.approx(85.68)
    # Active holdings exposure metric tracks market holdings separately from idle equity
    assert s_2024.avg_active_holdings_exposure_pct > 19.0
    assert not b_df.empty


def test_98_a6_ambiguous_intraday_entry_stop_telemetry_consistency() -> None:
    cal = M7SessionCalendar()
    b_df, _ = _make_synthetic_uptrend_df(cal, "2024-11-01", "2024-12-20", 24000.0, 25000.0)
    s_df, _ = _make_synthetic_uptrend_df(cal, "2024-11-01", "2024-12-20", 200.0, 210.0)
    d_sig = date(2024, 12, 10)
    d_fill = date(2024, 12, 11)
    # Spanning A6 bar on d_fill: Open(204) < Trigger(208) <= High(212) AND Low(195) <= Stop(198)
    s_df.loc[pd.Timestamp(d_fill), ["Open", "High", "Low", "Close"]] = [204.0, 212.0, 195.0, 200.0]

    def _run_a6(mode: SimulationMode):
        cfg = BacktestConfig(
            initial_equity=500_000.0,
            simulation_mode=mode,
            ablation_mode=AblationMode.UPTREND_LOCKED_BENCHMARK,
        )
        eng = BacktestEngine(cfg, calendar=cal)
        ord_a6 = SimulatedOrder(
            "ORD_A6", "A6SYM", "S_A6", OrderSide.BUY, OrderClass.CLASS_A_STOP_LIMIT, OrderCustody.BROKER_OMS,
            50, trigger_price=208.0, limit_price=209.0, stop_price=198.0, target_2r_price=231.0,
            tick_size=0.05, created_date=d_sig, decision_timestamp=datetime(2024, 12, 10, 15, 45, tzinfo=IST),
            submission_timestamp=datetime(2024, 12, 11, 8, 45, tzinfo=IST),
        )
        eng.ledger.reserve_for_order(ord_a6, 50.0)
        return eng.run({"A6SYM": s_df.copy()}, b_df, b_df, d_fill, date(2024, 12, 13))

    res_a = _run_a6(SimulationMode.MODE_A_EXPLORATORY)
    assert res_a.execution_quality["ambiguous_intraday_entry_stop_count"] == 1
    assert res_a.execution_quality["ambiguous_intraday_entry_stop_warning_present"] is True
    assert "AMBIGUOUS_INTRADAY_ENTRY_STOP" in res_a.warnings
    assert any(e.terminal_reason_code == "A6_AMBIGUOUS_INTRADAY_ENTRY_STOP" for e in res_a.audit_log)

    res_b = _run_a6(SimulationMode.MODE_B_FORWARD_CAUSAL)
    assert res_b.execution_quality["ambiguous_intraday_entry_stop_count"] == 0
    assert res_b.execution_quality["ambiguous_intraday_entry_stop_warning_present"] is False
    assert res_b.execution_quality["a6_ambiguous_cancelled_count"] == 1
    assert any(e.terminal_reason_code == "A6_AMBIGUOUS_INTRADAY_CANCELLED" for e in res_b.audit_log)


def test_99_multiple_corporate_actions_same_ex_date_sqlite_and_engine_e2e(tmp_path) -> None:
    from swing_automate.backtest_engine.data_universe import HistoricalBacktestDataLoader
    from swing_automate.backtest_engine.models import CorporateActionEvent, CorporateActionType

    cal = M7SessionCalendar()
    ex_d = date(2025, 6, 10)
    pay_d = date(2025, 6, 12)
    b_df, _ = _make_synthetic_uptrend_df(cal, "2025-05-01", "2025-06-16", 24000.0, 25000.0)
    raw_df, _ = _make_synthetic_uptrend_df(cal, "2025-05-01", "2025-06-16", 1180.0, 1220.0)
    post_mask = raw_df.index.date >= ex_d
    raw_df.loc[post_mask, ["Open", "High", "Low", "Close"]] /= 2.0
    raw_df.loc[post_mask, "Volume"] *= 2

    loader = HistoricalBacktestDataLoader(db_path=tmp_path / "multi_ca.db")
    ca_div = CorporateActionEvent("DUALCO", CorporateActionType.CASH_DIVIDEND, ex_d, date(2025, 6, 9), payout_date=pay_d, dividend_per_share=10.0)
    ca_spl = CorporateActionEvent("DUALCO", CorporateActionType.SPLIT, ex_d, date(2025, 6, 9), split_new=2.0, split_old=1.0)
    # Intentionally save DIVIDEND before SPLIT -> load must preserve both and sort SPLIT -> CASH_DIVIDEND deterministically
    loader.save_corporate_actions([ca_div, ca_spl])
    loaded = loader.load_corporate_actions(date(2025, 6, 1), date(2025, 6, 30))
    assert ("DUALCO", ex_d) in loaded
    assert [e.action_type for e in loaded[("DUALCO", ex_d)]] == [CorporateActionType.SPLIT, CorporateActionType.CASH_DIVIDEND]
    # Restore payout_date for engine settlement test
    events_for_engine = {("DUALCO", ex_d): [ca_div, ca_spl]}

    cfg = BacktestConfig(
        initial_equity=500_000.0,
        simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL,
        ablation_mode=AblationMode.UPTREND_LOCKED_BENCHMARK,
    )
    eng = BacktestEngine(cfg, calendar=cal)
    trd = SimulatedTrade(
        "T_DUAL", "DUALCO", "S99", "VCP", "CONFIRMED_UPTREND",
        date(2025, 6, 3), 100, 100, 1200.0, 1100.0, 1100.0, 1400.0, 10.0, 10_000.0, 0.0, 120_000.0, 120_000.0,
        last_clean_mark_price=1200.0,
    )
    eng.ledger.free_cash = 380_000.0
    eng.ledger.open_trades["DUALCO"] = trd

    res = eng.run(
        {"DUALCO": raw_df.copy()}, b_df, b_df, date(2025, 6, 9), date(2025, 6, 13),
        corporate_actions=events_for_engine, raw_market_data={"DUALCO": raw_df.copy()},
    )
    assert res.price_integrity["corporate_actions_supplied"] == 2
    assert res.event_path_coverage["ca_events_supplied"] == 2
    assert res.event_path_coverage["ca_events_executed"] == 2
    assert trd.remaining_shares == 200
    assert trd.initial_stop == 550.0 and trd.target_2r_price == 700.0
    # 200 post-split shares * ₹10 dividend settled on 2025-06-12 -> ₹2,000.00
    assert res.overall_summary.settled_ca_cash_pnl == pytest.approx(2000.0, abs=0.01)
    assert eng.ledger.free_cash == pytest.approx(382_000.0, abs=0.01)


def test_100_ex_date_tick_size_reference_scaling_and_order_hierarchy(tmp_path) -> None:
    from swing_automate.backtest_engine.models import BrokerOMSCAHandling, CorporateActionEvent, CorporateActionType

    cal = M7SessionCalendar()
    te = TickSizeEngine(cal)
    ex_d = date(2025, 6, 10)

    # Era 3 boundary shifts on ca_multiplier scaling
    scaled_1, tick_1 = te.resolve_ex_date_tick_size(ex_d, cum_ref_price=1200.0, ca_multiplier=2.0)
    assert scaled_1 == pytest.approx(600.0) and tick_1 == 0.05  # 1200 (0.10) -> 600 (0.05)
    scaled_2, tick_2 = te.resolve_ex_date_tick_size(ex_d, cum_ref_price=1000.0, ca_multiplier=5.0)
    assert scaled_2 == pytest.approx(200.0) and tick_2 == 0.01  # 1000 (0.05) -> 200 (0.01)
    scaled_3, tick_3 = te.resolve_ex_date_tick_size(ex_d, cum_ref_price=210.0, ca_multiplier=0.2)
    assert scaled_3 == pytest.approx(1050.0) and tick_3 == 0.10  # 210 (0.01) -> 1050 (0.10)

    # End-to-end BacktestEngine run verifying CANCEL_AND_RESUBMIT_REBASED picks scaled 0.05 tick & valid hierarchy
    b_df, _ = _make_synthetic_uptrend_df(cal, "2025-05-01", "2025-06-16", 24000.0, 25000.0)
    raw_df, _ = _make_synthetic_uptrend_df(cal, "2025-05-01", "2025-06-16", 1180.0, 1220.0)
    post_mask = raw_df.index.date >= ex_d
    raw_df.loc[post_mask, ["Open", "High", "Low", "Close"]] /= 2.0
    raw_df.loc[post_mask, "Volume"] *= 2
    # Prevent fill on ex_d by keeping Open/High below rebased trigger (1250/2 = 625)
    raw_df.loc[pd.Timestamp(ex_d), ["Open", "High", "Low", "Close"]] = [595.0, 605.0, 590.0, 600.0]

    cfg = BacktestConfig(
        initial_equity=500_000.0,
        simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL,
        broker_oms_ca_policy=BrokerOMSCAHandling.CANCEL_AND_RESUBMIT_REBASED,
        ablation_mode=AblationMode.UPTREND_LOCKED_BENCHMARK,
    )
    eng = BacktestEngine(cfg, calendar=cal)
    ord_pre = SimulatedOrder(
        "O_TICK", "TICKSYM", "S100", OrderSide.BUY, OrderClass.CLASS_A_STOP_LIMIT, OrderCustody.BROKER_OMS,
        10, trigger_price=1250.0, limit_price=1260.0, stop_price=1190.0, target_2r_price=1400.0,
        tick_size=0.10, created_date=date(2025, 6, 9),
        decision_timestamp=datetime(2025, 6, 9, 15, 45, tzinfo=IST),
        submission_timestamp=datetime(2025, 6, 10, 8, 44, tzinfo=IST),
    )
    eng.ledger.reserve_for_order(ord_pre, 20.0)
    ca_spl = CorporateActionEvent("TICKSYM", CorporateActionType.SPLIT, ex_d, date(2025, 6, 9), split_new=2.0, split_old=1.0)
    eng.run(
        {"TICKSYM": raw_df.copy()}, b_df, b_df, ex_d, ex_d,
        corporate_actions={("TICKSYM", ex_d): ca_spl}, raw_market_data={"TICKSYM": raw_df.copy()},
    )
    resub = [o for o in eng.ledger.pending_orders.values() if o.parent_order_id == "O_TICK"]
    assert any(e.order_id == "O_TICK" and e.terminal_reason_code == "CA_CANCEL_FOR_RESUBMIT" for e in eng.audit.events)
    assert len(resub) == 1 and resub[0].order_id == "O_TICK_CA"
    assert resub[0].tick_size == 0.05  # Scaled 1200/2=600 moved from ₹0.10 band to ₹0.05 band
    assert resub[0].stop_price < resub[0].trigger_price <= resub[0].limit_price
    assert round((resub[0].limit_price / 0.05) - round(resub[0].limit_price / 0.05), 6) == 0.0


def test_101_cash_dividend_pending_order_custody_handling() -> None:
    from swing_automate.backtest_engine.models import BrokerOMSCAHandling, CorporateActionEvent, CorporateActionType

    cal = M7SessionCalendar()
    fee = FourEraFeeEngine()
    tick = TickSizeEngine(cal)
    ex_d = date(2026, 9, 15)
    pre_dt = datetime(2026, 9, 15, 8, 45, tzinfo=IST)
    ca_div = CorporateActionEvent("DIVCO", CorporateActionType.CASH_DIVIDEND, ex_d, date(2026, 9, 14), payout_date=date(2026, 9, 25), dividend_per_share=12.0)

    def _seed_orders(ledger: M7PortfolioLedger):
        o_exch = SimulatedOrder(
            "O_EXCH", "DIVCO", "S1", OrderSide.BUY, OrderClass.CLASS_B_BUY_LIMIT, OrderCustody.EXCHANGE_BOOK,
            10, 200.0, 200.0, 190.0, 220.0, 0.01, date(2026, 9, 14),
            datetime(2026, 9, 14, 16, 0, tzinfo=IST), datetime(2026, 9, 15, 8, 40, tzinfo=IST),
        )
        o_oms = SimulatedOrder(
            "O_OMS", "DIVCO", "S2", OrderSide.BUY, OrderClass.CLASS_A_STOP_LIMIT, OrderCustody.BROKER_OMS,
            10, 202.0, 205.0, 190.0, 235.0, 0.01, date(2026, 9, 14),
            datetime(2026, 9, 14, 16, 0, tzinfo=IST), datetime(2026, 9, 15, 8, 40, tzinfo=IST),
        )
        ledger.reserve_for_order(o_exch, 5.0)
        ledger.reserve_for_order(o_oms, 5.0)

    # 1) Default policy (cancel_oms_on_cash_dividend=False): neither custody cancelled on CASH_DIVIDEND
    cfg_keep = BacktestConfig(broker_oms_ca_policy=BrokerOMSCAHandling.AUTO_CANCEL_EX_DATE, cancel_oms_on_cash_dividend=False)
    sim_keep = MicrostructureExecutionSimulator(cfg_keep, cal, tick, fee)
    l_keep = M7PortfolioLedger(cfg_keep, fee)
    _seed_orders(l_keep)
    canc_keep, resub_keep = sim_keep.handle_pending_orders_on_ex_date(l_keep, ca_div, 0.01, pre_dt)
    assert canc_keep == [] and resub_keep == []
    assert "O_EXCH" in l_keep.pending_orders and "O_OMS" in l_keep.pending_orders

    # 2) Explicit cancel_oms_on_cash_dividend=True: BROKER_OMS cancelled, EXCHANGE_BOOK stays pending
    cfg_canc = BacktestConfig(broker_oms_ca_policy=BrokerOMSCAHandling.AUTO_CANCEL_EX_DATE, cancel_oms_on_cash_dividend=True)
    sim_canc = MicrostructureExecutionSimulator(cfg_canc, cal, tick, fee)
    l_canc = M7PortfolioLedger(cfg_canc, fee)
    _seed_orders(l_canc)
    canc_oms, _ = sim_canc.handle_pending_orders_on_ex_date(l_canc, ca_div, 0.01, pre_dt)
    assert [o.order_id for o in canc_oms] == ["O_OMS"]
    assert "O_EXCH" in l_canc.pending_orders and "O_OMS" not in l_canc.pending_orders
    assert l_canc.audit.events[-1].terminal_reason_code == "CA_BROKER_OMS_DIVIDEND_CANCELLED"

    # 3) Split behavior preserved: EXCHANGE_BOOK still purged & BROKER_OMS still auto-cancelled
    ca_sp = CorporateActionEvent("DIVCO", CorporateActionType.SPLIT, ex_d, date(2026, 9, 14), split_new=2.0, split_old=1.0)
    l_sp = M7PortfolioLedger(cfg_keep, fee)
    _seed_orders(l_sp)
    canc_sp, _ = sim_keep.handle_pending_orders_on_ex_date(l_sp, ca_sp, 0.01, pre_dt)
    assert {o.order_id for o in canc_sp} == {"O_EXCH", "O_OMS"}


def test_102_no_trade_flat_positive_negative_and_zero_downside_metrics() -> None:
    # 1) Zero trades + flat cash equity curve over many sessions -> Sharpe=None, Sortino="N/A" (never -15.8745)
    s_no_trade_rf = MetricsCalculator.compute_summary(
        "NO_TRADE_RF", _dummy_eq([500_000.0] * 30), [], initial_equity_override=500_000.0, risk_free_rate_annual=0.0650
    )
    assert s_no_trade_rf.sharpe_ratio is None and s_no_trade_rf.sortino_ratio == "N/A"

    s_no_trade_0 = MetricsCalculator.compute_summary(
        "NO_TRADE_0", _dummy_eq([500_000.0] * 30), [], initial_equity_override=500_000.0, risk_free_rate_annual=0.0
    )
    assert s_no_trade_0.sharpe_ratio is None and s_no_trade_0.sortino_ratio == "N/A"

    # 2) Insufficient return observations (1 bar) -> Sharpe=None, Sortino="N/A"
    s_short = MetricsCalculator.compute_summary("SHORT", _dummy_eq([500_000.0]), [], initial_equity_override=500_000.0)
    assert s_short.sharpe_ratio is None and s_short.sortino_ratio == "N/A"

    # 3) Zero-variance constant compounded return below rf -> Sharpe=None, Sortino="N/A"
    s_const_drag = MetricsCalculator.compute_summary(
        "CONST_DRAG", _dummy_eq([100_010.0, 100_020.001, 100_030.0030001]), [], initial_equity_override=100_000.0, risk_free_rate_annual=0.20
    )
    assert s_const_drag.sharpe_ratio is None and s_const_drag.sortino_ratio == "N/A"

    # 4) Positive non-flat equity curve with zero downside -> Sharpe > 0, Sortino="INF"
    s_pos = MetricsCalculator.compute_summary(
        "POS", _dummy_eq([101_000.0, 102_200.0, 103_800.0]), [_dummy_trd("W102", 3800.0, 2.0)], initial_equity_override=100_000.0
    )
    assert s_pos.sharpe_ratio is not None and s_pos.sharpe_ratio > 0.0 and s_pos.sortino_ratio == "INF"

    # 5) Negative volatile returns -> finite negative Sharpe and Sortino
    s_neg = MetricsCalculator.compute_summary(
        "NEG", _dummy_eq([100_000.0, 99_200.0, 99_500.0, 98_400.0, 97_800.0]), [_dummy_trd("L102", -2200.0, -1.0)], initial_equity_override=100_000.0
    )
    assert s_neg.sharpe_ratio is not None and s_neg.sharpe_ratio < 0.0
    assert float(s_neg.sortino_ratio) < 0.0


