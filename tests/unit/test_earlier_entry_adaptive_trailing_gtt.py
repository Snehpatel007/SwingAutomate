"""Targeted tests for Earlier Entry, Adaptive Risk/Targets, Trailing Stops, and Kite GTT Reconciliation."""

from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
from pathlib import Path
import zoneinfo

import pytest

from swing_automate.backtest_engine.execution_sim import (
    MicrostructureExecutionSimulator,
    SessionMarketSnapshot,
)
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import M7PortfolioLedger
from swing_automate.backtest_engine.models import (
    BacktestConfig,
    ExecutionClassification,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    SimulatedOrder,
)
from swing_automate.research_backtest import (
    AdaptivePositionSizer,
    AdaptiveRiskConfig,
    AdaptiveRiskTierName,
    AdaptiveTargetEngine,
    BacktestVariant,
    BrokerGTTStatus,
    CausalSignalScanner,
    ClosedTradeOutcome,
    ComparativeResearchReporter,
    DynamicTrailingStopEngine,
    GTTLocalSyncState,
    HistoricalFoundationDataLoader,
    IsolatedStrategySimulator,
    KiteGTTReconciler,
    ResearchImprovementConfig,
    RollingPerformanceTracker,
    SimulatedBrokerGTTClient,
    TrailingStopConfig,
    TrailingStopMethod,
)
from swing_automate.research_backtest.signal_scanner import HistoricalFoundationCalendar
from swing_automate.backtest_engine.calendar_engine import TickSizeEngine
from tests.unit.test_research_backtest_harness import _seed_synthetic_foundation_db

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def _make_stop_limit_order(symbol: str, d_created: date, qty: int, trigger: float, limit_p: float, stop_p: float) -> SimulatedOrder:
    return SimulatedOrder(
        order_id=f"ORD_{symbol}",
        symbol=symbol,
        setup_id=f"SETUP_{symbol}",
        side=OrderSide.BUY,
        order_class=OrderClass.CLASS_A_STOP_LIMIT,
        custody=OrderCustody.BROKER_OMS,
        ordered_quantity=qty,
        trigger_price=trigger,
        limit_price=limit_p,
        stop_price=stop_p,
        target_2r_price=limit_p + 2.0 * (limit_p - stop_p),
        tick_size=0.05,
        created_date=d_created,
        decision_timestamp=datetime.combine(d_created, time(16, 0), tzinfo=IST),
        submission_timestamp=datetime.combine(d_created + timedelta(days=1), time(8, 45), tzinfo=IST),
        status=OrderLifecycleStatus.PENDING,
    )


def test_earlier_entry_daily_bar_gaps_chase_and_ambiguity() -> None:
    d_prev = date(2024, 6, 12)
    d_exec = date(2024, 6, 13)
    cal = HistoricalFoundationCalendar([d_prev, d_exec])
    fe = FourEraFeeEngine()
    tick = TickSizeEngine(calendar=cal)
    cfg = BacktestConfig()
    sim = MicrostructureExecutionSimulator(cfg, cal, tick, fe)

    # Mock minimal simulator instance around bundle-free helper
    class _BundleStub:
        all_trading_dates = [d_prev, d_exec]

    class _ScanStub:
        breakout_signals = []
        early_breakout_signals = []

    strat_sim = IsolatedStrategySimulator(
        _BundleStub(),  # type: ignore[arg-type]
        _ScanStub(),   # type: ignore[arg-type]
        variant=BacktestVariant.MODE_B_EARLIER_ENTRY,
    )

    # 1) Gap above max chase (open=103 > limit=102) -> skipped cleanly
    ord_gap = _make_stop_limit_order("GAPCO", d_prev, 100, trigger=101.0, limit_p=102.0, stop_p=94.0)
    out_gap, _ = strat_sim._simulate_early_stop_limit_entry(
        ord_gap,
        SessionMarketSnapshot("GAPCO", d_exec, 103.0, 105.0, 102.5, 104.0, 100_000, 100_000.0),
        sim,
    )
    assert out_gap.filled_shares == 0
    assert out_gap.reason_code == "GAP_BEYOND_MAX_CHASE"

    # 2) Same-bar ambiguous trigger + stop breach -> fail closed
    ord_amb = _make_stop_limit_order("AMBCO", d_prev, 100, trigger=101.0, limit_p=102.0, stop_p=94.0)
    out_amb, _ = strat_sim._simulate_early_stop_limit_entry(
        ord_amb,
        SessionMarketSnapshot("AMBCO", d_exec, 99.0, 103.0, 93.5, 102.0, 100_000, 100_000.0),
        sim,
    )
    assert out_amb.filled_shares == 0
    assert out_amb.reason_code == "AMBIGUOUS_DAILY_BAR_STOP"

    # 3) Clean intraday trigger cross (open=100, high=103.5, low=99.5) -> daily approx conservative fill ~101.20
    ord_ok = _make_stop_limit_order("OKCO", d_prev, 100, trigger=101.0, limit_p=102.0, stop_p=94.0)
    out_ok, close_over = strat_sim._simulate_early_stop_limit_entry(
        ord_ok,
        SessionMarketSnapshot("OKCO", d_exec, 100.0, 103.5, 99.5, 103.0, 100_000, 100_000.0),
        sim,
    )
    assert out_ok.filled_shares == 100
    assert 101.0 <= (out_ok.fill_price or 0.0) <= 102.0
    assert out_ok.reason_code == "DAILY_BAR_APPROX_STOP_LIMIT_FILL"
    assert close_over is True

    # 4) Gap inside chase band [101.0, 102.0] -> open 101.50 fills <= 102.0
    ord_open = _make_stop_limit_order("OPENCO", d_prev, 100, trigger=101.0, limit_p=102.0, stop_p=94.0)
    out_open, _ = strat_sim._simulate_early_stop_limit_entry(
        ord_open,
        SessionMarketSnapshot("OPENCO", d_exec, 101.50, 102.8, 100.5, 101.9, 100_000, 100_000.0),
        sim,
    )
    assert out_open.filled_shares == 100
    assert 101.50 <= (out_open.fill_price or 0.0) <= 102.0
    assert out_open.reason_code == "EARLY_OPEN_INSIDE_CHASE_ZONE"


