"""Unit tests for Milestone 3 Base Consolidation Detector.

Verifies multi-archetype detection (flat base, conventional correction, high & tight flag),
shallow consolidation rejection (< 3%), anti-creep anchor freezing ceiling (<= 1.03 * High_orig),
objective deep base allowances (benchmark correction vs right-side tightening),
look-ahead free pivot calculation, and dynamic EOD settlement finality.
"""

from datetime import date, datetime, time, timedelta
import zoneinfo
import numpy as np
import pandas as pd
import pytest

from swing_automate.data.calendar import MarketCalendar
from swing_automate.setup_engine.base_detector import BaseDetector, BaseDetectorConfig
from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseFailureReason,
    BaseLifecycleState,
    BaseState,
)

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def generate_daily_series(
    start_date: date,
    num_days: int,
    start_price: float,
    drift: float = 0.0,
    vol: float = 100000.0,
) -> pd.DataFrame:
    """Generate synthetic daily OHLCV series."""
    dates = []
    curr = start_date
    while len(dates) < num_days:
        if curr.weekday() < 5:  # Monday to Friday
            dates.append(curr)
        curr += timedelta(days=1)

    prices = []
    p = start_price
    for _ in range(num_days):
        prices.append(p)
        p += drift

    records = []
    for d, price in zip(dates, prices):
        records.append(
            {
                "Date": d,
                "Open": price,
                "High": price,
                "Low": price,
                "Close": price,
                "Volume": vol,
            }
        )

    df = pd.DataFrame(records).set_index("Date")
    return df


class MockCalendar(MarketCalendar):
    """Customizable mock calendar for testing EOD finality."""

    def __init__(self, eod_ready: bool = True):
        super().__init__()
        self._mock_eod_ready = eod_ready

    def is_eod_ready(self, dt: datetime = None) -> bool:
        return self._mock_eod_ready


def test_shallow_consolidation_rejected():
    """Consolidation with depth < 3.0% must be rejected as INSUFFICIENT_DEPTH / no base."""
    detector = BaseDetector()
    df = generate_daily_series(date(2025, 1, 1), 25, 100.0)
    # Set prices to stay within a tiny 1% range (100.0 to 99.2)
    df["High"] = 100.0
    df["Low"] = 99.2
    df["Close"] = 99.5
    eval_dt = datetime(2025, 1, 30, 16, 30, tzinfo=IST)

    state = detector.evaluate_base("TEST", df, eval_dt)
    assert state is None or state.geometry.archetype == BaseArchetype.INSUFFICIENT_DEPTH


def test_flat_base_detection_without_8_pct_dip():
    """Flat base with 6% depth and 16 trading sessions must be recognized as FLAT_BASE."""
    detector = BaseDetector()
    df = generate_daily_series(date(2025, 1, 1), 25, 100.0)

    # Establish an anchor high at day 5 (100.0), then lateral consolidation with 6% depth
    anchor_idx = df.index[4]
    df.loc[anchor_idx, "High"] = 100.0
    for i in range(5, 25):
        d = df.index[i]
        df.loc[d, "High"] = 99.0
        df.loc[d, "Low"] = 94.0  # 6% depth
        df.loc[d, "Close"] = 97.0
        df.loc[d, "Volume"] = 80000.0  # Dry-up volume

    eval_dt = datetime.combine(df.index[-1], time(16, 30), tzinfo=IST)
    state = detector.evaluate_base("FLAT_STOCK", df, eval_dt)

    assert state is not None
    assert state.geometry.archetype == BaseArchetype.FLAT_BASE
    assert 3.0 <= state.geometry.depth_pct <= 15.0
    assert state.geometry.length_days >= 15


