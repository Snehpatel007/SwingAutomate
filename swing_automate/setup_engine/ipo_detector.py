"""Institutional IPO Base Detector for Milestone 4.

Identifies institutional consolidation patterns in newly listed equities (15 to 150 trading sessions),
enforces anti-broken IPO protection (base low must not undercut 85% of listing day low),
employs differentiated volume baselines (SMA10 for young IPOs with 15-19 sessions, SMA20 for >= 20 sessions),
verifies institutional accumulation days, and determines objective quality tiers.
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


class IPODetector:
    """Specialized detector for institutional IPO bases."""

    def __init__(self, config: Optional[SetupEngineConfig] = None):
        self.config = config or SetupEngineConfig()

    def detect_ipo_base(
        self,
        symbol: str,
        df: pd.DataFrame,
        base_geometry: BaseGeometry,
        eval_dt: datetime,
        cycle_number: int = 1,
        rs_slope_norm: Optional[float] = None,
        benchmark_relative_strength: str = "UNKNOWN",
    ) -> Optional[SetupPatternResult]:
        """Evaluate OHLCV series for institutional IPO Base setup.

        Args:
            symbol: Stock symbol.
            df: Daily OHLCV series up to evaluation date.
            base_geometry: Active macro base geometry from Milestone 3.
            eval_dt: Evaluation datetime.
            cycle_number: Active macro cycle number from Milestone 2.
            rs_slope_norm: Normalized 30-week relative strength slope (%/week).
            benchmark_relative_strength: Qualitative RS category.

        Returns:
            SetupPatternResult if eligible candidate structure, or None if listing age out of bounds.
        """
        as_of_date = eval_dt.date()
        clean_df = self._standardize_df(df, as_of_date)
        history_length = len(clean_df)

        # 1. Listing Age Eligibility Gate (15 to 150 trading sessions)
        if history_length < self.config.ipo_listing_min_days:
            # Under 15 sessions: strictly insufficient history for any base
            return None
        if history_length > self.config.ipo_listing_max_days:
            # Over 150 sessions: transitions to mature equity base rules
            return None

        setup_id = f"SETUP_{symbol}_{base_geometry.base_id}"
        base_start_date = base_geometry.start_date
        base_df = clean_df.loc[base_start_date:as_of_date]

        base_length_days = len(base_df)
        if base_length_days < self.config.ipo_base_duration_min:
            # Base has fewer than 10 sessions
            return None

        disqualifying_factors: List[str] = []
        supporting_factors: List[str] = []
        missing_data_warnings: List[str] = []

        # 2. Mandatory Volume Data Verification & Differentiated Baseline
        is_young_ipo = history_length < 20
        vol_baseline_window = 10 if is_young_ipo else 20
        
        has_volume_col = "Volume" in clean_df.columns
        has_nan_volume = False

        if not has_volume_col:
            missing_data_warnings.append("MISSING_VOLUME_DATA: Missing Volume column")
            disqualifying_factors.append("MISSING_VOLUME_DATA: Missing Volume column")
        else:
            has_nan_volume = clean_df["Volume"].isna().any()
            if has_nan_volume:
                missing_data_warnings.append("MISSING_VOLUME_DATA: Volume column contains NaN values")
                disqualifying_factors.append("MISSING_VOLUME_DATA: Volume column contains NaN values")

            if (clean_df["Volume"] < 0).any():
                missing_data_warnings.append("MISSING_VOLUME_DATA: Negative volume detected")
                disqualifying_factors.append("MISSING_VOLUME_DATA: Negative volume detected")

            non_zero_vol_count = (clean_df["Volume"] > 0).sum()
            min_required_vol_sessions = 10 if is_young_ipo else 20
            if non_zero_vol_count < min_required_vol_sessions:
                missing_data_warnings.append(
                    f"MISSING_VOLUME_DATA: Insufficient volume history ({non_zero_vol_count} < {min_required_vol_sessions})"
                )
                disqualifying_factors.append(
                    f"MISSING_VOLUME_DATA: Insufficient volume history ({non_zero_vol_count} < {min_required_vol_sessions})"
                )

            if len(clean_df) >= vol_baseline_window:
                if (clean_df["Volume"].tail(vol_baseline_window) <= 0).all():
                    missing_data_warnings.append("INVALID_VOLUME_BASELINE: Volume is non-positive in baseline lookback")
                    disqualifying_factors.append("INVALID_VOLUME_BASELINE: Volume is non-positive in baseline lookback")

        supporting_factors.append(
            f"IPO_VOLUME_BASELINE: {'SMA10' if is_young_ipo else 'SMA20'} (Listing sessions: {history_length})"
        )

        # 3. Anti-Broken IPO Protection
        # Day 1 low is the absolute low of the first traded session in the listing history
        listing_day_low = float(clean_df.iloc[0]["Low"])
        base_low = float(base_df["Low"].min())
        base_high = float(base_df["High"].max())

        broken_ipo_floor = listing_day_low * self.config.ipo_broken_threshold_ratio
        if base_low < broken_ipo_floor:
            undercut_pct = round(((listing_day_low - base_low) / listing_day_low) * 100.0, 2)
            disqualifying_factors.append(
                f"BROKEN_IPO_BREACH: Base low {base_low:.2f} undercut Day 1 low {listing_day_low:.2f} by {undercut_pct}% (max 15%)"
            )

        # 4. Base Duration Constraints (10 to 50 trading sessions)
        if base_length_days > self.config.ipo_base_duration_max:
            disqualifying_factors.append(
                f"EXCESSIVE_IPO_BASE_DURATION: {base_length_days} days exceeds max {self.config.ipo_base_duration_max}d"
            )

        # 5. Base Depth Constraints
        depth_pct = round(((base_high - base_low) / base_high) * 100.0, 4) if base_high > 0 else 99.0
        max_allowed_depth = (
            self.config.vcp_deep_allowance_depth_max
            if base_geometry.is_deep_allowed
            else self.config.ipo_base_depth_max
        )

        if depth_pct < self.config.ipo_base_depth_min:
            disqualifying_factors.append(
                f"SHALLOW_IPO_BASE: Depth {depth_pct:.1f}% below min {self.config.ipo_base_depth_min:.1f}%"
            )
        elif depth_pct > max_allowed_depth:
            disqualifying_factors.append(
                f"EXCESSIVE_IPO_BASE_DEPTH: Depth {depth_pct:.1f}% exceeds max {max_allowed_depth:.1f}%"
            )

        # 6. Accumulation Days Calculation
        # Lagged baseline excludes candidate day t to prevent self-contamination
        if has_volume_col and not has_nan_volume:
            vol_series = clean_df["Volume"].shift(1).rolling(
                window=vol_baseline_window, min_periods=min(10, vol_baseline_window)
            ).mean()
        else:
            vol_series = pd.Series(index=clean_df.index, dtype=float)

        accumulation_count = 0
        for bar_date, row in base_df.iterrows():
            bar_vol = row.get("Volume", 0.0) if has_volume_col else 0.0
            baseline_vol = vol_series.loc[bar_date] if bar_date in vol_series.index else np.nan
            if pd.isna(baseline_vol) or baseline_vol <= 0:
                continue

            bar_high = row["High"]
            bar_low = row["Low"]
            bar_close = row["Close"]
            bar_range = bar_high - bar_low
            crp = (bar_close - bar_low) / bar_range if bar_range > 0 else 0.50

            vol_mult = bar_vol / baseline_vol
            if (
                vol_mult >= self.config.ipo_accumulation_vol_mult
                and crp >= self.config.ipo_accumulation_close_pos
            ):
                accumulation_count += 1

        if accumulation_count < self.config.ipo_min_accumulation_days:
            if accumulation_count == 0:
                disqualifying_factors.append(
                    f"ZERO_ACCUMULATION_DAYS: Expected >={self.config.ipo_min_accumulation_days}, found 0"
                )
            else:
                disqualifying_factors.append(
                    f"INSUFFICIENT_ACCUMULATION_DAYS: Found {accumulation_count}, required {self.config.ipo_min_accumulation_days}"
                )
        else:
            supporting_factors.append(
                f"STRONG_INSTITUTIONAL_ACCUMULATION: {accumulation_count} accumulation days detected"
            )

        # 7. Terminal Volume Dry-Up Calculation
        # Measured over the last 5 bars relative to the baseline volume
        terminal_window = min(5, len(base_df))
        terminal_df = base_df.tail(terminal_window)
        current_baseline_vol = vol_series.iloc[-1] if len(vol_series) > 0 else np.nan
        
        volume_dryup_ratio: Optional[float] = None
        if not pd.isna(current_baseline_vol) and current_baseline_vol > 0:
            terminal_mean_vol = terminal_df["Volume"].mean() if has_volume_col else 0.0
            volume_dryup_ratio = round(terminal_mean_vol / current_baseline_vol, 4)
            if volume_dryup_ratio <= self.config.vcp_terminal_vdry_max:
                supporting_factors.append(f"TERMINAL_VOLUME_DRYUP: Ratio {volume_dryup_ratio:.2f} <= {self.config.vcp_terminal_vdry_max}")
        else:
            missing_data_warnings.append("INVALID_VOLUME_BASELINE: Baseline volume is NaN or non-positive")
            disqualifying_factors.append("INVALID_VOLUME_BASELINE: Baseline volume is NaN or non-positive")

        # 8. Actionable Pivot and Stop Price Levels
        pivot_price = base_high
        structural_invalidation = base_low
        # Trade stop: recent low in the last 5 sessions, or 7% below pivot
        recent_low = float(terminal_df["Low"].min())
        trade_stop = max(recent_low, pivot_price * (1.0 - self.config.post_breakout_stop_pct / 100.0))

        # Check for cheat pivot: highest peak in the second half of the base that is below base_high
        cheat_pivot_price: Optional[float] = None
        is_early_cheat = False
        if len(base_df) >= 12:
            mid_idx = len(base_df) // 2
            second_half_df = base_df.iloc[mid_idx:]
            second_half_max = float(second_half_df["High"].max())
            if second_half_max < base_high and second_half_max >= base_high * (1.0 - self.config.vcp_cheat_pivot_proximity_max / 100.0):
                cheat_pivot_price = round(second_half_max, 4)
                is_early_cheat = True
                supporting_factors.append(f"IPO_CHEAT_PIVOT_AVAILABLE: {cheat_pivot_price:.2f} (Base High: {base_high:.2f})")

        # 9. Relative Strength Analysis
        if rs_slope_norm is not None:
            if rs_slope_norm >= self.config.rs_slope_rising_threshold:
                supporting_factors.append(f"OUTPERFORMING_RS: Slope {rs_slope_norm:.2f}%/wk")
            elif rs_slope_norm < 0:
                supporting_factors.append(f"LAGGING_RS: Slope {rs_slope_norm:.2f}%/wk")
        else:
            missing_data_warnings.append("MISSING_RS_SLOPE: Insufficient benchmark history")

        # 10. Quality Tier Determination
        quality_tier, is_valid = self._evaluate_quality_tier(
            disqualifying_factors=disqualifying_factors,
            supporting_factors=supporting_factors,
            base_length_days=base_length_days,
            depth_pct=depth_pct,
            accumulation_count=accumulation_count,
            volume_dryup_ratio=volume_dryup_ratio,
            rs_slope_norm=rs_slope_norm,
        )

        # 11. Lifecycle State
        last_close = float(clean_df.iloc[-1]["Close"])
        proximity_pct = ((pivot_price - last_close) / pivot_price) * 100.0 if pivot_price > 0 else 99.0
        
        lifecycle_state = SetupLifecycleState.FORMING
        if is_valid:
            if 0.0 <= proximity_pct <= self.config.near_trigger_proximity_pct:
                if volume_dryup_ratio is not None and volume_dryup_ratio <= self.config.vcp_terminal_vdry_max:
                    lifecycle_state = SetupLifecycleState.NEAR_TRIGGER
            elif last_close < base_low * (1.0 - self.config.support_breakdown_buffer_pct / 100.0):
                lifecycle_state = SetupLifecycleState.FAILED

        return SetupPatternResult(
            setup_id=setup_id,
            symbol=symbol,
            archetype=SetupPatternType.IPO_BASE,
            lifecycle_state=lifecycle_state,
            quality_tier=quality_tier,
            is_valid=is_valid,
            cycle_number=cycle_number,
            base_id=base_geometry.base_id,
            as_of_date=as_of_date,
            pivot_price=round(pivot_price, 4),
            structural_invalidation_price=round(structural_invalidation, 4),
            trade_stop_reference=round(trade_stop, 4),
            cheat_pivot_price=cheat_pivot_price,
            is_early_cheat=is_early_cheat,
            depth_pct=depth_pct,
            length_days=base_length_days,
            contractions_count=1,
            wave_depths=[depth_pct],
            volume_dryup_ratio=volume_dryup_ratio,
            accumulation_days_count=accumulation_count,
            rs_slope_norm=rs_slope_norm,
            benchmark_relative_strength=benchmark_relative_strength,
            supporting_factors=supporting_factors,
            disqualifying_factors=disqualifying_factors,
            missing_data_warnings=missing_data_warnings,
            secondary_metrics_json={
                "listing_sessions": history_length,
                "listing_day_low": listing_day_low,
                "broken_ipo_floor": broken_ipo_floor,
                "vol_baseline_window": vol_baseline_window,
            },
            eval_timestamp=eval_dt,
        )

    def _evaluate_quality_tier(
        self,
        disqualifying_factors: List[str],
        supporting_factors: List[str],
        base_length_days: int,
        depth_pct: float,
        accumulation_count: int,
        volume_dryup_ratio: Optional[float],
        rs_slope_norm: Optional[float],
    ) -> Tuple[SetupQualityTier, bool]:
        """Determine mutually exclusive quality tier."""
        # 1. DISQUALIFIED if any hard structural failure
        if disqualifying_factors:
            return SetupQualityTier.DISQUALIFIED, False

        # 2. EXEMPLARY requirements:
        # - 10 <= base_length <= 35 days
        # - Depth 10% to 25%
        # - >= 3 accumulation days
        # - Terminal volume dry-up <= 0.70
        # - Positive RS slope
        if (
            10 <= base_length_days <= 35
            and 10.0 <= depth_pct <= 25.0
            and accumulation_count >= 3
            and volume_dryup_ratio is not None
            and volume_dryup_ratio <= 0.70
            and rs_slope_norm is not None
            and rs_slope_norm > 0
        ):
            return SetupQualityTier.EXEMPLARY, True

        # 3. MARGINAL if:
        # - Volume dry-up ratio > 0.80 or missing
        # - Or accumulation count == 2 (minimum bare pass)
        # - Or depth between 30% and 35%
        # - Or base length between 40 and 50 days
        is_marginal = (
            volume_dryup_ratio is None
            or volume_dryup_ratio > self.config.vcp_terminal_vdry_max
            or accumulation_count == self.config.ipo_min_accumulation_days
            or depth_pct > 30.0
            or base_length_days > 40
        )
        if is_marginal:
            return SetupQualityTier.MARGINAL, True

        # 4. ACCEPTABLE: Default qualified tier
        return SetupQualityTier.ACCEPTABLE, True

    def _standardize_df(self, df: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
        """Filter and standardize dataframe up to as_of_date."""
        clean_df = df.copy()
        if not isinstance(clean_df.index, pd.DatetimeIndex):
            if "Date" in clean_df.columns:
                clean_df["Date"] = pd.to_datetime(clean_df["Date"])
                clean_df.set_index("Date", inplace=True)
            else:
                clean_df.index = pd.to_datetime(clean_df.index)

        clean_df = clean_df.sort_index()
        clean_df = clean_df.loc[: pd.Timestamp(as_of_date)]
        return clean_df