def test_adaptive_rolling_losses_gradual_recovery_and_overlap_limits() -> None:
    cfg = AdaptiveRiskConfig(defensive_suspend_sessions=3, wins_required_per_recovery_step=2)
    tracker = RollingPerformanceTracker(cfg)
    d0 = date(2024, 2, 1)
    tracker.on_session_start(d0, 500_000.0)

    # 1 win + 3 losses = 3/4 losses -> REDUCED tier (0.50% risk)
    tracker.record_closed_trade(ClosedTradeOutcome("T1", "A", date(2024, 2, 2), 2000.0, 1.5))
    tracker.record_closed_trade(ClosedTradeOutcome("T2", "B", date(2024, 2, 5), -1000.0, -1.0))
    tracker.record_closed_trade(ClosedTradeOutcome("T3", "C", date(2024, 2, 6), -1000.0, -1.0))
    snap3 = tracker.record_closed_trade(ClosedTradeOutcome("T4", "D", date(2024, 2, 7), -1000.0, -1.0))
    assert snap3.losses == 3
    assert snap3.active_tier.tier == AdaptiveRiskTierName.REDUCED_3_LOSSES
    assert snap3.active_tier.risk_per_trade_pct == pytest.approx(0.50)

    # Verify stop-distance rupee risk calculation cleanly
    dec_reduced = AdaptivePositionSizer.size_position(
        equity=500_000.0,
        free_cash=500_000.0,
        open_positions_and_pending_count=0,
        open_heat_rupees=0.0,
        gross_exposure_rupees=0.0,
        entry_price=500.0,
        stop_price=475.0,  # Rs 25 stop distance -> 0.50% * 500k = 2500 / 25 = 100 shares
        adv20_shares=200_000.0,
        snapshot=snap3,
    )
    assert dec_reduced.approved is True
    assert dec_reduced.shares == 100
    assert dec_reduced.actual_rupee_risk == pytest.approx(2500.0)

    # Tight overlapping position limit: max_open_positions=4 in REDUCED_3_LOSSES
    dec_overlap = AdaptivePositionSizer.size_position(
        equity=500_000.0,
        free_cash=500_000.0,
        open_positions_and_pending_count=4,
        open_heat_rupees=10_000.0,
        gross_exposure_rupees=100_000.0,
        entry_price=500.0,
        stop_price=475.0,
        adv20_shares=200_000.0,
        snapshot=snap3,
    )
    assert dec_overlap.approved is False
    assert "ADAPTIVE_MAX_POSITIONS_REACHED" in (dec_overlap.rejection_reason or "")

    # 4th loss -> 4/4 losses -> DEFENSIVE_4_LOSSES_SUSPENDED
    snap4 = tracker.record_closed_trade(ClosedTradeOutcome("T5", "E", date(2024, 2, 8), -1000.0, -1.0))
    assert snap4.losses == 4
    assert snap4.active_tier.tier == AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED
    assert snap4.active_tier.allow_new_entries is False

    # Suspended during cooldown -> rejected cleanly
    dec_susp = AdaptivePositionSizer.size_position(
        equity=500_000.0,
        free_cash=500_000.0,
        open_positions_and_pending_count=0,
        open_heat_rupees=0.0,
        gross_exposure_rupees=0.0,
        entry_price=500.0,
        stop_price=475.0,
        adv20_shares=200_000.0,
        snapshot=snap4,
    )
    assert dec_susp.approved is False
    assert dec_susp.rejection_reason == "DEFENSIVE_SUSPENSION_ACTIVE"

    # Cooldown ticks down across 3 sessions -> enters DEFENSIVE_RECOVERY_STEP1 (not immediately NORMAL)
    for k in range(3):
        snap_cd = tracker.on_session_start(date(2024, 2, 9 + k), 495_000.0)
    assert snap_cd.active_tier.tier == AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1

    # Single big win MUST NOT snap straight back to NORMAL!
    snap_w1 = tracker.record_closed_trade(ClosedTradeOutcome("T6", "F", date(2024, 2, 13), 4000.0, 3.0))
    assert snap_w1.active_tier.tier != AdaptiveRiskTierName.NORMAL

    # Sustained recovery across steps eventually restores STEP2 -> NORMAL
    snap_w2 = tracker.record_closed_trade(ClosedTradeOutcome("T7", "G", date(2024, 2, 14), 3000.0, 2.5))
    assert snap_w2.active_tier.tier == AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP2
    tracker.record_closed_trade(ClosedTradeOutcome("T8", "H", date(2024, 2, 15), 2500.0, 2.0))
    snap_norm = tracker.record_closed_trade(ClosedTradeOutcome("T9", "I", date(2024, 2, 16), 2500.0, 2.0))
    assert snap_norm.active_tier.tier == AdaptiveRiskTierName.NORMAL


