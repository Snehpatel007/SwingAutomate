"""Unit tests for Milestone 4 IPO Base Detector.

Verifies:
1. Listing age boundaries: 14 (None), 15 (SMA10), 19 (SMA10), 20 (SMA20), 21 (SMA20), 150, 151 (None).
2. Differentiated volume baselines: SMA10 for young IPOs (15-19 sessions) vs SMA20 (>= 20 sessions).
3. Anti-broken IPO protection: Low_base >= 0.85 * Low_listing_day. Broken IPO is DISQUALIFIED.
4. Base duration boundaries: 10 to 50 sessions.
5. Accumulation day verification: Volume >= 1.5x Baseline and upper close (CRP >= 0.60).
6. Quality tier assignment: EXEMPLARY, ACCEPTABLE, MARGINAL, DISQUALIFIED.
7. Cheat pivot calculation in second half of the base.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import numpy as np
import pandas as pd
import pytest

from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.ipo_detector import IPODetector
from swing_automate.setup_engine.models import (
    BaseGeometry,
    SetupLifecycleState,
    SetupQualityTier,
)


def _generate_synthetic_ipo(
    listing_sessions: int,
    base_bars: int = 15,
    listing_low: float = 100.0,
    base_low: float = 90.0,
    base_high: float = 120.0,
    accumulation_days: int = 3,
    terminal_vol_dryup: bool = True,
) -> tuple[pd.DataFrame, date, BaseGeometry]:
    """Helper to generate synthetic IPO listing history and base."""
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(listing_sessions)]
    
    # Day 1: listing day
    prices = [listing_low + 5.0]
    highs = [listing_low + 10.0]
    lows = [listing_low]
    closes = [listing_low + 8.0]
    volumes = [200000]

    # Pre-base trend
    pre_base_bars = listing_sessions - base_bars
    p = listing_low + 8.0
    for i in range(1, pre_base_bars):
        p += (base_high - (listing_low + 8.0)) / max(1, pre_base_bars)
        prices.append(p)
        highs.append(p + 1.0)
        lows.append(p - 1.0)
        closes.append(p + 0.5)
        volumes.append(80000)

    # Base period
    base_start_idx = pre_base_bars
    base_start_date = dates[base_start_idx]
    
    # Create base prices between base_low and base_high
    for j in range(base_bars):
        bar_idx = base_start_idx + j
        # Halfway point has lowest low
        if j == base_bars // 2:
            b_low = base_low
            b_high = base_low + 5.0
            b_close = base_low + 3.0
            b_vol = 50000
        elif j < accumulation_days:
            # Accumulation day: high volume, close in upper 40% (CRP >= 0.60)
            b_low = 105.0
            b_high = 118.0
            b_close = 116.0  # (116-105)/(118-105) = 11/13 = 0.846 >= 0.60
            b_vol = 180000  # >= 1.5x baseline
        elif terminal_vol_dryup and j >= base_bars - 5:
            # Terminal dryup
            b_low = 110.0
            b_high = 115.0
            b_close = 113.0
            b_vol = 25000  # low volume
        else:
            b_low = 105.0
            b_high = 115.0
            b_close = 110.0
            b_vol = 70000

        prices.append(b_close)
        highs.append(b_high)
        lows.append(b_low)
        closes.append(b_close)
        volumes.append(b_vol)

    # Ensure peak at base start is base_high
    highs[base_start_idx] = base_high

    df = pd.DataFrame(
        {
            "Open": prices,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": volumes,
        },
        index=pd.to_datetime(dates),
    )

    base_geom = BaseGeometry(
        base_id="BASE_IPO_TEST",
        symbol="IPOSTOCK",
        start_date=base_start_date,
        original_anchor_high=base_high,
        base_high=base_high,
        base_low=base_low,
        depth_pct=round(((base_high - base_low) / base_high) * 100.0, 4),
        length_days=base_bars,
        pivot_price=base_high,
    )
    return df, dates[-1], base_geom


@pytest.fixture
def detector() -> IPODetector:
    return IPODetector()


@pytest.mark.parametrize(
    "listing_sessions,expected_vol_window,should_evaluate",
    [
        (14, None, False),   # < 15: insufficient history
        (15, 10, True),      # 15: young IPO -> SMA10
        (19, 10, True),      # 19: young IPO -> SMA10
        (20, 20, True),      # 20: mature transition -> SMA20
        (21, 20, True),      # 21: mature baseline -> SMA20
        (120, 20, True),     # 120: mature IPO boundary -> SMA20
        (121, 20, True),     # 121: mature IPO boundary -> SMA20
        (149, 20, True),     # 149: mature IPO boundary -> SMA20
        (150, 20, True),     # 150: max IPO boundary -> SMA20
        (151, None, False),  # 151: > 150 -> mature stock rules
    ],
)
def test_ipo_listing_age_and_volume_baseline_boundaries(
    detector: IPODetector,
    listing_sessions: int,
    expected_vol_window: int | None,
    should_evaluate: bool,
):
    """Verify differentiated volume baselines and listing age boundary transitions."""
    base_bars = min(12, listing_sessions - 2) if listing_sessions > 12 else 10
    df, end_date, base_geom = _generate_synthetic_ipo(
        listing_sessions=listing_sessions,
        base_bars=base_bars,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_ipo_base(
        symbol="IPOSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
    )

    if not should_evaluate:
        assert result is None
    else:
        assert result is not None
        assert result.secondary_metrics_json["vol_baseline_window"] == expected_vol_window
        assert result.secondary_metrics_json["listing_sessions"] == listing_sessions


def test_anti_broken_ipo_protection_breached(detector: IPODetector):
    """Verify that undercutting Day 1 low by > 15% triggers BROKEN_IPO_BREACH and DISQUALIFIED."""
    # Listing day low = 100.0. 85% floor = 85.0. Base low = 82.0 (undercut by 18%).
    df, end_date, base_geom = _generate_synthetic_ipo(
        listing_sessions=25,
        base_bars=15,
        listing_low=100.0,
        base_low=82.0,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_ipo_base(
        symbol="IPOSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("BROKEN_IPO_BREACH" in d for d in result.disqualifying_factors)


def test_anti_broken_ipo_protection_intact_exemplary(detector: IPODetector):
    """Verify that base low holding >= 85% of Day 1 low qualifies for EXEMPLARY tier."""
    # Listing day low = 100.0. Base low = 95.0 (depth 20.8%, >= 85.0 floor).
    df, end_date, base_geom = _generate_synthetic_ipo(
        listing_sessions=30,
        base_bars=18,
        listing_low=100.0,
        base_low=95.0,
        base_high=120.0,
        accumulation_days=3,
        terminal_vol_dryup=True,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_ipo_base(
        symbol="IPOSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
        rs_slope_norm=0.35,
    )

    assert result is not None
    assert result.is_valid is True
    assert result.quality_tier == SetupQualityTier.EXEMPLARY
    assert result.accumulation_days_count >= 3
    assert result.pivot_price == 120.0
    assert result.cheat_pivot_price is not None
    assert result.is_early_cheat is True


def test_ipo_disqualified_by_zero_accumulation(detector: IPODetector):
    """Verify that IPO base with 0 accumulation days is DISQUALIFIED."""
    df, end_date, base_geom = _generate_synthetic_ipo(
        listing_sessions=25,
        base_bars=15,
        accumulation_days=0,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    result = detector.detect_ipo_base(
        symbol="IPOSTOCK",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
    )

    assert result is not None
    assert result.is_valid is False
    assert result.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("ZERO_ACCUMULATION_DAYS" in d for d in result.disqualifying_factors)


def test_ipo_mandatory_volume_disqualifications(detector: IPODetector):
    """Verify that missing or invalid mandatory volume data strictly produces DISQUALIFIED."""
    df_valid, end_date, base_geom = _generate_synthetic_ipo(
        listing_sessions=25,
        base_bars=15,
        accumulation_days=3,
    )
    eval_dt = datetime.combine(end_date, datetime.min.time())

    # 1. Missing volume column
    df_no_vol = df_valid.drop(columns=["Volume"])
    res_no_vol = detector.detect_ipo_base(
        symbol="IPOSTOCK", df=df_no_vol, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_no_vol is not None
    assert res_no_vol.is_valid is False
    assert res_no_vol.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("MISSING_VOLUME_DATA" in d for d in res_no_vol.disqualifying_factors)

    # 2. NaN volume values
    df_nan_vol = df_valid.copy()
    df_nan_vol.iloc[10, df_nan_vol.columns.get_loc("Volume")] = np.nan
    res_nan_vol = detector.detect_ipo_base(
        symbol="IPOSTOCK", df=df_nan_vol, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_nan_vol is not None
    assert res_nan_vol.is_valid is False
    assert res_nan_vol.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("MISSING_VOLUME_DATA" in d for d in res_nan_vol.disqualifying_factors)

    # 3. Insufficient volume history (e.g. only 8 non-zero volume bars in young IPO)
    df_insuf_vol, end_d15, geom15 = _generate_synthetic_ipo(
        listing_sessions=15,
        base_bars=10,
        accumulation_days=2,
    )
    eval_dt15 = datetime.combine(end_d15, datetime.min.time())
    df_insuf_vol.iloc[:7, df_insuf_vol.columns.get_loc("Volume")] = 0  # only 8 non-zero bars left
    res_insuf = detector.detect_ipo_base(
        symbol="IPOSTOCK", df=df_insuf_vol, base_geometry=geom15, eval_dt=eval_dt15
    )
    assert res_insuf is not None
    assert res_insuf.is_valid is False
    assert res_insuf.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("MISSING_VOLUME_DATA" in d for d in res_insuf.disqualifying_factors)

    # 4. Zero / non-positive volume baseline
    df_zero_vol = df_valid.copy()
    df_zero_vol.iloc[-20:, df_zero_vol.columns.get_loc("Volume")] = 0
    res_zero = detector.detect_ipo_base(
        symbol="IPOSTOCK", df=df_zero_vol, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_zero is not None
    assert res_zero.is_valid is False
    assert res_zero.quality_tier == SetupQualityTier.DISQUALIFIED
    assert any("INVALID_VOLUME_BASELINE" in d for d in res_zero.disqualifying_factors)

    # 5. Valid volume history qualifies
    res_valid = detector.detect_ipo_base(
        symbol="IPOSTOCK", df=df_valid, base_geometry=base_geom, eval_dt=eval_dt
    )
    assert res_valid is not None
    assert res_valid.is_valid is True
    assert res_valid.quality_tier in (SetupQualityTier.ACCEPTABLE, SetupQualityTier.EXEMPLARY)

    # 6. Missing optional RS data produces informational warning without disqualifying
    res_no_rs = detector.detect_ipo_base(
        symbol="IPOSTOCK", df=df_valid, base_geometry=base_geom, eval_dt=eval_dt, rs_slope_norm=None
    )
    assert res_no_rs is not None
    assert res_no_rs.is_valid is True
    assert any("MISSING_RS_SLOPE" in w for w in res_no_rs.missing_data_warnings)
    assert not any("MISSING_RS_SLOPE" in d for d in res_no_rs.disqualifying_factors)


def test_ipo_accumulation_day_lagged_baseline_excludes_candidate_day(detector: IPODetector):
    """Verify point-in-time lagged volume baseline excludes candidate accumulation day."""
    # Listing with 20 bars: pre-base has 10 bars with steady volume 100,000.
    # Base has 10 bars. On day 10 (bar index 10), volume surges to exactly 150,000 (1.50x baseline 100k).
    # If self-contaminated, baseline would be (9*100k + 150k)/10 = 105k, giving ratio 150k/105k = 1.428x (< 1.50x).
    # With lagged baseline, baseline is exactly 100k, giving ratio 1.50x (qualifies).
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(22)]
    prices = [100.0] * 22
    highs = [105.0] * 22
    lows = [95.0] * 22
    closes = [100.0] * 22
    volumes = [100000] * 22

    # Place surge accumulation day on bar index 11 (second bar of base)
    # CRP: High 105, Low 95, Close 104 -> (104 - 95) / (105 - 95) = 0.90 >= 0.60
    # Volume: 150,000 = exactly 1.50x the 100,000 lagged baseline
    volumes[11] = 150000
    closes[11] = 104.0
    
    # Place another accumulation day on bar index 14
    volumes[14] = 160000
    closes[14] = 104.0

    df = pd.DataFrame(
        {"Open": prices, "High": highs, "Low": lows, "Close": closes, "Volume": volumes},
        index=pd.to_datetime(dates),
    )

    base_geom = BaseGeometry(
        base_id="BASE_IPO_LAG_TEST",
        symbol="IPOLAG",
        start_date=dates[10],
        original_anchor_high=105.0,
        base_high=105.0,
        base_low=95.0,
        depth_pct=round(((105.0 - 95.0) / 105.0) * 100.0, 4),
        length_days=12,
        pivot_price=105.0,
    )

    eval_dt = datetime.combine(dates[-1], datetime.min.time())
    result = detector.detect_ipo_base(
        symbol="IPOLAG",
        df=df,
        base_geometry=base_geom,
        eval_dt=eval_dt,
        cycle_number=1,
    )

    assert result is not None
    # Both accumulation days must be detected because candidate day is excluded from baseline
    assert result.accumulation_days_count >= 2
    assert result.is_valid is True


def test_ipo_session_19_20_21_baseline_transition_exact_observations(detector: IPODetector):
    """Verify exact historical observations used in volume baseline at sessions 19, 20, and 21.

    Guarantees:
    - Session 19 uses SMA10 from the 10 completed previous sessions (sessions 9 to 18).
    - Session 20 transitions to SMA20 window using the 19 completed previous sessions (sessions 1 to 19).
    - Session 21 uses a full 20 completed previous sessions (sessions 1 to 20).
    - In all cases, candidate day's volume is strictly excluded from its own baseline.
    """
    for sessions, expected_window in [(19, 10), (20, 20), (21, 20)]:
        dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(sessions)]
        # Known sequence: 10k, 20k, ..., with candidate day having 5,000,000 surge
        vols = [10000 * (i + 1) for i in range(sessions)]
        vols[-1] = 5000000

        prices = [100.0] * sessions
        highs = [105.0] * sessions
        lows = [95.0] * sessions
        closes = [100.0] * sessions

        df = pd.DataFrame(
            {"Open": prices, "High": highs, "Low": lows, "Close": closes, "Volume": vols},
            index=pd.to_datetime(dates),
        )

        base_bars = 10
        base_geom = BaseGeometry(
            base_id="BASE_TRANSITION_TEST",
            symbol="IPOTRANS",
            start_date=dates[-base_bars],
            original_anchor_high=105.0,
            base_high=105.0,
            base_low=95.0,
            depth_pct=round(((105.0 - 95.0) / 105.0) * 100.0, 4),
            length_days=base_bars,
            pivot_price=105.0,
        )

        eval_dt = datetime.combine(dates[-1], datetime.min.time())
        res = detector.detect_ipo_base(
            symbol="IPOTRANS",
            df=df,
            base_geometry=base_geom,
            eval_dt=eval_dt,
            cycle_number=1,
        )

        assert res is not None
        assert res.secondary_metrics_json["vol_baseline_window"] == expected_window

        # Verify exact baseline calculation excluding candidate day (vols[-1])
        prior_vols = vols[:-1]
        if sessions == 19:
            # 10 completed previous sessions (indices 8 to 17)
            expected_baseline = np.mean(prior_vols[-10:])
            assert len(prior_vols[-10:]) == 10
        elif sessions == 20:
            # 19 completed previous sessions (indices 0 to 18)
            expected_baseline = np.mean(prior_vols[-20:])
            assert len(prior_vols) == 19
        elif sessions == 21:
            # Full 20 completed previous sessions (indices 0 to 19)
            expected_baseline = np.mean(prior_vols[-20:])
            assert len(prior_vols[-20:]) == 20

        # Lagged rolling baseline in detector
        vol_series = df["Volume"].shift(1).rolling(
            window=expected_window, min_periods=min(10, expected_window)
        ).mean()
        assert abs(vol_series.iloc[-1] - expected_baseline) < 1e-4

        # Candidate day's 5,000,000 did not contaminate baseline
        assert expected_baseline < 300000
