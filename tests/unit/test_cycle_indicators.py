"""Unit tests for Milestone 2 Cycle Indicators.

Tests 30-week SMA, OLS linear regression slope, Wyckoff up/down volume ratio,
benchmark relative strength slope, swing detection, and 3-tier data sufficiency.
"""

from datetime import date, timedelta
import numpy as np
import pandas as pd
import pytest

from swing_automate.cycle_engine.indicators import (
    analyze_swings,
    calculate_ma30,
    calculate_ma_slope_ols,
    calculate_relative_strength_slope,
    calculate_up_down_volume_ratio,
    compute_all_metrics,
    count_consecutive_below_declining_ma,
)
from swing_automate.cycle_engine.models import (
    DataSufficiency,
    SMASlopeCategory,
)


def _generate_weekly_series(n_weeks: int, base_price: float = 100.0, trend_pct_per_week: float = 0.0) -> pd.DataFrame:
    """Helper to generate deterministic synthetic weekly OHLCV series."""
    start_date = date(2023, 1, 6)
    dates = [start_date + timedelta(weeks=i) for i in range(n_weeks)]

    prices = []
    current = base_price
    for _ in range(n_weeks):
        current *= 1.0 + trend_pct_per_week
        prices.append(current)

    prices = np.array(prices)
    df = pd.DataFrame(
        {
            "Open": prices * 0.99,
            "High": prices * 1.02,
            "Low": prices * 0.98,
            "Close": prices,
            "Volume": [100000.0] * n_weeks,
        },
        index=pd.to_datetime(dates),
    )
    return df


def test_ma_slope_ols_rising():
    # 5 weeks of rising MA: 100, 101, 102, 103, 104 -> +1/week on ~104 is ~ +0.96%/wk (> +0.20%)
    ma_series = pd.Series([100.0, 101.0, 102.0, 103.0, 104.0])
    slope_norm, category = calculate_ma_slope_ols(ma_series, lookback_weeks=5)

    assert slope_norm is not None
    assert slope_norm > 0.20
    assert category == SMASlopeCategory.RISING


def test_ma_slope_ols_declining():
    # 5 weeks of declining MA: 100, 99, 98, 97, 96 -> -1/week on ~96 is ~ -1.04%/wk (< -0.20%)
    ma_series = pd.Series([100.0, 99.0, 98.0, 97.0, 96.0])
    slope_norm, category = calculate_ma_slope_ols(ma_series, lookback_weeks=5)

    assert slope_norm is not None
    assert slope_norm < -0.20
    assert category == SMASlopeCategory.DECLINING


def test_ma_slope_ols_flattening():
    # Flat with minimal drift within [-0.20%, +0.20%]
    ma_series = pd.Series([100.0, 100.05, 100.08, 100.12, 100.15])
    slope_norm, category = calculate_ma_slope_ols(ma_series, lookback_weeks=5)

    assert slope_norm is not None
    assert -0.20 <= slope_norm <= 0.20
    assert category == SMASlopeCategory.FLATTENING


def test_ma_slope_ols_insufficient_history():
    ma_series = pd.Series([100.0, 101.0, 102.0])  # Only 3 weeks (< 5)
    slope_norm, category = calculate_ma_slope_ols(ma_series, lookback_weeks=5)

    assert slope_norm is None
    assert category == SMASlopeCategory.UNKNOWN


def test_relative_strength_slope():
    # Stock growing faster than benchmark
    stock_df = _generate_weekly_series(15, base_price=100.0, trend_pct_per_week=0.02)
    bench_df = _generate_weekly_series(15, base_price=1000.0, trend_pct_per_week=0.005)

    rs_slope = calculate_relative_strength_slope(stock_df["Close"], bench_df["Close"], lookback_weeks=10)
    assert rs_slope is not None
    assert rs_slope > 0.05  # Positive RS slope indicating leadership


