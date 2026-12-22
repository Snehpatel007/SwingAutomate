"""Multi-factor scoring engine (100.0 points total).

Implements Section 6 of Milestone 5:
- Component 1: Setup Structure & Base Quality (25.0 pts)
- Component 2: Volume & Institutional Accumulation (20.0 pts)
- Component 3: Relative Strength & Momentum (20.0 pts)
- Component 4: Base Stage & Structural Continuation (15.0 pts)
- Component 5: Trend & Regime Alignment (10.0 pts)
- Component 6: Execution Feasibility & Liquidity (10.0 pts)
- Net score calculation with honest non-negative overhead deduction.
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from swing_automate.scoring_engine.config import ScoringConfig
from swing_automate.scoring_engine.models import (
    ComponentScore,
    GateResult,
    PricingGeometry,
    ScoreBreakdown,
)
from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseGeometry,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
)


def is_valid_base_stage(val: Any) -> bool:
    """Strictly validates integer base stage per §6.4 (boolean exclusion)."""
    return type(val) is int and not isinstance(val, bool) and val > 0


class MultiFactorScorer:
    """Evaluates candidates across all 6 technical scoring dimensions."""

    # ---------------------------------------------------------
    # Component 1: Setup Structure & Base Quality (Max 25.0 pts)
    # ---------------------------------------------------------
    @classmethod
    def score_c1(
        cls,
        setup: SetupPatternResult,
        base_geometry: BaseGeometry,
        close_price: float,
    ) -> Tuple[ComponentScore, ComponentScore, ComponentScore, float]:
        """Score C1.1, C1.2, C1.3."""
        # C1.1: Volatility & Contraction Tightness (Max 10.0 pts)
        depth = base_geometry.depth_pct
        if depth <= 12.0:
            c1_1_pts = 10.0
            c1_1_diag = "VOLATILITY_VERY_TIGHT"
        elif depth <= 20.0:
            c1_1_pts = 8.0
            c1_1_diag = "VOLATILITY_TIGHT"
        elif depth <= 30.0:
            c1_1_pts = 5.0
            c1_1_diag = "VOLATILITY_MODERATE"
        elif depth <= 40.0:
            c1_1_pts = 2.0
            c1_1_diag = "VOLATILITY_LOOSE"
        else:
            c1_1_pts = 0.0
            c1_1_diag = "VOLATILITY_EXCESSIVE"

        c1_1 = ComponentScore(
            code="C1.1",
            name="Volatility & Contraction Tightness",
            raw_value=round(depth, 2),
            points=c1_1_pts,
            max_points=10.0,
            is_valid=True,
            diagnostic=c1_1_diag,
        )

        # C1.2: Base Duration & Maturity (Max 8.0 pts)
        length = base_geometry.length_days
        is_flag = (
            setup.archetype == SetupPatternType.POLE_AND_FLAG
            or getattr(setup.archetype, "value", str(setup.archetype)) in ("POLE_AND_FLAG", "HIGH_TIGHT_FLAG")
            or getattr(base_geometry, "archetype", None) == BaseArchetype.HIGH_TIGHT_FLAG
        )

        if length < 1:
            c1_2_pts = 0.0
            c1_2_diag = "SUB_SESSION_DURATION_INVALID"
        elif is_flag:
            if 5 <= length <= 15:
                c1_2_pts = 8.0
                c1_2_diag = "FLAG_DURATION_OPTIMAL"
            elif 16 <= length <= 20:
                c1_2_pts = 5.0
                c1_2_diag = "FLAG_DURATION_ACCEPTABLE"
            else:
                c1_2_pts = 2.0
                c1_2_diag = "FLAG_DURATION_SUBOPTIMAL"
        else:
            if 20 <= length <= 65:
                c1_2_pts = 8.0
                c1_2_diag = "BASE_DURATION_OPTIMAL"
            elif 66 <= length <= 90:
                c1_2_pts = 6.0
                c1_2_diag = "BASE_DURATION_EXTENDED_CONSTRUCTIVE"
            elif 15 <= length <= 19:
                c1_2_pts = 4.0
                c1_2_diag = "BASE_DURATION_COMPACT"
            elif 91 <= length <= 120:
                c1_2_pts = 2.0
                c1_2_diag = "BASE_DURATION_LATE_STAGE"
            else:
                c1_2_pts = 0.0
                c1_2_diag = "BASE_DURATION_OUT_OF_BOUNDS"

        c1_2 = ComponentScore(
            code="C1.2",
            name="Base Duration & Maturity",
            raw_value=length,
            points=c1_2_pts,
            max_points=8.0,
            is_valid=length >= 1,
            diagnostic=c1_2_diag,
        )

        # C1.3: Pivot Alignment (Max 7.0 pts)
        pivot = setup.pivot_price
        if pivot > 0.0 and close_price > 0.0:
            dist_pct = (abs(close_price - pivot) / pivot) * 100.0
            if dist_pct <= 1.50:
                c1_3_pts = 7.0
                c1_3_diag = "PIVOT_ALIGNMENT_EXCELLENT"
            elif dist_pct <= 3.00:
                c1_3_pts = 5.0
                c1_3_diag = "PIVOT_ALIGNMENT_GOOD"
            elif dist_pct <= 5.00:
                c1_3_pts = 3.0
                c1_3_diag = "PIVOT_ALIGNMENT_ACCEPTABLE"
            else:
                c1_3_pts = 0.0
                c1_3_diag = "PIVOT_ALIGNMENT_EXTENDED"
        else:
            dist_pct = None
            c1_3_pts = 0.0
            c1_3_diag = "PIVOT_PRICE_INVALID"

        c1_3 = ComponentScore(
            code="C1.3",
            name="Pivot Alignment",
            raw_value=round(dist_pct, 2) if dist_pct is not None else None,
            points=c1_3_pts,
            max_points=7.0,
            is_valid=dist_pct is not None,
            diagnostic=c1_3_diag,
        )

        c1_total = round(c1_1.points + c1_2.points + c1_3.points, 4)
        return c1_1, c1_2, c1_3, c1_total

    # ---------------------------------------------------------
    # Component 2: Volume & Institutional Accumulation (Max 20.0 pts)
    # ---------------------------------------------------------
    @classmethod
    def score_c2(
        cls,
        setup: Optional[SetupPatternResult] = None,
        up_down_vol_ratio: Optional[float] = None,
        vol_ratio_sessions: int = 50,
        is_ipo: bool = False,
        up_down_ratio: Optional[float] = None,
        dry_up_ratio: Optional[float] = None,
        n_up_down_bars: Optional[int] = None,
        n_dry_up_bars: Optional[int] = None,
    ) -> Tuple[ComponentScore, ComponentScore, float]:
        """Score C2.1 and C2.2."""
        ratio_val = up_down_ratio if up_down_ratio is not None else up_down_vol_ratio
        sessions = n_up_down_bars if n_up_down_bars is not None else vol_ratio_sessions
        dryup = (
            dry_up_ratio
            if dry_up_ratio is not None
            else (getattr(setup, "volume_dryup_ratio", None) if setup else None)
        )

        # C2.1: Up/Down Volume Ratio (Max 10.0 pts)
        min_sessions = 20 if is_ipo else 35
        if sessions < min_sessions or ratio_val is None or not math.isfinite(ratio_val):
            c2_1_pts = 0.0
            c2_1_diag = "UP_DOWN_VOLUME_HISTORY_INSUFFICIENT"
            c2_1_valid = False
        else:
            c2_1_valid = True
            ratio = ratio_val
            if ratio >= 1.50:
                c2_1_pts = 10.0
                c2_1_diag = "UP_DOWN_VOLUME_INSTITUTIONAL_HEAVY"
            elif ratio >= 1.20:
                c2_1_pts = 8.0
                c2_1_diag = "UP_DOWN_VOLUME_ACCUMULATION"
            elif ratio >= 1.00:
                c2_1_pts = 5.0
                c2_1_diag = "UP_DOWN_VOLUME_NEUTRAL_POSITIVE"
            elif ratio >= 0.80:
                c2_1_pts = 2.0
                c2_1_diag = "UP_DOWN_VOLUME_MILD_DISTRIBUTION"
            else:
                c2_1_pts = 0.0
                c2_1_diag = "UP_DOWN_VOLUME_DISTRIBUTION"

        c2_1 = ComponentScore(
            code="C2.1",
            name="Up/Down Volume Ratio",
            raw_value=round(ratio_val, 2) if ratio_val is not None else None,
            points=c2_1_pts,
            max_points=10.0,
            is_valid=c2_1_valid,
            diagnostic=c2_1_diag,
        )

        # C2.2: Volume Contraction / Dry-Up (Max 10.0 pts)
        if dryup is None or not math.isfinite(dryup) or dryup < 0.0:
            c2_2_pts = 0.0
            c2_2_diag = "VOLUME_DRYUP_DATA_MISSING"
            c2_2_valid = False
        else:
            c2_2_valid = True
            if dryup <= 0.40:
                c2_2_pts = 10.0
                c2_2_diag = "VOLUME_EXTREME_DRYUP"
            elif dryup <= 0.60:
                c2_2_pts = 8.0
                c2_2_diag = "VOLUME_HEALTHY_CONTRACTION"
            elif dryup <= 0.80:
                c2_2_pts = 5.0
                c2_2_diag = "VOLUME_MODERATE_CONTRACTION"
            elif dryup <= 1.00:
                c2_2_pts = 2.0
                c2_2_diag = "VOLUME_SLIGHT_CONTRACTION"
            else:
                c2_2_pts = 0.0
                c2_2_diag = "VOLUME_NO_CONTRACTION"

        c2_2 = ComponentScore(
            code="C2.2",
            name="Volume Contraction / Dry-Up",
            raw_value=round(dryup, 2) if dryup is not None else None,
            points=c2_2_pts,
            max_points=10.0,
            is_valid=c2_2_valid,
            diagnostic=c2_2_diag,
        )

        c2_total = round(c2_1.points + c2_2.points, 4)
        return c2_1, c2_2, c2_total

    # ---------------------------------------------------------
    # Component 3: Relative Strength & Momentum (Max 20.0 pts)
    # ---------------------------------------------------------
    @classmethod
    def score_c3(
        cls,
        stock_closes: Dict[int, float],  # {0: close_T, 63: close_T-63, 126: close_T-126, 252: close_T-252}
        benchmark_closes: Dict[int, float],  # same for benchmark
        listing_age: Optional[int],
        obs_count: int,
        rs_slope_norm: Optional[float] = None,
        config: Optional[ScoringConfig] = None,
    ) -> Tuple[ComponentScore, ComponentScore, float, str]:
        """Score C3.1 and C3.2 with complete young/mature partitioning.

        Returns:
            Tuple[c3_1, c3_2, c3_total, gate11_status]
        """
        # C3.1: Benchmark-Relative Excess Return (Max 12.0 pts)
        c3_1_pts = 0.0
        c3_1_valid = False
        c3_1_diag = "UNKNOWN"
        gate11_status = "FAILED"
        combined_rs: Optional[float] = None

        # Check for invalid listing metadata
        if (
            listing_age is None
            or isinstance(listing_age, bool)
            or not isinstance(listing_age, int)
            or listing_age < 0
            or isinstance(obs_count, bool)
            or not isinstance(obs_count, int)
            or obs_count < 0
        ):
            c3_1_diag = "STOCK_LISTING_METADATA_MISSING"
            gate11_status = "FAILED"
        elif listing_age == 0:
            # Bucket 0A: Pre-Listing
            c3_1_diag = "STOCK_NOT_YET_LISTED_OR_ZERO_AGE"
            gate11_status = "FAILED"
        elif 1 <= listing_age <= 14:
            # Bucket 1: Ultra-Young
            c3_1_diag = "INSUFFICIENT_HISTORY_FOR_RS"
            gate11_status = "FAILED"
        elif listing_age <= 252:
            # Young Stock Check (Buckets 2, 3, 4, 5, or Young Provider Gap)
            required_obs = max(1, listing_age - 3)
            if obs_count < required_obs:
                c3_1_diag = "YOUNG_LISTING_PROVIDER_DATA_GAP"
                gate11_status = "FAILED"
            else:
                # Benchmark check at T and required endpoint
                b_t = benchmark_closes.get(0)
                s_t = stock_closes.get(0)
                if b_t is None or s_t is None or b_t <= 0.0 or s_t <= 0.0:
                    c3_1_diag = "BENCHMARK_UNAVAILABLE"
                    gate11_status = "FAILED"
                elif 15 <= listing_age <= 63:
                    # Bucket 2: Listing-to-date
                    s_0 = stock_closes.get(listing_age) or stock_closes.get(obs_count)
                    b_0 = benchmark_closes.get(listing_age) or benchmark_closes.get(obs_count)
                    if s_0 and b_0 and s_0 > 0.0 and b_0 > 0.0:
                        s_ret = (s_t - s_0) / s_0
                        b_ret = (b_t - b_0) / b_0
                        combined_rs = (s_ret - b_ret) * 100.0
                        c3_1_valid = True
                        c3_1_diag = "YOUNG_IPO_LISTING_TO_DATE_RS"
                        gate11_status = "PASSED"
                    else:
                        c3_1_diag = "BENCHMARK_UNAVAILABLE"
                        gate11_status = "FAILED"
                elif 64 <= listing_age <= 126:
                    # Bucket 3: 63-session window
                    s_63 = stock_closes.get(63)
                    b_63 = benchmark_closes.get(63)
                    if s_63 and b_63 and s_63 > 0.0 and b_63 > 0.0:
                        s_ret = (s_t - s_63) / s_63
                        b_ret = (b_t - b_63) / b_63
                        combined_rs = (s_ret - b_ret) * 100.0
                        c3_1_valid = True
                        c3_1_diag = "YOUNG_LISTING_SINGLE_WINDOW_63D"
                        gate11_status = "PASSED"
                    else:
                        c3_1_diag = "BENCHMARK_UNAVAILABLE"
                        gate11_status = "FAILED"
                elif 127 <= listing_age <= 199:
                    # Bucket 4: Dual window (63 & 126)
                    s_63 = stock_closes.get(63)
                    b_63 = benchmark_closes.get(63)
                    s_126 = stock_closes.get(126)
                    b_126 = benchmark_closes.get(126)
                    if s_63 and b_63 and s_126 and b_126 and s_63 > 0 and b_63 > 0 and s_126 > 0 and b_126 > 0:
                        rs_63 = ((s_t - s_63) / s_63 - (b_t - b_63) / b_63) * 100.0
                        rs_126 = ((s_t - s_126) / s_126 - (b_t - b_126) / b_126) * 100.0
                        combined_rs = (4.0 / 7.0) * rs_63 + (3.0 / 7.0) * rs_126
                        c3_1_valid = True
                        c3_1_diag = "YOUNG_LISTING_DUAL_WINDOW_63_126"
                        gate11_status = "PASSED"
                    else:
                        c3_1_diag = "BENCHMARK_UNAVAILABLE"
                        gate11_status = "FAILED"
                else:
                    # Bucket 5: Transitional Listing (200-252)
                    s_63 = stock_closes.get(63)
                    b_63 = benchmark_closes.get(63)
                    s_126 = stock_closes.get(126)
                    b_126 = benchmark_closes.get(126)
                    if s_63 and b_63 and s_126 and b_126 and s_63 > 0 and b_63 > 0 and s_126 > 0 and b_126 > 0:
                        rs_63 = ((s_t - s_63) / s_63 - (b_t - b_63) / b_63) * 100.0
                        rs_126 = ((s_t - s_126) / s_126 - (b_t - b_126) / b_126) * 100.0
                        combined_rs = (4.0 / 7.0) * rs_63 + (3.0 / 7.0) * rs_126
                        c3_1_valid = True
                        c3_1_diag = "TRANSITIONAL_LISTING_DUAL_WINDOW"
                        gate11_status = "PASSED"
                    else:
                        c3_1_diag = "BENCHMARK_UNAVAILABLE"
                        gate11_status = "FAILED"
        else:
            # Mature Stock Partitioning (§6.1.2)
            b_t = benchmark_closes.get(0)
            b_63 = benchmark_closes.get(63)
            b_126 = benchmark_closes.get(126)
            b_252 = benchmark_closes.get(252)

            # Check Case M10: Benchmark missing or corrupted fails closed
            mature_min_obs = config.mature_min_observations if config else 228
            if (
                b_t is None
                or b_63 is None
                or b_126 is None
                or b_252 is None
                or b_t <= 0.0
                or b_63 <= 0.0
                or b_126 <= 0.0
                or b_252 <= 0.0
                or not math.isfinite(b_t)
                or not math.isfinite(b_63)
                or not math.isfinite(b_126)
                or not math.isfinite(b_252)
            ):
                c3_1_diag = "BENCHMARK_UNAVAILABLE"
                gate11_status = "FAILED"
            elif obs_count < mature_min_obs:
                # Case M9: Severe history gap
                c3_1_diag = "MATURE_STOCK_SEVERE_HISTORY_GAP"
                gate11_status = "FAILED"
            else:
                s_t = stock_closes.get(0)
                s_63 = stock_closes.get(63)
                s_126 = stock_closes.get(126)
                s_252 = stock_closes.get(252)

                if s_t is None or s_t <= 0.0 or not math.isfinite(s_t):
                    c3_1_diag = "STOCK_DATA_CORRUPTED"
                    gate11_status = "FAILED"
                else:
                    has_63 = s_63 is not None and s_63 > 0.0 and math.isfinite(s_63)
                    has_126 = s_126 is not None and s_126 > 0.0 and math.isfinite(s_126)
                    has_252 = s_252 is not None and s_252 > 0.0 and math.isfinite(s_252)

                    b_ret_63 = (b_t - b_63) / b_63
                    b_ret_126 = (b_t - b_126) / b_126
                    b_ret_252 = (b_t - b_252) / b_252

                    # Case M1: All 3 endpoints present
                    if has_63 and has_126 and has_252:
                        rs_63 = ((s_t - s_63) / s_63 - b_ret_63) * 100.0
                        rs_126 = ((s_t - s_126) / s_126 - b_ret_126) * 100.0
                        rs_252 = ((s_t - s_252) / s_252 - b_ret_252) * 100.0
                        combined_rs = 0.40 * rs_63 + 0.30 * rs_126 + 0.30 * rs_252
                        c3_1_valid = True
                        c3_1_diag = "MATURE_STOCK_TRIPLE_WINDOW_STANDARD"
                        gate11_status = "PASSED"

                    # Case M2: 252d missing
                    elif has_63 and has_126 and not has_252:
                        rs_63 = ((s_t - s_63) / s_63 - b_ret_63) * 100.0
                        rs_126 = ((s_t - s_126) / s_126 - b_ret_126) * 100.0
                        combined_rs = (4.0 / 7.0) * rs_63 + (3.0 / 7.0) * rs_126
                        c3_1_valid = True
                        c3_1_diag = "MATURE_STOCK_252D_ENDPOINT_FALLBACK"
                        gate11_status = "PASSED"

                    # Case M3: 126d missing
                    elif has_63 and not has_126 and has_252:
                        rs_63 = ((s_t - s_63) / s_63 - b_ret_63) * 100.0
                        rs_252 = ((s_t - s_252) / s_252 - b_ret_252) * 100.0
                        combined_rs = (4.0 / 7.0) * rs_63 + (3.0 / 7.0) * rs_252
                        c3_1_valid = True
                        c3_1_diag = "MATURE_STOCK_126D_ENDPOINT_FALLBACK"
                        gate11_status = "PASSED"

                    # Case M4: 63d missing
                    elif not has_63 and has_126 and has_252:
                        rs_126 = ((s_t - s_126) / s_126 - b_ret_126) * 100.0
                        rs_252 = ((s_t - s_252) / s_252 - b_ret_252) * 100.0
                        combined_rs = 0.50 * rs_126 + 0.50 * rs_252
                        c3_1_valid = True
                        c3_1_diag = "MATURE_STOCK_63D_ENDPOINT_RESTRICTED"
                        gate11_status = "RESTRICTED"

                    # Case M5: 126d & 252d missing
                    elif has_63 and not has_126 and not has_252:
                        combined_rs = ((s_t - s_63) / s_63 - b_ret_63) * 100.0
                        c3_1_valid = True
                        c3_1_diag = "MATURE_STOCK_TWO_ENDPOINTS_MISSING_RESTRICTED"
                        gate11_status = "RESTRICTED"

                    # Case M6: 63d & 252d missing
                    elif not has_63 and has_126 and not has_252:
                        combined_rs = ((s_t - s_126) / s_126 - b_ret_126) * 100.0
                        c3_1_valid = True
                        c3_1_diag = "MATURE_STOCK_TWO_ENDPOINTS_MISSING_RESTRICTED"
                        gate11_status = "RESTRICTED"

                    # Case M7: 63d & 126d missing
                    elif not has_63 and not has_126 and has_252:
                        combined_rs = ((s_t - s_252) / s_252 - b_ret_252) * 100.0
                        c3_1_valid = True
                        c3_1_diag = "MATURE_STOCK_TWO_ENDPOINTS_MISSING_RESTRICTED"
                        gate11_status = "RESTRICTED"

                    # Case M8: All 3 missing
                    else:
                        c3_1_diag = "MATURE_STOCK_ALL_ENDPOINTS_MISSING"
                        gate11_status = "FAILED"

        # Map combined RS to points per §6.1.2:
        # >+25% -> 12.0; +15-25% -> 9.5; +5-15% -> 7.0; 0-5% -> 4.0; <0% -> 0.0 pts
        if combined_rs is not None and c3_1_valid:
            if combined_rs > 25.0:
                c3_1_pts = 12.0
            elif combined_rs >= 15.0:
                c3_1_pts = 9.5
            elif combined_rs >= 5.0:
                c3_1_pts = 7.0
            elif combined_rs >= 0.0:
                c3_1_pts = 4.0
            else:
                c3_1_pts = 0.0

        c3_1 = ComponentScore(
            code="C3.1",
            name="Benchmark-Relative Excess Return vs Nifty 500",
            raw_value=round(combined_rs, 2) if combined_rs is not None else None,
            points=c3_1_pts,
            max_points=12.0,
            is_valid=c3_1_valid,
            diagnostic=c3_1_diag,
        )

        # C3.2: 3-Month Momentum / RS Velocity (Max 8.0 pts)
        if rs_slope_norm is not None and math.isfinite(rs_slope_norm):
            c3_2_valid = True
            slope = rs_slope_norm
            if slope >= 1.50:
                c3_2_pts = 8.0
                c3_2_diag = "MOMENTUM_VELOCITY_VERY_STRONG"
            elif slope >= 1.00:
                c3_2_pts = 6.0
                c3_2_diag = "MOMENTUM_VELOCITY_STRONG"
            elif slope >= 0.50:
                c3_2_pts = 4.0
                c3_2_diag = "MOMENTUM_VELOCITY_MODERATE"
            elif slope >= 0.00:
                c3_2_pts = 2.0
                c3_2_diag = "MOMENTUM_VELOCITY_MILD_POSITIVE"
            else:
                c3_2_pts = 0.0
                c3_2_diag = "MOMENTUM_VELOCITY_NEGATIVE"
        else:
            c3_2_pts = 0.0
            c3_2_valid = False
            c3_2_diag = "MOMENTUM_VELOCITY_DATA_MISSING"

        c3_2 = ComponentScore(
            code="C3.2",
            name="3-Month Momentum / RS Velocity",
            raw_value=round(rs_slope_norm, 2) if rs_slope_norm is not None else None,
            points=c3_2_pts,
            max_points=8.0,
            is_valid=c3_2_valid,
            diagnostic=c3_2_diag,
        )

        c3_total = round(c3_1.points + c3_2.points, 4)
        return c3_1, c3_2, c3_total, gate11_status

    # ---------------------------------------------------------
    # Component 4: Base Stage & Structural Continuation (Max 15.0 pts)
    # ---------------------------------------------------------
    @classmethod
    def score_c4(
        cls,
        base_geometry: Optional[BaseGeometry] = None,
        base_stage: Any = 1,
        is_base_on_base: bool = False,
        near_escalation: bool = False,
        prior_trend_gain_pct: Optional[float] = None,
        listing_age: Optional[int] = None,
        n_obs: Optional[int] = None,
    ) -> Tuple[ComponentScore, ComponentScore, float, GateResult]:
        """Score C4.1 and C4.2 with complete 15-case decision table.

        Returns:
            Tuple[c4_1, c4_2, c4_total, gate3_result]
        """
        # C4.1: Prior Trend Strength (Max 7.0 pts)
        advance = (
            prior_trend_gain_pct
            if prior_trend_gain_pct is not None
            else getattr(base_geometry, "prior_advance_pct", 0.0)
        )
        if advance is None or not math.isfinite(advance) or advance < 15.0:
            c4_1_pts = 0.0
            c4_1_diag = "PRIOR_ADVANCE_INSUFFICIENT"
        elif advance >= 100.0:
            c4_1_pts = 7.0
            c4_1_diag = "PRIOR_TREND_POWERFUL"
        elif advance >= 50.0:
            c4_1_pts = 5.5
            c4_1_diag = "PRIOR_TREND_STRONG"
        elif advance >= 30.0:
            c4_1_pts = 4.0
            c4_1_diag = "PRIOR_TREND_MODERATE"
        else:  # 15.0 <= advance < 30.0
            c4_1_pts = 2.0
            c4_1_diag = "PRIOR_TREND_MILD"

        c4_1 = ComponentScore(
            code="C4.1",
            name="Prior Trend Strength",
            raw_value=round(advance, 2) if advance is not None else None,
            points=c4_1_pts,
            max_points=7.0,
            is_valid=True,
            diagnostic=c4_1_diag,
        )

        # C4.2: Base Stage & Base-on-Base Escalation (Max 8.0 pts) - 15-case decision table
        c4_2_pts = 0.5
        c4_2_valid = False
        gate3_result = GateResult.FAILED
        c4_2_diag = "INVALID_BASE_STAGE_FAIL_CLOSED"

        if not is_valid_base_stage(base_stage):
            c4_2_pts = 0.5
            c4_2_diag = "INVALID_BASE_STAGE_FAIL_CLOSED"
            gate3_result = GateResult.FAILED
        else:
            stage_int = int(base_stage)
            c4_2_valid = True

            if stage_int == 1:
                if is_base_on_base:
                    # Row 3: Contradictory
                    c4_2_pts = 1.0
                    c4_2_diag = "CONTRADICTORY_BASE_STAGE_FLAGS"
                    gate3_result = GateResult.PASSED
                elif near_escalation:
                    # Row 5: Near escalation
                    c4_2_pts = 7.5
                    c4_2_diag = "BASE_STAGE_1_NEAR_ESCALATION"
                    gate3_result = GateResult.PASSED
                else:
                    # Row 4: Standard early base
                    c4_2_pts = 8.0
                    c4_2_diag = "BASE_STAGE_1_PRIME"
                    gate3_result = GateResult.PASSED

            elif stage_int == 2:
                if is_base_on_base:
                    # Row 7: Base-on-base compounder
                    c4_2_pts = 8.0
                    c4_2_diag = "BASE_STAGE_2_BASE_ON_BASE_COMPOUNDER"
                    gate3_result = GateResult.PASSED
                elif near_escalation:
                    # Row 8: Near escalation
                    c4_2_pts = 6.5
                    c4_2_diag = "BASE_STAGE_2_NEAR_ESCALATION"
                    gate3_result = GateResult.PASSED
                else:
                    # Row 6: Standard continuation
                    c4_2_pts = 7.0
                    c4_2_diag = "BASE_STAGE_2_CONSTRUCTIVE"
                    gate3_result = GateResult.PASSED

            elif stage_int == 3:
                if is_base_on_base:
                    # Row 10: Base-on-base
                    c4_2_pts = 6.0
                    c4_2_diag = "BASE_STAGE_3_BASE_ON_BASE"
                    gate3_result = GateResult.PASSED
                elif near_escalation:
                    # Row 11: Near escalation
                    c4_2_pts = 4.5
                    c4_2_diag = "BASE_STAGE_3_NEAR_ESCALATION"
                    gate3_result = GateResult.PASSED
                else:
                    # Row 9: Late continuation
                    c4_2_pts = 5.0
                    c4_2_diag = "BASE_STAGE_3_MATURING"
                    gate3_result = GateResult.PASSED

            elif stage_int == 4:
                if near_escalation:
                    # Row 13: Near escalation
                    c4_2_pts = 2.5
                    c4_2_diag = "BASE_STAGE_4_NEAR_ESCALATION"
                    gate3_result = GateResult.RESTRICTED
                else:
                    # Row 12: Exhaustion candidate
                    c4_2_pts = 3.0
                    c4_2_diag = "BASE_STAGE_4_LATE_EXHAUSTION"
                    gate3_result = GateResult.RESTRICTED

            else:  # stage >= 5
                # Row 14: Exhausted / Disqualified
                c4_2_pts = 1.0
                c4_2_diag = "BASE_STAGE_5_EXHAUSTED"
                gate3_result = GateResult.FAILED

        c4_2 = ComponentScore(
            code="C4.2",
            name="Base Stage & Escalation",
            raw_value=base_stage if not isinstance(base_stage, bool) else str(base_stage),
            points=c4_2_pts,
            max_points=8.0,
            is_valid=c4_2_valid,
            diagnostic=c4_2_diag,
        )

        c4_total = round(c4_1.points + c4_2.points, 4)
        return c4_1, c4_2, c4_total, gate3_result

    # ---------------------------------------------------------
    # Component 5: Trend & Regime Alignment (Max 10.0 pts)
    # ---------------------------------------------------------
    @classmethod
    def score_c5(
        cls,
        cycle_phase: Optional[CyclePhase] = None,
        reset_status: Optional[CycleResetStatus] = None,
        cycle_confidence: Optional[float] = None,
        close_price: Optional[float] = None,
        ema20: Optional[float] = None,
        sma50: Optional[float] = None,
        sma200: Optional[float] = None,
        slope50: Optional[Any] = None,
        slope200: Optional[Any] = None,
        listing_age: Optional[int] = 300,
        n_obs: Optional[int] = 250,
        phase: Optional[CyclePhase] = None,
        sma200_slope: Optional[float] = None,
        sma50_slope: Optional[float] = None,
    ) -> Tuple[ComponentScore, ComponentScore, float]:
        """Score C5.1 and C5.2 with complete 25-case decision table."""
        resolved_phase = cycle_phase or phase
        conf = cycle_confidence if cycle_confidence is not None else 0.80

        # C5.1: Cycle Phase Confluence (Max 6.0 pts)
        c5_1_pts = 0.0
        c5_1_valid = False
        c5_1_diag = "UNKNOWN"

        if (
            conf is None
            or isinstance(conf, bool)
            or not isinstance(conf, (int, float))
            or not math.isfinite(conf)
            or conf < 0.0
            or conf > 1.0
        ):
            c5_1_diag = "CYCLE_CONFIDENCE_INVALID_FAIL_CLOSED"
            c5_1_valid = False
        elif resolved_phase == CyclePhase.MARKUP and reset_status == CycleResetStatus.ACTIVE:
            c5_1_valid = True
            if conf >= 0.60:
                c5_1_pts = 6.0
                c5_1_diag = "CYCLE_MARKUP_ACTIVE_HIGH_CONFIDENCE"
            else:
                c5_1_pts = 4.5
                c5_1_diag = "CYCLE_MARKUP_ACTIVE_MODERATE_CONFIDENCE"
        elif reset_status == CycleResetStatus.PENDING_CYCLE_RESET:
            c5_1_valid = True
            c5_1_pts = 3.0
            c5_1_diag = "CYCLE_PENDING_RESET"
        elif resolved_phase == CyclePhase.ACCUMULATION:
            c5_1_valid = True
            c5_1_pts = 3.0
            c5_1_diag = "CYCLE_ACCUMULATION"
        elif resolved_phase == CyclePhase.TRANSITION:
            c5_1_valid = True
            c5_1_pts = 1.5
            c5_1_diag = "CYCLE_TRANSITION"
        elif resolved_phase == CyclePhase.DISTRIBUTION:
            c5_1_valid = True
            c5_1_pts = 0.5
            c5_1_diag = "CYCLE_DISTRIBUTION"
        elif resolved_phase == CyclePhase.MARKDOWN:
            c5_1_valid = True
            c5_1_pts = 0.0
            c5_1_diag = "CYCLE_MARKDOWN"
        else:
            c5_1_valid = False
            c5_1_pts = 0.0
            c5_1_diag = "CYCLE_UNKNOWN_OR_CORRUPTED"

        c5_1 = ComponentScore(
            code="C5.1",
            name="Cycle Phase Confluence",
            raw_value=resolved_phase.value if resolved_phase else None,
            points=c5_1_pts,
            max_points=6.0,
            is_valid=c5_1_valid,
            diagnostic=c5_1_diag,
        )

        # C5.2: Moving Average Trend Stack (Max 4.0 pts) - Complete 25-Case Partitioned Table
        def parse_slope(s: Any, num_slope: Optional[float]) -> str:
            if isinstance(s, str):
                su = s.strip().upper()
                if su in ("RISING", "FLAT", "FALLING", "MISSING"):
                    return su
            if num_slope is not None and math.isfinite(num_slope):
                if num_slope > 0.01:
                    return "RISING"
                if num_slope < -0.01:
                    return "FALLING"
                return "FLAT"
            return "MISSING"

        sl50 = parse_slope(slope50, sma50_slope)
        sl200 = parse_slope(slope200, sma200_slope)

        c5_2_pts = 0.0
        c5_2_valid = False
        c5_2_diag: str

        age = listing_age if listing_age is not None else 300
        n_obs_count = n_obs if n_obs is not None else 250

        # Row 1: Missing, Non-Finite, or <= 0: Close, EMA20, or SMA50
        if (
            close_price is None
            or ema20 is None
            or sma50 is None
            or not math.isfinite(close_price)
            or not math.isfinite(ema20)
            or not math.isfinite(sma50)
            or close_price <= 0.0
            or ema20 <= 0.0
            or sma50 <= 0.0
        ):
            c5_2_pts = 0.0
            c5_2_diag = "MA_DATA_INSUFFICIENT_OR_CORRUPTED"

        # Row 2: Counter-Trend: Close < SMA(50)
        elif close_price < sma50:
            c5_2_pts = 0.0
            c5_2_valid = True
            c5_2_diag = "MA_COUNTER_TREND_BELOW_SMA50"

        # Row 3: Partial Alignment: Close >= SMA50, but Close < EMA20 or EMA20 < SMA50
        elif close_price < ema20 or ema20 < sma50:
            c5_2_pts = 1.5
            c5_2_valid = True
            c5_2_diag = "MA_PARTIAL_ALIGNMENT"

        # Stack Aligned: Close >= EMA20 >= SMA50 > 0
        elif age < 200:
            # Young Stock Rows 4-7
            c5_2_valid = True
            if sl50 == "RISING":
                c5_2_pts = 3.0
                c5_2_diag = "MA_IPO_ALIGNED_SMA50_RISING"
            elif sl50 == "FLAT":
                c5_2_pts = 2.0
                c5_2_diag = "MA_IPO_ALIGNED_SMA50_FLAT"
            elif sl50 == "FALLING":
                c5_2_pts = 1.5
                c5_2_diag = "MA_IPO_ALIGNED_SMA50_FALLING"
            else:
                c5_2_pts = 2.0
                c5_2_diag = "MA_IPO_ALIGNED_SMA50_SLOPE_MISSING"

        else:
            # Mature Stock Rows 8-25 (listing_age >= 200)
            # Row 8: Missing, Non-Finite, <=0 SMA200 or Nobs < 200
            if (
                sma200 is None
                or not math.isfinite(sma200)
                or sma200 <= 0.0
                or n_obs_count < 200
            ):
                c5_2_pts = 0.0
                c5_2_diag = "MA_SMA200_CORRUPTED_FAIL_CLOSED"

            # Row 9: Stack Inversion (SMA50 < SMA200)
            elif sma50 < sma200:
                c5_2_pts = 2.0
                c5_2_valid = True
                c5_2_diag = "MA_STACK_BELOW_SMA200"

            # Rows 10-25: Full Stack (Close >= EMA20 >= SMA50 >= SMA200 > 0)
            else:
                c5_2_valid = True
                matrix = {
                    ("RISING", "RISING"): (4.0, "MA_FULL_STACK_RISING_RISING"),
                    ("RISING", "FLAT"): (3.5, "MA_FULL_STACK_RISING_FLAT"),
                    ("RISING", "FALLING"): (2.5, "MA_FULL_STACK_RISING_FALLING"),
                    ("RISING", "MISSING"): (3.0, "MA_FULL_STACK_RISING_MISSING"),
                    ("FLAT", "RISING"): (3.0, "MA_FULL_STACK_FLAT_RISING"),
                    ("FLAT", "FLAT"): (2.5, "MA_FULL_STACK_FLAT_FLAT"),
                    ("FLAT", "FALLING"): (2.0, "MA_FULL_STACK_FLAT_FALLING"),
                    ("FLAT", "MISSING"): (2.0, "MA_FULL_STACK_FLAT_MISSING"),
                    ("FALLING", "RISING"): (2.0, "MA_FULL_STACK_FALLING_RISING"),
                    ("FALLING", "FLAT"): (1.5, "MA_FULL_STACK_FALLING_FLAT"),
                    ("FALLING", "FALLING"): (1.0, "MA_FULL_STACK_FALLING_FALLING"),
                    ("FALLING", "MISSING"): (1.0, "MA_FULL_STACK_FALLING_MISSING"),
                    ("MISSING", "RISING"): (2.5, "MA_FULL_STACK_MISSING_RISING"),
                    ("MISSING", "FLAT"): (2.0, "MA_FULL_STACK_MISSING_FLAT"),
                    ("MISSING", "FALLING"): (1.5, "MA_FULL_STACK_MISSING_FALLING"),
                    ("MISSING", "MISSING"): (1.5, "MA_FULL_STACK_MISSING_MISSING"),
                }
                c5_2_pts, c5_2_diag = matrix.get((sl50, sl200), (1.5, "MA_FULL_STACK_MISSING_MISSING"))

        c5_2 = ComponentScore(
            code="C5.2",
            name="Moving Average Trend Stack",
            raw_value={"close": close_price, "ema20": ema20, "sma50": sma50, "sma200": sma200},
            points=c5_2_pts,
            max_points=4.0,
            is_valid=c5_2_valid,
            diagnostic=c5_2_diag,
        )

        c5_total = round(c5_1.points + c5_2.points, 4)
        return c5_1, c5_2, c5_total

    # ---------------------------------------------------------
    # Component 6: Execution Feasibility & Liquidity (Max 10.0 pts)
    # ---------------------------------------------------------
    @classmethod
    def score_c6(
        cls,
        pricing: PricingGeometry,
        adto_cr: Optional[float],
        n_volume_bars: int = 20,
        is_ipo: bool = False,
        adto_bars_count: Optional[int] = None,
        config: Optional[ScoringConfig] = None,
    ) -> Tuple[ComponentScore, ComponentScore, float]:
        """Score C6.1 and C6.2."""
        # C6.1: Asymmetric Reward-to-Risk Ratio (Max 5.0 pts)
        rr = pricing.reward_to_risk
        if rr is None or not math.isfinite(rr) or rr <= 0.0:
            c6_1_pts = 0.0
            c6_1_diag = "INVALID_RR_GEOMETRY"
            c6_1_valid = False
        elif rr >= 3.0:
            c6_1_pts = 5.0
            c6_1_diag = "ASYMMETRIC_RR_PRIME"
            c6_1_valid = True
        elif rr >= 2.5:
            c6_1_pts = 4.0
            c6_1_diag = "ASYMMETRIC_RR_STRONG"
            c6_1_valid = True
        elif rr >= 2.0:
            c6_1_pts = 3.0
            c6_1_diag = "ASYMMETRIC_RR_ACCEPTABLE"
            c6_1_valid = True
        elif rr >= 1.5:
            c6_1_pts = 1.5
            c6_1_diag = "ASYMMETRIC_RR_MARGINAL"
            c6_1_valid = True
        else:
            c6_1_pts = 0.0
            c6_1_diag = "ASYMMETRIC_RR_INSUFFICIENT"
            c6_1_valid = True

        c6_1 = ComponentScore(
            code="C6.1",
            name="Reward-to-Risk Ratio (R:R)",
            raw_value=round(rr, 2) if rr is not None else None,
            points=c6_1_pts,
            max_points=5.0,
            is_valid=c6_1_valid,
            diagnostic=c6_1_diag,
        )

        # C6.2: Institutional Liquidity ADTO20 (Max 5.0 pts)
        bars_count = adto_bars_count if adto_bars_count is not None else n_volume_bars
        min_bars_mature = config.min_volume_bars_mature if config else 15
        min_bars_ipo = config.min_volume_bars_ipo if config else 10
        min_bars = min_bars_ipo if is_ipo else min_bars_mature

        min_watch = config.min_adto_cr_watch if config else 0.75
        min_buy = config.min_adto_cr_buy if config else 2.00
        c6_2_valid = True

        if bars_count < min_bars:
            c6_2_pts = 0.0
            c6_2_valid = False
            c6_2_diag = "INSUFFICIENT_LIQUIDITY_BARS"
        elif adto_cr is None or not math.isfinite(adto_cr) or adto_cr < min_watch:
            c6_2_pts = 0.0
            c6_2_diag = "LIQUIDITY_BELOW_0_75_CR"
        elif adto_cr < min_buy:
            c6_2_pts = 1.5
            c6_2_diag = "THIN_LIQUIDITY_WATCHLIST_RESTRICTED"
        elif adto_cr < 5.0:
            c6_2_pts = 3.0
            c6_2_diag = "STANDARD_SWING_LIQUIDITY"
        elif adto_cr < 10.0:
            c6_2_pts = 4.0
            c6_2_diag = "CLEAN_MIDCAP_LIQUIDITY"
        else:
            c6_2_pts = 5.0
            c6_2_diag = "LARGE_CAP_INSTITUTIONAL_LIQUIDITY"

        c6_2 = ComponentScore(
            code="C6.2",
            name="Institutional Liquidity ADTO20",
            raw_value=round(adto_cr, 4) if adto_cr is not None else None,
            points=c6_2_pts,
            max_points=5.0,
            is_valid=c6_2_valid,
            diagnostic=c6_2_diag,
        )

        c6_total = round(c6_1.points + c6_2.points, 4)
        return c6_1, c6_2, c6_total

    @classmethod
    def calculate_score_breakdown(
        cls,
        c1: Tuple[ComponentScore, ComponentScore, ComponentScore, float],
        c2: Tuple[ComponentScore, ComponentScore, float],
        c3: Tuple[ComponentScore, ComponentScore, float, str],
        c4: Tuple[ComponentScore, ComponentScore, float, GateResult],
        c5: Tuple[ComponentScore, ComponentScore, float],
        c6: Tuple[ComponentScore, ComponentScore, float],
        overhead_deduction: float,
        config: Optional[ScoringConfig] = None,
    ) -> ScoreBreakdown:
        """Combine all 6 dimensions into complete score breakdown with configurable weights."""
        c1_scale = (config.c1_setup_structure_max / 25.0) if config else 1.0
        c2_scale = (config.c2_volume_accumulation_max / 20.0) if config else 1.0
        c3_scale = (config.c3_relative_strength_max / 20.0) if config else 1.0
        c4_scale = (config.c4_base_stage_max / 15.0) if config else 1.0
        c5_scale = (config.c5_trend_regime_max / 10.0) if config else 1.0
        c6_scale = (config.c6_liquidity_execution_max / 10.0) if config else 1.0

        def scale_comp(cs: ComponentScore, scale: float) -> ComponentScore:
            if scale == 1.0:
                return cs
            return ComponentScore(
                code=cs.code,
                name=cs.name,
                raw_value=cs.raw_value,
                points=round(cs.points * scale, 4),
                max_points=round(cs.max_points * scale, 4),
                is_valid=cs.is_valid,
                diagnostic=cs.diagnostic,
            )

        c1_1 = scale_comp(c1[0], c1_scale)
        c1_2 = scale_comp(c1[1], c1_scale)
        c1_3 = scale_comp(c1[2], c1_scale)
        c1_total = round(c1[3] * c1_scale, 4)

        c2_1 = scale_comp(c2[0], c2_scale)
        c2_2 = scale_comp(c2[1], c2_scale)
        c2_total = round(c2[2] * c2_scale, 4)

        c3_1 = scale_comp(c3[0], c3_scale)
        c3_2 = scale_comp(c3[1], c3_scale)
        c3_total = round(c3[2] * c3_scale, 4)

        c4_1 = scale_comp(c4[0], c4_scale)
        c4_2 = scale_comp(c4[1], c4_scale)
        c4_total = round(c4[2] * c4_scale, 4)

        c5_1 = scale_comp(c5[0], c5_scale)
        c5_2 = scale_comp(c5[1], c5_scale)
        c5_total = round(c5[2] * c5_scale, 4)

        c6_1 = scale_comp(c6[0], c6_scale)
        c6_2 = scale_comp(c6[1], c6_scale)
        c6_total = round(c6[2] * c6_scale, 4)

        gross_score = round(c1_total + c2_total + c3_total + c4_total + c5_total + c6_total, 4)
        # Deduct overhead penalty: Net = max(0.0, Gross - D_overhead)
        net_score = round(max(0.0, gross_score - overhead_deduction), 4)

        return ScoreBreakdown(
            c1_1=c1_1,
            c1_2=c1_2,
            c1_3=c1_3,
            c1_total=c1_total,
            c2_1=c2_1,
            c2_2=c2_2,
            c2_total=c2_total,
            c3_1=c3_1,
            c3_2=c3_2,
            c3_total=c3_total,
            c4_1=c4_1,
            c4_2=c4_2,
            c4_total=c4_total,
            c5_1=c5_1,
            c5_2=c5_2,
            c5_total=c5_total,
            c6_1=c6_1,
            c6_2=c6_2,
            c6_total=c6_total,
            gross_score=gross_score,
            overhead_deduction=overhead_deduction,
            net_score=net_score,
        )
