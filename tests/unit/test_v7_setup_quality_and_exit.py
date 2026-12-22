"""Unit and integration tests for V7 Setup Quality Overhaul + EMA20 Runner Exit."""

from __future__ import annotations

import csv
from dataclasses import replace as dc_replace
from datetime import date, datetime, timedelta
import json
import zoneinfo

import numpy as np
import pandas as pd

from swing_automate.backtest_engine.execution_sim import (
    MicrostructureExecutionSimulator,
    SessionMarketSnapshot,
)
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import M7PortfolioLedger, Mode2AuditLogger
from swing_automate.backtest_engine.models import (
    AblationMode,
    BacktestConfig,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    PriceBasisMode,
    RatchetState,
    SimulatedOrder,
    SimulationMode,
    UniverseScope,
)
from swing_automate.research_backtest import (
    BacktestVariant,
    CausalSignalScanner,
    ControlledRiskEnvelope,
    ControlledRiskReporter,
    DynamicTrailingStopEngine,
    HistoricalFoundationDataLoader,
    IsolatedStrategySimulator,
    SetupQualityOverhaulConfig,
    TrailingStopConfig,
    TrailingStopMethod,
    V7QualityEvaluator,
    compute_target_at_r_multiple,
    compute_v7_indicators,
)
from swing_automate.research_backtest.signal_scanner import HistoricalFoundationCalendar
from swing_automate.scoring_engine.pricing import round_to_tick_down
from tests.unit.test_research_backtest_harness import _seed_synthetic_foundation_db

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def _make_clean_df(n: int = 80, base_close: float = 200.0) -> pd.DataFrame:
    dates = pd.bdate_range("2024-01-01", periods=n)
    closes = np.linspace(base_close * 0.96, base_close, n)
    # Normal prior range (~2.4%) tightening cleanly to ~0.8% in last 10 sessions (so ATR5 < ATR14)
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


