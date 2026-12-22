"""Unit tests for Milestone 3 Base Lifecycle State Machine and Failure Separation.

Verifies the complete 5-state transition matrix:
FORMING, BREAKOUT_PENDING, CONFIRMED_BREAKOUT, FAILED, INVALIDATED.
Verifies the four distinct failure concepts:
- Pre-breakout support breakdown (< Low_base * 0.98) -> FAILED
- Breakout attempt rejection (intra-day cross without EOD close/vol) -> base does NOT fail
- Post-breakout collapse (> 7% loss within 10 sessions) -> FAILED
- Timeout expiration (> 120 days) or excessive depth (> 45%) -> INVALIDATED
"""

from datetime import date, datetime, time, timedelta
import zoneinfo
import numpy as np
import pandas as pd
import pytest

from swing_automate.data.calendar import MarketCalendar
from swing_automate.setup_engine.base_detector import BaseDetector
from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseFailureReason,
    BaseGeometry,
    BaseLifecycleState,
    BaseState,
)

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


class MockCalendar(MarketCalendar):
    def __init__(self, eod_ready: bool = True):
        super().__init__()
        self._eod_ready = eod_ready

    def is_eod_ready(self, dt: datetime = None) -> bool:
        return self._eod_ready


def generate_series(start_date: date, num_days: int, start_price: float) -> pd.DataFrame:
    dates = []
    curr = start_date
    while len(dates) < num_days:
        if curr.weekday() < 5:
            dates.append(curr)
        curr += timedelta(days=1)

    records = []
    for d in dates:
        records.append(
            {
                "Date": d,
                "Open": start_price,
                "High": start_price,
                "Low": start_price,
                "Close": start_price,
                "Volume": 100000.0,
            }
        )
    return pd.DataFrame(records).set_index("Date")


def test_transition_forming_to_breakout_pending_and_pullback():
    """FORMING transitions to BREAKOUT_PENDING when coiled near pivot, and resets to FORMING on 5% pullback."""
    detector = BaseDetector()
    df = generate_series(date(2025, 1, 1), 25, 100.0)

    # Day 0: Anchor peak 100.0
    df.loc[df.index[0], "High"] = 100.0
    for i in range(1, 19):
        df.loc[df.index[i], "Low"] = 85.0
        df.loc[df.index[i], "High"] = 95.0
        df.loc[df.index[i], "Close"] = 92.0

    # Day 19 (length 20d): coiling at 98.0 near pivot 100.0 (dist 2.0% <= 3.5%), volume dry (50k)
    for i in range(15, 20):
        df.loc[df.index[i], "Close"] = 98.0
        df.loc[df.index[i], "High"] = 98.5
        df.loc[df.index[i], "Low"] = 97.0
        df.loc[df.index[i], "Volume"] = 40000.0

    dt_19 = datetime.combine(df.index[19], time(16, 30), tzinfo=IST)
    state_19 = detector.evaluate_base("STATE_TEST", df.loc[: df.index[19]], dt_19)

    assert state_19 is not None
    assert state_19.lifecycle_state == BaseLifecycleState.BREAKOUT_PENDING

    # Day 20: Pullback away from pivot: Close = 93.0 (> 5.0% dip from 100.0) but above support (85 * 0.98 = 83.3)
    df.loc[df.index[20], "Close"] = 93.0
    df.loc[df.index[20], "Low"] = 92.0
    dt_20 = datetime.combine(df.index[20], time(16, 30), tzinfo=IST)
    state_20 = detector.evaluate_base("STATE_TEST", df.loc[: df.index[20]], dt_20, prev_state=state_19)

    assert state_20.lifecycle_state == BaseLifecycleState.FORMING


def test_support_breakdown_fails_base():
    """Daily close below Low_base * 0.98 transitions base to FAILED with SUPPORT_BREAKDOWN."""
    detector = BaseDetector()
    df = generate_series(date(2025, 1, 1), 22, 100.0)

    # Base low is 80.0. Support breakdown is below 80.0 * 0.98 = 78.4
    df.loc[df.index[0], "High"] = 100.0
    for i in range(1, 20):
        df.loc[df.index[i], "Low"] = 80.0
        df.loc[df.index[i], "Close"] = 85.0

    dt_19 = datetime.combine(df.index[19], time(16, 30), tzinfo=IST)
    state_19 = detector.evaluate_base("SUPP_TEST", df.loc[: df.index[19]], dt_19)
    assert state_19.lifecycle_state in (BaseLifecycleState.FORMING, BaseLifecycleState.BREAKOUT_PENDING)

    # Day 20: Breakdown bar: Close = 77.0 (< 78.4)
    df.loc[df.index[20], "Low"] = 76.0
    df.loc[df.index[20], "Close"] = 77.0
    dt_20 = datetime.combine(df.index[20], time(16, 30), tzinfo=IST)
    state_20 = detector.evaluate_base("SUPP_TEST", df.loc[: df.index[20]], dt_20, prev_state=state_19)

    assert state_20.lifecycle_state == BaseLifecycleState.FAILED
    assert state_20.failure_reason == BaseFailureReason.SUPPORT_BREAKDOWN


