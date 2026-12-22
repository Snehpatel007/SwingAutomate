"""Unit tests for Flat Base / Tight Shelf, Breakout Detector, and Intraday Monitor.

Verifies:
1. ShelfDetector: prior runup >= 20%, duration >= 15d, depth 3-15%, ultra-tight <= 8%, coiling floor held.
2. BreakoutDetector: look-ahead free EOD confirmation gated by MarketCalendar.is_eod_ready().
3. BreakoutDetector failure modes: pre-breakout support breakdown and rapid post-breakout collapse.
4. IntradayMonitor: live quote ingestion, dynamic tradable minutes, volume projection, stale tick rejection.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import zoneinfo
import numpy as np
import pandas as pd
import pytest

from swing_automate.data.calendar import MarketCalendar, market_calendar
from swing_automate.setup_engine.breakout_detector import BreakoutDetector
from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.intraday_monitor import IntradayMonitor
from swing_automate.setup_engine.models import (
    BaseGeometry,
    BreakoutEventContract,
    LiveQuoteContract,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)
from swing_automate.setup_engine.shelf_detector import ShelfDetector

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def _generate_synthetic_shelf(
    prior_advance_pct: float = 25.0,
    shelf_bars: int = 18,
    shelf_depth_pct: float = 7.0,
    shelf_high: float = 100.0,
    coiling_breach: bool = False,
    volume_dryup: bool = True,
) -> tuple[pd.DataFrame, date, BaseGeometry]:
    """Helper to generate flat shelf consolidation."""
    total_bars = 40 + shelf_bars
    dates = market_calendar.get_trading_days(date(2024, 1, 1), date(2024, 8, 1))[:total_bars]
    
    # 20 bars base, 20 bars runup
    prices = [75.0] * 20
    step = (shelf_high - 75.0) / 20
    p = 75.0
    for i in range(20):
        p += step
        prices.append(p)

    shelf_start_idx = 40
    shelf_start_date = dates[shelf_start_idx]
    shelf_low = shelf_high * (1.0 - shelf_depth_pct / 100.0)

    # Shelf bars: fluctuate tightly
    for j in range(shelf_bars):
        if coiling_breach and j >= shelf_bars - 4:
            # Undercut 92% coiling floor (e.g. at 90.0 < 92.0)
            bar_price = 90.0
        else:
            bar_price = shelf_high - (j % 3) * 1.5
        prices.append(bar_price)

    highs = [pr + 0.5 for pr in prices]
    lows = [pr - 0.5 for pr in prices]
    highs[shelf_start_idx] = shelf_high
    lows[shelf_start_idx + 4] = shelf_low

    volumes = [50000] * (total_bars - 5)
    terminal_vol = 20000 if volume_dryup else 60000
    volumes.extend([terminal_vol] * 5)

    df = pd.DataFrame(
        {
            "Open": prices,
            "High": highs,
            "Low": lows,
            "Close": prices,
            "Volume": volumes,
        },
        index=pd.to_datetime(dates),
    )

    shelf_df = df.loc[shelf_start_date:]
    actual_high = float(shelf_df["High"].max())
    actual_low = float(shelf_df["Low"].min())
    actual_depth = round(((actual_high - actual_low) / actual_high) * 100.0, 4)

    base_geom = BaseGeometry(
        base_id="BASE_SHELF_TEST",
        symbol="SHELFSTOCK",
        start_date=shelf_start_date,
        original_anchor_high=actual_high,
        base_high=actual_high,
        base_low=actual_low,
        depth_pct=actual_depth,
        length_days=shelf_bars,
        pivot_price=actual_high,
        prior_advance_pct=prior_advance_pct,
    )
    return df, dates[-1], base_geom


# -------------------------------------------------------------
# 1. ShelfDetector Tests
# -------------------------------------------------------------

def test_flat_base_shelf_ultra_tight_exemplary():
    """Verify ultra-tight shelf (depth <= 8%, duration >= 15d, dryup) achieves EXEMPLARY tier."""
    detector = ShelfDetector()
    df, end_date, base_geom = _generate_synthetic_shelf(
        prior_advance_pct=35.0,
        shelf_bars=20,
        shelf_depth_pct=6.5,
        volume_dryup=True,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_shelf(
        symbol="SHELFSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
        rs_slope_norm=0.30,
    )

    assert result is not None
    assert result.is_valid is True
    assert result.quality_tier == SetupQualityTier.EXEMPLARY
    assert result.pivot_price == base_geom.pivot_price
    assert any("ULTRA_TIGHT_SHELF" in s for s in result.supporting_factors)


def test_shelf_disqualified_by_coiling_floor_breach():
    """Verify shelf that breaches 92% coiling floor in recent window is DISQUALIFIED."""
    detector = ShelfDetector()
    df, end_date, base_geom = _generate_synthetic_shelf(
        shelf_bars=20,
        shelf_depth_pct=7.0,
        coiling_breach=True,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_shelf(
        symbol="SHELFSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("COILING_FLOOR_BREACH" in d for d in result.disqualifying_factors)


def test_shelf_disqualified_by_insufficient_prior_advance():
    """Verify shelf with prior advance < 20% is DISQUALIFIED."""
    detector = ShelfDetector()
    df, end_date, base_geom = _generate_synthetic_shelf(
        prior_advance_pct=12.0,  # Below 20%
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_shelf(
        symbol="SHELFSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("INSUFFICIENT_PRIOR_ADVANCE" in d for d in result.disqualifying_factors)


def test_shelf_mandatory_volume_disqualifications():
    """Verify missing or invalid volume data strictly produces DISQUALIFIED in ShelfDetector."""
    detector = ShelfDetector()
    df_valid, end_date, base_geom = _generate_synthetic_shelf(shelf_bars=18)
    eval_dt = datetime.combine(end_date, datetime.min.time())

    # 1. Missing volume column
    df_no_vol = df_valid.drop(columns=["Volume"])
    res_no_vol = detector.detect_shelf(
        symbol="SHELFSTOCK", df=df_no_vol, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_no_vol is not None
    assert res_no_vol.is_valid is False
    assert res_no_vol.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("MISSING_VOLUME_DATA" in d for d in res_no_vol.disqualifying_factors)

    # 2. NaN volume values
    df_nan_vol = df_valid.copy()
    df_nan_vol.iloc[-5, df_nan_vol.columns.get_loc("Volume")] = np.nan
    res_nan_vol = detector.detect_shelf(
        symbol="SHELFSTOCK", df=df_nan_vol, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_nan_vol is not None
    assert res_nan_vol.is_valid is False
    assert res_nan_vol.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("MISSING_VOLUME_DATA" in d for d in res_nan_vol.disqualifying_factors)

    # 3. Insufficient volume history (< 20 bars in lookback)
    df_short_vol = df_valid.tail(15)  # only 15 bars
    res_short = detector.detect_shelf(
        symbol="SHELFSTOCK", df=df_short_vol, base_geometry=base_geom, eval_dt=eval_dt
    )
    # df with len < 15 returns None, with len 15-19 fails volume sufficiency
    df_18_bars = df_valid.tail(18)
    res_18 = detector.detect_shelf(
        symbol="SHELFSTOCK", df=df_18_bars, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_18 is not None
    assert res_18.is_valid is False
    assert res_18.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("MISSING_VOLUME_DATA" in d for d in res_18.disqualifying_factors)

    # 4. Zero / non-positive volume baseline
    df_zero_vol = df_valid.copy()
    df_zero_vol.iloc[-20:, df_zero_vol.columns.get_loc("Volume")] = 0
    res_zero = detector.detect_shelf(
        symbol="SHELFSTOCK", df=df_zero_vol, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_zero is not None
    assert res_zero.is_valid is False
    assert res_zero.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("INVALID_VOLUME_BASELINE" in d for d in res_zero.disqualifying_factors)

    # 5. Missing optional RS slope does NOT disqualify
    res_no_rs = detector.detect_shelf(
        symbol="SHELFSTOCK", df=df_valid, base_geometry=base_geom, eval_dt=eval_dt, rs_slope_norm=None
    )
    assert res_no_rs is not None
    assert res_no_rs.is_valid is True
    assert any("MISSING_RS_SLOPE" in w for w in res_no_rs.missing_data_warnings)
    assert not any("MISSING_RS_SLOPE" in d for d in res_no_rs.disqualifying_factors)


def test_shelf_micro_handle_qualification():
    """Verify internal micro-handle qualification (duration >= 5d, depth <= 8%, Low >= 0.85 * High_base)."""
    detector = ShelfDetector()

    # 1. Valid micro-handle: duration 7 bars (>= 5 and < 15), depth 5.0% (<= 8.0%), low holds 95.0 >= 0.85 * 100.0
    total_bars = 47
    dates = market_calendar.get_trading_days(date(2024, 1, 1), date(2024, 8, 1))[:total_bars]
    prices = [100.0] * 40 + [98.0, 97.0, 96.0, 95.5, 96.5, 98.0, 99.0]
    highs = [101.0] * 40 + [99.0, 98.5, 98.0, 97.5, 98.0, 99.0, 100.0]
    lows = [99.0] * 40 + [97.0, 96.0, 95.0, 95.0, 96.0, 97.0, 98.0]
    volumes = [50000] * 42 + [15000] * 5  # volume dryup

    df = pd.DataFrame(
        {"Open": prices, "High": highs, "Low": lows, "Close": prices, "Volume": volumes},
        index=pd.to_datetime(dates),
    )

    base_geom = BaseGeometry(
        base_id="BASE_HANDLE_TEST",
        symbol="HANDLESTOCK",
        start_date=dates[40],
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=95.0,
        depth_pct=5.0,
        length_days=7,
        pivot_price=100.0,
        prior_advance_pct=25.0,
    )

    eval_dt = datetime.combine(dates[-1], datetime.min.time())
    res_valid = detector.detect_shelf(
        symbol="HANDLESTOCK", df=df, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_valid is not None
    assert res_valid.is_valid is True
    assert res_valid.secondary_metrics_json["is_micro_handle"] is True
    assert any("MICRO_HANDLE_QUALIFIED" in s for s in res_valid.supporting_factors)

    # 2. Micro-handle too deep: 9.5% depth exceeds micro_handle_max_depth 8.0%
    lows_deep = list(lows)
    lows_deep[43] = 90.5  # depth (100 - 90.5)/100 = 9.5%
    df_deep = pd.DataFrame(
        {"Open": prices, "High": highs, "Low": lows_deep, "Close": prices, "Volume": volumes},
        index=pd.to_datetime(dates),
    )
    res_deep = detector.detect_shelf(
        symbol="HANDLESTOCK", df=df_deep, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_deep is not None
    assert res_deep.is_valid is False
    assert any("EXCESSIVE_MICRO_HANDLE_DEPTH" in d for d in res_deep.disqualifying_factors)

    # 3. Micro-handle too short: 4 bars < micro_handle_min_bars 5
    geom_short = BaseGeometry(
        base_id="BASE_HANDLE_TEST",
        symbol="HANDLESTOCK",
        start_date=dates[43],
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=95.0,
        depth_pct=5.0,
        length_days=4,
        pivot_price=100.0,
    )
    res_short = detector.detect_shelf(
        symbol="HANDLESTOCK", df=df, base_geometry=geom_short, eval_dt=eval_dt
    )
    assert res_short is None

    # 4. Micro-handle location breach: Low undercuts 85% of base high (82.0 < 85.0)
    lows_floor = list(lows)
    lows_floor[43] = 82.0
    df_floor = pd.DataFrame(
        {"Open": prices, "High": highs, "Low": lows_floor, "Close": prices, "Volume": volumes},
        index=pd.to_datetime(dates),
    )
    res_floor = detector.detect_shelf(
        symbol="HANDLESTOCK", df=df_floor, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_floor is not None
    assert res_floor.is_valid is False
    assert any("MICRO_HANDLE_LOCATION_BREACH" in d for d in res_floor.disqualifying_factors)


# -------------------------------------------------------------
# 2. BreakoutDetector Tests
# -------------------------------------------------------------

def test_breakout_gated_by_eod_finality():
    """Verify breakout cannot be confirmed if MarketCalendar.is_eod_ready() is False."""
    detector = BreakoutDetector()
    df, end_date, base_geom = _generate_synthetic_shelf(shelf_bars=15)
    
    # Simulate a breakout candle at 14:00 IST (market still open, not EOD ready)
    eval_dt = datetime.combine(end_date, time(14, 0), tzinfo=IST)
    
    # Modify last bar to be a breakout bar
    last_idx = df.index[-1]
    df.loc[last_idx, "Close"] = 103.0  # Above 100.0 pivot
    df.loc[last_idx, "High"] = 104.0
    df.loc[last_idx, "Volume"] = 150000  # 3x volume

    setup = SetupPatternResult(
        setup_id="SETUP_TEST",
        symbol="SHELFSTOCK",
        archetype=SetupPatternType.FLAT_BASE_SHELF,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id=base_geom.base_id,
        as_of_date=end_date,
        pivot_price=100.0,
    )

    updated_setup, event = detector.evaluate_eod(setup, df, base_geom, eval_dt)
    
    # Must NOT confirm breakout before EOD readiness
    assert updated_setup.lifecycle_state != SetupLifecycleState.CONFIRMED
    assert event is None


def test_breakout_confirmed_at_eod_with_event_contract():
    """Verify breakout confirmation at completed EOD creates BreakoutEventContract."""
    detector = BreakoutDetector()
    df, end_date, base_geom = _generate_synthetic_shelf(shelf_bars=15)
    
    # 17:00 IST: official EOD settlement complete
    eval_dt = datetime.combine(end_date, time(17, 0), tzinfo=IST)
    
    last_idx = df.index[-1]
    df.loc[last_idx, "Close"] = 103.0
    df.loc[last_idx, "High"] = 104.0
    df.loc[last_idx, "Low"] = 99.5
    df.loc[last_idx, "Volume"] = 150000

    setup = SetupPatternResult(
        setup_id=f"SETUP_SHELFSTOCK_{base_geom.base_id}",
        symbol="SHELFSTOCK",
        archetype=SetupPatternType.FLAT_BASE_SHELF,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id=base_geom.base_id,
        as_of_date=end_date,
        pivot_price=100.0,
    )

    updated_setup, event = detector.evaluate_eod(setup, df, base_geom, eval_dt)

    assert updated_setup.lifecycle_state == SetupLifecycleState.CONFIRMED
    assert updated_setup.breakout_volume_mult is not None and updated_setup.breakout_volume_mult >= 1.50
    assert event is not None
    assert event.event_id == f"BREAKOUT_SHELFSTOCK_{base_geom.base_id}_{end_date.isoformat()}"
    assert event.macro_pivot_price == base_geom.pivot_price
    assert event.eod_finality_verified is True


def test_pre_breakout_support_breakdown_fails_setup():
    """Verify pre-breakout support breakdown (< base_low * 0.98) transitions setup to FAILED."""
    detector = BreakoutDetector()
    df, end_date, base_geom = _generate_synthetic_shelf(shelf_bars=15, shelf_depth_pct=7.0)
    eval_dt = datetime.combine(end_date, time(17, 0), tzinfo=IST)
    
    # Base low is 93.0. 98% floor is 91.14. Close at 89.0 breaks support.
    last_idx = df.index[-1]
    df.loc[last_idx, "Close"] = 89.0

    setup = SetupPatternResult(
        setup_id="SETUP_TEST",
        symbol="SHELFSTOCK",
        archetype=SetupPatternType.FLAT_BASE_SHELF,
        lifecycle_state=SetupLifecycleState.FORMING,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id=base_geom.base_id,
        as_of_date=end_date,
        pivot_price=100.0,
    )

    updated_setup, event = detector.evaluate_eod(setup, df, base_geom, eval_dt)

    assert updated_setup.lifecycle_state == SetupLifecycleState.FAILED
    assert updated_setup.is_valid is False
    assert any("SUPPORT_BREAKDOWN" in d for d in updated_setup.disqualifying_factors)
    assert event is None


def test_post_breakout_window_boundary():
    """Verify rapid post-breakout collapse fails setup within window (<= 10d), but not after window (> 10d)."""
    detector = BreakoutDetector()
    trading_days = market_calendar.get_trading_days(date(2024, 1, 1), date(2024, 6, 1))
    
    breakout_date = trading_days[30]
    session_10 = trading_days[40]  # exactly 10 sessions after breakout_date
    session_11 = trading_days[41]  # 11 sessions after breakout_date

    # Setup with pivot = 100.0, stop = 7% below pivot = 93.0
    setup_confirmed = SetupPatternResult(
        setup_id="SETUP_POST_BO_TEST",
        symbol="POSTBO",
        archetype=SetupPatternType.FLAT_BASE_SHELF,
        lifecycle_state=SetupLifecycleState.CONFIRMED,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_POST_BO",
        as_of_date=breakout_date,
        pivot_price=100.0,
        breakout_date=breakout_date,
    )

    base_geom = BaseGeometry(
        base_id="BASE_POST_BO",
        symbol="POSTBO",
        start_date=trading_days[10],
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=90.0,
        depth_pct=10.0,
        length_days=20,
        pivot_price=100.0,
    )

    # 1. At session 10 (within 10-session collapse window):
    # Close at 91.0 is below 93.0 collapse stop (and above 88.2 support breakdown)
    df_s10 = pd.DataFrame(
        {
            "Open": [100.0] * 41,
            "High": [102.0] * 41,
            "Low": [90.5] * 41,
            "Close": [100.0] * 40 + [91.0],
            "Volume": [50000] * 41,
        },
        index=pd.to_datetime(trading_days[:41]),
    )
    eval_dt10 = datetime.combine(session_10, time(17, 0), tzinfo=IST)
    res_s10, _ = detector.evaluate_eod(setup_confirmed, df_s10, base_geom, eval_dt10)
    assert res_s10.lifecycle_state == SetupLifecycleState.FAILED
    assert res_s10.is_valid is False
    assert any("POST_BREAKOUT_COLLAPSE" in d for d in res_s10.disqualifying_factors)

    # 2. At session 11 (beyond 10-session collapse window):
    setup_confirmed_s11 = SetupPatternResult(
        setup_id="SETUP_POST_BO_TEST",
        symbol="POSTBO",
        archetype=SetupPatternType.FLAT_BASE_SHELF,
        lifecycle_state=SetupLifecycleState.CONFIRMED,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_POST_BO",
        as_of_date=session_11,
        pivot_price=100.0,
        breakout_date=breakout_date,
    )
    df_s11 = pd.DataFrame(
        {
            "Open": [100.0] * 42,
            "High": [102.0] * 42,
            "Low": [90.5] * 42,
            "Close": [100.0] * 41 + [91.0],
            "Volume": [50000] * 42,
        },
        index=pd.to_datetime(trading_days[:42]),
    )
    eval_dt11 = datetime.combine(session_11, time(17, 0), tzinfo=IST)
    res_s11, _ = detector.evaluate_eod(setup_confirmed_s11, df_s11, base_geom, eval_dt11)
    # Beyond collapse window: rapid post-breakout collapse does not fail the setup
    assert res_s11.lifecycle_state == SetupLifecycleState.CONFIRMED
    assert res_s11.is_valid is True
    assert not any("POST_BREAKOUT_COLLAPSE" in d for d in res_s11.disqualifying_factors)


# -------------------------------------------------------------
# 3. IntradayMonitor Tests
# -------------------------------------------------------------

def test_intraday_monitor_stale_quote_rejected():
    """Verify quote older than 300 seconds is rejected by IntradayMonitor."""
    monitor = IntradayMonitor()
    quote_time = datetime(2024, 3, 15, 10, 0, tzinfo=IST)
    current_time = datetime(2024, 3, 15, 10, 10, tzinfo=IST)  # 600s age > 300s

    quote = LiveQuoteContract(
        symbol="TEST",
        timestamp=quote_time,
        ltp=102.0,
        open_price=99.0,
        day_high=102.5,
        day_low=98.5,
        day_volume=50000,
    )
    setup = SetupPatternResult(
        setup_id="SETUP_TEST",
        symbol="TEST",
        archetype=SetupPatternType.VCP,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_1",
        as_of_date=date(2024, 3, 15),
        pivot_price=100.0,
    )

    alert = monitor.process_quote(setup, quote, baseline_volume=50000, now_dt=current_time)
    assert alert is None


def test_intraday_monitor_dynamic_projection_and_alert():
    """Verify dynamic session minutes calculation and ephemeral ProvisionalBreakoutAlert generation."""
    monitor = IntradayMonitor()
    
    # 10:45 IST: 90 elapsed minutes from 09:15 open (total 375 minutes in regular session)
    quote_time = datetime(2024, 3, 15, 10, 45, tzinfo=IST)
    quote = LiveQuoteContract(
        symbol="TEST",
        timestamp=quote_time,
        ltp=102.0,  # Above 100.0 pivot
        open_price=99.5,
        day_high=102.5,
        day_low=99.0,
        day_volume=30000,  # 30k in 90m -> projected 30k * (375/90) = 125k
    )
    setup = SetupPatternResult(
        setup_id="SETUP_TEST",
        symbol="TEST",
        archetype=SetupPatternType.VCP,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_1",
        as_of_date=date(2024, 3, 15),
        pivot_price=100.0,
    )

    alert = monitor.process_quote(setup, quote, baseline_volume=50000, now_dt=quote_time)
    
    assert alert is not None
    assert alert.status == "TRIGGERED"
    assert alert.ltp == 102.0
    assert alert.target_pivot == 100.0
    assert alert.elapsed_tradable_minutes == 90
    assert alert.total_tradable_minutes == 375
    # Projected volume = 30000 * (375 / 90) = 125,000
    assert alert.projected_volume == 125000
    # Multiplier over 50,000 baseline = 2.5x >= 1.5x
    assert alert.projected_volume_mult == 2.50
    assert "PROVISIONAL" in alert.disclaimer