def test_adaptive_target_and_dynamic_trailing_stops_bharti_style_and_gaps() -> None:
    tracker = RollingPerformanceTracker()
    snap_norm = tracker.on_session_start(date(2025, 5, 29), 500_000.0)
    tgt_eng = AdaptiveTargetEngine()

    # Weak regime -> conservative 8-10% initial partial target (no hard cap on remaining runner)
    plan_weak = tgt_eng.compute_initial_target(
        entry_price=1800.0,
        stop_price=1650.0,
        l1_regime="L1_DEFENSIVE_DISTRIBUTION",
        rolling_snapshot=snap_norm,
        supply_regime="BLUE_SKY_EXPANSION",
        high_overhead=None,
        ath_lifetime=None,
        atr_pct=3.0,
    )
    assert 8.0 <= plan_weak.initial_target_pct <= 10.5

    # Strong constructive uptrend -> higher target objective
    plan_strong = tgt_eng.compute_initial_target(
        entry_price=1800.0,
        stop_price=1650.0,
        l1_regime="L1_CONSTRUCTIVE_UPTREND",
        rolling_snapshot=snap_norm,
        supply_regime="BLUE_SKY_EXPANSION",
        high_overhead=None,
        ath_lifetime=None,
        atr_pct=3.0,
    )
    assert plan_strong.initial_target_r >= 3.0
    assert plan_strong.initial_target_price > plan_weak.initial_target_price

    # Bharti-Hexacom-style trajectory: entry 1800, stop 1650, rallies to 2050 (+13.9%), then reverses to 1640.
    # Trailing stop locks profit above 1800 and exits cleanly with profit instead of -8.3%/-10% loss.
    cal = HistoricalFoundationCalendar([date(2025, 5, 29) + timedelta(days=i) for i in range(40) if (date(2025, 5, 29) + timedelta(days=i)).weekday() < 5])
    fe = FourEraFeeEngine()
    cfg = BacktestConfig()
    ledger = M7PortfolioLedger(cfg, fe)
    ord_in = _make_stop_limit_order("BHARTI", date(2025, 5, 28), 20, 1795.0, 1805.0, 1650.0)
    ledger.reserve_for_order(ord_in, 50.0)
    trd = ledger.apply_entry_fill(ord_in, 20, 1800.0, date(2025, 5, 29), 0.05)

    t_eng = DynamicTrailingStopEngine(TrailingStopConfig(method=TrailingStopMethod.HYBRID_STRUCTURAL))
    tstate = t_eng.init_state(
        trade_id=trd.trade_id,
        symbol="BHARTI",
        entry_price=1800.0,
        initial_stop=1650.0,
        target_price=plan_weak.initial_target_price,
        partial_book_fraction=0.50,
    )

    # Rally session 1: high 1995 (+10.8%, >= max(9% weak target, 1.25R=1987.5)), close 1985 -> partial booked + stop ratcheted above entry
    bar1 = SessionMarketSnapshot("BHARTI", date(2025, 6, 3), 1820.0, 1995.0, 1815.0, 1985.0, 500_000, 500_000.0)
    tranches1, _ = t_eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar1, ledger=ledger, fee_engine=fe, settle_date=date(2025, 6, 4), cap_shares=50_000, tick_size=0.05
    )
    assert len(tranches1) == 1
    assert tranches1[0].shares == 10  # 50% partial booked
    assert tstate.active_stop > 1800.0

    # EOD rally to 2050 -> trailing stop ratchets upward further; later pullback in ATR never moves stop downward!
    adj1 = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 6, 5), high_today=2050.0, close_today=2030.0, atr14=40.0, swing_low=1910.0, ema20=1900.0, fee_engine=fe, tick_size=0.05
    )
    assert adj1 is not None and adj1.new_stop >= 1970.0
    stop_peak = tstate.active_stop

    adj_down = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 6, 6), high_today=1980.0, close_today=1975.0, atr14=150.0, swing_low=1820.0, ema20=1850.0, fee_engine=fe, tick_size=0.05
    )
    assert adj_down is None
    assert tstate.active_stop == stop_peak  # Never moved downward!

    # Overnight gap down through trailing stop -> exits at gap open price!
    bar_gap = SessionMarketSnapshot("BHARTI", date(2025, 6, 9), 1920.0, 1930.0, 1900.0, 1905.0, 500_000, 500_000.0)
    tranches_gap, tags_gap = t_eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_gap, ledger=ledger, fee_engine=fe, settle_date=date(2025, 6, 10), cap_shares=50_000, tick_size=0.05
    )
    assert len(tranches_gap) == 1
    assert tranches_gap[0].exit_price == pytest.approx(1920.0)
    assert "OVERNIGHT_GAP_SLIPPAGE" in tags_gap
    assert trd.realized_net_pnl > 0.0  # Profit protected instead of -10% loss!

    # Deterministic same-candle ambiguity check: stop touched AND target touched -> stop triggers BEFORE target
    ord_a = _make_stop_limit_order("AMBTGT", date(2025, 6, 2), 10, 100.0, 101.0, 95.0)
    ledger.reserve_for_order(ord_a, 10.0)
    trd_a = ledger.apply_entry_fill(ord_a, 10, 100.0, date(2025, 6, 3), 0.05)
    tstate_a = t_eng.init_state(trade_id=trd_a.trade_id, symbol="AMBTGT", entry_price=100.0, initial_stop=95.0, target_price=110.0)
    bar_span = SessionMarketSnapshot("AMBTGT", date(2025, 6, 4), 101.0, 112.0, 94.0, 109.0, 100_000, 100_000.0)
    tr_span, tags_span = t_eng.evaluate_session_exits(
        trade=trd_a, tstate=tstate_a, bar=bar_span, ledger=ledger, fee_engine=fe, settle_date=date(2025, 6, 5), cap_shares=50_000, tick_size=0.05
    )
    assert len(tr_span) == 1
    assert tr_span[0].exit_reason == "INITIAL_STOP_HIT"
    assert "AMBIGUOUS_STOP_BEFORE_TARGET" in tags_span