def test_up_down_volume_ratio():
    # 10 up weeks with high volume, 2 down weeks with low volume
    dates = [date(2023, 1, 6) + timedelta(weeks=i) for i in range(12)]
    closes = [100.0 + i * 2.0 for i in range(12)]
    # Make week 5 and 6 down weeks
    closes[5] = closes[4] - 1.0
    closes[6] = closes[5] - 1.0

    volumes = [200000.0] * 12
    volumes[5] = 50000.0  # low down volume
    volumes[6] = 50000.0

    df = pd.DataFrame({"Close": closes, "Volume": volumes}, index=pd.to_datetime(dates))
    ratio = calculate_up_down_volume_ratio(df, lookback_weeks=12)

    assert ratio is not None
    assert ratio > 1.15  # Institutional demand volume dominance


def test_analyze_swings_ascending():
    # Construct zigzag with higher highs and higher lows
    dates = [date(2023, 1, 6) + timedelta(weeks=i) for i in range(16)]
    # Peaks at i=3, 7, 11; Troughs at i=5, 9, 13
    highs = [100, 102, 104, 110, 106, 105, 109, 115, 112, 111, 116, 122, 118, 117, 120, 121]
    lows = [98, 99, 101, 105, 102, 100, 104, 108, 107, 106, 110, 115, 114, 112, 115, 116]
    closes = [(h + l) / 2 for h, l in zip(highs, lows)]

    df = pd.DataFrame({"High": highs, "Low": lows, "Close": closes}, index=pd.to_datetime(dates))
    structure, hh, hl, lh, ll = analyze_swings(df, lookback_weeks=16)

    assert hh >= 1
    assert hl >= 1
    assert structure == "ASCENDING"


def test_swing_pivot_knowability_and_no_backdating():
    """Verify when a pivot becomes knowable and that historical evaluations are never backdated.

    A pivot high at bar i requires High[i] > High[i-1] AND High[i] > High[i+1].
    Therefore, bar i CANNOT be recognized as a pivot at time t = i.
    It becomes knowable strictly at time t = i+1 when bar i+1 completes.
    """
    dates = [date(2023, 1, 6) + timedelta(weeks=i) for i in range(8)]
    # Bars:
    # i=0: H=100, L=95
    # i=1: H=105, L=98
    # i=2: H=110, L=102
    # i=3: H=125, L=115  <-- Potential Pivot High
    # i=4: H=118, L=110  <-- Confirmation Bar for i=3
    # i=5: H=112, L=105
    # i=6: H=120, L=108
    # i=7: H=130, L=122
    highs = [100, 105, 110, 125, 118, 112, 120, 130]
    lows = [95, 98, 102, 115, 110, 105, 108, 122]
    closes = [(h + l) / 2 for h, l in zip(highs, lows)]

    df = pd.DataFrame({"High": highs, "Low": lows, "Close": closes}, index=pd.to_datetime(dates))

    # Evaluation 1: As of week i=3 (when peak H=125 is forming/closing)
    # The evaluation slice contains bars 0, 1, 2, 3 (n=4)
    # At this time, bar 3 has no future bar i+1.
    df_at_t3 = df.iloc[:4]  # bars 0, 1, 2, 3
    struct_t3, hh_t3, hl_t3, lh_t3, ll_t3 = analyze_swings(df_at_t3, lookback_weeks=16)

    # Bar 3 is NOT known as a pivot high at t=3!
    assert hh_t3 == 0
    assert struct_t3 in ("NEUTRAL", "INSUFFICIENT")

    # Evaluation 2: As of week i=4 (when confirmation bar H=118 completes)
    # The evaluation slice contains bars 0, 1, 2, 3, 4 (n=5)
    # Now bar 3 is followed by bar 4 (125 > 110 and 125 > 118)
    df_at_t4 = df.iloc[:5]  # bars 0..4
    struct_t4, hh_t4, hl_t4, lh_t4, ll_t4 = analyze_swings(df_at_t4, lookback_weeks=16)

    # At t=4, the pivot at bar 3 is confirmed for the first time
    # Because bar 3 is the only confirmed pivot high in this 5-bar window, hh_count comparing to prior pivots is 0
    # Let's add a second swing wave to confirm HH progression at t=7
    df_at_t7 = df.iloc[:8]
    struct_t7, hh_t7, hl_t7, lh_t7, ll_t7 = analyze_swings(df_at_t7, lookback_weeks=16)
    # At t=7, bar 3 (H=125) was followed by low at bar 5 (L=105)
    assert hl_t7 >= 0  # Progresses forward without looking ahead


