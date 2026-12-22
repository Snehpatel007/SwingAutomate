"""Unit tests for Milestone 4 VCP (Volatility Contraction Pattern) Detector.

Verifies:
1. Look-ahead free 3-bar swing segmentation (swings confirmed only after bar i+1).
2. Successive contraction ratio invariant: D(T_k) <= 0.70 * D(T_{k-1}).
3. Wave count constraints: 2 to 4 contractions.
4. Depth boundary constraints: T1 depth [12%, 35%], terminal depth <= 8%.
5. Upper base location invariant: Low(T_final) >= High_base * 0.85.
6. Cheat pivot look-ahead free calculation.
7. Mutually exclusive quality tier assignment (EXEMPLARY, ACCEPTABLE, MARGINAL, DISQUALIFIED).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import numpy as np
import pandas as pd
import pytest

from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.models import (
    BaseGeometry,
    SetupLifecycleState,
    SetupQualityTier,
)
from swing_automate.setup_engine.vcp_detector import VCPDetector


def _generate_synthetic_vcp(
    start_date: date = date(2024, 1, 31),
    t1_low: float = 77.0,
    t2_high: float = 96.8,
    t2_low: float = 85.0,
    t3_high: float = 94.8,
    t3_low: float = 89.0,
    terminal_vol: int = 35000,
) -> tuple[pd.DataFrame, date, BaseGeometry]:
    """Helper to generate clean 3-wave synthetic VCP data."""
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(70)]
    prices = []
    p = 60.0
    for i in range(30):
        prices.append(p)
        p += (100.0 - 60.0) / 29.0

    base_curve = [
        100.0, 95.0, 90.0, 84.0, 80.0, 78.0, 82.0, 88.0, 92.0, 95.0, 96.0,
        93.0, 89.0, 86.0, 89.0, 92.0, 94.0,
        92.0, 90.0, 91.5, 92.5, 93.0
    ]
    prices.extend(base_curve)
    while len(prices) < len(dates):
        prices.append(prices[-1])

    highs = [p + 0.5 for p in prices]
    lows = [p - 0.5 for p in prices]
    
    # Anchor high at index 30 (2024-01-31)
    highs[30] = 100.5
    # T1 low at index 35
    lows[35] = t1_low
    # T2 peak at index 40
    highs[40] = t2_high
    # T2 low at index 43
    lows[43] = t2_low
    # T3 peak at index 46
    highs[46] = t3_high
    # T3 low at index 48
    lows[47] = t3_low + 1.0
    lows[48] = t3_low
    lows[49] = t3_low + 1.0
    prices[48] = t3_low + 0.5

    volumes = [100000] * len(dates)
    for i in range(len(dates) - 5, len(dates)):
        volumes[i] = terminal_vol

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
        base_id="BASE_VCP_TEST",
        symbol="VCPSTOCK",
        start_date=dates[30],
        original_anchor_high=100.5,
        base_high=100.5,
        base_low=t1_low,
        depth_pct=round(((100.5 - t1_low) / 100.5) * 100.0, 4),
        length_days=len(dates) - 30,
        pivot_price=100.5,
    )
    return df, dates[-1], base_geom


@pytest.fixture
def detector() -> VCPDetector:
    return VCPDetector()


def test_vcp_swing_segmentation_zero_lookahead(detector: VCPDetector):
    """Verify that 3-bar swing segmentation requires bar i+1 and never looks ahead."""
    df, end_date, base_geom = _generate_synthetic_vcp()
    base_df = df.loc[base_geom.start_date:]
    waves, swing_highs, swing_lows = detector._segment_contraction_waves(base_df, end_date)

    # Must confirm 3 waves
    assert len(waves) == 3
    # Every swing low must have occurred before the final bar because bar i+1 confirmed it
    max_date = base_df.index[-1].date()
    for d, l in swing_lows:
        assert d < max_date


def test_vcp_valid_three_contraction_acceptable(detector: VCPDetector):
    """Verify standard 3-contraction VCP is detected as valid ACCEPTABLE tier."""
    df, end_date, base_geom = _generate_synthetic_vcp(t3_high=94.8, t3_low=89.0)
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_vcp(
        symbol="VCPSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
        rs_slope_norm=0.35,
    )

    assert result is not None
    assert result.is_valid is True
    assert result.contractions_count == 3
    assert result.quality_tier == SetupQualityTier.ACCEPTABLE
    assert result.pivot_price == 100.5
    assert result.cheat_pivot_price == 94.8
    assert result.is_early_cheat is True
    assert result.volume_dryup_ratio is not None and result.volume_dryup_ratio <= 0.80


def test_vcp_valid_three_contraction_exemplary(detector: VCPDetector):
    """Verify tight 3-contraction VCP with terminal depth <= 5% achieves EXEMPLARY tier."""
    # Terminal wave: 94.8 -> 91.0 (depth = 4.0% <= 5.0%)
    df, end_date, base_geom = _generate_synthetic_vcp(t3_high=94.8, t3_low=91.0, terminal_vol=25000)
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_vcp(
        symbol="VCPSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
        rs_slope_norm=0.35,
    )

    assert result is not None
    assert result.is_valid is True
    assert result.quality_tier == SetupQualityTier.EXEMPLARY
    assert result.contractions_count == 3


def test_vcp_disqualified_non_contracting_ratio(detector: VCPDetector):
    """Verify that expanding waves (ratio > 0.70) are DISQUALIFIED as non-contracting."""
    # T1 depth: 100.5 -> 85.0 (15.42% depth)
    # T2 depth: 96.8 -> 80.0 (17.35% depth -> expansion!)
    df, end_date, base_geom = _generate_synthetic_vcp(t1_low=85.0, t2_low=80.0)
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_vcp(
        symbol="VCPSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("exceeded 0.70x" in d for d in result.disqualifying_factors)


def test_vcp_upper_base_location_invariant(detector: VCPDetector):
    """Verify that if terminal contraction undercuts 85% of base high, it is DISQUALIFIED."""
    # Base high is 100.5. 85% floor is 85.425. If t3_low = 84.0, undercuts floor!
    df, end_date, base_geom = _generate_synthetic_vcp(t3_low=84.0)
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_vcp(
        symbol="VCPSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("fell below upper base floor" in d for d in result.disqualifying_factors)