def test_kite_gtt_reconciler_confirmation_duplicates_stale_and_rejections() -> None:
    broker = SimulatedBrokerGTTClient()
    reconciler = KiteGTTReconciler(broker, dry_run=True)

    # 1. Initial placement requires broker confirmation -> SYNCED
    b1 = reconciler.ensure_stop_gtt(
        trade_id="TRD1", canonical_isin="INE001", symbol="NSE:RELIANCE-EQ", desired_stop=2400.0, quantity=10, last_price=2550.0, reason="INIT"
    )
    assert b1.sync_state == GTTLocalSyncState.SYNCED
    assert b1.confirmed_stop == pytest.approx(2400.0)

    # 2. Exact duplicate request suppressed cleanly
    b_dup = reconciler.ensure_stop_gtt(
        trade_id="TRD1", canonical_isin="INE001", symbol="RELIANCE", desired_stop=2400.0, quantity=10, last_price=2560.0, reason="DUP"
    )
    assert b_dup.sync_state == GTTLocalSyncState.SYNCED
    assert reconciler.audit_log[-1].action == "DUPLICATE_NOOP_SKIPPED"

    # 3. Modification rejected -> NEVER assumes broker stop moved; marks divergence cleanly
    broker.fail_next_modify_reason = "RATE_LIMIT_OR_TOKEN_EXPIRED"
    b_rej = reconciler.ensure_stop_gtt(
        trade_id="TRD1", canonical_isin="INE001", symbol="RELIANCE", desired_stop=2500.0, quantity=10, last_price=2650.0, reason="TRAIL_UP"
    )
    assert b_rej.sync_state == GTTLocalSyncState.MODIFY_REJECTED_LOCAL_DIVERGENCE
    assert b_rej.confirmed_stop == pytest.approx(2400.0)  # Old confirmed stop preserved!

    # 4. Reconcile auto-repairs failed modify cleanly against broker state
    rep1 = reconciler.reconcile_with_broker(last_prices_by_symbol={"RELIANCE": 2650.0}, auto_repair=True)
    assert rep1["TRD1"] == GTTLocalSyncState.SYNCED
    assert reconciler.bindings["TRD1"].confirmed_stop == pytest.approx(2500.0)

    # 5. Stale/cancelled broker state detected cleanly
    broker.inject_broker_external_status(b1.trigger_id, BrokerGTTStatus.CANCELLED, reason="EX_DATE_CA_PURGE")  # type: ignore[arg-type]
    rep2 = reconciler.reconcile_with_broker(last_prices_by_symbol={"RELIANCE": 2650.0}, auto_repair=True)
    assert rep2["TRD1"] == GTTLocalSyncState.BROKER_TERMINATED
    assert len(reconciler.audit_log) >= 5


