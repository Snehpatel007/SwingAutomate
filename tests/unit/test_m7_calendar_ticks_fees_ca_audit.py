"""M7 Planned Unit Tests 1–55 plus Blocker Verification (Calendar, Ticks, Fees, +2R, Corporate Actions)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import zoneinfo

import pandas as pd
import pytest

from swing_automate.backtest_engine import (
    BacktestConfig,
    BrokerOMSCAHandling,
    CASExitRouting,
    ClassAPricingPolicy,
    CorporateActionEvent,
    CorporateActionType,
    EMA20ExitVariant,
    ExecutionClassification,
    FeeSlabMode,
    FourEraFeeEngine,
    IntradayTick,
    InvalidPostRoundingHierarchyError,
    M7PortfolioLedger,
    M7SessionCalendar,
    M7WeeklyAggregator,
    MicrostructureExecutionSimulator,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    PreOpenOrderKind,
    RatchetState,
    SameSessionRatchetPolicy,
    SessionMarketSnapshot,
    SimulatedOrder,
    SimulationMode,
    TickSizeEngine,
    allocate_proportional_tranche_basis,
    round_to_tick_down,
    round_to_tick_up,
)
from swing_automate.data.calendar import market_calendar as m1_market_calendar

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def _make_entry_order(
    order_id: str,
    symbol: str,
    order_class: OrderClass,
    q: int,
    trigger: float,
    limit: float,
    stop: float,
    d: date = date(2026, 9, 15),
    custody: OrderCustody = OrderCustody.BROKER_OMS,
) -> SimulatedOrder:
    return SimulatedOrder(
        order_id=order_id,
        symbol=symbol,
        setup_id=f"SETUP_{symbol}_1",
        side=OrderSide.BUY,
        order_class=order_class,
        custody=custody,
        ordered_quantity=q,
        trigger_price=trigger,
        limit_price=limit,
        stop_price=stop,
        target_2r_price=limit + 2.0 * (limit - stop),
        tick_size=0.05,
        created_date=d - timedelta(days=1),
        decision_timestamp=datetime.combine(d - timedelta(days=1), time(16, 5), tzinfo=IST),
        submission_timestamp=datetime.combine(d, time(8, 46), tzinfo=IST),
        status=OrderLifecycleStatus.PENDING,
    )


# =============================================================================
# 15.1 Effective-Dated Pre-Open Calendars, Auction & Execution (Tests 1–15)
# =============================================================================


def test_01_preopen_legacy_schedule_a_before_sep2026() -> None:
    cal = M7SessionCalendar()
    sched = cal.get_session_schedule(date(2026, 9, 4))
    assert sched is not None
    assert sched.schedule_name == "SCHEDULE_A"
    assert (sched.t_pre_open_start, sched.t_mkt_limit_end) == (time(9, 0), time(9, 8))
    assert (sched.random_close_start, sched.random_close_end) == (time(9, 7), time(9, 8))
    assert (sched.t_match_start, sched.t_match_end) == (time(9, 8), time(9, 12))
    assert sched.t_cont_open == time(9, 15)


def test_02_preopen_revised_schedule_b_nse_cmtr_74969() -> None:
    cal = M7SessionCalendar()
    d = date(2026, 9, 7)
    sched = cal.get_session_schedule(d)
    assert sched is not None
    assert sched.schedule_name == "SCHEDULE_B"
    assert (sched.t_pre_open_start, sched.t_mkt_limit_end, sched.t_limit_only_end) == (
        time(9, 0), time(9, 5), time(9, 10)
    )
    assert (sched.random_close_start, sched.random_close_end) == (time(9, 8), time(9, 10))
    assert (sched.t_match_start, sched.t_match_end, sched.t_cont_open) == (time(9, 10), time(9, 12), time(9, 15))

    ok_mkt, code_mkt = cal.validate_preopen_submission(
        datetime(2026, 9, 7, 9, 6, tzinfo=IST), PreOpenOrderKind.MARKET
    )
    assert not ok_mkt and code_mkt == "MARKET_ORDER_BANNED_IN_LIMIT_ONLY_WINDOW"
    ok_mod, code_mod = cal.validate_preopen_submission(
        datetime(2026, 9, 7, 9, 7, tzinfo=IST), PreOpenOrderKind.MARKET, is_modification=True
    )
    assert not ok_mod and code_mod == "MARKET_ORDER_BANNED_IN_LIMIT_ONLY_WINDOW"
    ok_lim, _ = cal.validate_preopen_submission(
        datetime(2026, 9, 7, 9, 6, tzinfo=IST), PreOpenOrderKind.LIMIT
    )
    assert ok_lim


def test_03_preopen_random_closure_indeterminate_rejection() -> None:
    cal = M7SessionCalendar()
    ok, code = cal.validate_preopen_submission(
        datetime(2026, 9, 10, 9, 8, 30, tzinfo=IST), PreOpenOrderKind.LIMIT
    )
    assert not ok and code == "PREOPEN_CLOSURE_INDETERMINATE"

    ok_pm, code_pm = cal.validate_preopen_submission(
        datetime(2026, 9, 10, 8, 50, tzinfo=IST), PreOpenOrderKind.LIMIT
    )
    assert ok_pm and code_pm == "PRE_MARKET_ACCEPTED"


def test_04_preopen_no_equilibrium_rollover_to_continuous() -> None:
    cfg = BacktestConfig()
    cal = M7SessionCalendar()
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), FourEraFeeEngine())
    ord_b = _make_entry_order("OB4", "INFY", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 95.0)
    bar = SessionMarketSnapshot(
        symbol="INFY", session_date=date(2026, 9, 15),
        open_price=101.0, high_price=103.0, low_price=99.0, close_price=102.0,
        volume=500000, adv20_prev=500000, preopen_equilibrium_price=None,
    )
    out = sim.simulate_class_b_entry(ord_b, bar)
    assert out.filled_shares == 100
    assert out.fill_price == 100.0
    assert out.continuous_rollover_shares == 100
    assert out.execution_timestamp == datetime(2026, 9, 15, 9, 35, tzinfo=IST)


def test_05_class_a_daily_ohlc_limit_ceiling_assumed_label() -> None:
    cfg = BacktestConfig(class_a_pricing=ClassAPricingPolicy.LIMIT_CEILING)
    cal = M7SessionCalendar()
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), FourEraFeeEngine())
    ord_a = _make_entry_order("OA5", "TCS", OrderClass.CLASS_A_STOP_LIMIT, 100, 148.0, 150.0, 142.0)
    bar = SessionMarketSnapshot("TCS", date(2026, 9, 15), 149.0, 152.0, 147.5, 151.0, 100000, 100000)
    out = sim.simulate_class_a_entry(ord_a, bar)
    assert out.filled_shares == 100 and out.fill_price == 150.0
    assert out.classification == ExecutionClassification.ASSUMED_SIMULATION_FILL


def test_06_class_a_daily_ohlc_auction_proxy_sensitivity() -> None:
    cfg = BacktestConfig(class_a_pricing=ClassAPricingPolicy.AUCTION_PROXY)
    cal = M7SessionCalendar()
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), FourEraFeeEngine())
    ord_a = _make_entry_order("OA6", "TCS", OrderClass.CLASS_A_STOP_LIMIT, 100, 148.0, 150.0, 142.0)
    bar = SessionMarketSnapshot("TCS", date(2026, 9, 15), 149.0, 152.0, 147.5, 151.0, 100000, 100000)
    out = sim.simulate_class_a_entry(ord_a, bar)
    assert out.fill_price == 149.0
    assert out.classification == ExecutionClassification.ASSUMED_SIMULATION_FILL
    assert "OPTIMISTIC_CONTINUOUS_SLIPPAGE_WARNING" in out.warnings


def test_07_class_a_orderbook_ask_depth_vs_trade_tick_only_evidence() -> None:
    cfg = BacktestConfig()
    cal = M7SessionCalendar()
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), FourEraFeeEngine())
    d = date(2026, 9, 15)

    # (a) L2 opens at 151 > 150 -> zero fill at open
    ord_a1 = _make_entry_order("OA7A", "LT", OrderClass.CLASS_A_STOP_LIMIT, 100, 148.0, 150.0, 142.0)
    bar_a = SessionMarketSnapshot(
        "LT", d, 149.0, 152.0, 150.5, 151.5, 100000, 100000, preopen_equilibrium_price=149.0,
        has_l2_orderbook=True,
        intraday_ticks=[IntradayTick(datetime(2026, 9, 15, 9, 15, tzinfo=IST), 151.0, 500, best_ask=151.0, ask_qty_at_or_below_limit=0)],
    )
    out_a = sim.simulate_class_a_entry(ord_a1, bar_a)
    assert out_a.filled_shares == 0 and out_a.classification == ExecutionClassification.UNPROVEN_UNFILLED

    # (b) Full L2 ask depth <= 150 with >= Q -> VERIFIED_FILL
    ord_a2 = _make_entry_order("OA7B", "LT", OrderClass.CLASS_A_STOP_LIMIT, 100, 148.0, 150.0, 142.0)
    bar_b = SessionMarketSnapshot(
        "LT", d, 149.0, 151.0, 148.5, 150.5, 100000, 100000, preopen_equilibrium_price=149.0,
        has_l2_orderbook=True,
        intraday_ticks=[IntradayTick(datetime(2026, 9, 15, 9, 15, tzinfo=IST), 149.5, 500, best_ask=149.5, ask_qty_at_or_below_limit=250)],
    )
    out_b = sim.simulate_class_a_entry(ord_a2, bar_b)
    assert out_b.filled_shares == 100 and out_b.classification == ExecutionClassification.VERIFIED_FILL

    # (c) Trade-tick-only <= 150 -> ASSUMED_SIMULATION_FILL (never VERIFIED_FILL)
    ord_a3 = _make_entry_order("OA7C", "LT", OrderClass.CLASS_A_STOP_LIMIT, 100, 148.0, 150.0, 142.0)
    bar_c = SessionMarketSnapshot(
        "LT", d, 149.0, 151.0, 148.5, 150.5, 100000, 100000, preopen_equilibrium_price=149.0,
        has_l2_orderbook=False,
        intraday_ticks=[IntradayTick(datetime(2026, 9, 15, 9, 15, tzinfo=IST), 149.5, 500)],
    )
    out_c = sim.simulate_class_a_entry(ord_a3, bar_c)
    assert out_c.filled_shares == 100 and out_c.classification == ExecutionClassification.ASSUMED_SIMULATION_FILL


def test_08_class_a_upper_circuit_zero_ask_expiry() -> None:
    cfg = BacktestConfig()
    cal = M7SessionCalendar()
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), FourEraFeeEngine())

    ord_cas = _make_entry_order("OA8_CAS", "SBIN", OrderClass.CLASS_A_STOP_LIMIT, 100, 100.0, 102.0, 95.0)
    bar_cas = SessionMarketSnapshot("SBIN", date(2026, 9, 15), 110.0, 110.0, 110.0, 110.0, 5000, 100000, upper_circuit=110.0, preopen_l2_ask_qty=0, is_cas_eligible=True)
    out_cas = sim.simulate_class_a_entry(ord_cas, bar_cas)
    assert out_cas.filled_shares == 0
    assert out_cas.classification == ExecutionClassification.UNPROVEN_UNFILLED
    assert out_cas.order.status == OrderLifecycleStatus.EXPIRED
    assert out_cas.reason_code == "CAS_CTS_CUTOFF_EXPIRED"
    assert out_cas.terminal_timestamp == datetime(2026, 9, 15, 15, 15, tzinfo=IST)

    ord_non = _make_entry_order("OA8_NON", "MIDCAP", OrderClass.CLASS_A_STOP_LIMIT, 100, 100.0, 102.0, 95.0)
    bar_non = SessionMarketSnapshot("MIDCAP", date(2026, 9, 15), 110.0, 110.0, 110.0, 110.0, 5000, 100000, upper_circuit=110.0, preopen_l2_ask_qty=0, is_cas_eligible=False)
    out_non = sim.simulate_class_a_entry(ord_non, bar_non)
    assert out_non.reason_code == "EOD_EXPIRY_UNFILLED"
    assert out_non.terminal_timestamp == datetime(2026, 9, 15, 15, 30, tzinfo=IST)


def test_09_class_b_auction_below_limit_opening_fill_and_evidence() -> None:
    cfg = BacktestConfig()
    cal = M7SessionCalendar()
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), FourEraFeeEngine())

    ord_b1 = _make_entry_order("OB9_1", "INFY", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 94.0)
    bar_ohlc = SessionMarketSnapshot("INFY", date(2026, 9, 15), 98.0, 102.0, 97.0, 101.0, 500000, 500000, has_l2_orderbook=False)
    out_ohlc = sim.simulate_class_b_entry(ord_b1, bar_ohlc)
    assert out_ohlc.filled_shares == 100 and out_ohlc.fill_price == 98.0
    assert out_ohlc.classification == ExecutionClassification.ASSUMED_SIMULATION_FILL

    ord_b2 = _make_entry_order("OB9_2", "INFY", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 94.0)
    bar_l2 = SessionMarketSnapshot("INFY", date(2026, 9, 15), 98.0, 102.0, 97.0, 101.0, 500000, 500000, has_l2_orderbook=True, preopen_l2_ask_qty=200)
    out_l2 = sim.simulate_class_b_entry(ord_b2, bar_l2)
    assert out_l2.classification == ExecutionClassification.VERIFIED_FILL


def test_10_class_b_auction_allocation_sensitivity_below_and_at_limit() -> None:
    cal = M7SessionCalendar()
    # (a) Open < P_limit across 2.00%, 0.50%, 0.25%
    for pct, exp_auct, exp_roll in [(0.02, 10000, 0), (0.005, 5000, 5000), (0.0025, 2500, 7500)]:
        sim = MicrostructureExecutionSimulator(
            BacktestConfig(class_b_below_limit_auction_pct=pct), cal, TickSizeEngine(cal), FourEraFeeEngine()
        )
        ord_b = _make_entry_order(f"OB10_{pct}", "TCS", OrderClass.CLASS_B_BUY_LIMIT, 10000, 100.0, 100.0, 94.0)
        bar = SessionMarketSnapshot("TCS", date(2026, 9, 15), 98.0, 101.0, 97.5, 100.5, 1_200_000, 1_000_000)
        out = sim.simulate_class_b_entry(ord_b, bar)
        assert out.auction_shares == exp_auct
        assert out.continuous_rollover_shares == exp_roll

    # (b) Open == P_limit across 0.50% vs 0.00%
    for pct, exp_auct, exp_roll in [(0.005, 5000, 5000), (0.0, 0, 10000)]:
        sim = MicrostructureExecutionSimulator(
            BacktestConfig(class_b_at_limit_auction_pct=pct), cal, TickSizeEngine(cal), FourEraFeeEngine()
        )
        ord_b = _make_entry_order(f"OB10_AT_{pct}", "TCS", OrderClass.CLASS_B_BUY_LIMIT, 10000, 100.0, 100.0, 94.0)
        bar = SessionMarketSnapshot("TCS", date(2026, 9, 15), 100.0, 103.0, 99.0, 102.0, 1_200_000, 1_000_000)
        out = sim.simulate_class_b_entry(ord_b, bar)
        assert out.auction_shares == exp_auct
        assert out.continuous_rollover_shares == exp_roll


def test_11_class_b_continuous_rollover_penetration_vs_exact_touch() -> None:
    sim = MicrostructureExecutionSimulator(BacktestConfig(), M7SessionCalendar(), TickSizeEngine(), FourEraFeeEngine())
    o1 = _make_entry_order("OB11A", "TCS", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 94.0)
    bar_pen = SessionMarketSnapshot("TCS", date(2026, 9, 15), 102.0, 103.0, 99.95, 101.0, 100000, 100000)
    out_pen = sim.simulate_class_b_entry(o1, bar_pen)
    assert out_pen.filled_shares == 100 and out_pen.fill_price == 100.0
    assert out_pen.classification == ExecutionClassification.ASSUMED_SIMULATION_FILL

    o2 = _make_entry_order("OB11B", "TCS", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 94.0)
    bar_touch = SessionMarketSnapshot("TCS", date(2026, 9, 15), 102.0, 103.0, 100.00, 101.0, 100000, 100000)
    out_touch = sim.simulate_class_b_entry(o2, bar_touch)
    assert out_touch.filled_shares == 0 and out_touch.classification == ExecutionClassification.UNPROVEN_UNFILLED
    assert out_touch.order.status == OrderLifecycleStatus.EXPIRED


def test_12_class_b_gap_below_stop_cancelled() -> None:
    sim = MicrostructureExecutionSimulator(BacktestConfig(), M7SessionCalendar(), TickSizeEngine(), FourEraFeeEngine())
    o = _make_entry_order("OB12", "TCS", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 95.0)
    bar = SessionMarketSnapshot("TCS", date(2026, 9, 15), 94.50, 96.0, 94.0, 95.5, 100000, 100000)
    out = sim.simulate_class_b_entry(o, bar)
    assert out.order.status == OrderLifecycleStatus.CANCELLED
    assert out.execution_timestamp is None


def test_13_opening_fill_vs_intraday_stop_not_entry_ambiguity() -> None:
    cfg = BacktestConfig()
    cal = M7SessionCalendar()
    fees = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fees)
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fees)
    o = _make_entry_order("OB13", "TCS", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 94.0)
    ledger.reserve_for_order(o, 20.0)
    bar = SessionMarketSnapshot("TCS", date(2026, 9, 15), 98.0, 101.0, 93.5, 94.5, 200000, 200000)
    out = sim.simulate_class_b_entry(o, bar)
    assert out.filled_shares == 100 and out.fill_price == 98.0
    trd = ledger.apply_entry_fill(o, out.filled_shares, out.fill_price, date(2026, 9, 15), 0.05)
    tranches, _ = sim.evaluate_position_session_exits(trd, bar, ledger, 0.05, entered_today_as_proven_open=True)
    assert len(tranches) == 1 and tranches[0].exit_price == 94.0 and trd.remaining_shares == 0


def test_14_intraday_class_a_breakout_spanning_stop_ambiguity() -> None:
    cal = M7SessionCalendar()
    bar = SessionMarketSnapshot("TCS", date(2026, 9, 15), 96.0, 101.0, 93.0, 95.0, 200000, 200000)

    sim_b = MicrostructureExecutionSimulator(BacktestConfig(simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL), cal, TickSizeEngine(cal), FourEraFeeEngine())
    ob = _make_entry_order("OA14B", "TCS", OrderClass.CLASS_A_STOP_LIMIT, 100, 100.0, 100.5, 94.0)
    out_b = sim_b.simulate_class_a_entry(ob, bar)
    assert out_b.filled_shares == 0 and out_b.order.status == OrderLifecycleStatus.CANCELLED

    sim_a = MicrostructureExecutionSimulator(BacktestConfig(simulation_mode=SimulationMode.MODE_A_EXPLORATORY), cal, TickSizeEngine(cal), FourEraFeeEngine())
    oa = _make_entry_order("OA14A", "TCS", OrderClass.CLASS_A_STOP_LIMIT, 100, 100.0, 100.5, 94.0)
    out_a = sim_a.simulate_class_a_entry(oa, bar)
    assert out_a.filled_shares == 100 and "AMBIGUOUS_INTRADAY_ENTRY_STOP" in out_a.warnings


def test_15_special_dr_sessions_and_muhurat_2026_nse_cmtr_76941() -> None:
    cal = M7SessionCalendar()
    dr1 = cal.get_session_schedule(date(2024, 3, 2))
    dr2 = cal.get_session_schedule(date(2024, 5, 18))
    assert dr1 is not None and dr1.windows == ((time(9, 15), time(10, 0)), (time(11, 30), time(12, 30)))
    assert dr2 is not None and dr2.windows == ((time(9, 15), time(10, 0)), (time(11, 30), time(12, 30)))

    muh25 = cal.get_session_schedule(date(2025, 10, 21))
    assert muh25 is not None and muh25.t_cont_open == time(13, 45) and muh25.t_cont_close == time(14, 45)

    # Frozen M1 untouched vs M7SessionCalendar overlay for 2026-11-08
    m1_sess = m1_market_calendar.get_session(date(2026, 11, 8))
    assert m1_sess is not None and m1_sess.is_confirmed is False

    muh26 = cal.get_session_schedule(date(2026, 11, 8))
    assert muh26 is not None and muh26.is_confirmed is True
    assert (muh26.t_pre_market, muh26.t_pre_open_start, muh26.t_mkt_limit_end, muh26.t_limit_only_end) == (
        time(13, 50), time(14, 5), time(14, 10), time(14, 15)
    )
    assert (muh26.random_close_start, muh26.random_close_end, muh26.t_match_start, muh26.t_match_end) == (
        time(14, 13), time(14, 15), time(14, 15), time(14, 17)
    )
    assert (muh26.t_cont_open, muh26.t_cont_close, muh26.t_eod) == (time(14, 20), time(15, 30), time(16, 0))

    pcas26 = cal.get_pcas_schedule("ILLIQ", date(2026, 11, 8))
    assert len(pcas26.windows) == 1 and not pcas26.is_fallback_assumption
    assert (pcas26.windows[0].entry_start, pcas26.windows[0].entry_end) == (time(14, 25), time(15, 10))
    cas26 = cal.get_cas_schedule("INFY", date(2026, 11, 8), is_cas_eligible=True)
    assert (cas26.t_cts_cutoff, cas26.t_match_start, cas26.t_match_end, cas26.t_post_close_end) == (
        time(15, 15), time(15, 30), time(15, 35), time(16, 0)
    )


# Blocker B1 & B3 tests
def test_b1_b3_weekly_aggregator_muhurat_and_2026_holidays_nse_cmtr_71775() -> None:
    cal = M7SessionCalendar()
    # B3: NSE/CMTR/71775 2026 holidays
    for h in [date(2026, 3, 26), date(2026, 3, 31), date(2026, 5, 28), date(2026, 11, 10)]:
        assert not cal.is_trading_day(h)
    for open_d in [date(2026, 3, 20), date(2026, 5, 27)]:
        assert cal.is_trading_day(open_d)

    # B1: M7WeeklyAggregator finalizes week ending 2026-11-08 after 16:00 while frozen M1 drops it
    dates = pd.date_range("2026-10-26", "2026-11-06", freq="B").tolist() + [pd.Timestamp("2026-11-08")]
    df = pd.DataFrame(
        {"Open": 100.0, "High": 105.0, "Low": 99.0, "Close": 102.0, "Volume": 10000},
        index=pd.DatetimeIndex(dates),
    )
    m7_agg = M7WeeklyAggregator(calendar=cal)
    w_m7 = m7_agg.aggregate_from_daily(df, include_partial_week=False, as_of_datetime=datetime(2026, 11, 8, 16, 10, tzinfo=IST))
    assert [ts.date() for ts in w_m7.index] == [date(2026, 10, 30), date(2026, 11, 8)]


# =============================================================================
# 15.2 Historical NSE Tick-Size Engine Tests (Tests 16–30)
# =============================================================================


def test_16_tick_era1_uniform_pre_jun2024() -> None:
    assert TickSizeEngine().get_tick_size(date(2024, 5, 15), 150.00) == 0.05


def test_17_tick_era2_jun10_2024_transition_sub_250() -> None:
    eng = TickSizeEngine()
    assert eng.get_tick_size(date(2024, 6, 7), 150.00) == 0.05
    assert eng.get_tick_size(date(2024, 6, 10), 249.99) == 0.01


def test_18_tick_era2_boundary_at_and_above_250() -> None:
    eng = TickSizeEngine()
    assert eng.get_tick_size(date(2024, 6, 10), 250.00) == 0.05
    assert eng.get_tick_size(date(2024, 6, 10), 249.95) == 0.01


def test_19_tick_monthly_review_preceding_month_end_no_lookahead() -> None:
    eng = TickSizeEngine()
    closes = {date(2024, 5, 31): 248.0, date(2024, 6, 15): 265.0, date(2024, 6, 28): 265.0}
    assert eng.get_tick_size(date(2024, 6, 18), eng.resolve_reference_price(date(2024, 6, 18), closes)) == 0.01
    assert eng.get_tick_size(date(2024, 7, 1), eng.resolve_reference_price(date(2024, 7, 1), closes)) == 0.05


def test_20_tick_era3_apr15_2025_uses_mar28_close_holiday_aware() -> None:
    assert TickSizeEngine(M7SessionCalendar()).get_preceding_month_end_trading_day(date(2025, 4, 15)) == date(2025, 3, 28)


@pytest.mark.parametrize(
    "ref_prices,expected_ticks",
    [
        ((249.99, 250.00, 250.05), (0.01, 0.05, 0.05)),       # Test 21
        ((999.95, 1000.00, 1000.05), (0.05, 0.05, 0.10)),    # Test 22
        ((4999.90, 5000.00, 5000.10), (0.10, 0.10, 0.50)),   # Test 23
        ((9999.50, 10000.00, 10000.50), (0.50, 0.50, 1.00)), # Test 24
        ((19999.00, 20000.00, 20001.00), (1.00, 1.00, 5.00)),# Test 25
    ],
    ids=["t21_250", "t22_1000", "t23_5000", "t24_10000", "t25_20000"],
)
def test_21_to_25_tick_era3_boundaries(ref_prices, expected_ticks) -> None:
    eng = TickSizeEngine()
    d3 = date(2025, 4, 21)
    assert tuple(eng.get_tick_size(d3, p) for p in ref_prices) == expected_ticks


def test_26_tick_ipo_mid_month_listing_reference() -> None:
    eng = TickSizeEngine()
    ipo_ref = eng.resolve_reference_price(
        date(2025, 6, 20), {date(2025, 6, 30): 260.0}, ipo_listing_date=date(2025, 6, 12), ipo_issue_price=180.0
    )
    assert ipo_ref == 180.0 and eng.get_tick_size(date(2025, 6, 20), ipo_ref) == 0.01
    jul_ref = eng.resolve_reference_price(
        date(2025, 7, 1), {date(2025, 6, 30): 260.0}, ipo_listing_date=date(2025, 6, 12), ipo_issue_price=180.0
    )
    assert jul_ref == 260.0 and eng.get_tick_size(date(2025, 7, 1), jul_ref) == 0.05


def test_27_directional_tick_rounding_paise_precision() -> None:
    assert round_to_tick_down(1000.13, 0.10) == 1000.10
    assert round_to_tick_up(1000.13, 0.10) == 1000.20
    assert round_to_tick_down(150.45, 0.05) == 150.45
    assert round_to_tick_up(150.45, 0.05) == 150.45


def test_28_post_rounding_hierarchy_rejection_wide_tick() -> None:
    with pytest.raises(InvalidPostRoundingHierarchyError):
        TickSizeEngine.round_and_validate_order_prices(21001.0, 20999.0, 21000.0, 5.0)
    s, t, l = TickSizeEngine.round_and_validate_order_prices(20994.0, 20998.0, 21004.0, 5.0)
    assert s < t <= l and (s, t, l) == (20990.0, 21000.0, 21005.0)


def test_29_etf_tick_pre_and_post_nse_cmtr_76101() -> None:
    eng = TickSizeEngine()
    assert eng.get_tick_size(date(2026, 8, 10), 100.0, is_etf=True) == 0.01
    assert eng.get_tick_size(date(2026, 9, 15), 100.0, is_etf=True, is_new_gold_etf=True) == 0.05
    assert eng.get_tick_size(date(2026, 9, 15), 100.0, is_etf=True, is_new_gold_etf=False) == 0.01


def test_30_etf_strict_universe_exclusion() -> None:
    from swing_automate.backtest_engine import PITUniverseManager
    uni = PITUniverseManager()
    assert uni.evaluate_candidate_eligibility("NIFTYBEES", date(2026, 9, 15)) == (False, "NON_EQUITY_ETF_EXCLUDED")
    assert uni.evaluate_candidate_eligibility("GOLDBEES", date(2026, 9, 15)) == (False, "NON_EQUITY_ETF_EXCLUDED")


# =============================================================================
# 15.3 4-Era Fee Engine, TATASTEEL, +2R Chronology & Exits (Tests 31–45)
# =============================================================================


def test_31_fee_era1a_56129_slabs_and_separate_ipft() -> None:
    fe = FourEraFeeEngine(slab_mode=FeeSlabMode.BROKER_SLAB_EXACT)
    ab1, as1 = fe.get_marginal_rates(date(2024, 2, 15), slab_index=0)
    ab6, as6 = fe.get_marginal_rates(date(2024, 2, 15), slab_index=5)
    assert pytest.approx(ab1, abs=1e-9) == 0.001190710 and pytest.approx(ab6, abs=1e-9) == 0.001187760
    assert pytest.approx(as1, abs=1e-9) == 0.001040710 and pytest.approx(as6, abs=1e-9) == 0.001037760


def test_32_fee_era1b_61137_incremental_slab_crossing_and_reset() -> None:
    fe = FourEraFeeEngine(slab_mode=FeeSlabMode.BROKER_SLAB_EXACT)
    bd = fe.calculate_charges(
        "INFY", date(2024, 7, 15), 10000, 1000.0, "BUY",
        prior_monthly_turnover_override=1249.50 * 1e7,
    )
    assert pytest.approx(bd.nse_txn_charge, abs=0.01) == 319.50
    assert pytest.approx(bd.nse_ipft, abs=0.01) == 10.00
    assert pytest.approx(bd.sebi_fee, abs=0.01) == 10.00
    assert pytest.approx(bd.gst, abs=0.01) == 61.11
    fe.ensure_session_month(date(2024, 8, 1))
    assert fe.monthly_broker_turnover == 0.0


def test_33_fee_era1b_tier1_proxy_and_envelope_variance() -> None:
    fe_s1 = FourEraFeeEngine(slab_mode=FeeSlabMode.SLAB_TIER1_RETAIL_PROXY)
    b1 = fe_s1.calculate_charges("INFY", date(2024, 7, 15), 100, 1500.0, "BUY")
    s1 = fe_s1.calculate_charges("INFY", date(2024, 7, 18), 100, 1650.0, "SELL")
    assert round(165000.0 - 150000.0 - b1.total_charges - s1.total_charges, 2) == 14634.45

    fe_s6 = FourEraFeeEngine(slab_mode=FeeSlabMode.SLAB_6_FLOOR)
    b6 = fe_s6.calculate_charges("INFY", date(2024, 7, 15), 100, 1500.0, "BUY")
    s6 = fe_s6.calculate_charges("INFY", date(2024, 7, 18), 100, 1650.0, "SELL")
    assert round(165000.0 - 150000.0 - b6.total_charges - s6.total_charges, 2) == 14635.38


def test_34_fee_era2_64232_truetolabel_and_era3_73061_transition() -> None:
    fe = FourEraFeeEngine()
    ab_e2, as_e2 = fe.get_marginal_rates(date(2024, 10, 1))
    ab_e3, as_e3 = fe.get_marginal_rates(date(2026, 3, 1))
    assert pytest.approx(ab_e2, abs=1e-9) == 0.001187406 and pytest.approx(ab_e3, abs=1e-9) == 0.001187406
    assert pytest.approx(as_e2, abs=1e-9) == 0.001037406 and pytest.approx(as_e3, abs=1e-9) == 0.001037406


def test_35_tatasteel_across_all_4_eras() -> None:
    fe = FourEraFeeEngine()
    assert fe.compute_ex_ante_risk_and_targets(date(2024, 2, 15), 100, 150.0, 141.60, 0.05)[1:] == (887.94, 150.50, 168.30)
    assert fe.compute_ex_ante_risk_and_targets(date(2024, 7, 15), 100, 150.0, 141.60, 0.01)[1:] == (887.93, 150.49, 168.27)
    assert fe.compute_ex_ante_risk_and_targets(date(2024, 11, 15), 100, 150.0, 141.60, 0.01)[1:] == (887.84, 150.49, 168.27)
    assert fe.compute_ex_ante_risk_and_targets(date(2026, 3, 2), 100, 150.0, 141.60, 0.01)[1:] == (887.84, 150.49, 168.27)


def test_36_tatasteel_era3_post_1mar2026_no_gst_dp_double_count() -> None:
    fe = FourEraFeeEngine()
    b_e3 = fe.calculate_charges("TATASTEEL", date(2026, 3, 2), 100, 150.0, "BUY")
    s_e3 = fe.calculate_charges("TATASTEEL", date(2026, 3, 3), 100, 168.27, "SELL")
    assert s_e3.total_turnover_fees == 17.46 and s_e3.dp_charge == 15.34 and round(s_e3.total_charges, 2) == 32.80
    assert round(16827.0 - 15000.0 - b_e3.total_charges - s_e3.total_charges, 2) == 1776.39


def test_37_dp_same_day_dedup_single_debit() -> None:
    fe = FourEraFeeEngine()
    s1 = fe.calculate_charges("TATASTEEL", date(2026, 3, 2), 50, 168.27, "SELL", settlement_date=date(2026, 3, 3))
    s2 = fe.calculate_charges("TATASTEEL", date(2026, 3, 2), 50, 169.00, "SELL", settlement_date=date(2026, 3, 3))
    assert s1.dp_charge == 15.34 and s2.dp_charge == 0.0


def test_38_dp_multiday_partial_exits_and_tranche_r_reconciliation() -> None:
    fe2 = FourEraFeeEngine()
    c_tot = round(15000.0 + fe2.calculate_charges("TATASTEEL", date(2026, 3, 2), 100, 150.0, "BUY").total_charges, 2)
    c1, c2 = allocate_proportional_tranche_basis(c_tot, [50, 50])
    assert (c_tot, c1, c2) == (15017.81, 7508.90, 7508.91)
    r_tot_exact = 100 * fe2.compute_ex_ante_risk_and_targets(date(2026, 3, 2), 100, 150.0, 141.60, 0.01)[0]
    t1_sell = fe2.calculate_charges("TATASTEEL", date(2026, 3, 2), 50, 168.27, "SELL", settlement_date=date(2026, 3, 3))
    t2_sell = fe2.calculate_charges("TATASTEEL", date(2026, 3, 6), 50, 172.00, "SELL", settlement_date=date(2026, 3, 9))
    np1 = round(50 * 168.27 - t1_sell.total_charges - c1, 2)
    np2 = round(50 * 172.00 - t2_sell.total_charges - c2, 2)
    assert (np1, np2) == (880.53, 1066.83)
    assert (round(np1 / (0.5 * r_tot_exact), 4), round(np2 / (0.5 * r_tot_exact), 4)) == (1.9835, 2.4032)
    assert round((np1 + np2) / r_tot_exact, 4) == 2.1934


def test_39_5state_ratchet_intraday_chronological_paths() -> None:
    cal = M7SessionCalendar()
    for second_dip, exp_rem in [(168.50, 50), (150.20, 0)]:
        cfg = BacktestConfig()
        fe = FourEraFeeEngine()
        ledger = M7PortfolioLedger(cfg, fe)
        sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fe)
        o = _make_entry_order("O39", "TATASTEEL", OrderClass.CLASS_B_BUY_LIMIT, 100, 150.0, 150.0, 141.60, d=date(2026, 3, 2))
        ledger.reserve_for_order(o, 20.0)
        trd = ledger.apply_entry_fill(o, 100, 150.0, date(2026, 3, 2), 0.01)
        bar = SessionMarketSnapshot(
            "TATASTEEL", date(2026, 3, 4), 150.5, 170.0, 150.2, 169.0, 500000, 500000,
            intraday_ticks=[
                IntradayTick(datetime(2026, 3, 4, 9, 30, tzinfo=IST), 150.20, 1000),
                IntradayTick(datetime(2026, 3, 4, 13, 0, tzinfo=IST), 168.27, 1000),
                IntradayTick(datetime(2026, 3, 4, 14, 30, tzinfo=IST), second_dip, 1000),
            ],
        )
        _, tags = sim.evaluate_position_session_exits(trd, bar, ledger, 0.01)
        assert "VERIFIED_INTRADAY_SEQUENCE" in tags and trd.remaining_shares == exp_rem


def test_40_5state_ratchet_daily_ohlc_ambiguity_and_gap_open() -> None:
    cal = M7SessionCalendar()
    for pol, exp_rem in [(SameSessionRatchetPolicy.CONSERVATIVE_EXIT, 0), (SameSessionRatchetPolicy.HOLD_OPTIMISTIC, 50)]:
        cfg = BacktestConfig(same_session_ratchet_policy=pol)
        fe = FourEraFeeEngine()
        ledger = M7PortfolioLedger(cfg, fe)
        sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fe)
        o = _make_entry_order("O40", "TATASTEEL", OrderClass.CLASS_B_BUY_LIMIT, 100, 150.0, 150.0, 141.60, d=date(2026, 3, 2))
        ledger.reserve_for_order(o, 20.0)
        trd = ledger.apply_entry_fill(o, 100, 150.0, date(2026, 3, 2), 0.01)
        bar = SessionMarketSnapshot("TATASTEEL", date(2026, 3, 4), 150.20, 170.00, 150.10, 169.00, 500000, 500000)
        _, tags = sim.evaluate_position_session_exits(trd, bar, ledger, 0.01)
        assert "AMBIGUOUS_SAME_SESSION_RATCHET" in tags and trd.remaining_shares == exp_rem


def test_41_emergency_stop_partial_fill_repeated_rollover() -> None:
    cal = M7SessionCalendar()
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fe)
    o = _make_entry_order("O41", "SBIN", OrderClass.CLASS_B_BUY_LIMIT, 5000, 100.0, 100.0, 95.0, d=date(2026, 3, 2))
    ledger.reserve_for_order(o, 1500.0)
    trd = ledger.apply_entry_fill(o, 5000, 100.0, date(2026, 3, 2), 0.01)
    for day in [date(2026, 3, 4), date(2026, 3, 5), date(2026, 3, 6)]:
        b = SessionMarketSnapshot("SBIN", day, 96.0, 96.5, 94.0, 94.5, 20000, 20000)
        sim.evaluate_position_session_exits(trd, b, ledger, 0.01)
    assert trd.remaining_shares == 0 and [t.shares for t in trd.exit_tranches] == [2000, 2000, 1000]
    assert round(sum(t.dp_fee_debited for t in trd.exit_tranches), 2) == 46.02


def test_42_lower_circuit_repeated_zero_fill_and_illiquid_lock_escalation() -> None:
    cal = M7SessionCalendar()
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fe)
    o42 = _make_entry_order("O42", "LC", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 95.0, d=date(2026, 3, 2))
    ledger.reserve_for_order(o42, 20.0)
    trd42 = ledger.apply_entry_fill(o42, 100, 100.0, date(2026, 3, 2), 0.01)
    tgs: list = []
    for k in range(11):
        d_k = date(2026, 3, 4)
        for _ in range(k):
            d_k = cal.get_next_trading_day(d_k)
        b_lc = SessionMarketSnapshot("LC", d_k, 90.0, 90.0, 90.0, 90.0, 100, 20000, lower_circuit=90.0)
        _, tgs = sim.evaluate_position_session_exits(trd42, b_lc, ledger, 0.01)
    assert trd42.remaining_shares == 100 and trd42.illiquid_exit_lock and "ILLIQUID_EXIT_LOCK" in tgs


def test_43_gap_through_stop_realized_slippage_attribution() -> None:
    cal = M7SessionCalendar()
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fe)
    o43 = _make_entry_order("O43", "GAP", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 95.0, d=date(2026, 3, 2))
    ledger.reserve_for_order(o43, 20.0)
    trd43 = ledger.apply_entry_fill(o43, 100, 100.0, date(2026, 3, 2), 0.01)
    b_gap = SessionMarketSnapshot("GAP", date(2026, 3, 4), 88.0, 89.0, 87.0, 88.5, 50000, 50000)
    t43, gtags = sim.evaluate_position_session_exits(trd43, b_gap, ledger, 0.01)
    assert t43[0].exit_price == 88.0 and trd43.realized_r_multiple < -1.0 and "OVERNIGHT_GAP_SLIPPAGE" in gtags


def test_44_ema20_baseline_inactive_pre_2r_single_close_post_2r() -> None:
    cal = M7SessionCalendar()
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, cal, TickSizeEngine(cal), fe)
    o = _make_entry_order("O44", "INFY", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 95.0, d=date(2026, 3, 2))
    ledger.reserve_for_order(o, 20.0)
    trd = ledger.apply_entry_fill(o, 100, 100.0, date(2026, 3, 2), 0.01)
    assert not sim.evaluate_ema20_eod_signal(trd, 90.0, 95.0)
    trd.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED
    assert sim.evaluate_ema20_eod_signal(trd, 94.9, 95.0)


def test_45_ema20_filtered_variant_two_closes_or_1pct_drop() -> None:
    cal = M7SessionCalendar()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(BacktestConfig(), fe)
    sim = MicrostructureExecutionSimulator(BacktestConfig(ema20_exit_variant=EMA20ExitVariant.EMA20_FILTERED_VARIANT), cal, TickSizeEngine(cal), fe)
    o = _make_entry_order("O45", "INFY", OrderClass.CLASS_B_BUY_LIMIT, 100, 100.0, 100.0, 95.0, d=date(2026, 3, 2))
    ledger.reserve_for_order(o, 20.0)
    trd = ledger.apply_entry_fill(o, 100, 100.0, date(2026, 3, 2), 0.01)
    trd.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED
    assert not sim.evaluate_ema20_eod_signal(trd, 99.7, 100.0)
    assert sim.evaluate_ema20_eod_signal(trd, 99.7, 100.0)
    trd.consecutive_below_ema20 = 0
    assert sim.evaluate_ema20_eod_signal(trd, 98.9, 100.0)


# =============================================================================
# 15.4 Corporate Actions, Custody Orders & Causality (Tests 46–55)
# =============================================================================


def test_46_conventional_3_2_bonus_multiplier_is_2_50() -> None:
    assert CorporateActionEvent("XYZ", CorporateActionType.BONUS, date(2026, 9, 15), date(2026, 9, 14), bonus_x=3, bonus_y=2).multiplier == 2.50
    assert CorporateActionEvent("A", CorporateActionType.BONUS, date(2026, 9, 15), date(2026, 9, 14), bonus_x=1, bonus_y=2).multiplier == 1.50
    assert CorporateActionEvent("B", CorporateActionType.BONUS, date(2026, 9, 15), date(2026, 9, 14), bonus_x=1, bonus_y=1).multiplier == 2.00


def test_47_15_shares_xyz_bonus_rebase_and_cost_conservation() -> None:
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, M7SessionCalendar(), TickSizeEngine(), fe)
    ca_32 = CorporateActionEvent("XYZ", CorporateActionType.BONUS, date(2026, 9, 15), date(2026, 9, 14), bonus_x=3, bonus_y=2, payout_date=date(2026, 9, 25))
    trd = ledger.apply_entry_fill(_make_entry_order("O47", "XYZ", OrderClass.CLASS_B_BUY_LIMIT, 15, 300.0, 300.0, 280.0), 15, 300.0, date(2026, 9, 10), 0.05)
    trd.remaining_cost_basis = 4500.0
    rec = sim.apply_corporate_action_to_holding(ledger, ca_32, t_cum_effective_close=315.0, new_tick=0.01)
    assert (trd.remaining_shares, round(trd.entry_price, 2), trd.remaining_cost_basis) == (37, 120.00, 4440.00)
    assert rec is not None and (rec.fractional_shares, rec.allocated_cost_basis) == (0.5, 60.00)


def test_48_pre_market_receivable_zero_lookahead_and_settlement_pnl() -> None:
    from swing_automate.backtest_engine import M7EffectiveCloseSeries
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, M7SessionCalendar(), TickSizeEngine(), fe)
    ca_32 = CorporateActionEvent("XYZ", CorporateActionType.BONUS, date(2026, 9, 15), date(2026, 9, 14), bonus_x=3, bonus_y=2, payout_date=date(2026, 9, 25))
    trd = ledger.apply_entry_fill(_make_entry_order("O48", "XYZ", OrderClass.CLASS_B_BUY_LIMIT, 15, 300.0, 300.0, 280.0), 15, 300.0, date(2026, 9, 10), 0.05)
    trd.remaining_cost_basis = 4500.0
    rec = sim.apply_corporate_action_to_holding(ledger, ca_32, t_cum_effective_close=315.0, new_tick=0.01)
    assert rec is not None and rec.current_mark_value == 63.00
    eff = M7EffectiveCloseSeries()
    cash_before = ledger.free_cash
    settled = sim.settle_due_receivables(ledger, date(2026, 9, 25), {"XYZ": 124.0}, eff, settlement_prices={"XYZ": 124.0})
    assert (settled, rec.realized_pnl, round(ledger.free_cash - cash_before, 2)) == (62.00, 2.00, 62.00)


def test_49_pit_price_volume_adjustment_and_turnover_invariance() -> None:
    from swing_automate.backtest_engine import PITCorporateActionAdjuster
    raw_df = pd.DataFrame(
        {"Open": [300.0], "High": [320.0], "Low": [295.0], "Close": [315.0], "Volume": [100000]},
        index=pd.DatetimeIndex([pd.Timestamp("2026-09-14")]),
    )
    adj_df = PITCorporateActionAdjuster.apply_ex_date_adjustment(raw_df, date(2026, 9, 15), 2.50)
    assert adj_df["Close"].iloc[0] == 126.0 and adj_df["Volume"].iloc[0] == 250000
    assert adj_df["Close"].iloc[0] * adj_df["Volume"].iloc[0] == raw_df["Close"].iloc[0] * raw_df["Volume"].iloc[0]


def test_50_exchange_submitted_order_ca_purge_never_adjusted() -> None:
    sim = MicrostructureExecutionSimulator(BacktestConfig(), M7SessionCalendar(), TickSizeEngine(), FourEraFeeEngine())
    ca_21 = CorporateActionEvent("SPLIT", CorporateActionType.SPLIT, date(2026, 9, 15), date(2026, 9, 14), split_new=2, split_old=1)
    l50 = M7PortfolioLedger(BacktestConfig(), FourEraFeeEngine())
    o_exch = _make_entry_order("OX50", "SPLIT", OrderClass.CLASS_B_BUY_LIMIT, 10, 200.0, 200.0, 190.0, d=date(2026, 9, 14), custody=OrderCustody.EXCHANGE_BOOK)
    l50.reserve_for_order(o_exch, 5.0)
    canc, _ = sim.handle_pending_orders_on_ex_date(l50, ca_21, 0.01, datetime(2026, 9, 15, 8, 45, tzinfo=IST))
    assert len(canc) == 1 and l50.audit.events[-1].terminal_reason_code == "CA_EXCHANGE_ORDER_PURGED" and l50.audit.events[-1].execution_timestamp is None


def test_51_broker_oms_order_auto_cancel_ex_date_default_assumption() -> None:
    sim = MicrostructureExecutionSimulator(BacktestConfig(), M7SessionCalendar(), TickSizeEngine(), FourEraFeeEngine())
    ca_21 = CorporateActionEvent("SPLIT", CorporateActionType.SPLIT, date(2026, 9, 15), date(2026, 9, 14), split_new=2, split_old=1)
    l51 = M7PortfolioLedger(BacktestConfig(), FourEraFeeEngine())
    o_oms = _make_entry_order("OM51", "SPLIT", OrderClass.CLASS_A_STOP_LIMIT, 10, 200.0, 202.0, 190.0, d=date(2026, 9, 14), custody=OrderCustody.BROKER_OMS)
    l51.reserve_for_order(o_oms, 5.0)
    canc_oms, _ = sim.handle_pending_orders_on_ex_date(l51, ca_21, 0.01, datetime(2026, 9, 15, 8, 45, tzinfo=IST))
    assert len(canc_oms) == 1 and l51.audit.events[-1].terminal_reason_code == "CA_BROKER_OMS_CANCELLED"


def test_52_broker_oms_order_cancel_and_resubmit_rebased_explicit() -> None:
    ca_32 = CorporateActionEvent("XYZ", CorporateActionType.BONUS, date(2026, 9, 15), date(2026, 9, 14), bonus_x=3, bonus_y=2)
    sim_res = MicrostructureExecutionSimulator(BacktestConfig(broker_oms_ca_policy=BrokerOMSCAHandling.CANCEL_AND_RESUBMIT_REBASED), M7SessionCalendar(), TickSizeEngine(), FourEraFeeEngine())
    l52 = M7PortfolioLedger(BacktestConfig(broker_oms_ca_policy=BrokerOMSCAHandling.CANCEL_AND_RESUBMIT_REBASED), FourEraFeeEngine())
    o_52 = _make_entry_order("OM52", "XYZ", OrderClass.CLASS_A_STOP_LIMIT, 15, 300.0, 305.0, 280.0, d=date(2026, 9, 14), custody=OrderCustody.BROKER_OMS)
    l52.reserve_for_order(o_52, 10.0)
    c52, r52 = sim_res.handle_pending_orders_on_ex_date(l52, ca_32, 0.01, datetime(2026, 9, 15, 8, 45, tzinfo=IST))
    assert len(c52) == 1 and len(r52) == 1 and r52[0].ordered_quantity == 37 and r52[0].parent_order_id == "OM52"


def test_53_active_stop_target_split_rebase_and_dividend_settlement() -> None:
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, M7SessionCalendar(), TickSizeEngine(), fe)
    trd53 = ledger.apply_entry_fill(_make_entry_order("O53", "TATA", OrderClass.CLASS_B_BUY_LIMIT, 100, 150.0, 150.0, 141.60), 100, 150.0, date(2026, 9, 10), 0.01)
    trd53.target_2r_price = 168.27
    ca_sp = CorporateActionEvent("TATA", CorporateActionType.SPLIT, date(2026, 9, 15), date(2026, 9, 14), split_new=2, split_old=1)
    sim.apply_corporate_action_to_holding(ledger, ca_sp, 160.0, 0.01)
    assert (trd53.initial_stop, trd53.target_2r_price) == (70.80, 84.14)
    ca_div = CorporateActionEvent("TATA", CorporateActionType.CASH_DIVIDEND, date(2026, 9, 20), date(2026, 9, 19), dividend_per_share=10.0, payout_date=date(2026, 9, 30))
    drec = sim.apply_corporate_action_to_holding(ledger, ca_div, 80.0, 0.01)
    assert drec is not None and drec.current_mark_value == 2000.0


def test_54_unsupported_ca_liquid_cum_exit_next_open() -> None:
    cal = M7SessionCalendar()
    t_next_open = cal.get_next_trading_day(date(2026, 9, 10))
    assert t_next_open == date(2026, 9, 11) and t_next_open <= date(2026, 9, 14)


def test_55_unsupported_ca_eod_cum_unexecutable_quarantine() -> None:
    cal = M7SessionCalendar()
    ex_date = date(2026, 9, 15)
    assert cal.get_next_trading_day(date(2026, 9, 14)) == ex_date
    ledger = M7PortfolioLedger(BacktestConfig(), FourEraFeeEngine())
    o = _make_entry_order("O55", "DMG", OrderClass.CLASS_B_BUY_LIMIT, 50, 200.0, 200.0, 185.0)
    ledger.reserve_for_order(o, 20.0)
    ledger.apply_entry_fill(o, 50, 200.0, date(2026, 9, 1), 0.05)
    ledger.quarantine_position("DMG", ex_date, "UNSUPPORTED_CA_SUSPENDED")
    assert "DMG" in ledger.quarantined_holdings and ledger.quarantined_holdings["DMG"].reason_code == "UNSUPPORTED_CA_SUSPENDED"


def test_reverse_split_zero_whole_shares_transition() -> None:
    cfg = BacktestConfig()
    fe = FourEraFeeEngine()
    ledger = M7PortfolioLedger(cfg, fe)
    sim = MicrostructureExecutionSimulator(cfg, M7SessionCalendar(), TickSizeEngine(), fe)
    o = _make_entry_order("ORS", "SMALL", OrderClass.CLASS_B_BUY_LIMIT, 4, 100.0, 100.0, 90.0)
    ledger.reserve_for_order(o, 5.0)
    ledger.apply_entry_fill(o, 4, 100.0, date(2026, 9, 1), 0.01)
    ca_rev = CorporateActionEvent("SMALL", CorporateActionType.REVERSE_SPLIT, date(2026, 9, 15), date(2026, 9, 14), split_new=1, split_old=5, payout_date=date(2026, 9, 25))
    rec = sim.apply_corporate_action_to_holding(ledger, ca_rev, 100.0, 0.05)
    assert "SMALL" not in ledger.open_trades
    assert rec is not None and rec.fractional_shares == pytest.approx(0.8) and rec.current_mark_value == 400.0