def test_high_and_tight_flag_detection():
    """Stock with >= 50% prior runup and 12-day tight flag (10% depth) classifies as HIGH_TIGHT_FLAG."""
    detector = BaseDetector()
    # 35 days total: 20 days advance (100 to 160 = +60% runup), then 12 days flag
    dates = []
    curr = date(2025, 1, 1)
    while len(dates) < 35:
        if curr.weekday() < 5:
            dates.append(curr)
        curr += timedelta(days=1)

    records = []
    # 20 days runup: 100 to 160
    prices = np.linspace(100.0, 160.0, 20)
    for d, p in zip(dates[:20], prices):
        records.append({"Date": d, "Open": p, "High": p * 1.01, "Low": p * 0.99, "Close": p, "Volume": 150000.0})

    # Flag for next 15 days: High 160, Low 145 (depth 9.4%), close coiling near 158
    for d in dates[20:]:
        records.append({"Date": d, "Open": 155.0, "High": 159.0, "Low": 145.0, "Close": 157.0, "Volume": 60000.0})

    df = pd.DataFrame(records).set_index("Date")
    eval_dt = datetime.combine(dates[-1], time(16, 30), tzinfo=IST)

    state = detector.evaluate_base("FLAG_STOCK", df, eval_dt)
    assert state is not None
    assert state.geometry.archetype == BaseArchetype.HIGH_TIGHT_FLAG
    assert state.geometry.length_days >= 10


def test_anti_creep_anchor_freezing_ceiling():
    """Anti-creep rule: Repeated small new highs that exceed 1.03 * High_orig terminate base."""
    detector = BaseDetector()
    df = generate_daily_series(date(2025, 1, 1), 30, 95.0)

    # Day 0, 1 are around 95.0. Anchor high = 100.0 on Day 3 (index 2)
    anchor_idx = df.index[2]
    df.loc[anchor_idx, "High"] = 100.0
    df.loc[anchor_idx, "Close"] = 99.0
    for i in range(3, 15):
        d = df.index[i]
        df.loc[d, "High"] = 96.0
        df.loc[d, "Low"] = 90.0
        df.loc[d, "Close"] = 94.0

    eval_dt = datetime.combine(df.index[14], time(16, 30), tzinfo=IST)
    state = detector.evaluate_base("CREEP_TEST", df, eval_dt)
    assert state is not None
    assert state.lifecycle_state in (BaseLifecycleState.FORMING, BaseLifecycleState.BREAKOUT_PENDING)
    assert state.geometry.original_anchor_high == 100.0

    # Intra-base creep within +3.0%: High = 102.0 (<= 1.03 * 100)
    df.loc[df.index[15], "High"] = 102.0
    df.loc[df.index[15], "Close"] = 96.0  # Did not break out
    state = detector.evaluate_base("CREEP_TEST", df, datetime.combine(df.index[15], time(16, 30), tzinfo=IST), prev_state=state)
    assert state.lifecycle_state == BaseLifecycleState.FORMING
    assert state.geometry.original_anchor_high == 100.0  # Anchor strictly preserved!
    assert state.geometry.base_high == 102.0  # Highest price recorded

    # Creep breach > +3.0%: High = 104.5 (> 103.0) without breakout criteria
    df.loc[df.index[16], "High"] = 104.5
    df.loc[df.index[16], "Close"] = 98.0  # Low close, not a confirmed breakout
    df.loc[df.index[16], "Volume"] = 50000.0  # Low volume
    state_after_breach = detector.evaluate_base(
        "CREEP_TEST", df, datetime.combine(df.index[16], time(16, 30), tzinfo=IST), prev_state=state
    )

    # Must be invalidated for boundary expansion rather than indefinitely extending
    assert state_after_breach.lifecycle_state == BaseLifecycleState.INVALIDATED
    assert state_after_breach.failure_reason == BaseFailureReason.BOUNDARY_EXPANSION