def test_end_to_end_comparative_abcd_and_reports(tmp_path: Path) -> None:
    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path=db_path).load(
        warmup_start=date(2022, 12, 1), eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15)
    )
    scan = CausalSignalScanner(bundle).scan(eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15), progress_every=0)

    var_results = {}
    for var in (
        BacktestVariant.MODE_A_BASELINE,
        BacktestVariant.MODE_B_EARLIER_ENTRY,
        BacktestVariant.MODE_C_EARLIER_ADAPTIVE_RISK_TARGET,
        BacktestVariant.MODE_D_FULL_TRAILING,
    ):
        var_results[var.value] = IsolatedStrategySimulator(
            bundle, scan, initial_equity=500_000.0, variant=var
        ).run_all_strategies()

    trail_comp = {}
    for tm in (TrailingStopMethod.ATR_TRAIL, TrailingStopMethod.SWING_LOW_TRAIL, TrailingStopMethod.EMA20_TRAIL, TrailingStopMethod.HYBRID_STRUCTURAL):
        trail_comp[tm.value] = IsolatedStrategySimulator(
            bundle, scan, initial_equity=500_000.0, variant=BacktestVariant.MODE_D_FULL_TRAILING, trailing_method_override=tm
        ).run_all_strategies()

    out_dir = tmp_path / "comp_out"
    paths = ComparativeResearchReporter(
        bundle=bundle,
        scan_result=scan,
        variant_results=var_results,
        trailing_comparison_results=trail_comp,
        output_root=out_dir,
    ).generate_all()

    assert paths["overall_abcd_csv"].is_file()
    assert paths["trailing_comp_csv"].is_file()
    assert paths["comparative_trades_csv"].is_file()
    assert paths["case_studies_md"].is_file()
    assert paths["kite_gtt_readiness_md"].is_file()
    assert paths["comparative_analysis_md"].is_file()
    import json
    summary_payload = json.loads(paths["comparative_audit_json"].read_text(encoding="utf-8"))
    assert summary_payload["reconciliation"]["passed"] is True
    assert summary_payload["reconciliation"]["mismatches"] == 0
    with open(paths["overall_abcd_csv"], "r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 20  # 4 variants x 5 strategies


def test_comparative_reporting_formats_string_profit_factor_safely() -> None:
    from swing_automate.research_backtest.comparative_reporting import _fmt, _fmt_pf

    assert _fmt_pf("INF", 2) == "INF"
    assert _fmt_pf("INF", 0) == "N/A"
    assert _fmt_pf(None, 3) == "N/A"
    assert _fmt_pf(1.75, 4) == "1.7500"
    assert _fmt(None) == "N/A"
    assert _fmt("N/A") == "N/A"
    assert _fmt(12.345, 2, "%") == "12.35%"


def test_controlled_risk_envelope_variants_abcde_and_reports(tmp_path: Path) -> None:
    import json
    from swing_automate.research_backtest import ControlledRiskEnvelope, ControlledRiskReporter

    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path=db_path).load(
        warmup_start=date(2022, 12, 1), eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15)
    )
    scan = CausalSignalScanner(bundle).scan(eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15), progress_every=0)
    env = ControlledRiskEnvelope()

    var_results = {}
    for var in (
        BacktestVariant.MODE_A_BASELINE,
        BacktestVariant.MODE_B_EARLIER_ENTRY,
        BacktestVariant.MODE_C_CONTROLLED_ADAPTIVE_TARGET,
        BacktestVariant.MODE_D_CONTROLLED_TRAILING,
        BacktestVariant.MODE_E_FULL_ADAPTIVE,
    ):
        var_results[var.value] = IsolatedStrategySimulator(
            bundle,
            scan,
            initial_equity=500_000.0,
            variant=var,
            controlled_risk_envelope=env,
        ).run_all_strategies()

    # Fixed 0.25% variants (A, B, C, D) never emit adaptive tier transitions
    for fv in ("A_BASELINE", "B_EARLIER_ENTRY", "C_EARLIER_ADAPTIVE_TARGET", "D_EARLIER_TRAILING_STOPS"):
        for s_res in var_results[fv].values():
            assert s_res.rolling_tier_transitions == []
            assert s_res.controlled_risk_envelope is not None
            assert s_res.controlled_risk_envelope["fixed_risk_per_trade_pct"] == 0.25

    trail_comp = {}
    for tm in (
        TrailingStopMethod.ATR_TRAIL,
        TrailingStopMethod.SWING_LOW_TRAIL,
        TrailingStopMethod.EMA20_TRAIL,
        TrailingStopMethod.HYBRID_STRUCTURAL,
    ):
        trail_comp[tm.value] = IsolatedStrategySimulator(
            bundle,
            scan,
            initial_equity=500_000.0,
            variant=BacktestVariant.MODE_D_CONTROLLED_TRAILING,
            trailing_method_override=tm,
            controlled_risk_envelope=env,
        ).run_all_strategies()

    out_dir = tmp_path / "v3_out"
    paths = ControlledRiskReporter(
        bundle=bundle,
        scan_result=scan,
        variant_results=var_results,
        trailing_comparison_results=trail_comp,
        controlled_envelope=env,
        output_root=out_dir,
    ).generate_all()

    assert paths["overall_csv"].is_file()
    assert paths["yearly_csv"].is_file()
    assert paths["monthly_csv"].is_file()
    assert paths["trailing_csv"].is_file()
    assert paths["comparative_trades_csv"].is_file()
    assert paths["stock_level_breakouts_csv"].is_file()
    assert paths["equity_curves_csv"].is_file()
    assert paths["drawdown_csv"].is_file()
    assert paths["drawdown_md"].is_file()
    assert paths["case_studies_md"].is_file()
    assert paths["risk_exposure_analysis_md"].is_file()

    audit_payload = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    assert audit_payload["reconciliation"]["passed"] is True
    assert audit_payload["reconciliation"]["mismatches"] == 0


