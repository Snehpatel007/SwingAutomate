"""High-Precision Pole & Flag (Bull Flag / High & Tight Flag) Detector for Milestone 4.

Evaluates institutional impulse runup (The Pole) and subsequent tight consolidation (The Flag)
using normalized OLS linear regression slope, volume surge verification, and flag-to-pole
volume exhaustion ratios.
"""

from __future__ import annotations

from datetime import date, datetime
import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.models import (
    BaseGeometry,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)

logger = logging.getLogger(__name__)


class FlagDetector:
    """Specialized detector for Bull Flag and High & Tight Flag continuation patterns."""

    def __init__(self, config: Optional[SetupEngineConfig] = None):
        self.config = config or SetupEngineConfig()

    def detect_flag(
        self,
        symbol: str,
        df: pd.DataFrame,
        base_geometry: BaseGeometry,
        eval_dt: datetime,
        cycle_number: int = 1,
        rs_slope_norm: Optional[float] = None,
        benchmark_relative_strength: str = "UNKNOWN",
    ) -> Optional[SetupPatternResult]:
        """Evaluate OHLCV series for Pole & Flag pattern.

        Args:
            symbol: Stock symbol.
            df: Daily OHLCV series up to evaluation date.
            base_geometry: Active macro base geometry from Milestone 3.
            eval_dt: Evaluation datetime.
            cycle_number: Active macro cycle number from Milestone 2.
            rs_slope_norm: Normalized 30-week relative strength slope (%/week).
            benchmark_relative_strength: Qualitative RS category.

        Returns:
            SetupPatternResult if candidate structure is evaluated, or None if insufficient history.
        """
        as_of_date = eval_dt.date()
        clean_df = self._standardize_df(df, as_of_date)
        if len(clean_df) < 15:
            return None

        setup_id = f"SETUP_{symbol}_{base_geometry.base_id}"
        flag_start_date = base_geometry.start_date
        flag_df = clean_df.loc[flag_start_date:as_of_date]

        if len(flag_df) < self.config.flag_duration_min:
            return None

        # 1. Mandatory Data Verification
        missing_data_warnings = []
        is_volume_sufficient = len(clean_df) >= 20
        has_negative_volume = (clean_df["Volume"] < 0).any()
        has_zero_volume_history = (clean_df["Volume"].tail(20) <= 0).all() if is_volume_sufficient else True

        if not is_volume_sufficient:
            missing_data_warnings.append("MISSING_VOLUME_DATA: History < 20 sessions")
        if has_negative_volume or has_zero_volume_history:
            missing_data_warnings.append("MISSING_VOLUME_DATA: Non-positive volume in lookback")

        # 2. Identify Pole Preceding the Flag
        # Flag starts at base_geometry.start_date (anchor high of base).
        # Pole is the advance leading up to anchor high.
        pre_flag_df = clean_df.loc[:flag_start_date]
        pole_info = self._analyze_pole(pre_flag_df, clean_df)

        pole_advance_pct = pole_info["pole_advance_pct"]
        pole_length_days = pole_info["pole_length_days"]
        pole_volume_spikes = pole_info["pole_volume_spikes"]
        pole_mean_volume = pole_info["pole_mean_volume"]

        # 3. Analyze Flag Consolidation
        flag_length_days = len(flag_df)
        flag_high = float(flag_df["High"].max())
        flag_low = float(flag_df["Low"].min())
        flag_depth_pct = round(((flag_high - flag_low) / flag_high) * 100.0, 4) if flag_high > 0 else 99.0
        flag_mean_volume = float(flag_df["Volume"].mean())

        # Normalized linear regression slope through flag closes
        flag_slope_norm = self._calculate_normalized_slope(flag_df["Close"])

        # Volume ratio: Mean Flag Vol / Mean Pole Vol
        flag_vol_ratio = (
            round(flag_mean_volume / pole_mean_volume, 4)
            if pole_mean_volume and pole_mean_volume > 0
            else 1.0
        )

        v_dry = self._calculate_volume_dryup(clean_df, as_of_date)

        # Actionable Pivot: Highest swing high or upper flag ceiling
        flag_pivot = base_geometry.pivot_price
        support_level = base_geometry.base_low * (1.0 - self.config.support_breakdown_buffer_pct / 100.0)
        trade_stop = flag_pivot * (1.0 - self.config.post_breakout_stop_pct / 100.0)

        supporting_factors: List[str] = []
        disqualifying_factors: List[str] = []

        if missing_data_warnings:
            disqualifying_factors.extend(missing_data_warnings)

        # 4. Check Pole Rules
        if pole_advance_pct < self.config.pole_min_advance_pct:
            disqualifying_factors.append(
                f"INSUFFICIENT_POLE_ADVANCE: {pole_advance_pct:.1f}% < min {self.config.pole_min_advance_pct}%"
            )
        else:
            supporting_factors.append(f"Strong impulse pole advance: +{pole_advance_pct:.1f}% in {pole_length_days}d")

        if pole_length_days < self.config.pole_min_duration:
            disqualifying_factors.append(
                f"INSUFFICIENT_POLE_DURATION: {pole_length_days}d < min {self.config.pole_min_duration}d"
            )
        elif pole_length_days > self.config.pole_max_duration:
            disqualifying_factors.append(
                f"EXCESSIVE_POLE_DURATION: {pole_length_days}d > max {self.config.pole_max_duration}d"
            )

        if pole_volume_spikes < self.config.pole_min_spike_days:
            disqualifying_factors.append(
                f"INSUFFICIENT_POLE_VOLUME_SPIKES: {pole_volume_spikes} < min {self.config.pole_min_spike_days}"
            )
        else:
            supporting_factors.append(f"Institutional volume surge verified: {pole_volume_spikes} spike days")

        # 5. Check Flag Rules
        if flag_length_days > self.config.flag_duration_max:
            disqualifying_factors.append(
                f"EXCESSIVE_FLAG_DURATION: {flag_length_days}d > max {self.config.flag_duration_max}d"
            )
        elif flag_length_days < self.config.flag_duration_min:
            disqualifying_factors.append(
                f"INSUFFICIENT_FLAG_DURATION: {flag_length_days}d < min {self.config.flag_duration_min}d"
            )
        else:
            supporting_factors.append(f"Orderly flag duration: {flag_length_days} sessions")

        if flag_depth_pct > self.config.flag_depth_max:
            disqualifying_factors.append(
                f"EXCESSIVE_FLAG_DEPTH: {flag_depth_pct:.1f}% > max {self.config.flag_depth_max}% (reclassifies as base)"
            )
        elif flag_depth_pct < self.config.flag_depth_min:
            disqualifying_factors.append(
                f"SHALLOW_FLAG_DEPTH: {flag_depth_pct:.1f}% < min {self.config.flag_depth_min}%"
            )
        else:
            supporting_factors.append(f"Tight flag depth: {flag_depth_pct:.1f}% <= {self.config.flag_depth_max}%")

        if flag_slope_norm > self.config.flag_max_slope:
            disqualifying_factors.append(
                f"WEDGING_FLAG_SLOPE: {flag_slope_norm:+.2f}%/d > ceiling {self.config.flag_max_slope:+.2f}%/d (upward wedging)"
            )
        elif flag_slope_norm < self.config.flag_min_slope:
            disqualifying_factors.append(
                f"CLIFF_FLAG_SLOPE: {flag_slope_norm:+.2f}%/d < floor {self.config.flag_min_slope:+.2f}%/d (excessive distribution)"
            )
        else:
            supporting_factors.append(f"Constructive flag channel drift: {flag_slope_norm:+.2f}%/day")

        if flag_vol_ratio > self.config.flag_to_pole_volume_ratio:
            disqualifying_factors.append(
                f"INSUFFICIENT_VOLUME_EXHAUSTION: Ratio {flag_vol_ratio:.2f} > max {self.config.flag_to_pole_volume_ratio:.2f}"
            )
        else:
            supporting_factors.append(f"Flag volume dried relative to pole: {flag_vol_ratio:.2f} <= {self.config.flag_to_pole_volume_ratio:.2f}")

        # 6. Mutually Exclusive Quality Tier Determination
        # Evaluation Order: DISQUALIFIED -> EXEMPLARY -> MARGINAL -> ACCEPTABLE
        is_disqualified = len(disqualifying_factors) > 0

        if is_disqualified:
            quality_tier = SetupQualityTier.DISQUALIFIED
            is_valid = False
        else:
            # EXEMPLARY:
            # - Pole advance >= +50%
            # - Pole volume spikes >= 3
            # - Flag depth <= 8.0%
            # - Slope in [-0.30%, 0.0%]/day
            # - Flag/pole volume <= 0.50
            # - RS slope rising (>= +0.20%/week)
            is_exemplary = (
                pole_advance_pct >= self.config.high_tight_flag_pole_pct
                and pole_volume_spikes >= 3
                and flag_depth_pct <= self.config.tight_flag_depth_max
                and -0.30 <= flag_slope_norm <= 0.0
                and flag_vol_ratio <= 0.50
                and rs_slope_norm is not None
                and rs_slope_norm >= self.config.rs_slope_rising_threshold
            )

            # MARGINAL:
            # - Flag depth in (14%, 18%]
            # - Flag/pole vol ratio in (0.65, 0.70]
            # - Pole advance in [30%, 35%)
            is_marginal = (
                flag_depth_pct > 14.0
                or flag_vol_ratio > 0.65
                or pole_advance_pct < 35.0
            )

            if is_exemplary:
                quality_tier = SetupQualityTier.EXEMPLARY
                is_valid = True
                supporting_factors.append("HIGH_AND_TIGHT_FLAG: Exemplary momentum pole and tight flag consolidation")
            elif is_marginal:
                quality_tier = SetupQualityTier.MARGINAL
                is_valid = True
            else:
                quality_tier = SetupQualityTier.ACCEPTABLE
                is_valid = True

        # Lifecycle state determination
        curr_close = float(flag_df.iloc[-1]["Close"])
        dist_to_pivot = ((flag_pivot - curr_close) / flag_pivot) * 100.0

        lifecycle_state = SetupLifecycleState.FORMING
        if is_valid:
            if 0.0 <= dist_to_pivot <= self.config.near_trigger_proximity_pct and v_dry is not None and v_dry <= self.config.vcp_terminal_vdry_max:
                lifecycle_state = SetupLifecycleState.NEAR_TRIGGER

        secondary_metrics = {
            "pole_advance_pct": round(pole_advance_pct, 4),
            "pole_length_days": pole_length_days,
            "pole_volume_spikes": pole_volume_spikes,
            "flag_slope_norm": round(flag_slope_norm, 4),
            "flag_vol_ratio": round(flag_vol_ratio, 4),
            "is_high_tight_flag": pole_advance_pct >= self.config.high_tight_flag_pole_pct,
        }

        return SetupPatternResult(
            setup_id=setup_id,
            symbol=symbol,
            archetype=SetupPatternType.POLE_AND_FLAG,
            lifecycle_state=lifecycle_state,
            quality_tier=quality_tier,
            is_valid=is_valid,
            cycle_number=cycle_number,
            base_id=base_geometry.base_id,
            as_of_date=as_of_date,
            pivot_price=flag_pivot,
            structural_invalidation_price=support_level,
            trade_stop_reference=trade_stop,
            depth_pct=flag_depth_pct,
            length_days=flag_length_days,
            flag_slope_norm=flag_slope_norm,
            pole_advance_pct=pole_advance_pct,
            volume_dryup_ratio=v_dry,
            rs_slope_norm=rs_slope_norm,
            benchmark_relative_strength=benchmark_relative_strength,
            supporting_factors=supporting_factors,
            disqualifying_factors=disqualifying_factors,
            missing_data_warnings=missing_data_warnings,
            secondary_metrics_json=secondary_metrics,
            eval_timestamp=eval_dt,
        )

    def _analyze_pole(self, pre_flag_df: pd.DataFrame, full_df: pd.DataFrame) -> Dict[str, Any]:
        """Identify impulse origin low and verify volume spike days during pole."""
        if len(pre_flag_df) < 5:
            return {
                "pole_advance_pct": 0.0,
                "pole_length_days": 0,
                "pole_volume_spikes": 0,
                "pole_mean_volume": 0.0,
            }

        peak_high = float(pre_flag_df.iloc[-1]["High"])
        max_lookback = min(len(pre_flag_df), self.config.pole_max_duration)
        sub_df = pre_flag_df.iloc[-max_lookback:]

        # Origin low is the lowest low in the lookback window preceding peak
        origin_idx = sub_df["Low"].idxmin()
        origin_row = sub_df.loc[origin_idx]
        origin_low = float(origin_row["Low"])

        pole_slice = pre_flag_df.loc[origin_idx:]
        pole_length_days = len(pole_slice)
        pole_advance_pct = (
            round(((peak_high - origin_low) / origin_low) * 100.0, 4)
            if origin_low > 0
            else 0.0
        )
        pole_mean_volume = float(pole_slice["Volume"].mean()) if len(pole_slice) > 0 else 0.0

        # Calculate volume spike days: Volume >= 2.0x SMA20(Volume) and upper-half close
        spike_count = 0
        for i in range(len(pole_slice)):
            current_bar = pole_slice.iloc[i]
            bar_date = pole_slice.index[i]
            # Calculate 20d SMA volume as of that date
            hist_to_bar = full_df.loc[:bar_date]
            if len(hist_to_bar) >= 20:
                sma20 = float(hist_to_bar["Volume"].tail(20).mean())
                vol = float(current_bar["Volume"])
                high = float(current_bar["High"])
                low = float(current_bar["Low"])
                close = float(current_bar["Close"])
                pos = (close - low) / (high - low) if high > low else 0.5
                if vol >= self.config.pole_volume_spike_mult * sma20 and pos >= self.config.pole_spike_close_pos:
                    spike_count += 1

        return {
            "pole_advance_pct": pole_advance_pct,
            "pole_length_days": pole_length_days,
            "pole_volume_spikes": spike_count,
            "pole_mean_volume": pole_mean_volume,
        }

    def _calculate_normalized_slope(self, series: pd.Series) -> float:
        """Compute OLS linear regression slope normalized by mean price (%/day)."""
        n = len(series)
        if n < 3:
            return 0.0
        y = series.values.astype(float)
        x = np.arange(n, dtype=float)
        mean_y = float(np.mean(y))
        if mean_y <= 0:
            return 0.0

        x_dev = x - np.mean(x)
        y_dev = y - mean_y
        raw_slope = float(np.sum(x_dev * y_dev) / np.sum(x_dev**2))
        normalized_slope = (raw_slope / mean_y) * 100.0
        return round(normalized_slope, 4)

    def _calculate_volume_dryup(self, df: pd.DataFrame, as_of_date: date) -> Optional[float]:
        sub_df = df.loc[:as_of_date]
        if len(sub_df) < 20:
            return None
        v5 = float(sub_df["Volume"].tail(5).mean())
        v20 = float(sub_df["Volume"].tail(20).mean())
        if v20 <= 0:
            return None
        return round(v5 / v20, 4)

    def _standardize_df(self, df: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
        res = df.copy()
        if "Date" in res.columns:
            res["Date"] = pd.to_datetime(res["Date"]).dt.date
            res = res.set_index("Date")
        elif not isinstance(res.index[0], date):
            res.index = pd.to_datetime(res.index).date
        res = res.sort_index()
        return res.loc[:as_of_date]