def test_v7_target_2_5r_net_cost_stop_lock_and_no_trailing() -> None:
    cfg = BacktestConfig(
        initial_equity=500_000.0,
        simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL,
        ablation_mode=AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING,
        universe_scope=UniverseScope.ALL_NSE_EQ_PIT,
        price_basis_mode=PriceBasisMode.RAW_UNADJUSTED_WITH_PIT_CA,
        enforce_circuit_replay=True,
    )
    fee_engine = FourEraFeeEngine()
    audit = Mode2AuditLogger()
    cal = HistoricalFoundationCalendar([date(2024, 6, 3) + timedelta(days=i) for i in range(15)])
    ledger = M7PortfolioLedger(cfg, fee_engine, audit)
    entry_dt = date(2024, 6, 3)
    entry_px = 500.0
    stop_px = 470.0  # 6.00% SL (passes <= 8.00%)
    tick = 0.05
    qty = 40

    r_u, r_tot, s_be, p_25r = compute_target_at_r_multiple(
        fee_engine, entry_dt, qty, entry_px, stop_px, tick, r_multiple=2.5
    )
    _, _, _, p_20r = compute_target_at_r_multiple(
        fee_engine, entry_dt, qty, entry_px, stop_px, tick, r_multiple=2.0
    )
    assert p_25r > p_20r
    # Verify fee-inclusive net >= 2.5 * R_tot when selling full qty at p_25r (sell_ch.total_charges already includes DP)
    sell_ch = fee_engine.calculate_charges("INE001A01036", entry_dt, qty, p_25r, "SELL", mutate_accumulators=False)
    buy_ch = fee_engine.calculate_charges("INE001A01036", entry_dt, qty, entry_px, "BUY", mutate_accumulators=False)
    net_if_sold_25r = qty * (p_25r - entry_px) - buy_ch.total_charges - sell_ch.total_charges
    assert net_if_sold_25r >= 2.5 * r_tot - 5.0

    ord_obj = SimulatedOrder(
        order_id="ORD_V7_1",
        symbol="INE001A01036",
        setup_id="SETUP_1",
        side=OrderSide.BUY,
        order_class=OrderClass.CLASS_A_STOP_LIMIT,
        custody=OrderCustody.BROKER_OMS,
        ordered_quantity=qty,
        trigger_price=entry_px,
        limit_price=entry_px,
        stop_price=stop_px,
        target_2r_price=p_25r,
        tick_size=tick,
        created_date=date(2024, 6, 2),
        decision_timestamp=datetime(2024, 6, 2, 16, 0, tzinfo=IST),
        submission_timestamp=datetime(2024, 6, 3, 8, 45, tzinfo=IST),
        status=OrderLifecycleStatus.PENDING,
        regime_at_entry="CONFIRMED_UPTREND",
        setup_archetype="FLAT_BASE_SHELF",
        sector="General",
        industry="General",
    )
    ledger.reserve_for_order(ord_obj, buy_ch.total_charges)
    trd = ledger.apply_entry_fill(ord_obj, qty, entry_px, entry_dt, tick)

    eng = DynamicTrailingStopEngine(
        TrailingStopConfig(
            method=TrailingStopMethod.COST_STOP_AND_EMA20_RUNNER,
            profit_lock_floor_pct=2.5,  # MUST be ignored in COST_STOP_AND_EMA20_RUNNER
        )
    )
    tstate = eng.init_state(
        trade_id=trd.trade_id,
        symbol=trd.symbol,
        entry_price=entry_px,
        initial_stop=stop_px,
        target_price=p_25r,
        partial_book_fraction=0.50,
        target_calculation="TEST_2.5R",
        s_net_be_price=s_be,
        tick_size=tick,
    )

    # Pre-partial session: high rises +10%, close below EMA20 -> NO trailing & NO EMA20 exit allowed pre-partial
    bar_d1 = SessionMarketSnapshot(
        symbol=trd.symbol,
        session_date=date(2024, 6, 4),
        open_price=502.0,
        high_price=550.0,
        low_price=498.0,
        close_price=510.0,
        volume=100_000,
        adv20_prev=100_000.0,
    )
    tr_d1, _ = eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_d1, ledger=ledger, fee_engine=fee_engine,
        settle_date=date(2024, 6, 5), cap_shares=10_000, tick_size=tick,
    )
    assert tr_d1 == []
    assert tstate.partial_booked is False
    adj_d1 = eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2024, 6, 4),
        high_today=550.0, close_today=510.0, atr14=10.0, swing_low=490.0, ema20=520.0,
        fee_engine=fee_engine, tick_size=tick, next_session_date=date(2024, 6, 5),
    )
    assert adj_d1 is None
    assert tstate.active_stop == stop_px  # Never trailed!

    # Session D2: intraday High hits p_25r -> books 50% (20 shares) ONCE & locks stop to exact entry_price (500.00), NOT 512.50!
    bar_d2 = SessionMarketSnapshot(
        symbol=trd.symbol,
        session_date=date(2024, 6, 5),
        open_price=512.0,
        high_price=p_25r + 5.0,
        low_price=510.0,
        close_price=p_25r + 2.0,
        volume=150_000,
        adv20_prev=100_000.0,
    )
    tr_d2, _ = eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_d2, ledger=ledger, fee_engine=fee_engine,
        settle_date=date(2024, 6, 6), cap_shares=10_000, tick_size=tick,
    )
    assert len(tr_d2) == 1
    assert tr_d2[0].shares == 20
    assert tr_d2[0].exit_reason == "TARGET_2.5R_PARTIAL"
    assert tstate.partial_booked is True
    assert trd.remaining_shares == 20
    assert trd.ratchet_state == RatchetState.REMAINING_STOP_RATCHETED
    assert tstate.active_stop == round_to_tick_down(entry_px, tick) == 500.0
    assert trd.active_stop == 500.0

    # Session D3: massive rally to 700, close 690 -> update_eod_trailing_stop must still return None (no trailing!)
    bar_d3 = SessionMarketSnapshot(
        symbol=trd.symbol,
        session_date=date(2024, 6, 6),
        open_price=p_25r,
        high_price=700.0,
        low_price=p_25r - 5.0,
        close_price=690.0,
        volume=200_000,
        adv20_prev=100_000.0,
    )
    tr_d3, _ = eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_d3, ledger=ledger, fee_engine=fee_engine,
        settle_date=date(2024, 6, 7), cap_shares=10_000, tick_size=tick,
    )
    assert tr_d3 == []  # No 2nd target!
    adj_d3 = eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2024, 6, 6),
        high_today=700.0, close_today=690.0, atr14=12.0, swing_low=620.0, ema20=600.0,
        fee_engine=fee_engine, tick_size=tick, next_session_date=date(2024, 6, 7),
    )
    assert adj_d3 is None
    assert tstate.active_stop == 500.0  # Stop remains at exact cost price!

    # Session D4: pullback touches exact cost stop 500.0 -> exits remaining 20 at cost price stop
    bar_d4 = SessionMarketSnapshot(
        symbol=trd.symbol,
        session_date=date(2024, 6, 7),
        open_price=505.0,
        high_price=508.0,
        low_price=500.0,
        close_price=502.0,
        volume=100_000,
        adv20_prev=100_000.0,
    )
    tr_d4, _ = eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_d4, ledger=ledger, fee_engine=fee_engine,
        settle_date=date(2024, 6, 10), cap_shares=10_000, tick_size=tick,
    )
    assert len(tr_d4) == 1
    assert tr_d4[0].shares == 20
    assert tr_d4[0].exit_reason == "COST_PRICE_STOP_HIT"
    assert tr_d4[0].exit_price == 500.0
    assert trd.remaining_shares == 0


    # Also verify EMA20 EOD runner timing in frozen M7 helper (strictly active ONLY after partial booking)
    assert sim_eval_pre_post(cfg, cal, fee_engine)