def test_percentage_trail_1_to_1_math_rounding_next_session_gap_and_ca() -> None:
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(BacktestConfig(initial_equity=500_000.0), fe)
    ord_in = _make_stop_limit_order("PCT1TO1", date(2025, 8, 19), 10, 1000.0, 1005.0, 900.0)
    ledger.reserve_for_order(ord_in, 5.0)
    trd = ledger.apply_entry_fill(ord_in, 10, 1000.0, date(2025, 8, 20), 0.05)

    t_eng = DynamicTrailingStopEngine(TrailingStopConfig(method=TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1))
    tstate = t_eng.init_state(
        trade_id=trd.trade_id,
        symbol="PCT1TO1",
        entry_price=1000.0,
        initial_stop=900.0,
        target_price=1200.0,  # Must NOT trigger 2R partial exit or activation threshold
        partial_book_fraction=0.50,
    )

    # 1. Exactly 1% stock rise -> exactly 1% stop rise (900 -> 909.00)
    adj1 = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 8, 20),
        high_today=1010.0, close_today=1005.0, atr14=30.0, swing_low=950.0, ema20=960.0,
        fee_engine=fe, tick_size=0.05,
    )
    assert adj1 is not None and adj1.new_stop == pytest.approx(909.00)
    assert tstate.active_stop == pytest.approx(909.00)

    # 2. Exactly 5% stock rise -> exactly 5% stop rise (900 -> 945.00), NO min-profit threshold delay
    adj5 = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 8, 21),
        high_today=1050.0, close_today=1040.0, atr14=30.0, swing_low=950.0, ema20=960.0,
        fee_engine=fe, tick_size=0.05,
    )
    assert adj5 is not None and adj5.new_stop == pytest.approx(945.00)

    # 3. Exactly 10% stock rise -> exactly 10% stop rise (900 -> 990.00)
    adj10 = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 8, 22),
        high_today=1100.0, close_today=1085.0, atr14=30.0, swing_low=950.0, ema20=960.0,
        fee_engine=fe, tick_size=0.05,
    )
    assert adj10 is not None and adj10.new_stop == pytest.approx(990.00)

    # 4. Falling stock NEVER lowers stop; subsequent move below HWM does not overwrite HWM (1100 preserved)
    adj_fall = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 8, 25),
        high_today=1060.0, close_today=1020.0, atr14=10.0, swing_low=1010.0, ema20=1015.0,
        fee_engine=fe, tick_size=0.05,
    )
    assert adj_fall is None
    assert tstate.active_stop == pytest.approx(990.00)
    assert tstate.highest_high_since_entry == pytest.approx(1100.0)

    # 5. Multiple upward moves + tick rounding: HWM 1250.33 -> 900 * (1250.33/1000) = 1125.297 -> 1125.25 tick
    # Also crosses old 2R target (1200) cleanly WITHOUT partial exit or profit-lock jump!
    bar_no_partial = SessionMarketSnapshot("PCT1TO1", date(2025, 8, 26), 1030.0, 1250.33, 1020.0, 1230.0, 500_000, 500_000.0)
    tr_sess, _ = t_eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_no_partial, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 27), cap_shares=50_000, tick_size=0.05,
    )
    # 2R target must NOT book a partial exit; same-session low 1020 > prev stop 990 (not retroactively compared to EOD stop!)
    assert tr_sess == []
    assert trd.remaining_shares == 10
    adj_tick = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 8, 26),
        high_today=1250.33, close_today=1230.0, atr14=30.0, swing_low=1150.0, ema20=1160.0,
        fee_engine=fe, tick_size=0.05,
    )
    assert adj_tick is not None and adj_tick.new_stop == pytest.approx(1125.25)

    # 6. Corporate action split (2:1, k=2.0): entry 1000->500, initial_stop 900->450, active_stop 1125.25->562.60, hwm 1250.33->625.165
    DynamicTrailingStopEngine.rebase_for_split(tstate, 2.0, 0.05)
    trd.entry_price /= 2.0
    trd.initial_stop = 450.0
    trd.active_stop = tstate.active_stop
    trd.remaining_shares *= 2
    assert tstate.active_stop == pytest.approx(562.60)
    # Post-split HWM moves to 650 (+30% from 500 entry) -> 450 * (650/500) = 585.00
    adj_ca = t_eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2025, 8, 27),
        high_today=650.0, close_today=645.0, atr14=15.0, swing_low=600.0, ema20=610.0,
        fee_engine=fe, tick_size=0.05,
    )
    assert adj_ca is not None and adj_ca.new_stop == pytest.approx(585.00)

    # 7. Next-session only check: on 2025-08-27 same session, stop 585 wasn't active yet; on 2025-08-28 gap open 570 <= 585 fills conservatively at 570!
    bar_gap = SessionMarketSnapshot("PCT1TO1", date(2025, 8, 28), 570.0, 580.0, 565.0, 568.0, 500_000, 500_000.0)
    tr_gap, tags_gap = t_eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_gap, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 29), cap_shares=50_000, tick_size=0.05,
    )
    assert len(tr_gap) == 1
    assert tr_gap[0].exit_price == pytest.approx(570.0)
    assert tr_gap[0].exit_reason == "GAP_THROUGH_TRAILING_STOP"
    assert "OVERNIGHT_GAP_SLIPPAGE" in tags_gap