def test_look_ahead_free_pivot_calculation():
    """Right-side swing high becomes pivot only after bar i+1 completes."""
    detector = BaseDetector()
    df = generate_daily_series(date(2025, 1, 1), 25, 90.0)

    # Base starts at index 0 (High = 100.0), drops to Low = 80.0 at index 8
    df.loc[df.index[0], "High"] = 100.0
    for i in range(1, 8):
        df.loc[df.index[i], "High"] = 92.0
        df.loc[df.index[i], "Low"] = 88.0
        df.loc[df.index[i], "Close"] = 90.0

    df.loc[df.index[8], "Low"] = 80.0
    df.loc[df.index[8], "High"] = 88.0

    # Right side recovery: index 14 is a local high (96.0), index 13 was 93.0, index 15 is 94.0
    df.loc[df.index[13], "High"] = 93.0
    df.loc[df.index[14], "High"] = 96.0  # Candidate swing high
    df.loc[df.index[15], "High"] = 94.0  # Confirms index 14 on date 15!

    # On date 14: bar 15 has NOT occurred yet. Index 14 cannot be confirmed as a pivot!
    dt_14 = datetime.combine(df.index[14], time(16, 30), tzinfo=IST)
    state_14 = detector.evaluate_base("PIVOT_TEST", df.loc[: df.index[14]], dt_14)
    assert state_14 is not None
    # Pivot must fall back to base high (100.0) because right-side swing high is not yet confirmed
    assert state_14.geometry.pivot_price == 100.0

    # On date 15: bar 15 has completed, confirming index 14 (96.0) as a valid 3-bar swing high!
    dt_15 = datetime.combine(df.index[15], time(16, 30), tzinfo=IST)
    state_15 = detector.evaluate_base("PIVOT_TEST", df.loc[: df.index[15]], dt_15, prev_state=state_14)
    assert state_15 is not None
    assert state_15.geometry.pivot_price == 96.0
    assert state_15.geometry.pivot_date == df.index[14]


def test_deep_base_allowance_with_benchmark_drawdown():
    """Depth of 38% is allowed into BREAKOUT_PENDING if benchmark suffered >= 8% drawdown."""
    detector = BaseDetector()
    stock_df = generate_daily_series(date(2025, 1, 1), 25, 95.0)
    bench_df = generate_daily_series(date(2025, 1, 1), 25, 24000.0)

    # Stock has 38% depth (100 to 62)
    stock_df.loc[stock_df.index[0], "High"] = 100.0
    stock_df.loc[stock_df.index[10], "Low"] = 62.0  # 38% depth
    # Right side recovery near pivot
    for i in range(15, 25):
        stock_df.loc[stock_df.index[i], "Close"] = 98.0
        stock_df.loc[stock_df.index[i], "Volume"] = 50000.0

    # Benchmark suffered 10% drawdown (24000 to 21600)
    bench_df.loc[bench_df.index[0], "High"] = 24000.0
    bench_df.loc[bench_df.index[8], "Low"] = 21600.0  # 10% drawdown

    eval_dt = datetime.combine(stock_df.index[-1], time(16, 30), tzinfo=IST)
    state = detector.evaluate_base("DEEP_STOCK", stock_df, eval_dt, benchmark_df=bench_df)

    assert state is not None
    assert state.geometry.is_deep_allowed is True
    assert state.geometry.archetype == BaseArchetype.DEEP_CONSTRUCTIVE
    assert "Benchmark correction allowance" in (state.geometry.deep_allowance_reason or "")


def test_deep_base_without_allowance_classified_loose_and_wide():
    """Depth of 38% without benchmark drawdown or right-side handle is classified LOOSE_AND_WIDE."""
    detector = BaseDetector()
    stock_df = generate_daily_series(date(2025, 1, 1), 25, 95.0)
    bench_df = generate_daily_series(date(2025, 1, 1), 25, 24000.0)

    # Stock has 38% depth
    stock_df.loc[stock_df.index[0], "High"] = 100.0
    stock_df.loc[stock_df.index[10], "Low"] = 62.0

    # Benchmark was flat (no drawdown)
    bench_df["High"] = 24000.0
    bench_df["Low"] = 23800.0  # only 0.8% dip

    eval_dt = datetime.combine(stock_df.index[-1], time(16, 30), tzinfo=IST)
    state = detector.evaluate_base("DEEP_STOCK", stock_df, eval_dt, benchmark_df=bench_df)

    assert state is not None
    assert state.geometry.is_deep_allowed is False
    assert state.geometry.archetype == BaseArchetype.LOOSE_AND_WIDE
    # Cannot transition to BREAKOUT_PENDING
    assert state.lifecycle_state != BaseLifecycleState.BREAKOUT_PENDING


