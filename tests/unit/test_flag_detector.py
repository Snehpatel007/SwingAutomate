"""Unit tests for Milestone 4 Pole & Flag (Bull Flag / High & Tight Flag) Detector.

Verifies:
1. Pole impulse advance requirements: standard >= 30%, High & Tight >= 50% in 10-40 sessions.
2. Pole volume surge days verification (>= 2 days with Vol >= 2.0x SMA20 and upper close).
3. Flag consolidation duration (5-25 days) and depth (4-18%).
4. Normalized OLS slope boundary conditions (-0.60% to +0.10%/day; wedging > +0.10% rejected).
5. Flag-to-pole volume exhaustion ratio (Mean Flag Vol / Mean Pole Vol <= 0.70).
6. Mutually exclusive quality tier assignment (EXEMPLARY, ACCEPTABLE, MARGINAL, DISQUALIFIED).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import numpy as np
import pandas as pd
import pytest

from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.flag_detector import FlagDetector
from swing_automate.setup_engine.models import (
    BaseGeometry,
    SetupLifecycleState,
    SetupQualityTier,
)


def _generate_synthetic_flag(
    pole_advance_pct: float = 40.0,
    pole_bars: int = 20,
    flag_bars: int = 10,
    flag_depth_pct: float = 8.0,
    flag_slope_daily: float = -0.15,  # % per day
    has_pole_volume_spikes: bool = True,
    flag_volume_ratio: float = 0.50,
) -> tuple[pd.DataFrame, date, BaseGeometry]:
    """Helper to generate synthetic Pole & Flag price and volume history."""
    total_bars = 30 + pole_bars + flag_bars
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(total_bars)]
    
    # 1. 30 bars baseline: 80.0 flat
    prices = [80.0] * 30
    volumes = [50000] * 30

    # 2. Pole impulse runup: 70 -> 70 * (1 + pole_advance_pct / 100)
    pole_start_price = 70.0
    pole_end_price = pole_start_price * (1.0 + pole_advance_pct / 100.0)
    pole_step = (pole_end_price - pole_start_price) / max(1, pole_bars - 1)

    p = pole_start_price
    for i in range(pole_bars):
        prices.append(p)
        p += pole_step
        # Volume surges on specific days
        spike_indices = (2, 5) if pole_bars <= 10 else (4, 10, 16)
        if has_pole_volume_spikes and i in spike_indices:
            volumes.append(150000)  # > 2.0x 50k
        else:
            volumes.append(60000)

    # 3. Flag consolidation: starts at pole_end_price
    flag_start_price = pole_end_price
    flag_mean_vol = int(60000 * flag_volume_ratio)
    
    p = flag_start_price
    flag_prices = []
    flag_volumes = []
    for j in range(flag_bars):
        # gentle slope
        p += (flag_slope_daily / 100.0) * flag_start_price
        flag_prices.append(p)
        flag_volumes.append(flag_mean_vol)

    prices.extend(flag_prices)
    volumes.extend(flag_volumes)

    highs = [pr + 0.5 for pr in prices]
    lows = [pr - 0.5 for pr in prices]
    
    # The anchor high of the base is at the end of the pole
    anchor_idx = 30 + pole_bars - 1
    highs[anchor_idx] = pole_end_price + 0.5
    flag_start_date = dates[anchor_idx]

    # Set flag lowest low to achieve requested flag_depth_pct
    target_low = highs[anchor_idx] * (1.0 - flag_depth_pct / 100.0)
    lows[anchor_idx + (flag_bars // 2)] = target_low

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

    base_geom = BaseGeometry(
        base_id="BASE_FLAG_TEST",
        symbol="FLAGSTOCK",
        start_date=flag_start_date,
        original_anchor_high=highs[anchor_idx],
        base_high=highs[anchor_idx],
        base_low=min(lows[anchor_idx:]),
        depth_pct=flag_depth_pct,
        length_days=flag_bars,
        pivot_price=highs[anchor_idx],
        prior_advance_pct=pole_advance_pct,
    )
    return df, dates[-1], base_geom


@pytest.fixture
def detector() -> FlagDetector:
    return FlagDetector()


def test_standard_bull_flag_acceptable(detector: FlagDetector):
    """Verify standard bull flag (35% pole, 10d flag, -0.15%/d slope) qualifies as ACCEPTABLE."""
    df, end_date, base_geom = _generate_synthetic_flag(
        pole_advance_pct=35.0,
        pole_bars=20,
        flag_bars=10,
        flag_depth_pct=8.0,
        flag_slope_daily=-0.15,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_flag(
        symbol="FLAGSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
        rs_slope_norm=0.25,
    )

    assert result is not None
    assert result.is_valid is True
    assert result.quality_tier == SetupQualityTier.ACCEPTABLE
    assert result.pivot_price == base_geom.base_high
    assert result.pole_advance_pct is not None and result.pole_advance_pct >= 30.0
    assert result.flag_slope_norm is not None and -0.60 <= result.flag_slope_norm <= 0.10


def test_high_and_tight_flag_exemplary(detector: FlagDetector):
    """Verify high & tight flag (60% pole in 20d, 8d tight flag, volume dry-up) achieves EXEMPLARY."""
    df, end_date, base_geom = _generate_synthetic_flag(
        pole_advance_pct=60.0,
        pole_bars=20,
        flag_bars=8,
        flag_depth_pct=7.0,
        flag_slope_daily=-0.10,
        flag_volume_ratio=0.40,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_flag(
        symbol="FLAGSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
        rs_slope_norm=0.40,
    )

    assert result is not None
    assert result.is_valid is True
    assert result.quality_tier == SetupQualityTier.EXEMPLARY
    assert any("HIGH_AND_TIGHT_FLAG" in s for s in result.supporting_factors)


def test_flag_disqualified_by_insufficient_pole_advance(detector: FlagDetector):
    """Verify that pole advance < 30% fails impulse requirement and is DISQUALIFIED."""
    df, end_date, base_geom = _generate_synthetic_flag(
        pole_advance_pct=18.0,  # Below 30% min
        pole_bars=20,
        flag_bars=10,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_flag(
        symbol="FLAGSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("INSUFFICIENT_POLE_ADVANCE" in d for d in result.disqualifying_factors)


def test_flag_disqualified_by_wedging_upward_slope(detector: FlagDetector):
    """Verify that wedging flag (normalized slope > +0.10%/day) is DISQUALIFIED."""
    df, end_date, base_geom = _generate_synthetic_flag(
        pole_advance_pct=35.0,
        pole_bars=20,
        flag_bars=10,
        flag_slope_daily=0.35,  # Upward wedging > +0.10%
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_flag(
        symbol="FLAGSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("WEDGING_FLAG_SLOPE" in d for d in result.disqualifying_factors)


def test_flag_disqualified_by_insufficient_volume_exhaustion(detector: FlagDetector):
    """Verify that flag volume >= 0.70 of pole volume is DISQUALIFIED (lack of supply exhaustion)."""
    df, end_date, base_geom = _generate_synthetic_flag(
        pole_advance_pct=35.0,
        pole_bars=20,
        flag_bars=10,
        flag_volume_ratio=0.90,  # High volume churn > 0.70
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_flag(
        symbol="FLAGSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("INSUFFICIENT_VOLUME_EXHAUSTION" in d for d in result.disqualifying_factors)


def test_flag_pole_min_duration_boundary(detector: FlagDetector):
    """Verify pole_min_duration (10 sessions) boundary."""
    # 1. 9 sessions: strictly insufficient duration for impulse pole (< 10)
    df_short, end_d9, geom9 = _generate_synthetic_flag(
        pole_advance_pct=35.0,
        pole_bars=9,
        flag_bars=8,
    )
    eval_dt9 = datetime.combine(end_d9, datetime.min.time())
    res_short = detector.detect_flag(
        symbol="FLAGSTOCK", df=df_short, base_geometry=geom9, eval_dt=eval_dt9
    )
    assert res_short is not None
    assert res_short.is_valid is False
    assert res_short.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("INSUFFICIENT_POLE_DURATION" in d for d in res_short.disqualifying_factors)

    # 2. 10 sessions: meets minimum duration requirement
    df_valid, end_d10, geom10 = _generate_synthetic_flag(
        pole_advance_pct=35.0,
        pole_bars=10,
        flag_bars=8,
    )
    eval_dt10 = datetime.combine(end_d10, datetime.min.time())
    res_valid = detector.detect_flag(
        symbol="FLAGSTOCK", df=df_valid, base_geometry=geom10, eval_dt=eval_dt10
    )
    assert res_valid is not None
    assert res_valid.is_valid is True
    assert not any("INSUFFICIENT_POLE_DURATION" in d for d in res_valid.disqualifying_factors)


def test_flag_tight_flag_depth_max_enforcement(detector: FlagDetector):
    """Verify tight_flag_depth_max (12.0%) controls exemplary High & Tight Flag qualification."""
    # HTF advance: 55%, 3 volume spikes, slope -0.10, vol ratio 0.40, RS slope 0.25
    # Flag depth 11% (<= tight_flag_depth_max: 12.0%, but > 8.0%) -> must qualify as EXEMPLARY
    df_11, end_d11, geom11 = _generate_synthetic_flag(
        pole_advance_pct=55.0,
        pole_bars=20,
        flag_bars=10,
        flag_depth_pct=11.0,
        flag_slope_daily=-0.10,
        has_pole_volume_spikes=True,
        flag_volume_ratio=0.40,
    )
    eval_dt11 = datetime.combine(end_d11, datetime.min.time())
    res_11 = detector.detect_flag(
        symbol="FLAGSTOCK", df=df_11, base_geometry=geom11, eval_dt=eval_dt11, rs_slope_norm=0.25
    )
    assert res_11 is not None
    assert res_11.is_valid is True
    assert res_11.quality_tier == SetupQualityTier.EXEMPLARY

    # Flag depth 13% (> tight_flag_depth_max: 12.0%) -> cannot qualify as EXEMPLARY
    df_13, end_d13, geom13 = _generate_synthetic_flag(
        pole_advance_pct=55.0,
        pole_bars=20,
        flag_bars=10,
        flag_depth_pct=13.0,
        flag_slope_daily=-0.10,
        has_pole_volume_spikes=True,
        flag_volume_ratio=0.40,
    )
    eval_dt13 = datetime.combine(end_d13, datetime.min.time())
    res_13 = detector.detect_flag(
        symbol="FLAGSTOCK", df=df_13, base_geometry=geom13, eval_dt=eval_dt13, rs_slope_norm=0.25
    )
    assert res_13 is not None
    assert res_13.quality_tier != SetupQualityTier.EXEMPLARY