def test_target_2r_plus_percentage_trail_1_to_1_comprehensive_and_adv20_cap() -> None:
    fe = FourEraFeeEngine()
    t_eng = DynamicTrailingStopEngine(TrailingStopConfig(method=TrailingStopMethod.TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1))

    # 1. Fixed fee-inclusive +2R & breakeven calculation + intraday target + 50% partial + +2.5% floor + 1:1 trail
    ledger = M7PortfolioLedger(BacktestConfig(initial_equity=500_000.0), fe)
    ord1 = _make_stop_limit_order("V5CO", date(2025, 8, 18), 20, 1000.0, 1000.0, 950.0)
    ledger.reserve_for_order(ord1, 50.0)
    trd1 = ledger.apply_entry_fill(ord1, 20, 1000.0, date(2025, 8, 19), 0.05)
    r_u, r_tot, s_be, p_2r = fe.compute_ex_ante_risk_and_targets(date(2025, 8, 19), 20, 1000.0, 950.0, 0.05)
    assert trd1.target_2r_price == pytest.approx(p_2r)
    assert s_be > 1000.0

    tstate1 = t_eng.init_state(
        trade_id=trd1.trade_id,
        symbol="V5CO",
        entry_price=trd1.entry_price,
        initial_stop=trd1.initial_stop,
        target_price=trd1.target_2r_price,
        partial_book_fraction=0.50,
        s_net_be_price=s_be,
        tick_size=0.05,
    )
    assert tstate1.profit_lock_floor_price == pytest.approx(1025.00)

    # Intraday rally touches +2R cleanly (with stop 950 untouched) -> 50% partial booked at P_+2R_net & floor raised to max(s_be, 1025)
    bar_tgt = SessionMarketSnapshot("V5CO", date(2025, 8, 20), 1005.0, p_2r + 2.0, 1002.0, p_2r + 1.0, 500_000, 500_000.0)
    tr_p, tags_p = t_eng.evaluate_session_exits(
        trade=trd1, tstate=tstate1, bar=bar_tgt, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 21), cap_shares=50_000, tick_size=0.05,
    )
    assert len(tr_p) == 1
    assert tr_p[0].shares == 10
    assert tr_p[0].exit_price == pytest.approx(p_2r)
    assert tr_p[0].exit_reason == "TARGET_2R_PARTIAL"
    assert trd1.remaining_shares == 10
    assert tstate1.partial_booked is True
    assert tstate1.stop_before_partial == pytest.approx(950.0)
    assert tstate1.active_stop == pytest.approx(max(s_be, 1025.0))
    assert tstate1.stop_after_partial == pytest.approx(tstate1.active_stop)

    # EOD HWM on 2025-08-20: 950 * (p_2r + 2)/1000 = ~1052.10 -> 1:1 stop advances above 1025, effective ONLY next session!
    adj_eod = t_eng.update_eod_trailing_stop(
        trade=trd1, tstate=tstate1, session_date=date(2025, 8, 20),
        high_today=p_2r + 2.0, close_today=p_2r + 1.0, atr14=30.0, swing_low=990.0, ema20=1000.0,
        fee_engine=fe, tick_size=0.05, next_session_date=date(2025, 8, 21),
    )
    assert adj_eod is not None and adj_eod.effective_date == "2025-08-21"
    expected_stop = pytest.approx(tstate1.active_stop)

    # Second touch above target NEVER books another partial exit; pulling back NEVER lowers stop
    bar_2nd = SessionMarketSnapshot("V5CO", date(2025, 8, 21), p_2r + 1.0, p_2r + 5.0, tstate1.active_stop + 2.0, p_2r + 3.0, 500_000, 500_000.0)
    tr_2nd, _ = t_eng.evaluate_session_exits(
        trade=trd1, tstate=tstate1, bar=bar_2nd, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 22), cap_shares=50_000, tick_size=0.05,
    )
    assert tr_2nd == []
    assert trd1.remaining_shares == 10
    adj_pullback = t_eng.update_eod_trailing_stop(
        trade=trd1, tstate=tstate1, session_date=date(2025, 8, 22),
        high_today=p_2r - 10.0, close_today=p_2r - 15.0, atr14=100.0, swing_low=980.0, ema20=990.0,
        fee_engine=fe, tick_size=0.05, next_session_date=date(2025, 8, 25),
    )
    assert adj_pullback is None
    assert tstate1.active_stop == expected_stop

    # Remaining 10 shares stop out conservatively on gap down -> total tranche P&L & shares reconcile exactly
    bar_rem = SessionMarketSnapshot("V5CO", date(2025, 8, 25), tstate1.active_stop - 5.0, tstate1.active_stop, tstate1.active_stop - 8.0, tstate1.active_stop - 6.0, 500_000, 500_000.0)
    tr_rem, tags_rem = t_eng.evaluate_session_exits(
        trade=trd1, tstate=tstate1, bar=bar_rem, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 26), cap_shares=50_000, tick_size=0.05,
    )
    assert len(tr_rem) == 1
    assert tr_rem[0].exit_reason == "GAP_THROUGH_TRAILING_STOP"
    assert trd1.remaining_shares == 0
    assert sum(tc.shares for tc in trd1.exit_tranches) == 20
    assert sum(tc.net_pnl for tc in trd1.exit_tranches) == pytest.approx(trd1.realized_net_pnl, abs=0.01)

    # 2. Small-lot S_net_be > +2.5% test (e.g. 2 shares @ 200 -> DP 15.34 / 2 = +7.67/sh -> S_net_be > +2.5% floor 205!)
    ord_sm = _make_stop_limit_order("SMALLCO", date(2025, 8, 18), 2, 200.0, 200.0, 180.0)
    ledger.reserve_for_order(ord_sm, 5.0)
    trd_sm = ledger.apply_entry_fill(ord_sm, 2, 200.0, date(2025, 8, 19), 0.05)
    _, _, s_be_sm, p_2r_sm = fe.compute_ex_ante_risk_and_targets(date(2025, 8, 19), 2, 200.0, 180.0, 0.05)
    assert s_be_sm > 205.0
    ts_sm = t_eng.init_state(
        trade_id=trd_sm.trade_id, symbol="SMALLCO", entry_price=200.0, initial_stop=180.0, target_price=p_2r_sm, s_net_be_price=s_be_sm
    )
    bar_sm = SessionMarketSnapshot("SMALLCO", date(2025, 8, 20), p_2r_sm + 2.0, p_2r_sm + 3.0, p_2r_sm, p_2r_sm + 1.0, 500_000, 500_000.0)
    tr_sm, _ = t_eng.evaluate_session_exits(
        trade=trd_sm, tstate=ts_sm, bar=bar_sm, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 21), cap_shares=50_000, tick_size=0.05,
    )
    assert len(tr_sm) == 1
    assert tr_sm[0].exit_reason == "TARGET_2R_GAP_OPEN_PARTIAL"
    assert ts_sm.active_stop == pytest.approx(s_be_sm)  # S_net_be > +2.5% floor wins!

    # 3. Causal ADV20 exit cap test & Stop-before-Target ambiguity test
    ord_cap = _make_stop_limit_order("CAPCO", date(2025, 8, 18), 100, 100.0, 100.0, 95.0)
    ledger.reserve_for_order(ord_cap, 10.0)
    trd_cap = ledger.apply_entry_fill(ord_cap, 100, 100.0, date(2025, 8, 19), 0.05)
    ts_cap = t_eng.init_state(trade_id=trd_cap.trade_id, symbol="CAPCO", entry_price=100.0, initial_stop=95.0, target_price=trd_cap.target_2r_price)
    # 50% partial wants 50 shares, but cap_shares=15 caps partial execution strictly at 15!
    bar_cap = SessionMarketSnapshot("CAPCO", date(2025, 8, 20), 101.0, trd_cap.target_2r_price + 1.0, 100.0, trd_cap.target_2r_price, 500, 150.0)
    tr_cap, _ = t_eng.evaluate_session_exits(
        trade=trd_cap, tstate=ts_cap, bar=bar_cap, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 21), cap_shares=15, tick_size=0.05,
    )
    assert len(tr_cap) == 1 and tr_cap[0].shares == 15 and trd_cap.remaining_shares == 85

    ord_amb = _make_stop_limit_order("AMB2R", date(2025, 8, 18), 10, 100.0, 100.0, 95.0)
    ledger.reserve_for_order(ord_amb, 10.0)
    trd_amb = ledger.apply_entry_fill(ord_amb, 10, 100.0, date(2025, 8, 19), 0.05)
    ts_amb = t_eng.init_state(trade_id=trd_amb.trade_id, symbol="AMB2R", entry_price=100.0, initial_stop=95.0, target_price=trd_amb.target_2r_price)
    bar_amb = SessionMarketSnapshot("AMB2R", date(2025, 8, 20), 100.5, trd_amb.target_2r_price + 2.0, 94.0, 105.0, 500_000, 500_000.0)
    tr_amb, tags_amb = t_eng.evaluate_session_exits(
        trade=trd_amb, tstate=ts_amb, bar=bar_amb, ledger=ledger, fee_engine=fe,
        settle_date=date(2025, 8, 21), cap_shares=50_000, tick_size=0.05,
    )
    assert len(tr_amb) == 1
    assert tr_amb[0].exit_reason == "INITIAL_STOP_HIT"
    assert "AMBIGUOUS_STOP_BEFORE_TARGET" in tags_amb