def sim_eval_pre_post(cfg: BacktestConfig, cal: HistoricalFoundationCalendar, fee_engine: FourEraFeeEngine) -> bool:
    from swing_automate.backtest_engine.calendar_engine import TickSizeEngine

    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fee_engine)
    audit2 = Mode2AuditLogger()
    ledger2 = M7PortfolioLedger(cfg, fee_engine, audit2)
    d0 = date(2024, 6, 3)
    bch = fee_engine.calculate_charges("INE999A01011", d0, 20, 500.0, "BUY", mutate_accumulators=False)
    o2 = SimulatedOrder(
        order_id="ORD_EMA_1", symbol="INE999A01011", setup_id="S_EMA", side=OrderSide.BUY,
        order_class=OrderClass.CLASS_A_STOP_LIMIT, custody=OrderCustody.BROKER_OMS,
        ordered_quantity=20, trigger_price=500.0, limit_price=500.0, stop_price=470.0,
        target_2r_price=575.0, tick_size=0.05, created_date=date(2024, 6, 2),
        decision_timestamp=datetime(2024, 6, 2, 16, 0, tzinfo=IST),
        submission_timestamp=datetime(2024, 6, 3, 8, 45, tzinfo=IST),
        status=OrderLifecycleStatus.PENDING, regime_at_entry="CONFIRMED_UPTREND",
        setup_archetype="FLAT_BASE_SHELF", sector="General", industry="General",
    )
    ledger2.reserve_for_order(o2, bch.total_charges)
    t2 = ledger2.apply_entry_fill(o2, 20, 500.0, d0, 0.05)
    # Pre-partial: close < EMA20 must NOT trigger EMA20 exit!
    assert sim.evaluate_ema20_eod_signal(t2, 495.0, 505.0) is False
    # After partial booking (ratchet_state == REMAINING_STOP_RATCHETED): close < EMA20 MUST trigger!
    t2.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED
    assert sim.evaluate_ema20_eod_signal(t2, 540.0, 545.0) is True
    return True


