"""Market Regime Classification Engine (Level 1 Benchmark Posture and Level 2 Portfolio Precedence Cascade)."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.risk_engine.config import RiskConfig
from swing_automate.risk_engine.models import (
    BenchmarkData,
    BenchmarkPosture,
    BreadthData,
    FTDPhase,
    FTDStatus,
    MarketRegime,
)


def classify_benchmark_state(
    b_data: BenchmarkData,
    current_session: int,
    config: RiskConfig,
) -> Tuple[BenchmarkPosture, FTDStatus]:
    """
    Evaluates individual benchmark posture and active FTD lifecycle in strict hierarchical order:
    1. Input Boundary Validation
    2A. Rally-Low Breach State Invalidation & Lifecycle Mutation (Precedence & Persistence Invariant)
    2B. Distribution Day Saturation (DEFENSIVE_DISTRIBUTION)
    3A. Rally-Low Breach Posture Resolution (CORRECTION)
    3B. Active Rally Attempt in Progress (RALLY_ATTEMPT)
    3C. Stale Rally Attempt (RALLY_ATTEMPT_STALE)
    3D. Day 1 Rally Failure or Correction Continuity / Rebound Rejection (CORRECTION)
    4. Elevated Distribution or Technical Pressure (PRESSURE)
    5. Deep Correction without Active FTD (CORRECTION)
    6. Constructive Baseline Uptrend (CONSTRUCTIVE_UPTREND)
    Fallback: PRESSURE
    """
    # 1. Input Boundary Validation
    required_numerics = [
        b_data.close, b_data.low, b_data.high, b_data.open, b_data.volume,
        b_data.ma20, b_data.ma50, b_data.ma200
    ]
    if (
        b_data.is_stale
        or b_data.is_missing
        or b_data.history_len < config.min_benchmark_history_sessions
        or any(x is None or not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x) or x <= 0.0 for x in required_numerics)
    ):
        return BenchmarkPosture.DATA_INVALID, FTDStatus(phase=FTDPhase.NONE, ftd_session_index=None, ftd_low=None)

    # Update active FTD lifecycle against current session and price action
    current_ftd = b_data.ftd_status.update_lifecycle(
        current_session=current_session,
        current_low=b_data.low,
        close=b_data.close,
        ma20=b_data.ma20,
        ma50=b_data.ma50,
        ma200=b_data.ma200,
        distribution_days_25=b_data.distribution_days_25,
        config=config,
    )

    # Blocker 1: Evaluate FTD Confirmation Trigger if rally attempt is active and FTD is not already active
    if not current_ftd.is_active and b_data.rally_attempt_active:
        current_ftd = current_ftd.evaluate_ftd_trigger(
            current_session=current_session,
            rally_attempt_active=b_data.rally_attempt_active,
            rally_day=b_data.rally_day,
            rally_low=b_data.rally_low if b_data.rally_low is not None else 0.0,
            current_low=b_data.low,
            close=b_data.close,
            prev_close=b_data.prev_close,
            volume=b_data.volume,
            prev_volume=b_data.prev_volume,
            five_day_high=b_data.five_day_high,
            config=config,
        )

    # Persist the evaluated FTD lifecycle state back to b_data (Issue 1)
    b_data.ftd_status = current_ftd

    # 2A. Rally-Low Breach State Invalidation & Lifecycle Mutation (Precedence & Persistence Invariant, Revision 2.6)
    # If a rally attempt was active and current low breaches below the locked rally low (Low_t < L_rally),
    # the rally is immediately and permanently invalidated, persisting all 4 state mutations regardless of DD count:
    # 1. Sets rally_attempt_active = False.
    # 2. Updates stored correction low to the breached session's low (correction_low = Low_t).
    # 3. Clears/resets the invalidated rally's session state (rally_day = 0, rally_low = None, in_correction = True)
    #    so it cannot reactivate on a subsequent recovery.
    # 4. Keeps FTD state INVALIDATED consistently (ftd_status = FTDStatus(phase=FTDPhase.INVALIDATED, ...)).
    has_rally_breached = b_data.rally_attempt_active and (b_data.rally_low is not None) and (b_data.low < b_data.rally_low)
    if has_rally_breached:
        b_data.rally_attempt_active = False
        b_data.correction_low = b_data.low
        b_data.rally_day = 0
        b_data.rally_low = None
        b_data.in_correction = True
        b_data.ftd_status = FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=None, ftd_low=None)
        current_ftd = b_data.ftd_status

    # 2B. Distribution Day Saturation (>= config.dd_defensive_threshold)
    # Precedence Rule: When DD >= config.dd_defensive_threshold, the benchmark posture is DEFENSIVE_DISTRIBUTION.
    # If a rally-low breach occurred on this same session, the 4-point rally invalidation in Step 2A has already executed,
    # ensuring FTD and rally lifecycle states both remain INVALIDATED and cannot resurrect across sessions.
    if b_data.distribution_days_25 >= config.dd_defensive_threshold:
        return BenchmarkPosture.DEFENSIVE_DISTRIBUTION, b_data.ftd_status

    # 3A. Rally-Low Breach Posture Resolution
    # If the rally attempt was breached (and DD is below defensive threshold), return CORRECTION with INVALIDATED FTD.
    if has_rally_breached:
        return BenchmarkPosture.CORRECTION, b_data.ftd_status

    # 3B. Active Rally Attempt in Progress (Days 1 to config.ftd_max_session holding Low_t >= L_rally, without active FTD)
    if (
        b_data.rally_attempt_active
        and b_data.rally_day <= config.ftd_max_session
        and not current_ftd.is_active
        and (b_data.rally_low is not None and b_data.low >= b_data.rally_low)
    ):
        return BenchmarkPosture.RALLY_ATTEMPT, b_data.ftd_status

    # 3C. Stale Rally Attempt (Day 8+ holding Low_t >= L_rally, without active FTD)
    if (
        b_data.rally_attempt_active
        and b_data.rally_day > config.ftd_max_session
        and not current_ftd.is_active
        and (b_data.rally_low is not None and b_data.low >= b_data.rally_low)
    ):
        return BenchmarkPosture.RALLY_ATTEMPT_STALE, b_data.ftd_status

    # 3D. Day 1 Rally Failure or Correction Continuity (Including Rebound Rejection)
    # When an index is undergoing a correction and attempts a Day 1 reversal (or rebounds post-invalidation):
    # If any Day 1 condition fails (or price rebounds without establishing Low <= correction_low),
    # it must produce the documented CORRECTION posture consistently.
    if b_data.in_correction and not b_data.rally_attempt_active and not current_ftd.is_active:
        b_data.ftd_status = FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=None, ftd_low=None)
        return BenchmarkPosture.CORRECTION, b_data.ftd_status

    # 4. Elevated Distribution or Technical Pressure
    is_elevated_dd = (config.dd_pressure_threshold <= b_data.distribution_days_25 < config.dd_defensive_threshold)
    is_technical_pressure = (b_data.close < b_data.ma50 and b_data.ma50 > b_data.ma200)
    if is_elevated_dd or is_technical_pressure:
        return BenchmarkPosture.PRESSURE, b_data.ftd_status

    # 5. Deep Correction (Close below 50 and 200 DMA without Active FTD)
    # Blocker 1: Must check `not current_ftd.is_active` so an index with a newly confirmed or active FTD
    # recovering under moving averages is not wiped out into CORRECTION.
    if b_data.close < b_data.ma50 and b_data.close < b_data.ma200 and not current_ftd.is_active:
        b_data.ftd_status = FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=None, ftd_low=None)
        return BenchmarkPosture.CORRECTION, b_data.ftd_status

    # 6. Constructive Baseline Uptrend (Low distribution days, price above 50 and 200 DMA)
    if b_data.close > b_data.ma50 and b_data.ma50 > b_data.ma200 and b_data.distribution_days_25 < config.dd_pressure_threshold:
        return BenchmarkPosture.CONSTRUCTIVE_UPTREND, b_data.ftd_status

    # Deterministic Fallback (Covers active FTD recovering under moving averages -> State 10 PRESSURE)
    return BenchmarkPosture.PRESSURE, b_data.ftd_status


def classify_market_regime(
    n50_posture: BenchmarkPosture,
    n50_ftd: FTDStatus,
    n500_posture: BenchmarkPosture,
    n500_ftd: FTDStatus,
    n50_dd: int,
    n500_dd: int,
    breadth_50: float,
    breadth_200: float,
    breadth_valid: bool,
    config: RiskConfig,
) -> MarketRegime:
    """
    Exhaustive Precedence Decision Function.
    Evaluates Priority 1 through Priority 9 with zero fall-through.
    """
    # PRIORITY 1: Feed Integrity & Breadth Quorum Fail-Closed
    if (
        n50_posture == BenchmarkPosture.DATA_INVALID
        or n500_posture == BenchmarkPosture.DATA_INVALID
        or not breadth_valid
        or not math.isfinite(breadth_50)
        or not math.isfinite(breadth_200)
        or breadth_50 < 0.0
        or breadth_50 > 100.0
        or breadth_200 < 0.0
        or breadth_200 > 100.0
    ):
        return MarketRegime.DEFENSIVE_PRESERVATION

    # PRIORITY 2: Distribution Day Saturation
    if (
        n50_posture == BenchmarkPosture.DEFENSIVE_DISTRIBUTION
        or n500_posture == BenchmarkPosture.DEFENSIVE_DISTRIBUTION
        or n50_dd >= config.dd_defensive_threshold
        or n500_dd >= config.dd_defensive_threshold
    ):
        return MarketRegime.DEFENSIVE_PRESERVATION

    # PRIORITY 3: Severe Long-Term Breadth Collapse
    if breadth_200 < config.breadth_collapse_pct:
        return MarketRegime.DEFENSIVE_PRESERVATION

    # PRIORITY 4: Dual Benchmark Correction
    if (
        n50_posture == BenchmarkPosture.CORRECTION
        and n500_posture == BenchmarkPosture.CORRECTION
        and not n50_ftd.is_active
        and not n500_ftd.is_active
    ):
        return MarketRegime.MARKET_IN_CORRECTION

    # PRIORITY 5: Single Benchmark Correction Without Active Rally / Active FTD
    if (
        (n50_posture == BenchmarkPosture.CORRECTION or n500_posture == BenchmarkPosture.CORRECTION)
        and n50_posture != BenchmarkPosture.RALLY_ATTEMPT
        and n500_posture != BenchmarkPosture.RALLY_ATTEMPT
        and not n50_ftd.is_active
        and not n500_ftd.is_active
    ):
        return MarketRegime.MARKET_IN_CORRECTION

    # PRIORITY 6: Active Rally Attempt or Genuine Asymmetric Active FTD Conflict
    if (
        n50_posture == BenchmarkPosture.RALLY_ATTEMPT
        or n500_posture == BenchmarkPosture.RALLY_ATTEMPT
        or (n50_ftd.is_active and n500_posture == BenchmarkPosture.CORRECTION)
        or (n500_ftd.is_active and n50_posture == BenchmarkPosture.CORRECTION)
    ):
        return MarketRegime.RALLY_ATTEMPT

    # PRIORITY 7: Elevated Distribution or Weak Breadth
    is_n50_elevated_dd = (config.dd_pressure_threshold <= n50_dd < config.dd_defensive_threshold)
    is_n500_elevated_dd = (config.dd_pressure_threshold <= n500_dd < config.dd_defensive_threshold)
    is_weak_breadth = (breadth_50 < config.breadth_weak_pct)
    if is_n50_elevated_dd or is_n500_elevated_dd or is_weak_breadth:
        return MarketRegime.UPTREND_UNDER_PRESSURE

    # PRIORITY 8: Benchmark Posture Divergence, Technical Pressure or Stale Rally
    if (
        n50_posture in [BenchmarkPosture.PRESSURE, BenchmarkPosture.RALLY_ATTEMPT_STALE]
        or n500_posture in [BenchmarkPosture.PRESSURE, BenchmarkPosture.RALLY_ATTEMPT_STALE]
    ):
        return MarketRegime.UPTREND_UNDER_PRESSURE

    # PRIORITY 9: Dual Benchmark Confirmed Uptrend
    if (
        n50_posture == BenchmarkPosture.CONSTRUCTIVE_UPTREND
        and n500_posture == BenchmarkPosture.CONSTRUCTIVE_UPTREND
        and n50_dd < config.dd_pressure_threshold
        and n500_dd < config.dd_pressure_threshold
        and breadth_50 >= config.breadth_healthy_pct
    ):
        return MarketRegime.CONFIRMED_UPTREND

    # DETERMINISTIC FALLBACK
    return MarketRegime.UPTREND_UNDER_PRESSURE


def evaluate_breadth_quorum(
    constituents: List[Dict[str, Any]],
    config: RiskConfig,
) -> BreadthData:
    """
    Evaluates breadth quorums across Nifty 500 constituents.
    Fails closed if active count < 450, SMA20 count < 450, SMA50 count < 425, SMA200 count < 400,
    or if constituent prices contain NaN, Inf, or non-finite values.
    """
    total = len(constituents)
    active = 0
    valid_sma20 = 0
    valid_sma50 = 0
    valid_sma200 = 0
    above_sma20 = 0
    above_sma50 = 0
    above_sma200 = 0

    for c in constituents:
        price = c.get("close")
        if price is None or not isinstance(price, (int, float)) or isinstance(price, bool) or not math.isfinite(price) or price <= 0.0:
            return BreadthData(
                total_constituents=total,
                active_constituents=active,
                valid_sma20_count=valid_sma20,
                valid_sma50_count=valid_sma50,
                valid_sma200_count=valid_sma200,
                pct_above_sma20=0.0,
                pct_above_sma50=0.0,
                pct_above_sma200=0.0,
                is_valid=False,
                rejection_reason="NON_FINITE_OR_INVALID_CONSTITUENT_PRICE",
            )
        active += 1

        sma20 = c.get("ma20")
        if sma20 is not None and isinstance(sma20, (int, float)) and not isinstance(sma20, bool) and math.isfinite(sma20) and sma20 > 0.0:
            valid_sma20 += 1
            if price > sma20:
                above_sma20 += 1

        sma50 = c.get("ma50")
        if sma50 is not None and isinstance(sma50, (int, float)) and not isinstance(sma50, bool) and math.isfinite(sma50) and sma50 > 0.0:
            valid_sma50 += 1
            if price > sma50:
                above_sma50 += 1

        sma200 = c.get("ma200")
        if sma200 is not None and isinstance(sma200, (int, float)) and not isinstance(sma200, bool) and math.isfinite(sma200) and sma200 > 0.0:
            valid_sma200 += 1
            if price > sma200:
                above_sma200 += 1

    # Check quorums
    if active < config.min_breadth_active_constituents:
        return BreadthData(
            total_constituents=total,
            active_constituents=active,
            valid_sma20_count=valid_sma20,
            valid_sma50_count=valid_sma50,
            valid_sma200_count=valid_sma200,
            pct_above_sma20=0.0,
            pct_above_sma50=0.0,
            pct_above_sma200=0.0,
            is_valid=False,
            rejection_reason=f"ACTIVE_CONSTITUENTS_BELOW_QUORUM_{active}_LT_{config.min_breadth_active_constituents}",
        )

    if valid_sma20 < config.min_breadth_valid_sma20:
        return BreadthData(
            total_constituents=total,
            active_constituents=active,
            valid_sma20_count=valid_sma20,
            valid_sma50_count=valid_sma50,
            valid_sma200_count=valid_sma200,
            pct_above_sma20=0.0,
            pct_above_sma50=0.0,
            pct_above_sma200=0.0,
            is_valid=False,
            rejection_reason=f"SMA20_OBSERVATIONS_BELOW_QUORUM_{valid_sma20}_LT_{config.min_breadth_valid_sma20}",
        )

    if valid_sma50 < config.min_breadth_valid_sma50:
        return BreadthData(
            total_constituents=total,
            active_constituents=active,
            valid_sma20_count=valid_sma20,
            valid_sma50_count=valid_sma50,
            valid_sma200_count=valid_sma200,
            pct_above_sma20=0.0,
            pct_above_sma50=0.0,
            pct_above_sma200=0.0,
            is_valid=False,
            rejection_reason=f"SMA50_OBSERVATIONS_BELOW_QUORUM_{valid_sma50}_LT_{config.min_breadth_valid_sma50}",
        )

    if valid_sma200 < config.min_breadth_valid_sma200:
        return BreadthData(
            total_constituents=total,
            active_constituents=active,
            valid_sma20_count=valid_sma20,
            valid_sma50_count=valid_sma50,
            valid_sma200_count=valid_sma200,
            pct_above_sma20=0.0,
            pct_above_sma50=0.0,
            pct_above_sma200=0.0,
            is_valid=False,
            rejection_reason=f"SMA200_OBSERVATIONS_BELOW_QUORUM_{valid_sma200}_LT_{config.min_breadth_valid_sma200}",
        )

    pct_20 = (above_sma20 / valid_sma20) * 100.0 if valid_sma20 > 0 else 0.0
    pct_50 = (above_sma50 / valid_sma50) * 100.0 if valid_sma50 > 0 else 0.0
    pct_200 = (above_sma200 / valid_sma200) * 100.0 if valid_sma200 > 0 else 0.0

    return BreadthData(
        total_constituents=total,
        active_constituents=active,
        valid_sma20_count=valid_sma20,
        valid_sma50_count=valid_sma50,
        valid_sma200_count=valid_sma200,
        pct_above_sma20=pct_20,
        pct_above_sma50=pct_50,
        pct_above_sma200=pct_200,
        is_valid=True,
    )