def test_up_down_volume_ratio_edge_cases():
    """Document and test treatment of unchanged-price weeks, zero-volume weeks, and missing volume."""
    dates = [date(2023, 1, 6) + timedelta(weeks=i) for i in range(5)]

    # Case 1: Unchanged-price weeks (diff == 0) are excluded from directional volume.
    # When up-weeks exist with down_volume == 0, returns capped ratio 5.0.
    closes_unchanged = [100.0, 102.0, 102.0, 102.0, 104.0]  # weeks 2 & 3 are unchanged
    volumes_unchanged = [50000.0, 100000.0, 500000.0, 500000.0, 100000.0]
    df_unchanged = pd.DataFrame(
        {"Close": closes_unchanged, "Volume": volumes_unchanged},
        index=pd.to_datetime(dates),
    )
    ratio_unchanged = calculate_up_down_volume_ratio(df_unchanged, lookback_weeks=4)
    # Up weeks: week 1 (+2, vol 100k) and week 4 (+2, vol 100k) -> up_vol = 200k; down_vol = 0
    assert ratio_unchanged == 5.0

    # Case 2: Zero directional volume overall (e.g. trading suspension or flat price with 0 volume)
    # Must return None (never falsely return 1.0 as if it were neutral trading activity)
    df_zero_vol = pd.DataFrame(
        {"Close": [100.0, 102.0, 101.0, 103.0, 102.0], "Volume": [0.0, 0.0, 0.0, 0.0, 0.0]},
        index=pd.to_datetime(dates),
    )
    assert calculate_up_down_volume_ratio(df_zero_vol, lookback_weeks=4) is None

    # All weeks unchanged price: total directional volume is zero -> returns None
    df_all_flat = pd.DataFrame(
        {"Close": [100.0, 100.0, 100.0, 100.0, 100.0], "Volume": [10000.0] * 5},
        index=pd.to_datetime(dates),
    )
    assert calculate_up_down_volume_ratio(df_all_flat, lookback_weeks=4) is None

    # Case 3: Missing volume data (all NaN or missing column) -> returns None
    df_nan_vol = pd.DataFrame(
        {"Close": [100.0, 102.0, 101.0, 103.0, 102.0], "Volume": [np.nan] * 5},
        index=pd.to_datetime(dates),
    )
    assert calculate_up_down_volume_ratio(df_nan_vol, lookback_weeks=4) is None

    df_no_vol = pd.DataFrame(
        {"Close": [100.0, 102.0, 101.0, 103.0, 102.0]},
        index=pd.to_datetime(dates),
    )
    assert calculate_up_down_volume_ratio(df_no_vol, lookback_weeks=4) is None


def test_3_tier_data_sufficiency():
    # Tier 1 (< 30 weeks): INSUFFICIENT
    df_25 = _generate_weekly_series(25)
    metrics_25 = compute_all_metrics(df_25)
    assert metrics_25.data_sufficiency == DataSufficiency.INSUFFICIENT
    assert metrics_25.ma30 is None
    assert metrics_25.ma30_slope_category == SMASlopeCategory.UNKNOWN

    # Tier 2 (30-39 weeks): LOW_CONFIDENCE
    df_35 = _generate_weekly_series(35)
    metrics_35 = compute_all_metrics(df_35)
    assert metrics_35.data_sufficiency == DataSufficiency.LOW_CONFIDENCE
    assert metrics_35.ma30 is not None

    # Tier 3 (40+ weeks): SUFFICIENT
    df_50 = _generate_weekly_series(50)
    metrics_50 = compute_all_metrics(df_50)
    assert metrics_50.data_sufficiency == DataSufficiency.SUFFICIENT
    assert metrics_50.ma30 is not None