def test_dynamic_eod_finality_breakout_gating():
    """Breakout is held in BREAKOUT_PENDING before EOD settlement; confirmed only after EOD finality."""
    mock_cal_early = MockCalendar(eod_ready=False)
    detector_early = BaseDetector(calendar=mock_cal_early)

    df = generate_daily_series(date(2025, 1, 1), 25, 95.0)
    # Form base: 100 high, 85 low, 20d duration
    df.loc[df.index[0], "High"] = 100.0
    for i in range(1, 24):
        df.loc[df.index[i], "Low"] = 85.0
        df.loc[df.index[i], "Close"] = 96.0
        df.loc[df.index[i], "Volume"] = 60000.0

    # Progress base to index 23
    dt_23 = datetime.combine(df.index[23], time(16, 30), tzinfo=IST)
    state_23 = detector_early.evaluate_base("EOD_TEST", df.loc[: df.index[23]], dt_23)
    assert state_23 is not None

    # Breakout bar at index 24: Close = 104.0, Volume = 200,000 (3x 60k), upper half
    breakout_date = df.index[24]
    df.loc[breakout_date, "Open"] = 100.0
    df.loc[breakout_date, "High"] = 105.0
    df.loc[breakout_date, "Low"] = 99.5
    df.loc[breakout_date, "Close"] = 104.0
    df.loc[breakout_date, "Volume"] = 200000.0

    dt = datetime.combine(breakout_date, time(15, 20), tzinfo=IST)

    # 1. Before EOD finality: remains BREAKOUT_PENDING
    state_early = detector_early.evaluate_base("EOD_TEST", df, dt, prev_state=state_23)
    assert state_early is not None
    assert state_early.lifecycle_state == BaseLifecycleState.BREAKOUT_PENDING

    # 2. After EOD finality: confirms CONFIRMED_BREAKOUT
    mock_cal_final = MockCalendar(eod_ready=True)
    detector_final = BaseDetector(calendar=mock_cal_final)
    state_final = detector_final.evaluate_base("EOD_TEST", df, dt, prev_state=state_early)
    assert state_final is not None
    assert state_final.lifecycle_state == BaseLifecycleState.CONFIRMED_BREAKOUT
    assert state_final.breakout_price == 104.0


@pytest.mark.parametrize(
    "creep_pct, expected_state, expected_reason",
    [
        (2.99, BaseLifecycleState.FORMING, BaseFailureReason.NONE),
        (3.00, BaseLifecycleState.FORMING, BaseFailureReason.NONE),
        (3.01, BaseLifecycleState.INVALIDATED, BaseFailureReason.BOUNDARY_EXPANSION),
    ],
)
def test_anchor_creep_exact_boundaries(creep_pct: float, expected_state: BaseLifecycleState, expected_reason: BaseFailureReason):
    """Test exact anchor creep boundaries at 2.99%, 3.00%, and 3.01% above original anchor high."""
    detector = BaseDetector()
    df = generate_daily_series(date(2025, 1, 1), 20, 95.0)

    # Establish anchor high = 100.0 at index 2
    anchor_idx = df.index[2]
    df.loc[anchor_idx, "High"] = 100.0
    df.loc[anchor_idx, "Close"] = 99.0
    for i in range(3, 15):
        d = df.index[i]
        df.loc[d, "High"] = 96.0
        df.loc[d, "Low"] = 90.0
        df.loc[d, "Close"] = 94.0

    eval_dt_14 = datetime.combine(df.index[14], time(16, 30), tzinfo=IST)
    state_14 = detector.evaluate_base("CREEP_BOUND", df.loc[: df.index[14]], eval_dt_14)
    assert state_14 is not None

    # Test creep bar at index 15
    test_high = 100.0 * (1.0 + creep_pct / 100.0)
    df.loc[df.index[15], "High"] = test_high
    df.loc[df.index[15], "Low"] = 93.0
    df.loc[df.index[15], "Close"] = 95.0  # Low close, not a breakout
    df.loc[df.index[15], "Volume"] = 50000.0

    eval_dt_15 = datetime.combine(df.index[15], time(16, 30), tzinfo=IST)
    state_15 = detector.evaluate_base("CREEP_BOUND", df.loc[: df.index[15]], eval_dt_15, prev_state=state_14)

    assert state_15.lifecycle_state == expected_state
    assert state_15.failure_reason == expected_reason


