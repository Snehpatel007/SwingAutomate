"""Quantitative indicators for Milestone 2 Cycle Lifecycle Engine.

Computes 30-week SMA, OLS linear regression slope, Wyckoff up/down volume ratio,
benchmark relative strength slope, and weekly swing structure strictly without look-ahead bias.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Optional, Tuple

import numpy as np
import pandas as pd

from swing_automate.cycle_engine.models import (
    CycleMetrics,
    DataSufficiency,
    SMASlopeCategory,
)

logger = logging.getLogger(__name__)


def calculate_ma30(series: pd.Series) -> pd.Series:
    """Calculate 30-period rolling simple moving average."""
    return series.rolling(window=30, min_periods=30).mean()


def calculate_ma_slope_ols(
    ma_series: pd.Series,
    lookback_weeks: int = 5,
    rising_threshold: float = 0.20,
    declining_threshold: float = -0.20,
) -> Tuple[Optional[float], SMASlopeCategory]:
    """Calculate normalized slope (% / week) of moving average via OLS linear regression.

    Args:
        ma_series: Series of 30-week SMA values.
        lookback_weeks: Number of weekly points for linear regression (default 5, valid 4-6).
        rising_threshold: Percentage slope boundary for RISING category (default +0.20%).
        declining_threshold: Percentage slope boundary for DECLINING category (default -0.20%).

    Returns:
        Tuple of (normalized_slope_pct_per_week, SMASlopeCategory).
    """
    if lookback_weeks < 2:
        raise ValueError(f"lookback_weeks must be >= 2, got {lookback_weeks}")

    valid_vals = ma_series.dropna().tail(lookback_weeks)
    if len(valid_vals) < lookback_weeks:
        return None, SMASlopeCategory.UNKNOWN

    y = valid_vals.values.astype(float)
    current_ma = y[-1]
    if current_ma <= 0 or np.isnan(current_ma):
        return None, SMASlopeCategory.UNKNOWN

    k = len(y)
    x = np.arange(k, dtype=float)

    # OLS linear regression slope: beta = (k*sum(xy) - sum(x)*sum(y)) / (k*sum(x^2) - (sum(x))^2)
    sum_x = np.sum(x)
    sum_y = np.sum(y)
    sum_xy = np.sum(x * y)
    sum_x2 = np.sum(x * x)

    denom = k * sum_x2 - (sum_x * sum_x)
    if denom == 0:
        return 0.0, SMASlopeCategory.FLATTENING

    beta = (k * sum_xy - sum_x * sum_y) / denom

    # Normalize as % change per week against the current 30-week SMA
    norm_slope = (beta / current_ma) * 100.0

    if norm_slope > rising_threshold:
        category = SMASlopeCategory.RISING
    elif norm_slope < declining_threshold:
        category = SMASlopeCategory.DECLINING
    else:
        category = SMASlopeCategory.FLATTENING

    return float(norm_slope), category


def calculate_relative_strength_slope(
    stock_closes: pd.Series,
    benchmark_closes: pd.Series,
    lookback_weeks: int = 10,
) -> Optional[float]:
    """Calculate relative strength slope (% / week) versus benchmark over N weeks.

    R_t = Close_stock,t / Close_benchmark,t
    RS_slope = ((R_t - R_t-N) / (N * R_t-N)) * 100%
    """
    if lookback_weeks <= 0:
        return None

    # Align on common index
    common_idx = stock_closes.dropna().index.intersection(benchmark_closes.dropna().index)
    if len(common_idx) < lookback_weeks + 1:
        return None

    aligned_stock = stock_closes.loc[common_idx].tail(lookback_weeks + 1)
    aligned_bench = benchmark_closes.loc[common_idx].tail(lookback_weeks + 1)

    r_series = aligned_stock / aligned_bench
    r_current = r_series.iloc[-1]
    r_past = r_series.iloc[0]

    if r_past <= 0 or np.isnan(r_past) or np.isnan(r_current):
        return None

    rs_slope = ((r_current - r_past) / (lookback_weeks * r_past)) * 100.0
    return float(rs_slope)


def calculate_up_down_volume_ratio(
    weekly_df: pd.DataFrame,
    lookback_weeks: int = 12,
) -> Optional[float]:
    """Calculate Wyckoff up/down volume ratio over recent N completed weeks.

    V_U/D = sum(Volume on up-weeks) / sum(Volume on down-weeks)

    Edge-Case Treatment:
    - Unchanged-price weeks (Close_t == Close_{t-1}): Treated as neutral/churn and excluded
      from both up and down sums so non-advancing volume does not distort accumulation scores.
    - Zero-volume down-weeks: If down_volume == 0 and up_volume > 0, returns 5.0 (capped max ratio).
    - Zero-volume overall: If both up_volume == 0 and down_volume == 0, returns 1.0 (neutral).
    - Missing volume data: If 'Volume' column is missing or all NaN, returns None.
    """
    if len(weekly_df) < 2 or "Close" not in weekly_df.columns or "Volume" not in weekly_df.columns:
        return None

    window = weekly_df.tail(lookback_weeks + 1).copy()
    if len(window) < 2:
        return None

    vol_series = window["Volume"].dropna()
    if len(vol_series) < 2 or vol_series.isna().all():
        return None

    price_diff = window["Close"].diff().iloc[1:]
    volumes = window["Volume"].iloc[1:]

    # Filter out any NaN entries
    valid_mask = (~price_diff.isna()) & (~volumes.isna())
    price_diff = price_diff[valid_mask]
    volumes = volumes[valid_mask]

    if len(volumes) == 0:
        return None

    # Strict separation: up-weeks (diff > 0), down-weeks (diff < 0), unchanged (diff == 0 excluded)
    up_volume = float(volumes[price_diff > 0].sum())
    down_volume = float(volumes[price_diff < 0].sum())

    # When total directional volume is zero (e.g. all prices unchanged, or zero traded volume),
    # return None to explicitly denote missing/insufficient directional evidence (never return 1.0).
    if (up_volume + down_volume) == 0.0:
        return None

    if down_volume == 0.0:
        return 5.0  # Cap ratio when zero down-volume occurs with positive up-volume

    if up_volume == 0.0:
        return 0.0

    return float(up_volume / down_volume)


def analyze_swings(
    weekly_df: pd.DataFrame,
    lookback_weeks: int = 16,
) -> Tuple[str, int, int, int, int]:
    """Analyze weekly swing highs and lows using 3-bar pivots strictly without look-ahead.

    Pivot High at bar i: High[i] > High[i-1] and High[i] > High[i+1], with i+1 <= current bar t.
    Pivot Low at bar i: Low[i] < Low[i-1] and Low[i] < Low[i+1], with i+1 <= current bar t.

    Returns:
        (structure_label, higher_highs, higher_lows, lower_highs, lower_lows)
    """
    if len(weekly_df) < 5 or "High" not in weekly_df.columns or "Low" not in weekly_df.columns:
        return "INSUFFICIENT", 0, 0, 0, 0

    window = weekly_df.tail(lookback_weeks)
    if len(window) < 5:
        return "INSUFFICIENT", 0, 0, 0, 0

    highs = window["High"].values
    lows = window["Low"].values
    n = len(window)

    swing_highs = []
    swing_lows = []

    # Look-ahead safe: bar i must be followed by bar i+1 within window (i+1 < n)
    for i in range(1, n - 1):
        if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]:
            swing_highs.append(highs[i])
        if lows[i] < lows[i - 1] and lows[i] < lows[i + 1]:
            swing_lows.append(lows[i])

    hh_count = 0
    lh_count = 0
    for j in range(1, len(swing_highs)):
        if swing_highs[j] > swing_highs[j - 1]:
            hh_count += 1
        elif swing_highs[j] < swing_highs[j - 1]:
            lh_count += 1

    hl_count = 0
    ll_count = 0
    for j in range(1, len(swing_lows)):
        if swing_lows[j] > swing_lows[j - 1]:
            hl_count += 1
        elif swing_lows[j] < swing_lows[j - 1]:
            ll_count += 1

    if (hh_count + hl_count) > (lh_count + ll_count) and (hh_count >= 1 or hl_count >= 1):
        structure = "ASCENDING"
    elif (lh_count + ll_count) > (hh_count + hl_count) and (lh_count >= 1 or ll_count >= 1):
        structure = "DESCENDING"
    else:
        structure = "NEUTRAL"

    return structure, hh_count, hl_count, lh_count, ll_count


def count_consecutive_below_declining_ma(
    weekly_df: pd.DataFrame,
    ma_series: pd.Series,
    lookback_weeks: int = 5,
    declining_threshold: float = -0.20,
) -> int:
    """Count consecutive completed weeks ending at latest bar where Close < MA30 and MA30 is declining.

    Strictly look-ahead free: evaluates past bars sequentially backwards.
    """
    if len(weekly_df) == 0 or len(ma_series) == 0:
        return 0

    closes = weekly_df["Close"].values
    mas = ma_series.values
    n = len(closes)

    count = 0
    for idx in range(n - 1, -1, -1):
        if idx < 0 or idx >= len(mas) or np.isnan(mas[idx]) or mas[idx] <= 0:
            break

        close_i = closes[idx]
        ma_i = mas[idx]

        # Condition 1: Close < MA30
        if close_i >= ma_i:
            break

        # Condition 2: MA30 is declining at this historical point
        if idx < lookback_weeks - 1:
            break

        y = mas[idx - lookback_weeks + 1 : idx + 1]
        if np.any(np.isnan(y)):
            break

        k = len(y)
        x = np.arange(k, dtype=float)
        sum_x = np.sum(x)
        sum_y = np.sum(y)
        sum_xy = np.sum(x * y)
        sum_x2 = np.sum(x * x)
        denom = k * sum_x2 - (sum_x * sum_x)
        if denom == 0:
            break

        beta = (k * sum_xy - sum_x * sum_y) / denom
        norm_slope = (beta / y[-1]) * 100.0

        if norm_slope < declining_threshold:
            count += 1
        else:
            break

    return count


def compute_all_metrics(
    stock_weekly_df: pd.DataFrame,
    benchmark_weekly_df: Optional[pd.DataFrame] = None,
    slope_lookback_weeks: int = 5,
    rising_threshold: float = 0.20,
    declining_threshold: float = -0.20,
) -> CycleMetrics:
    """Compute all quantitative indicators and assess 3-tier data sufficiency.

    Data Sufficiency Tiers:
    - Tier 1 (< 30 weeks): INSUFFICIENT -> strictly UNKNOWN
    - Tier 2 (30-39 weeks): LOW_CONFIDENCE -> provisional phase (conf <= 0.50, is_confirmed = False)
    - Tier 3 (40+ weeks): SUFFICIENT -> eligible for full normal classification
    """
    n_candles = len(stock_weekly_df)
    latest_date = (
        stock_weekly_df.index[-1].date()
        if hasattr(stock_weekly_df.index[-1], "date")
        else date.today()
    )
    latest_close = float(stock_weekly_df["Close"].iloc[-1]) if n_candles > 0 else 0.0

    # Determine 3-tier sufficiency
    if n_candles < 30:
        sufficiency = DataSufficiency.INSUFFICIENT
    elif n_candles < 40:
        sufficiency = DataSufficiency.LOW_CONFIDENCE
    else:
        sufficiency = DataSufficiency.SUFFICIENT

    if sufficiency == DataSufficiency.INSUFFICIENT:
        return CycleMetrics(
            as_of_date=latest_date,
            close_price=latest_close,
            weekly_candles_count=n_candles,
            data_sufficiency=sufficiency,
        )

    # 30-week SMA
    ma30_series = calculate_ma30(stock_weekly_df["Close"])
    current_ma30 = float(ma30_series.iloc[-1]) if not np.isnan(ma30_series.iloc[-1]) else None

    # OLS Slope
    norm_slope, slope_cat = calculate_ma_slope_ols(
        ma30_series,
        lookback_weeks=slope_lookback_weeks,
        rising_threshold=rising_threshold,
        declining_threshold=declining_threshold,
    )

    # Price to MA30 ratio
    price_to_ma = (latest_close / current_ma30) if current_ma30 and current_ma30 > 0 else None

    # Relative Strength slope vs Benchmark
    rs_slope = None
    if benchmark_weekly_df is not None and len(benchmark_weekly_df) > 0:
        rs_slope = calculate_relative_strength_slope(
            stock_weekly_df["Close"],
            benchmark_weekly_df["Close"],
            lookback_weeks=10,
        )

    # Wyckoff Up/Down volume ratio
    ud_vol = calculate_up_down_volume_ratio(stock_weekly_df, lookback_weeks=12)

    # Swing structure
    structure, hh, hl, lh, ll = analyze_swings(stock_weekly_df, lookback_weeks=16)

    # Consecutive weeks below declining MA30
    consec_below = count_consecutive_below_declining_ma(
        stock_weekly_df,
        ma30_series,
        lookback_weeks=slope_lookback_weeks,
        declining_threshold=declining_threshold,
    )

    # 52-week High Drawdown
    high_52w = stock_weekly_df["High"].tail(52).max() if "High" in stock_weekly_df.columns else latest_close
    drawdown = ((high_52w - latest_close) / high_52w) if high_52w and high_52w > 0 else 0.0

    return CycleMetrics(
        as_of_date=latest_date,
        close_price=latest_close,
        weekly_candles_count=n_candles,
        data_sufficiency=sufficiency,
        ma30=current_ma30,
        ma30_slope_norm=norm_slope,
        ma30_slope_category=slope_cat,
        price_to_ma30_ratio=price_to_ma,
        rs_slope=rs_slope,
        up_down_volume_ratio=ud_vol,
        swing_structure=structure,
        higher_highs=hh,
        higher_lows=hl,
        lower_highs=lh,
        lower_lows=ll,
        consecutive_weeks_below_declining_ma30=consec_below,
        drawdown_from_52w_high=float(drawdown),
    )