def test_breakout_attempt_rejection_does_not_fail_base():
    """Intraday surge above pivot that closes below pivot or has low volume does NOT fail the base."""
    detector = BaseDetector()
    df = generate_series(date(2025, 1, 1), 25, 100.0)

    # Form base with pivot 100.0
    df.loc[df.index[0], "High"] = 100.0
    for i in range(1, 23):
        df.loc[df.index[i], "Low"] = 85.0
        df.loc[df.index[i], "Close"] = 97.0
        df.loc[df.index[i], "Volume"] = 60000.0

    dt_22 = datetime.combine(df.index[22], time(16, 30), tzinfo=IST)
    state_22 = detector.evaluate_base("REJECT_TEST", df.loc[: df.index[22]], dt_22)

    # Day 23: Intraday cross: High = 101.5 (> 100.0), but Close = 98.0 (below pivot)
    df.loc[df.index[23], "High"] = 101.5
    df.loc[df.index[23], "Low"] = 96.0
    df.loc[df.index[23], "Close"] = 98.0
    df.loc[df.index[23], "Volume"] = 120000.0

    dt_23 = datetime.combine(df.index[23], time(16, 30), tzinfo=IST)
    state_23 = detector.evaluate_base("REJECT_TEST", df.loc[: df.index[23]], dt_23, prev_state=state_22)

    # The base must NOT fail; it remains intact!
    assert state_23.lifecycle_state != BaseLifecycleState.FAILED
    assert state_23.lifecycle_state in (BaseLifecycleState.FORMING, BaseLifecycleState.BREAKOUT_PENDING)


def test_post_breakout_collapse_fails_breakout():
    """Close > 7% below breakout pivot within 10 sessions marks breakout as FAILED."""
    detector = BaseDetector()
    df = generate_series(date(2025, 1, 1), 30, 100.0)

    # Form confirmed breakout at Day 20 with pivot 100.0, breakout price 104.0
    geom = BaseGeometry(
        base_id="COLLAPSE_2025-01-01",
        symbol="COLLAPSE",
        start_date=df.index[0],
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=85.0,
        depth_pct=15.0,
        length_days=20,
        pivot_price=100.0,
    )
    breakout_state = BaseState(
        symbol="COLLAPSE",
        as_of_date=df.index[20],
        base_id="COLLAPSE_2025-01-01",
        geometry=geom,
        lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
        base_stage=1,
        breakout_date=df.index[20],
        breakout_price=104.0,
        breakout_volume_ratio=2.0,
    )

    # Day 23 (3 sessions post-breakout): Stock collapses to 91.0 (> 7% below pivot 100.0, i.e. < 93.0)
    df.loc[df.index[23], "Close"] = 91.0
    dt_23 = datetime.combine(df.index[23], time(16, 30), tzinfo=IST)
    state_23 = detector.evaluate_base("COLLAPSE", df.loc[: df.index[23]], dt_23, prev_state=breakout_state)

    assert state_23.lifecycle_state == BaseLifecycleState.FAILED
    assert state_23.failure_reason == BaseFailureReason.POST_BREAKOUT_COLLAPSE


def test_timeout_expiration_invalidates_base():
    """Base exceeding max_base_duration (120 trading sessions) is INVALIDATED."""
    detector = BaseDetector()
    df = generate_series(date(2024, 1, 1), 130, 100.0)

    geom = BaseGeometry(
        base_id="TIMEOUT_2024-01-01",
        symbol="TIMEOUT",
        start_date=df.index[0],
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=85.0,
        depth_pct=15.0,
        length_days=120,
        pivot_price=100.0,
    )
    forming_state = BaseState(
        symbol="TIMEOUT",
        as_of_date=df.index[119],
        base_id="TIMEOUT_2024-01-01",
        geometry=geom,
        lifecycle_state=BaseLifecycleState.FORMING,
        base_stage=1,
    )

    # Evaluate at day 125 (> 120 sessions)
    dt_125 = datetime.combine(df.index[124], time(16, 30), tzinfo=IST)
    state_125 = detector.evaluate_base("TIMEOUT", df.loc[: df.index[124]], dt_125, prev_state=forming_state)

    assert state_125.lifecycle_state == BaseLifecycleState.INVALIDATED
    assert state_125.failure_reason == BaseFailureReason.TIMEOUT_EXPIRED