@pytest.mark.parametrize(
    "depth_pct, has_bench_correction, expected_state, expected_archetype, expected_reason",
    [
        (35.00, False, BaseLifecycleState.FORMING, BaseArchetype.CONVENTIONAL_CORRECTION, BaseFailureReason.NONE),
        (35.01, False, BaseLifecycleState.FORMING, BaseArchetype.LOOSE_AND_WIDE, BaseFailureReason.LOOSE_AND_WIDE_REJECTION),
        (45.00, True, BaseLifecycleState.FORMING, BaseArchetype.DEEP_CONSTRUCTIVE, BaseFailureReason.NONE),
        (45.01, True, BaseLifecycleState.INVALIDATED, BaseArchetype.DEEP_CONSTRUCTIVE, BaseFailureReason.EXCESSIVE_DEPTH),
    ],
)
def test_base_depth_exact_boundaries(
    depth_pct: float,
    has_bench_correction: bool,
    expected_state: BaseLifecycleState,
    expected_archetype: BaseArchetype,
    expected_reason: BaseFailureReason,
):
    """Test exact base depth boundaries at 35.00%, 35.01%, 45.00%, and 45.01%."""
    detector = BaseDetector()
    df = generate_daily_series(date(2025, 1, 1), 25, 95.0)

    # Establish peak = 100.0
    df.loc[df.index[0], "High"] = 100.0
    base_low = 100.0 * (1.0 - depth_pct / 100.0)
    df.loc[df.index[10], "Low"] = base_low

    bench_df = generate_daily_series(date(2025, 1, 1), 25, 24000.0)
    if has_bench_correction:
        bench_df.loc[bench_df.index[0], "High"] = 24000.0
        bench_df.loc[bench_df.index[8], "Low"] = 21600.0  # 10% drawdown >= 8%

    eval_dt = datetime.combine(df.index[-1], time(16, 30), tzinfo=IST)
    state = detector.evaluate_base("DEPTH_BOUND", df, eval_dt, benchmark_df=bench_df)

    assert state is not None
    assert state.lifecycle_state == expected_state
    assert state.geometry.archetype == expected_archetype
    assert state.failure_reason == expected_reason


def test_deep_base_trigger_2_independent_qualification():
    """Trigger 2 test: Flat benchmark (0% drawdown), but right-side handle <= 12% and V_dry <= 0.75 qualifies deep base."""
    detector = BaseDetector()
    df = generate_daily_series(date(2025, 1, 1), 30, 95.0)

    # 40% base depth (100.0 to 60.0)
    df.loc[df.index[0], "High"] = 100.0
    df.loc[df.index[10], "Low"] = 60.0

    # Right side handle over last 10 days: High = 95.0, Low = 86.0 (depth 9.47% <= 12%), dry volume (30k vs 100k avg)
    for i in range(20, 30):
        df.loc[df.index[i], "High"] = 95.0
        df.loc[df.index[i], "Low"] = 86.0
        df.loc[df.index[i], "Close"] = 94.0
        df.loc[df.index[i], "Volume"] = 30000.0

    # Benchmark has zero drawdown
    bench_df = generate_daily_series(date(2025, 1, 1), 30, 24000.0)

    eval_dt = datetime.combine(df.index[-1], time(16, 30), tzinfo=IST)
    state = detector.evaluate_base("HANDLE_QUAL", df, eval_dt, benchmark_df=bench_df)

    assert state is not None
    assert state.geometry.is_deep_allowed is True
    assert state.geometry.archetype == BaseArchetype.DEEP_CONSTRUCTIVE
    assert "Right-side tightening allowance" in (state.geometry.deep_allowance_reason or "")