def test_v5_end_to_end_simulator_tranche_reporting_open_and_ambiguous(tmp_path: Path) -> None:
    import json
    from swing_automate.research_backtest import ControlledRiskEnvelope, ControlledRiskReporter

    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path=db_path).load(
        warmup_start=date(2022, 12, 1), eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15)
    )
    scan = CausalSignalScanner(bundle).scan(eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15), progress_every=0)
    env = ControlledRiskEnvelope()

    var_results = {}
    for var in (
        BacktestVariant.MODE_D_CONTROLLED_TRAILING,
        BacktestVariant.MODE_D_PERCENTAGE_TRAIL_1_TO_1,
        BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1,
    ):
        var_results[var.value] = IsolatedStrategySimulator(
            bundle, scan, initial_equity=500_000.0, variant=var, controlled_risk_envelope=env,
        ).run_all_strategies()

    trail_comp = {}
    for tm in (
        TrailingStopMethod.HYBRID_STRUCTURAL,
        TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1,
        TrailingStopMethod.TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1,
    ):
        v_use = (
            BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1
            if tm == TrailingStopMethod.TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1
            else (
                BacktestVariant.MODE_D_PERCENTAGE_TRAIL_1_TO_1
                if tm == TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1
                else BacktestVariant.MODE_D_CONTROLLED_TRAILING
            )
        )
        trail_comp[tm.value] = IsolatedStrategySimulator(
            bundle, scan, initial_equity=500_000.0, variant=v_use, trailing_method_override=tm, controlled_risk_envelope=env,
        ).run_all_strategies()

    out_dir = tmp_path / "v5_out"
    paths = ControlledRiskReporter(
        bundle=bundle, scan_result=scan, variant_results=var_results,
        trailing_comparison_results=trail_comp, controlled_envelope=env, output_root=out_dir,
    ).generate_all()

    assert paths["tranche_level_trades_csv"].is_file()
    assert paths["v5_analysis_md"].is_file()
    assert paths["ambiguous_csv"].is_file()
    audit_payload = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    assert audit_payload["reconciliation"]["passed"] is True
    assert audit_payload["reconciliation"]["mismatches"] == 0
    assert audit_payload["reconciliation"]["tranche_mismatches"] == 0
    with open(paths["comparative_trades_csv"], "r", encoding="utf-8") as fh:
        cols = next(csv.reader(fh))
    for req_col in ("Target Calculation", "Profit Lock Floor (+2.5%)", "Partial Target Hit Date", "Partial Qty Booked", "Stop Before Partial", "Stop After Partial", "Final Exit Reason"):
        assert req_col in cols
