"""Minervini Volatility Contraction Pattern (VCP) Detector for Milestone 4.

Implements wave segmentation using confirmed 3-bar swing highs and swing lows
with strict zero look-ahead safety. Enforces successive contraction depth invariants,
terminal wave tightness, volume dry-up, cheat pivot calculation, and mutually
exclusive quality tier assignment.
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
    VCPWave,
)

logger = logging.getLogger(__name__)


class VCPDetector:
    """Specialized detector for Minervini Volatility Contraction Patterns."""

    def __init__(self, config: Optional[SetupEngineConfig] = None):
        self.config = config or SetupEngineConfig()

    def detect_vcp(
        self,
        symbol: str,
        df: pd.DataFrame,
        base_geometry: BaseGeometry,
        eval_dt: datetime,
        cycle_number: int = 1,
        rs_slope_norm: Optional[float] = None,
        benchmark_relative_strength: str = "UNKNOWN",
    ) -> Optional[SetupPatternResult]:
        """Evaluate OHLCV series within macro base container to detect VCP setup.

        Args:
            symbol: Stock symbol.
            df: Daily OHLCV DataFrame up to evaluation date.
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
        if len(clean_df) < 5:
            return None

        setup_id = f"SETUP_{symbol}_{base_geometry.base_id}"
        start_date = base_geometry.start_date
        base_df = clean_df.loc[start_date:as_of_date]

        if len(base_df) < 5:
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

        # 2. Wave Segmentation via Look-Ahead Free 3-Bar Swings
        waves, swing_highs, swing_lows = self._segment_contraction_waves(base_df, as_of_date)
        contractions_count = len(waves)
        wave_depths = [w.depth_pct for w in waves]

        # 3. Terminal Volume Dry-Up Calculation
        v_dry = self._calculate_volume_dryup(clean_df, as_of_date)

        # BaseHigh reference
        base_high = base_geometry.base_high
        pivot_price = base_geometry.pivot_price

        # Structural Invalidation Floor (support level)
        support_level = base_geometry.base_low * (1.0 - self.config.support_breakdown_buffer_pct / 100.0)
        trade_stop = pivot_price * (1.0 - self.config.post_breakout_stop_pct / 100.0)

        # Supporting & Disqualifying factors
        supporting_factors: List[str] = []
        disqualifying_factors: List[str] = []

        if missing_data_warnings:
            disqualifying_factors.extend(missing_data_warnings)

        # 4. Successive Contraction Invariant Checking
        has_min_contractions = contractions_count >= self.config.vcp_min_contractions
        has_max_contractions = contractions_count <= self.config.vcp_max_contractions

        if not has_min_contractions:
            disqualifying_factors.append(
                f"Contraction count {contractions_count} < min {self.config.vcp_min_contractions}"
            )
        elif not has_max_contractions:
            disqualifying_factors.append(
                f"Contraction count {contractions_count} > max {self.config.vcp_max_contractions}"
            )
        else:
            supporting_factors.append(f"Valid contraction wave count: {contractions_count} waves")

        # Check successive wave depth contraction ratios: D(k) <= ratio * D(k-1)
        ratios_valid = True
        max_observed_ratio = 0.0
        if contractions_count >= 2:
            for k in range(1, contractions_count):
                prev_depth = wave_depths[k - 1]
                curr_depth = wave_depths[k]
                ratio = curr_depth / prev_depth if prev_depth > 0 else 99.0
                max_observed_ratio = max(max_observed_ratio, ratio)
                if ratio > self.config.vcp_contraction_ratio_max:
                    ratios_valid = False
                    disqualifying_factors.append(
                        f"Wave {k+1} depth {curr_depth:.1f}% exceeded {self.config.vcp_contraction_ratio_max:.2f}x of wave {k} ({prev_depth:.1f}%)"
                    )

        if contractions_count >= 2 and ratios_valid:
            supporting_factors.append(
                f"Successive contraction ratio invariant met: max observed {max_observed_ratio:.2f} <= {self.config.vcp_contraction_ratio_max:.2f}"
            )

        # Initial wave depth check
        init_depth_max = (
            self.config.vcp_deep_allowance_depth_max
            if base_geometry.is_deep_allowed
            else self.config.vcp_initial_depth_max
        )
        if wave_depths:
            t1_depth = wave_depths[0]
            if t1_depth < self.config.vcp_initial_depth_min:
                disqualifying_factors.append(
                    f"Initial wave depth {t1_depth:.1f}% < min {self.config.vcp_initial_depth_min}%"
                )
            elif t1_depth > init_depth_max:
                disqualifying_factors.append(
                    f"Initial wave depth {t1_depth:.1f}% > max {init_depth_max}%"
                )
            else:
                supporting_factors.append(f"Initial contraction depth {t1_depth:.1f}% within valid range")

        # Terminal wave tightness check
        terminal_depth = wave_depths[-1] if wave_depths else 99.0
        if terminal_depth > self.config.vcp_terminal_depth_max:
            disqualifying_factors.append(
                f"Terminal contraction depth {terminal_depth:.1f}% > max {self.config.vcp_terminal_depth_max}%"
            )
        else:
            supporting_factors.append(f"Terminal contraction tight: {terminal_depth:.1f}% <= {self.config.vcp_terminal_depth_max}%")

        # Upper base location check: Low(L_final) >= High_base * ratio
        terminal_low = waves[-1].trough_price if waves else 0.0
        min_terminal_floor = base_high * self.config.vcp_upper_base_location_ratio
        if terminal_low < min_terminal_floor:
            disqualifying_factors.append(
                f"Terminal wave low {terminal_low:.2f} fell below upper base floor {min_terminal_floor:.2f}"
            )
        else:
            supporting_factors.append(f"Terminal wave coiled in upper base: {terminal_low:.2f} >= {min_terminal_floor:.2f}")

        # Volume drying check
        if v_dry is None:
            disqualifying_factors.append("Terminal volume dryup undefined due to insufficient volume history")
        elif v_dry > self.config.vcp_terminal_vdry_max:
            disqualifying_factors.append(
                f"Volume dryup ratio {v_dry:.2f} > max threshold {self.config.vcp_terminal_vdry_max:.2f}"
            )
        else:
            supporting_factors.append(f"Volume supply dry-up confirmed: {v_dry:.2f} <= {self.config.vcp_terminal_vdry_max:.2f}")

        # 5. Cheat Pivot Calculation
        # Cheat Pivot is the swing high initiating the final tightest contraction wave
        cheat_pivot_price = None
        is_early_cheat = False
        if waves and len(waves) >= 2:
            candidate_cheat = waves[-1].peak_price
            # Must be within cheat proximity of base high
            min_cheat_level = base_high * (1.0 - self.config.vcp_cheat_pivot_proximity_max / 100.0)
            if candidate_cheat >= min_cheat_level:
                cheat_pivot_price = candidate_cheat
                is_early_cheat = True
                supporting_factors.append(f"Actionable right-side cheat pivot identified at {cheat_pivot_price:.2f}")

        # 6. Mutually Exclusive Quality Tier Evaluation
        # Evaluation Order: DISQUALIFIED -> EXEMPLARY -> MARGINAL -> ACCEPTABLE
        is_disqualified = len(disqualifying_factors) > 0 or not ratios_valid or not has_min_contractions

        if is_disqualified:
            quality_tier = SetupQualityTier.DISQUALIFIED
            is_valid = False
        else:
            # Check EXEMPLARY conditions:
            # - 3 to 4 waves
            # - Max ratio <= 0.60
            # - Terminal depth <= 5.0%
            # - V_dry <= 0.65
            # - RS slope rising (>= +0.20%/week)
            is_exemplary = (
                contractions_count >= 3
                and max_observed_ratio <= 0.60
                and terminal_depth <= self.config.vcp_terminal_depth_exemplary
                and v_dry is not None
                and v_dry <= self.config.vcp_terminal_vdry_exemplary
                and rs_slope_norm is not None
                and rs_slope_norm >= self.config.rs_slope_rising_threshold
            )

            # Check MARGINAL conditions:
            # - Any borderline metric:
            #   - max ratio in (0.65, 0.70]
            #   - terminal depth in (7.0%, 8.0%]
            #   - terminal V_dry in (0.75, 0.80]
            is_marginal = (
                max_observed_ratio > 0.65
                or terminal_depth > 7.0
                or (v_dry is not None and v_dry > 0.75)
            )

            if is_exemplary:
                quality_tier = SetupQualityTier.EXEMPLARY
                is_valid = True
            elif is_marginal:
                quality_tier = SetupQualityTier.MARGINAL
                is_valid = True
            else:
                quality_tier = SetupQualityTier.ACCEPTABLE
                is_valid = True

        # Lifecycle state determination
        curr_close = float(base_df.iloc[-1]["Close"])
        effective_pivot = cheat_pivot_price or pivot_price
        dist_to_pivot = ((effective_pivot - curr_close) / effective_pivot) * 100.0

        lifecycle_state = SetupLifecycleState.FORMING
        if is_valid:
            if 0.0 <= dist_to_pivot <= self.config.near_trigger_proximity_pct and v_dry is not None and v_dry <= self.config.vcp_terminal_vdry_max:
                lifecycle_state = SetupLifecycleState.NEAR_TRIGGER

        secondary_metrics = {
            "vcp_waves": [w.to_dict() for w in waves],
            "max_observed_ratio": round(max_observed_ratio, 4) if max_observed_ratio > 0 else None,
            "terminal_depth": round(terminal_depth, 4),
            "terminal_vdry": round(v_dry, 4) if v_dry is not None else None,
        }

        return SetupPatternResult(
            setup_id=setup_id,
            symbol=symbol,
            archetype=SetupPatternType.VCP,
            lifecycle_state=lifecycle_state,
            quality_tier=quality_tier,
            is_valid=is_valid,
            cycle_number=cycle_number,
            base_id=base_geometry.base_id,
            as_of_date=as_of_date,
            pivot_price=pivot_price,
            cheat_pivot_price=cheat_pivot_price,
            structural_invalidation_price=support_level,
            trade_stop_reference=trade_stop,
            is_early_cheat=is_early_cheat,
            depth_pct=base_geometry.depth_pct,
            length_days=len(base_df),
            contractions_count=contractions_count,
            wave_depths=[round(d, 4) for d in wave_depths],
            volume_dryup_ratio=v_dry,
            rs_slope_norm=rs_slope_norm,
            benchmark_relative_strength=benchmark_relative_strength,
            supporting_factors=supporting_factors,
            disqualifying_factors=disqualifying_factors,
            missing_data_warnings=missing_data_warnings,
            secondary_metrics_json=secondary_metrics,
            eval_timestamp=eval_dt,
        )

    def _segment_contraction_waves(
        self, base_df: pd.DataFrame, as_of_date: date
    ) -> Tuple[List[VCPWave], List[Tuple[date, float]], List[Tuple[date, float]]]:
        """Segment base into alternating swing high / low contraction waves without look-ahead."""
        if len(base_df) < 3:
            return [], [], []

        highs = base_df["High"].values
        lows = base_df["Low"].values
        vols = base_df["Volume"].values
        dates = base_df.index.values

        # Confirmed 3-bar swing highs: High_i > High_{i-1} and High_i > High_{i+1}
        swing_highs: List[Tuple[date, float, int]] = []
        for i in range(1, len(highs) - 1):
            if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]:
                d = dates[i] if isinstance(dates[i], date) else pd.to_datetime(dates[i]).date()
                swing_highs.append((d, float(highs[i]), i))

        # Confirmed 3-bar swing lows: Low_j < Low_{j-1} and Low_j < Low_{j+1}
        swing_lows: List[Tuple[date, float, int]] = []
        for j in range(1, len(lows) - 1):
            if lows[j] < lows[j - 1] and lows[j] < lows[j + 1]:
                d = dates[j] if isinstance(dates[j], date) else pd.to_datetime(dates[j]).date()
                swing_lows.append((d, float(lows[j]), j))

        if not swing_lows:
            return [], [(d, h) for d, h, _ in swing_highs], []

        # Start with anchor high at index 0
        anchor_date = dates[0] if isinstance(dates[0], date) else pd.to_datetime(dates[0]).date()
        anchor_high = float(highs[0])

        waves: List[VCPWave] = []
        current_peak_date = anchor_date
        current_peak_price = anchor_high
        current_peak_idx = 0

        wave_num = 1
        low_idx_search = 0

        while low_idx_search < len(swing_lows) and wave_num <= self.config.vcp_max_contractions:
            # Find next confirmed swing low after current_peak_idx
            found_low = None
            for idx in range(low_idx_search, len(swing_lows)):
                l_date, l_price, l_idx = swing_lows[idx]
                if l_idx > current_peak_idx:
                    found_low = (l_date, l_price, l_idx)
                    low_idx_search = idx + 1
                    break

            if found_low is None:
                break

            l_date, l_price, l_idx = found_low
            depth_pct = round(((current_peak_price - l_price) / current_peak_price) * 100.0, 4)
            length_days = max(1, l_idx - current_peak_idx + 1)
            wave_vols = vols[current_peak_idx : l_idx + 1]
            avg_vol = float(np.mean(wave_vols)) if len(wave_vols) > 0 else None

            waves.append(
                VCPWave(
                    wave_number=wave_num,
                    start_date=current_peak_date,
                    trough_date=l_date,
                    peak_price=current_peak_price,
                    trough_price=l_price,
                    depth_pct=depth_pct,
                    length_days=length_days,
                    avg_volume=avg_vol,
                )
            )

            # Find next swing high after l_idx
            found_high = None
            for h_date, h_price, h_idx in swing_highs:
                if h_idx > l_idx:
                    found_high = (h_date, h_price, h_idx)
                    break

            if found_high is None:
                # No more confirmed swing highs; end segmentation
                break

            current_peak_date, current_peak_price, current_peak_idx = found_high
            wave_num += 1

        return waves, [(d, h) for d, h, _ in swing_highs], [(d, l) for d, l, _ in swing_lows]

    def _calculate_volume_dryup(self, df: pd.DataFrame, as_of_date: date) -> Optional[float]:
        """Compute terminal volume dry-up ratio SMA5(Vol) / SMA20(Vol)."""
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