def test_v7_thresholds_anti_shock_wicks_proximity_sl_and_causality() -> None:
    df = _make_clean_df(n=80, base_close=200.0)
    d_list = [idx.date() for idx in df.index]
    eval_pos = 75
    v7_df = compute_v7_indicators(df)

    # Clean setup passes all V7 checks with sim_entry=201.5, stop=187.0 (~7.20% SL <= 8.00%)
    res_ok = V7QualityEvaluator.evaluate_at(
        v7_df, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0
    )
    assert res_ok.passed is True
    assert res_ok.failed_conditions == ()

    # 1. No lookahead bias: extreme crash / giant upper wick at eval_pos + 1 must NOT affect eval_pos
    df_fut = df.copy()
    df_fut.iloc[eval_pos + 1, df_fut.columns.get_loc("Low")] = 50.0
    df_fut.iloc[eval_pos + 1, df_fut.columns.get_loc("Close")] = 60.0
    df_fut.iloc[eval_pos + 1, df_fut.columns.get_loc("High")] = 260.0
    v7_fut = compute_v7_indicators(df_fut)
    res_fut = V7QualityEvaluator.evaluate_at(
        v7_fut, [idx.date() for idx in df_fut.index], eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0
    )
    assert res_fut == res_ok

    # 2. Range contraction 5d (> 8.00%) & 10d (> 11.50%) & ATR5/ATR14 (> 1.00)
    df_r5 = df.copy()
    df_r5.iloc[eval_pos - 2, df_r5.columns.get_loc("High")] = df_r5.iloc[eval_pos - 2]["Close"] * 1.095
    v7_r5 = compute_v7_indicators(df_r5)
    r_r5 = V7QualityEvaluator.evaluate_at(v7_r5, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert "V7_RANGE5_GT_8PCT" in r_r5.failed_conditions

    df_atr = df.copy()
    for ka in range(eval_pos - 4, eval_pos + 1):
        ca = float(df_atr.iloc[ka]["Close"])
        df_atr.iloc[ka, df_atr.columns.get_loc("High")] = ca * 1.035
        df_atr.iloc[ka, df_atr.columns.get_loc("Low")] = ca * 0.965
    v7_atr = compute_v7_indicators(df_atr)
    r_atr = V7QualityEvaluator.evaluate_at(v7_atr, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert "V7_ATR5_GT_ATR14" in r_atr.failed_conditions

    df_r10 = df.copy()
    df_r10.iloc[eval_pos - 7, df_r10.columns.get_loc("Low")] = df_r10.iloc[eval_pos - 7]["Close"] * 0.88
    v7_r10 = compute_v7_indicators(df_r10)
    r_r10 = V7QualityEvaluator.evaluate_at(v7_r10, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert "V7_RANGE10_GT_11_5PCT" in r_r10.failed_conditions

    # 3. Anti-shock: single-day drop < -5.50% OR single-day bar range > 12.00% in preceding 15 sessions
    df_shock = df.copy()
    c_prev = float(df_shock.iloc[eval_pos - 12]["Close"])
    df_shock.iloc[eval_pos - 11, df_shock.columns.get_loc("Close")] = c_prev * 0.94  # -6.0% drop
    df_shock.iloc[eval_pos - 11, df_shock.columns.get_loc("Low")] = c_prev * 0.935
    v7_shock = compute_v7_indicators(df_shock)
    r_shock = V7QualityEvaluator.evaluate_at(v7_shock, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert "V7_ANTISHOCK_DROP_LT_NEG5_5PCT" in r_shock.failed_conditions

    df_rng12 = df.copy()
    c_bar = float(df_rng12.iloc[eval_pos - 10]["Close"])
    df_rng12.iloc[eval_pos - 10, df_rng12.columns.get_loc("High")] = c_bar * 1.07
    df_rng12.iloc[eval_pos - 10, df_rng12.columns.get_loc("Low")] = c_bar * 0.94  # (H-L)/C = 13% > 12%
    v7_rng12 = compute_v7_indicators(df_rng12)
    r_rng12 = V7QualityEvaluator.evaluate_at(v7_rng12, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert "V7_ANTISHOCK_BAR_RNG_GT_12PCT" in r_rng12.failed_conditions

    # 4. Upper-wick rejection: single > 4.00% near 10d high, and >= 4 qualifying rejection bars
    df_uw1 = df.copy()
    c_uw = float(df_uw1.iloc[eval_pos - 1]["Close"])
    df_uw1.iloc[eval_pos - 1, df_uw1.columns.get_loc("Open")] = c_uw * 0.998
    df_uw1.iloc[eval_pos - 1, df_uw1.columns.get_loc("High")] = c_uw * 1.045  # 4.5% upper wick!
    v7_uw1 = compute_v7_indicators(df_uw1)
    r_uw1 = V7QualityEvaluator.evaluate_at(v7_uw1, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert "V7_UPPER_WICK_SINGLE_GT_4PCT" in r_uw1.failed_conditions

    df_uw4 = df.copy()
    for k in range(eval_pos - 4, eval_pos):
        ck = float(df_uw4.iloc[k]["Close"])
        df_uw4.iloc[k, df_uw4.columns.get_loc("Open")] = ck * 0.999
        df_uw4.iloc[k, df_uw4.columns.get_loc("Low")] = ck * 0.995
        df_uw4.iloc[k, df_uw4.columns.get_loc("High")] = ck * 1.022  # range ~2.7% >= 1.5%, upper wick = 2.2% (~81% of range >= 0.40)
    v7_uw4 = compute_v7_indicators(df_uw4)
    r_uw4 = V7QualityEvaluator.evaluate_at(v7_uw4, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert r_uw4.rejection_candle_count_10d >= 4
    assert "V7_UPPER_WICK_REPEATED_4PLUS" in r_uw4.failed_conditions

    # 5. Breakout proximity > 4.50% against Max10_H
    df_prox = df.copy()
    df_prox.iloc[eval_pos - 8, df_prox.columns.get_loc("High")] = 212.0  # Max10_H = 212 vs Close=199 -> +6.5% > 4.5%
    v7_prox = compute_v7_indicators(df_prox)
    r_prox = V7QualityEvaluator.evaluate_at(v7_prox, d_list, eval_pos, sim_entry_price=214.0, initial_stop_loss=200.0)
    assert "V7_BREAKOUT_PROXIMITY_GT_4_5PCT" in r_prox.failed_conditions

    # 6. Initial SL > 8.00% (Option 1A strict check, e.g. VCP at 1.012*P with 0.93*P -> 8.10%!)
    r_sl = V7QualityEvaluator.evaluate_at(
        v7_df, d_list, eval_pos, sim_entry_price=101.2, initial_stop_loss=93.0
    )
    assert "V7_INITIAL_SL_GT_8PCT" in r_sl.failed_conditions
    assert r_sl.initial_sl_pct is not None and r_sl.initial_sl_pct > 8.0


def test_v7_operator_risk_circuit_whipsaw_and_delivery() -> None:
    df = _make_clean_df(n=80, base_close=200.0)
    d_list = [idx.date() for idx in df.index]
    eval_pos = 75
    d_eval = d_list[eval_pos]
    v7_df = compute_v7_indicators(df)

    # 1. Circuit downgrade within preceding 45 sessions -> immediate hard fail
    r_cb = V7QualityEvaluator.evaluate_at(
        v7_df,
        d_list,
        eval_pos,
        sim_entry_price=201.5,
        initial_stop_loss=187.0,
        band_downgrades=[(d_list[eval_pos - 10], "No Band", "20")],
    )
    assert r_cb.passed is False
    assert "V7_OP_CIRCUIT_DOWNGRADE" in r_cb.failed_conditions

    # Circuit downgrade older than 45 sessions -> outside 45d lookback
    r_cb_old = V7QualityEvaluator.evaluate_at(
        v7_df,
        d_list,
        eval_pos,
        sim_entry_price=201.5,
        initial_stop_loss=187.0,
        band_downgrades=[(d_list[eval_pos - 50], "20", "10")],
    )
    assert r_cb_old.passed is True

    # 2. Chronic whipsaw: >= 8 wide range days (>7%) in trailing 60 sessions
    df_ws = df.copy()
    for idx_w in range(eval_pos - 55, eval_pos - 47):  # 8 days far from recent 15d anti-shock
        cw = float(df_ws.iloc[idx_w]["Close"])
        df_ws.iloc[idx_w, df_ws.columns.get_loc("High")] = cw * 1.045
        df_ws.iloc[idx_w, df_ws.columns.get_loc("Low")] = cw * 0.965  # 8% range
    v7_ws = compute_v7_indicators(df_ws)
    r_ws = V7QualityEvaluator.evaluate_at(v7_ws, d_list, eval_pos, sim_entry_price=201.5, initial_stop_loss=187.0)
    assert r_ws.wide_range_days_60d >= 8
    assert "V7_OP_CHRONIC_WHIPSAW" in r_ws.failed_conditions

    # 3. Low delivery < 42%: warning ALONE does NOT reject clean setup,
    #    but low delivery PAIRED with wick/circuit/whipsaw adds V7_OP_LOW_DELIVERY_COMBO
    deliv_map = {d_list[i]: 35.0 for i in range(eval_pos - 19, eval_pos + 1)}
    r_deliv_only = V7QualityEvaluator.evaluate_at(
        v7_df,
        d_list,
        eval_pos,
        sim_entry_price=201.5,
        initial_stop_loss=187.0,
        delivery_by_date=deliv_map,
    )
    assert r_deliv_only.passed is True
    assert "DELIVERY_BELOW_42PCT_WARNING" in r_deliv_only.warnings
    assert r_deliv_only.avg_delivery_20d_pct == 35.0

    df_wick = df.copy()
    cw = float(df_wick.iloc[eval_pos - 1]["Close"])
    df_wick.iloc[eval_pos - 1, df_wick.columns.get_loc("Open")] = cw * 0.998
    df_wick.iloc[eval_pos - 1, df_wick.columns.get_loc("High")] = cw * 1.045
    v7_wick = compute_v7_indicators(df_wick)
    r_combo = V7QualityEvaluator.evaluate_at(
        v7_wick,
        d_list,
        eval_pos,
        sim_entry_price=201.5,
        initial_stop_loss=187.0,
        delivery_by_date=deliv_map,
    )
    assert r_combo.passed is False
    assert "V7_UPPER_WICK_SINGLE_GT_4PCT" in r_combo.failed_conditions
    assert "V7_OP_LOW_DELIVERY_COMBO" in r_combo.failed_conditions
    assert d_eval == d_list[eval_pos]


def test_v7_end_to_end_pipeline_ema20_runner_and_reconciliation(tmp_path) -> None:
    db_path = _seed_synthetic_foundation_db(tmp_path)
    bundle = HistoricalFoundationDataLoader(db_path=db_path).load(
        warmup_start=date(2022, 12, 1), eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15)
    )
    scan = CausalSignalScanner(bundle).scan(eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 15), progress_every=0)
    env = ControlledRiskEnvelope()

    for sig in scan.breakout_signals + scan.v7_early_breakout_signals:
        assert isinstance(sig.v7_passed, bool)
        assert isinstance(sig.v7_failed_conditions, tuple)

    v6_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
        controlled_risk_envelope=env,
    ).run_all_strategies()
    v7_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    # Check if an artificially forced V7-passing signal enforces fill-time SL% <= 8.00%
    if scan.breakout_signals or scan.v7_early_breakout_signals:
        ref_sigs = [
            b
            for b in (scan.v7_early_breakout_signals + scan.breakout_signals)
            if b.adapted_candidate is not None and b.signal_status == "BUY_ELIGIBLE"
        ]
        if ref_sigs:
            tgt = ref_sigs[0]
            # Force > 8% stop on adapted_candidate to verify simulator Option 1A fill rejection
            bad_ac = dc_replace(tgt.adapted_candidate, stop_loss=tgt.adapted_candidate.sim_entry * 0.90)
            bad_sig = dc_replace(
                tgt,
                chartink_passed=True,
                chartink_failed_conditions=(),
                v7_passed=True,
                v7_failed_conditions=(),
                initial_stop_loss=bad_ac.stop_loss,
                adapted_candidate=bad_ac,
            )
            scan_sl = dc_replace(
                scan,
                breakout_signals=[bad_sig] if tgt.signal_mode == "POST_EOD_CONFIRMED" else [],
                v7_early_breakout_signals=[bad_sig] if tgt.signal_mode == "PRE_BREAKOUT_STOP_LIMIT" else [],
            )
            sl_sim = IsolatedStrategySimulator(
                bundle,
                scan_sl,
                initial_equity=500_000.0,
                variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
                controlled_risk_envelope=env,
            ).run_strategy(tgt.strategy)
            assert sl_sim.trades == []

    out_dir = tmp_path / "v7_out"
    paths = ControlledRiskReporter(
        bundle=bundle,
        scan_result=scan,
        variant_results={
            BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL.value: v6_res,
            BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20.value: v7_res,
        },
        trailing_comparison_results={},
        controlled_envelope=env,
        output_root=out_dir,
    ).generate_all()

    for key in (
        "v7_setup_quality_filter_funnel_csv",
        "v7_condition_rejections_csv",
        "v7_filter_overlap_summary_csv",
        "v7_runner_exit_and_tranche_pnl_csv",
        "v7_ema20_runner_trade_audit_csv",
        "v7_setup_quality_overhaul_report_md",
    ):
        assert paths[key].is_file(), f"Missing {key}"

    audit_payload = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    assert audit_payload["reconciliation"]["passed"] is True
    assert audit_payload["reconciliation"]["mismatches"] == 0
    assert audit_payload["reconciliation"]["tranche_mismatches"] == 0

    with open(paths["stock_level_breakouts_csv"], "r", encoding="utf-8") as fh:
        bo_cols = next(csv.reader(fh))
    for c in ("V7 Passed", "V7 Failed Conditions", "V7 Initial SL %", "V7 Cons High 10d"):
        assert c in bo_cols


def test_v7_simulator_ema20_runner_next_open_and_gap_cost_stop(tmp_path) -> None:
    """
    Verify inside IsolatedStrategySimulator (MODE_D_V7_SETUP_QUALITY_EMA20):
    1) Pre-partial Close < EMA20 never triggers EMA20 exit.
    2) +2.5R hit books 50% once (TARGET_2.5R_PARTIAL) and locks stop at exact entry_price.
    3) Post-partial EOD Close < EMA20 exits at NEXT trading day's Open with EMA20_RUNNER_EXIT.
    4) Post-partial EOD Close < EMA20 followed by gap-open <= cost stop exits with GAP_THROUGH_COST_STOP.
    """
    from swing_automate.backtest_engine.execution_sim import AdaptedCandidate
    from swing_automate.data_foundation.models import CircuitBandKind
    from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle, SecurityEvaluationMeta
    from swing_automate.research_backtest.signal_scanner import (
        BreakoutSignalRecord,
        Level1DailyRegime,
        SignalScanResult,
    )
    from swing_automate.risk_engine.models import OrderType
    from swing_automate.scoring_engine.models import EligibilityStatus, ScoredCandidate
    from swing_automate.setup_engine.models import SetupPatternType

    # 30 business days so EMA20 (span=20) is well warmed up by session 22
    dates_pd = pd.bdate_range("2024-04-01", periods=32)
    dates = [d.date() for d in dates_pd]
    eval_dates = dates[20:]

    def _run_case(gap_below_cost_on_exit: bool):
        closes = [100.0] * 21 + [
            100.0,  # 21: decision date
            101.2,  # 22: entry @ 101.20 (Open 100.5, High 101.5, Low 100.4) -> below EMA20 on close test below
            99.8,   # 23: pre-partial Close < EMA20 (~100.1) -> MUST NOT trigger EMA20 exit
            118.0,  # 24: High spikes -> hits +2.5R target (~114.5), locks stop @ 101.20!
            116.0,  # 25: holds above EMA20 (~103)
            98.0 if gap_below_cost_on_exit else 101.5,  # 26: WAIT — keep Low > 101.20? Let's keep EMA20 higher!
            # Wait: EMA20 converges quickly if prices jumped to 118! Let's climb to 130 so EMA20 ~ 108!
            98.0,
            97.0,
            97.0,
            97.0,
            97.0,
        ]
        # Build clean bar values explicitly for sessions 21..31:
        opens = [c for c in closes]
        highs = [c + 0.5 for c in closes]
        lows = [c - 0.5 for c in closes]
        # Override key days after warm-up:
        # Day 22 (entry day): Open 100.5, High 102.0, Low 100.4, Close 101.2 (stop=95.0 -> 6.13% SL)
        opens[22], highs[22], lows[22], closes[22] = 100.5, 102.0, 100.4, 101.2
        # Day 23: pre-partial dip Close=98.0 (< EMA20 ~100.1), Low=96.0 (> stop 95.0)
        opens[23], highs[23], lows[23], closes[23] = 100.5, 101.0, 96.0, 98.0
        # Day 24: partial +2.5R rally: stop ~95.0, entry 101.2 -> 1R ~ 6.6 -> +2.5R ~ 117.7; High=135, Close=130 -> lifts EMA20!
        opens[24], highs[24], lows[24], closes[24] = 101.5, 135.0, 101.4, 130.0
        # Day 25: stay strong (Close 128, Low 125 -> keeps EMA20 around ~106+)
        opens[25], highs[25], lows[25], closes[25] = 130.0, 131.0, 125.0, 128.0
        # Day 26: EOD drops below EMA20 (~107) WITHOUT hitting cost stop (101.20): Low=103.0, Close=104.0!
        opens[26], highs[26], lows[26], closes[26] = 127.0, 127.5, 103.0, 104.0
        # Day 27: execution open day!
        if gap_below_cost_on_exit:
            opens[27], highs[27], lows[27], closes[27] = 99.0, 100.0, 98.0, 99.5
        else:
            opens[27], highs[27], lows[27], closes[27] = 103.2, 104.0, 102.5, 103.5

        rdf = pd.DataFrame(
            {
                "Open": opens,
                "High": highs,
                "Low": lows,
                "Close": closes,
                "Volume": [500_000] * len(dates),
                "Turnover": [50_000_000.0] * len(dates),
                "Series": ["EQ"] * len(dates),
                "Symbol": ["TESTSYM"] * len(dates),
            },
            index=dates_pd,
        )
        isin = "INE000T01011"
        sec = SecurityEvaluationMeta(
            canonical_isin=isin, current_symbol="TESTSYM", company_name="Test Corp",
            primary_series="EQ", isin_status="ACTIVE", listing_date=date(2015, 1, 1),
            delisting_date=None, first_seen_bhav_date=dates[0], last_seen_bhav_date=dates[-1],
            is_etf=False, has_verified_listing_date=True,
        )
        bdf = pd.DataFrame({"Close": [20_000.0] * len(dates)}, index=dates_pd)
        bundle = LoadedHistoricalBundle(
            db_path=tmp_path / "noop.db",
            all_trading_dates=dates,
            eval_trading_dates=eval_dates,
            benchmark_n50=bdf,
            benchmark_n500=bdf,
            securities={isin: sec},
            raw_bars_by_isin={isin: rdf},
            symbol_history_by_isin={isin: [("TESTSYM", "EQ", dates[0], None)]},
            verified_ca_by_isin_date={},
            blocking_ca_by_isin_date={},
            pending_ca_assessments=[],
            missing_listing_date_young_equities=[],
            nov20_calendar_verification={},
            circuit_lookup={},
            circuit_missing_dates=set(),
        )
        from unittest.mock import MagicMock

        dummy_sc = MagicMock(spec=ScoredCandidate)
        ac = AdaptedCandidate(
            original_candidate=dummy_sc,
            symbol=isin,
            setup_id="STP_TEST",
            order_class=OrderClass.CLASS_A_STOP_LIMIT,
            order_type=OrderType.BUY_MARKETABLE_LIMIT,
            tick_size=0.05,
            trigger_price=101.0,
            sim_entry=101.20,
            stop_loss=95.0,
            risk_pct=6.13,
            net_score=90.0,
            sort_key=(90.0, 0),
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
        sig = BreakoutSignalRecord(
            signal_id=f"EARLY_FLAT_{isin}",
            canonical_isin=isin,
            symbol="TESTSYM",
            company_name="Test Corp",
            strategy="FLAT_BASE_SHELF",
            setup_id="STP_TEST",
            base_id="BASE_1",
            setup_detection_date=dates[20],
            breakout_date=dates[22],
            next_session_date=dates[22],
            year=dates[22].year,
            month=dates[22].month,
            pivot_price=100.0,
            entry_reference=101.0,
            sim_entry_price=101.20,
            initial_stop_loss=95.0,
            risk_per_share=6.20,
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
            signal_decision_date=dates[21],
            trigger_price=101.0,
            max_chase_limit=102.0,
            chartink_passed=True,
            v7_passed=True,
        )
        l1 = {
            dt: Level1DailyRegime(
                session_date=dt, n50_posture="CONFIRMED_UPTREND", n500_posture="CONFIRMED_UPTREND",
                n50_ftd="NONE", n500_ftd="NONE", n50_dd25=0, n500_dd25=0, combined_l1_regime="L1_CONFIRMED_UPTREND",
            )
            for dt in dates
        }
        scan = SignalScanResult(
            level1_regimes=l1,
            setup_detections=[],
            breakout_signals=[],
            circuit_audit_records=[],
            ca_blocked_evaluations=[],
            ipo_gate1_incompatibility_count=0,
            v7_early_breakout_signals=[sig],
        )
        res = IsolatedStrategySimulator(
            bundle,
            scan,
            initial_equity=500_000.0,
            variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
            controlled_risk_envelope=ControlledRiskEnvelope(),
        ).run_strategy("FLAT_BASE_SHELF")
        return res, dates

    res_norm, dts = _run_case(gap_below_cost_on_exit=False)
    assert len(res_norm.trades) == 1
    t_norm = res_norm.trades[0]
    assert t_norm.is_closed is True
    assert t_norm.partial_target_hit_date == dts[24]
    assert t_norm.partial_exit_reason == "TARGET_2.5R_PARTIAL"
    assert t_norm.stop_after_partial == t_norm.entry_price == 101.20
    assert t_norm.stop_adjustments == [t_norm.stop_adjustments[0]]  # Single adjustment only (no trailing!)
    assert t_norm.final_exit_date == dts[27]  # Executed next session open after Day 26 EOD Close < EMA20
    assert t_norm.final_exit_price == 103.2
    assert t_norm.final_exit_reason == "EMA20_RUNNER_EXIT"

    res_gap, _ = _run_case(gap_below_cost_on_exit=True)
    assert len(res_gap.trades) == 1
    t_gap = res_gap.trades[0]
    assert t_gap.final_exit_date == dts[27]
    assert t_gap.final_exit_price == 99.0
    assert t_gap.final_exit_reason == "GAP_THROUGH_COST_STOP"

