"""Flat Base / Tight Shelf and Micro-Handle Detector for Milestone 4.

Identifies low-volatility tight horizontal consolidations (depth 3-15%, duration >= 15 sessions)
following a prior institutional advance (>= 20%), verifies tight coiling in the upper boundary
(last 8 bars hold >= 92% of shelf high), and handles ultra-tight internal micro-handles (<= 8% depth).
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


class ShelfDetector:
    """Specialized detector for Flat Base / Tight Shelf and internal Micro-Handle patterns."""

    def __init__(self, config: Optional[SetupEngineConfig] = None):
        self.config = config or SetupEngineConfig()

    def detect_shelf(
        self,
        symbol: str,
        df: pd.DataFrame,
        base_geometry: BaseGeometry,
        eval_dt: datetime,
        cycle_number: int = 1,
        rs_slope_norm: Optional[float] = None,
        benchmark_relative_strength: str = "UNKNOWN",
    ) -> Optional[SetupPatternResult]:
        """Evaluate OHLCV series for Flat Base / Tight Shelf setup.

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
        shelf_start_date = base_geometry.start_date
        shelf_df = clean_df.loc[shelf_start_date:as_of_date]

        shelf_length_days = len(shelf_df)
        if shelf_length_days < self.config.micro_handle_min_bars:
            # Fewer than 5 sessions: insufficient for any shelf or micro-handle
            return None

        disqualifying_factors: List[str] = []
        supporting_factors: List[str] = []
        missing_data_warnings: List[str] = []

        shelf_high = float(shelf_df["High"].max())
        shelf_low = float(shelf_df["Low"].min())
        depth_pct = round(((shelf_high - shelf_low) / shelf_high) * 100.0, 4) if shelf_high > 0 else 99.0

        is_micro_handle = (shelf_length_days < self.config.shelf_min_duration) or (depth_pct < self.config.shelf_depth_min)
        is_ultra_tight = depth_pct <= self.config.ultra_tight_shelf_depth_max

        # 1. Depth & Structural Constraints
        if is_micro_handle:
            # Micro-Handle inside parent macro base
            if depth_pct > self.config.micro_handle_max_depth:
                disqualifying_factors.append(
                    f"EXCESSIVE_MICRO_HANDLE_DEPTH: Depth {depth_pct:.2f}% exceeds max {self.config.micro_handle_max_depth:.1f}%"
                )
            handle_floor = base_geometry.base_high * self.config.micro_handle_location_ratio
            if shelf_low < handle_floor:
                disqualifying_factors.append(
                    f"MICRO_HANDLE_LOCATION_BREACH: Low {shelf_low:.2f} below {self.config.micro_handle_location_ratio:.2f} * BaseHigh {handle_floor:.2f}"
                )
            if not disqualifying_factors:
                supporting_factors.append(
                    f"MICRO_HANDLE_QUALIFIED: Duration {shelf_length_days}d >= {self.config.micro_handle_min_bars}d, Depth {depth_pct:.2f}% <= {self.config.micro_handle_max_depth:.1f}%, Low held >= {self.config.micro_handle_location_ratio:.2f} of Base High"
                )
        else:
            # Standard Flat Base / Tight Shelf
            if depth_pct < self.config.shelf_depth_min:
                disqualifying_factors.append(
                    f"INSUFFICIENT_DEPTH: Shelf depth {depth_pct:.2f}% is below minimum {self.config.shelf_depth_min:.1f}%"
                )
            elif depth_pct > self.config.shelf_depth_max:
                disqualifying_factors.append(
                    f"EXCESSIVE_SHELF_DEPTH: Shelf depth {depth_pct:.2f}% exceeds maximum {self.config.shelf_depth_max:.1f}%"
                )

            if is_ultra_tight and depth_pct >= self.config.shelf_depth_min:
                supporting_factors.append(
                    f"ULTRA_TIGHT_SHELF: Depth {depth_pct:.2f}% <= {self.config.ultra_tight_shelf_depth_max:.1f}%"
                )

        # 2. Prior Advance Verification (>= 20.0%)
        prior_advance_pct = base_geometry.prior_advance_pct
        if prior_advance_pct == 0.0:
            # Estimate prior runup if not provided in base_geometry
            pre_shelf_df = clean_df.loc[:shelf_start_date]
            if len(pre_shelf_df) >= 20:
                pre_low = float(pre_shelf_df.tail(60)["Low"].min())
                pre_high = float(pre_shelf_df.tail(60)["High"].max())
                prior_advance_pct = round(((pre_high - pre_low) / pre_low) * 100.0, 2) if pre_low > 0 else 0.0

        if not is_micro_handle:
            if prior_advance_pct < self.config.shelf_prior_advance_min:
                disqualifying_factors.append(
                    f"INSUFFICIENT_PRIOR_ADVANCE: {prior_advance_pct:.1f}% < required {self.config.shelf_prior_advance_min:.1f}%"
                )
            else:
                supporting_factors.append(
                    f"SUFFICIENT_PRIOR_ADVANCE: {prior_advance_pct:.1f}% >= {self.config.shelf_prior_advance_min:.1f}%"
                )

        # 3. Tight Coiling in Recent Window (last 8 bars)
        coiling_window = min(self.config.shelf_coiling_window, shelf_length_days)
        coiling_df = shelf_df.tail(coiling_window)
        coiling_min_low = float(coiling_df["Low"].min())
        coiling_floor = shelf_high * self.config.shelf_coiling_floor_ratio

        if not is_micro_handle:
            if coiling_min_low < coiling_floor:
                disqualifying_factors.append(
                    f"COILING_FLOOR_BREACH: Recent low {coiling_min_low:.2f} undercut 92% ceiling {coiling_floor:.2f}"
                )
            else:
                coiling_ratio = round(coiling_min_low / shelf_high, 4)
                supporting_factors.append(
                    f"TIGHT_COILING_VERIFIED: Last {coiling_window} bars held >= {coiling_ratio:.2f} of shelf high"
                )

        # 4. Mandatory Volume Evidence & Supply Dry-Up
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
            if non_zero_vol_count < 20 or len(clean_df) < 20:
                missing_data_warnings.append("MISSING_VOLUME_DATA: History < 20 sessions for SMA20 volume baseline")
                disqualifying_factors.append("MISSING_VOLUME_DATA: History < 20 sessions for SMA20 volume baseline")

            if len(clean_df) >= 20 and (clean_df["Volume"].tail(20) <= 0).all():
                missing_data_warnings.append("INVALID_VOLUME_BASELINE: Volume is non-positive in baseline lookback")
                disqualifying_factors.append("INVALID_VOLUME_BASELINE: Volume is non-positive in baseline lookback")

        volume_dryup_ratio: Optional[float] = None
        if has_volume_col and not has_nan_volume and len(clean_df) >= 20:
            sma20_vol = float(clean_df["Volume"].tail(20).mean())
            sma5_vol = float(clean_df["Volume"].tail(5).mean())
            if sma20_vol > 0:
                volume_dryup_ratio = round(sma5_vol / sma20_vol, 4)
                if volume_dryup_ratio <= self.config.vcp_terminal_vdry_max:
                    supporting_factors.append(
                        f"VOLUME_DRYUP_CONFIRMED: Ratio {volume_dryup_ratio:.2f} <= {self.config.vcp_terminal_vdry_max:.2f}"
                    )
            else:
                missing_data_warnings.append("INVALID_VOLUME_BASELINE: SMA20 volume baseline is non-positive or NaN")
                disqualifying_factors.append("INVALID_VOLUME_BASELINE: SMA20 volume baseline is non-positive or NaN")

        # 5. Relative Strength Evidence
        if rs_slope_norm is not None:
            if rs_slope_norm >= self.config.rs_slope_rising_threshold:
                supporting_factors.append(f"RISING_RELATIVE_STRENGTH: Slope {rs_slope_norm:.2f}%/wk")
            elif rs_slope_norm < 0:
                supporting_factors.append(f"LAGGING_RELATIVE_STRENGTH: Slope {rs_slope_norm:.2f}%/wk")
        else:
            missing_data_warnings.append("MISSING_RS_SLOPE: Insufficient benchmark history")

        # 6. Actionable Pivot and Stop Price Levels
        pivot_price = shelf_high
        structural_invalidation = shelf_low
        trade_stop = max(coiling_min_low, pivot_price * (1.0 - self.config.post_breakout_stop_pct / 100.0))

        # 7. Quality Tier Determination
        quality_tier, is_valid = self._evaluate_quality_tier(
            disqualifying_factors=disqualifying_factors,
            supporting_factors=supporting_factors,
            shelf_length_days=shelf_length_days,
            depth_pct=depth_pct,
            is_ultra_tight=is_ultra_tight,
            is_micro_handle=is_micro_handle,
            volume_dryup_ratio=volume_dryup_ratio,
            rs_slope_norm=rs_slope_norm,
            prior_advance_pct=prior_advance_pct,
        )

        # 8. Lifecycle State
        last_close = float(clean_df.iloc[-1]["Close"])
        proximity_pct = ((pivot_price - last_close) / pivot_price) * 100.0 if pivot_price > 0 else 99.0
        
        lifecycle_state = SetupLifecycleState.FORMING
        if is_valid:
            if 0.0 <= proximity_pct <= self.config.near_trigger_proximity_pct:
                if volume_dryup_ratio is not None and volume_dryup_ratio <= self.config.vcp_terminal_vdry_max:
                    lifecycle_state = SetupLifecycleState.NEAR_TRIGGER
            elif last_close < shelf_low * (1.0 - self.config.support_breakdown_buffer_pct / 100.0):
                lifecycle_state = SetupLifecycleState.FAILED

        return SetupPatternResult(
            setup_id=setup_id,
            symbol=symbol,
            archetype=SetupPatternType.FLAT_BASE_SHELF,
            lifecycle_state=lifecycle_state,
            quality_tier=quality_tier,
            is_valid=is_valid,
            cycle_number=cycle_number,
            base_id=base_geometry.base_id,
            as_of_date=as_of_date,
            pivot_price=round(pivot_price, 4),
            structural_invalidation_price=round(structural_invalidation, 4),
            trade_stop_reference=round(trade_stop, 4),
            depth_pct=depth_pct,
            length_days=shelf_length_days,
            contractions_count=1,
            wave_depths=[depth_pct],
            pole_advance_pct=round(prior_advance_pct, 4),
            volume_dryup_ratio=volume_dryup_ratio,
            rs_slope_norm=rs_slope_norm,
            benchmark_relative_strength=benchmark_relative_strength,
            supporting_factors=supporting_factors,
            disqualifying_factors=disqualifying_factors,
            missing_data_warnings=missing_data_warnings,
            secondary_metrics_json={
                "is_ultra_tight": is_ultra_tight,
                "is_micro_handle": is_micro_handle,
                "coiling_min_low": coiling_min_low,
                "coiling_floor": coiling_floor,
            },
            eval_timestamp=eval_dt,
        )

    def _evaluate_quality_tier(
        self,
        disqualifying_factors: List[str],
        supporting_factors: List[str],
        shelf_length_days: int,
        depth_pct: float,
        is_ultra_tight: bool,
        is_micro_handle: bool,
        volume_dryup_ratio: Optional[float],
        rs_slope_norm: Optional[float],
        prior_advance_pct: float,
    ) -> Tuple[SetupQualityTier, bool]:
        """Determine mutually exclusive quality tier."""
        # 1. DISQUALIFIED if any hard structural violation
        if disqualifying_factors:
            return SetupQualityTier.DISQUALIFIED, False

        # 2. Micro-Handle Quality Tier
        if is_micro_handle:
            if (
                depth_pct <= 5.0
                and volume_dryup_ratio is not None
                and volume_dryup_ratio <= self.config.vcp_terminal_vdry_exemplary
                and rs_slope_norm is not None
                and rs_slope_norm > 0
            ):
                return SetupQualityTier.EXEMPLARY, True
            return SetupQualityTier.ACCEPTABLE, True

        # 3. EXEMPLARY Flat Base / Shelf:
        # - Ultra-tight depth (<= 8.0%)
        # - Duration between 15 and 30 days
        # - Terminal volume dryup <= 0.65
        # - RS slope positive
        # - Prior advance >= 30%
        if (
            is_ultra_tight
            and 15 <= shelf_length_days <= 30
            and volume_dryup_ratio is not None
            and volume_dryup_ratio <= self.config.vcp_terminal_vdry_exemplary
            and rs_slope_norm is not None
            and rs_slope_norm > 0
            and prior_advance_pct >= 30.0
        ):
            return SetupQualityTier.EXEMPLARY, True

        # 4. MARGINAL if:
        # - Depth between 12% and 15%
        # - Volume dry-up ratio > 0.80 or missing
        # - Duration > 40 days
        # - Prior advance between 20% and 25%
        is_marginal = (
            depth_pct > 12.0
            or volume_dryup_ratio is None
            or volume_dryup_ratio > self.config.vcp_terminal_vdry_max
            or shelf_length_days > 40
            or prior_advance_pct < 25.0
        )
        if is_marginal:
            return SetupQualityTier.MARGINAL, True

        # 5. ACCEPTABLE: Qualified baseline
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

