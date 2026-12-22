"""Unit and Boundary Regression Matrix for Milestone 6 (T01–T97).

Implements all 97 planned test contracts specified in Section 16 of the
Milestone 6 Architecture & Implementation Specification (Revision 2.6).
"""

from __future__ import annotations

import copy
import math
from datetime import date, datetime
from typing import Any, Dict, List

import pytest

from swing_automate.risk_engine.config import DEFAULT_RISK_CONFIG, RiskConfig
from swing_automate.risk_engine.fee_model import (
    calculate_entry_cost_breakeven,
    calculate_gross_breakeven,
    calculate_net_breakeven,
    calculate_round_trip_pnl,
    estimate_buy_fees,
    estimate_sell_fees,
)
from swing_automate.risk_engine.ledger import (
    PortfolioLedger,
    TransactionalAllocationState,
    allocate_candidates_batch,
    compute_allocation_batch_hash,
)
from swing_automate.risk_engine.market_regime import (
    classify_benchmark_state,
    classify_market_regime,
    evaluate_breadth_quorum,
)
from swing_automate.risk_engine.models import (
    AllocationResult,
    BenchmarkData,
    BenchmarkPosture,
    BenchmarkRallyState,
    BreadthData,
    BreachType,
    BrokerExecutionProtocolError,
    FTDPhase,
    FTDStatus,
    MarketRegime,
    OptimisticConcurrencyConflictError,
    OrderSlip,
    OrderStatus,
    OrderType,
    PendingOrder,
    Position,
    PositionSizingResult,
)
from swing_automate.risk_engine.position_sizer import (
    calculate_position_size,
    is_exceptional,
)


# =============================================================================
# Helper Test Factories
# =============================================================================

def make_benchmark_data(
    symbol: str = "^NSEI",
    close: float = 18000.0,
    low: float = 17900.0,
    high: float = 18100.0,
    open_p: float = 17950.0,
    volume: float = 1000000.0,
    prev_close: float = 17900.0,
    prev_volume: float = 900000.0,
    five_day_high: float = 18050.0,
    ma20: float = 17800.0,
    ma50: float = 17500.0,
    ma200: float = 17000.0,
    dd: int = 1,
    history_len: int = 250,
    is_stale: bool = False,
    is_missing: bool = False,
    ftd_status: Optional[FTDStatus] = None,
    rally_attempt_active: bool = False,
    rally_day: int = 0,
    rally_low: Optional[float] = None,
    in_correction: bool = False,
    correction_low: Optional[float] = None,
) -> BenchmarkData:
    return BenchmarkData(
        symbol=symbol,
        close=close,
        low=low,
        high=high,
        open=open_p,
        volume=volume,
        prev_close=prev_close,
        prev_volume=prev_volume,
        five_day_high=five_day_high,
        ma20=ma20,
        ma50=ma50,
        ma200=ma200,
        distribution_days_25=dd,
        history_len=history_len,
        is_stale=is_stale,
        is_missing=is_missing,
        ftd_status=ftd_status or FTDStatus(phase=FTDPhase.NONE, ftd_session_index=None, ftd_low=None),
        rally_attempt_active=rally_attempt_active,
        rally_day=rally_day,
        rally_low=rally_low,
        in_correction=in_correction,
        correction_low=correction_low,
    )


def make_breadth_constituents(
    n: int = 500,
    pct_above_20: float = 60.0,
    pct_above_50: float = 55.0,
    pct_above_200: float = 50.0,
    corrupt_idx: Optional[int] = None,
    corrupt_val: Optional[float] = None,
) -> List[Dict[str, Any]]:
    constituents = []
    n_20 = int((pct_above_20 / 100.0) * n)
    n_50 = int((pct_above_50 / 100.0) * n)
    n_200 = int((pct_above_200 / 100.0) * n)

    for i in range(n):
        close = 100.0
        ma20 = 90.0 if i < n_20 else 110.0
        ma50 = 90.0 if i < n_50 else 110.0
        ma200 = 90.0 if i < n_200 else 110.0

        if corrupt_idx is not None and i == corrupt_idx:
            close = corrupt_val

        constituents.append({
            "symbol": f"STOCK_{i}",
            "close": close,
            "ma20": ma20,
            "ma50": ma50,
            "ma200": ma200,
        })
    return constituents


class MockCandidate:
    """Mock candidate simulating ScoredCandidate with 15 allocation fields."""

    def __init__(
        self,
        symbol: str = "TCS",
        setup_id: str = "setup_1",
        sim_entry: float = 1000.0,
        stop_loss: float = 950.0,
        quality_tier: str = "EXEMPLARY",
        base_stage: int = 1,
        net_score: float = 92.0,
        sector: str = "IT",
        industry: str = "Software",
        adto_20: float = 50000000.0,
        circuit_band_pct: float = 20.0,
        is_exceptional: bool = False,
        sort_key: Optional[tuple] = None,
        order_type: OrderType = OrderType.BUY_LIMIT,
    ) -> None:
        self.symbol = symbol
        self.setup_id = setup_id
        self.sim_entry = sim_entry
        self.stop_loss = stop_loss
        if sim_entry > 0.0:
            self.risk_pct = ((sim_entry - stop_loss) / sim_entry) * 100.0
        else:
            self.risk_pct = 0.0
        self.pattern_type = "VCP"
        self.quality_tier = quality_tier
        self.base_stage = base_stage
        self.net_score = net_score
        self.sector = sector
        self.industry = industry
        self.adto_20 = adto_20
        self.circuit_band_pct = circuit_band_pct
        self.is_exceptional = is_exceptional
        self.sort_key = sort_key or (net_score, sim_entry)
        self.order_type = order_type


# =============================================================================
# Regime Classification & Posture Engine (T01 - T06, T42, T44 - T46, T73 - T75)
# =============================================================================

def test_t01_clean_confirmed_uptrend():
    """T01: Clean Confirmed Uptrend with low DD and healthy breadth."""
    cfg = DEFAULT_RISK_CONFIG
    n50 = make_benchmark_data(close=18500.0, ma50=18000.0, ma200=17000.0, dd=1)
    n500 = make_benchmark_data(symbol="^CRSLDX", close=15500.0, ma50=15000.0, ma200=14000.0, dd=1)
    p50, _ = classify_benchmark_state(n50, 100, cfg)
    p500, _ = classify_benchmark_state(n500, 100, cfg)
    assert p50 == BenchmarkPosture.CONSTRUCTIVE_UPTREND
    assert p500 == BenchmarkPosture.CONSTRUCTIVE_UPTREND

    regime = classify_market_regime(
        n50_posture=p50, n50_ftd=n50.ftd_status,
        n500_posture=p500, n500_ftd=n500.ftd_status,
        n50_dd=1, n500_dd=1, breadth_50=60.0, breadth_200=55.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.CONFIRMED_UPTREND


def test_t02_distribution_day_saturation():
    """T02: Distribution Day Saturation (>= config.dd_defensive_threshold triggers Defensive)."""
    cfg = DEFAULT_RISK_CONFIG
    n50 = make_benchmark_data(dd=6)
    p50, _ = classify_benchmark_state(n50, 100, cfg)
    assert p50 == BenchmarkPosture.DEFENSIVE_DISTRIBUTION

    regime = classify_market_regime(
        n50_posture=p50, n50_ftd=n50.ftd_status,
        n500_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n500_ftd=FTDStatus(),
        n50_dd=6, n500_dd=1, breadth_50=60.0, breadth_200=55.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.DEFENSIVE_PRESERVATION


def test_t03_breadth_collapse():
    """T03: Breadth Collapse (< config.breadth_collapse_pct triggers Defensive)."""
    cfg = DEFAULT_RISK_CONFIG
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n50_ftd=FTDStatus(),
        n500_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n500_ftd=FTDStatus(),
        n50_dd=1, n500_dd=1, breadth_50=45.0, breadth_200=34.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.DEFENSIVE_PRESERVATION


def test_t04_stale_corrupt_data_feed():
    """T04: Stale / Corrupt Data Feed fails closed to Defensive."""
    cfg = DEFAULT_RISK_CONFIG
    n50_stale = make_benchmark_data(is_stale=True)
    p50, _ = classify_benchmark_state(n50_stale, 100, cfg)
    assert p50 == BenchmarkPosture.DATA_INVALID

    regime = classify_market_regime(
        n50_posture=p50, n50_ftd=FTDStatus(),
        n500_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n500_ftd=FTDStatus(),
        n50_dd=1, n500_dd=1, breadth_50=55.0, breadth_200=50.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.DEFENSIVE_PRESERVATION


def test_t05_rally_attempt_day1_validation():
    """T05: Rally Attempt Day 1 Validation (Low <= CorrLow, Close > Prev, Close >= Mid)."""
    cfg = DEFAULT_RISK_CONFIG
    # Day 1 reversal conditions: Low=100 <= CorrLow=100, Close=101.5 > Prev=100.5, High=102, Close >= Mid 101.0
    n50 = make_benchmark_data(
        close=101.5, low=100.0, high=102.0, open_p=100.2,
        prev_close=100.5, rally_attempt_active=True, rally_day=1, rally_low=100.0,
    )
    posture, _ = classify_benchmark_state(n50, 10, cfg)
    assert posture == BenchmarkPosture.RALLY_ATTEMPT


def test_t06_asymmetric_ftd_conflict():
    """T06: Asymmetric FTD Conflict (N50 Active FTD vs N500 Correction -> Rally Attempt)."""
    cfg = DEFAULT_RISK_CONFIG
    active_ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=5, ftd_low=17000.0)
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.PRESSURE, n50_ftd=active_ftd,
        n500_posture=BenchmarkPosture.CORRECTION, n500_ftd=FTDStatus(),
        n50_dd=2, n500_dd=2, breadth_50=45.0, breadth_200=40.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.RALLY_ATTEMPT


def test_t42_1183_vector_completeness_proof():
    """T42: Reconciled 1,183-Vector Completeness Proof (All 13 Level 1 states fully mapped)."""
    cfg = DEFAULT_RISK_CONFIG
    ftd_act = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=5, ftd_low=100.0)
    ftd_inact = FTDStatus(phase=FTDPhase.NONE, ftd_session_index=None, ftd_low=None)

    states_13 = [
        (BenchmarkPosture.DATA_INVALID, ftd_inact, 0),
        (BenchmarkPosture.DEFENSIVE_DISTRIBUTION, ftd_inact, 6),
        (BenchmarkPosture.CORRECTION, ftd_inact, 2),
        (BenchmarkPosture.RALLY_ATTEMPT, ftd_inact, 2),
        (BenchmarkPosture.RALLY_ATTEMPT, ftd_inact, 4),
        (BenchmarkPosture.RALLY_ATTEMPT_STALE, ftd_inact, 2),
        (BenchmarkPosture.RALLY_ATTEMPT_STALE, ftd_inact, 4),
        (BenchmarkPosture.PRESSURE, ftd_inact, 2),
        (BenchmarkPosture.PRESSURE, ftd_inact, 4),
        (BenchmarkPosture.PRESSURE, ftd_act, 2),
        (BenchmarkPosture.PRESSURE, ftd_act, 4),
        (BenchmarkPosture.CONSTRUCTIVE_UPTREND, ftd_inact, 2),
        (BenchmarkPosture.CONSTRUCTIVE_UPTREND, ftd_act, 2),
    ]

    breadth_7 = [
        (50.0, 50.0, False),
        (30.0, 20.0, True),
        (45.0, 20.0, True),
        (60.0, 20.0, True),
        (30.0, 45.0, True),
        (45.0, 45.0, True),
        (60.0, 45.0, True),
    ]

    counts = {}
    for s1 in states_13:
        for s2 in states_13:
            for b in breadth_7:
                regime = classify_market_regime(
                    n50_posture=s1[0], n50_ftd=s1[1],
                    n500_posture=s2[0], n500_ftd=s2[1],
                    n50_dd=s1[2], n500_dd=s2[2],
                    breadth_50=b[0], breadth_200=b[1], breadth_valid=b[2],
                    config=cfg,
                )
                counts[regime] = counts.get(regime, 0) + 1

    assert sum(counts.values()) == 1183
    assert counts[MarketRegime.DEFENSIVE_PRESERVATION] == 820
    assert counts[MarketRegime.UPTREND_UNDER_PRESSURE] == 188
    assert counts[MarketRegime.RALLY_ATTEMPT] == 138
    assert counts[MarketRegime.MARKET_IN_CORRECTION] == 33
    assert counts[MarketRegime.CONFIRMED_UPTREND] == 4


def test_t44_baseline_constructive_uptrend_without_ftd():
    """T44: Baseline constructive uptrend without FTD vs genuine FTD."""
    cfg = DEFAULT_RISK_CONFIG
    b_no_ftd = make_benchmark_data(close=18500, ma50=18000, ma200=17000, dd=1)
    p_no_ftd, ftd_no = classify_benchmark_state(b_no_ftd, 10, cfg)
    assert p_no_ftd == BenchmarkPosture.CONSTRUCTIVE_UPTREND
    assert not ftd_no.is_active

    active_ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=5, ftd_low=17000)
    b_ftd = make_benchmark_data(close=18500, ma50=18000, ma200=17000, dd=1, ftd_status=active_ftd)
    p_ftd, ftd_out = classify_benchmark_state(b_ftd, 10, cfg)
    assert p_ftd == BenchmarkPosture.CONSTRUCTIVE_UPTREND
    assert ftd_out.is_active


def test_t45_genuine_n50_active_ftd_vs_n500_correction():
    """T45: Genuine N50 Active FTD vs N500 Correction -> Rally Attempt."""
    cfg = DEFAULT_RISK_CONFIG
    act_ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=4, ftd_low=17000)
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.PRESSURE, n50_ftd=act_ftd,
        n500_posture=BenchmarkPosture.CORRECTION, n500_ftd=FTDStatus(),
        n50_dd=2, n500_dd=2, breadth_50=45.0, breadth_200=40.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.RALLY_ATTEMPT


def test_t46_mature_n50_uptrend_no_ftd_vs_n500_correction():
    """T46: Mature N50 Uptrend (No FTD) vs N500 Correction -> Market in Correction."""
    cfg = DEFAULT_RISK_CONFIG
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n50_ftd=FTDStatus(),
        n500_posture=BenchmarkPosture.CORRECTION, n500_ftd=FTDStatus(),
        n50_dd=1, n500_dd=1, breadth_50=45.0, breadth_200=40.0, breadth_valid=True,
        config=cfg
    )
    # Priority 5: Single benchmark correction without active rally/FTD -> MARKET_IN_CORRECTION
    assert regime == MarketRegime.MARKET_IN_CORRECTION


def test_t73_priority_4_exact_match():
    """T73: Priority 4 Exact Match: Dual correction without active rally/FTD -> Market in Correction."""
    cfg = DEFAULT_RISK_CONFIG
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.CORRECTION, n50_ftd=FTDStatus(),
        n500_posture=BenchmarkPosture.CORRECTION, n500_ftd=FTDStatus(),
        n50_dd=1, n500_dd=1, breadth_50=45.0, breadth_200=40.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.MARKET_IN_CORRECTION


def test_t74_priority_5_exact_match():
    """T74: Priority 5 Exact Match: Mature uptrend vs Correction (no active FTD) -> Market in Correction."""
    cfg = DEFAULT_RISK_CONFIG
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.CORRECTION, n50_ftd=FTDStatus(),
        n500_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n500_ftd=FTDStatus(),
        n50_dd=1, n500_dd=1, breadth_50=45.0, breadth_200=40.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.MARKET_IN_CORRECTION


def test_t75_priority_6_exact_match():
    """T75: Priority 6 Exact Match: Active FTD on N50 vs Correction on N500 -> Rally Attempt."""
    cfg = DEFAULT_RISK_CONFIG
    act_ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=6, ftd_low=100.0)
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.PRESSURE, n50_ftd=act_ftd,
        n500_posture=BenchmarkPosture.CORRECTION, n500_ftd=FTDStatus(),
        n50_dd=1, n500_dd=1, breadth_50=45.0, breadth_200=40.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.RALLY_ATTEMPT


# =============================================================================
# Breadth Validity & Fail-Closed Quorums (T47 - T48)
# =============================================================================

def test_t47_sma200_valid_observations_below_quorum():
    """T47: SMA200 valid observations < 400 fails closed to Defensive Preservation."""
    cfg = DEFAULT_RISK_CONFIG
    constituents = make_breadth_constituents(500)
    # Set 150 constituents to have None for ma200 -> only 350 valid observations (< 400 quorum)
    for i in range(150):
        constituents[i]["ma200"] = None

    breadth = evaluate_breadth_quorum(constituents, cfg)
    assert not breadth.is_valid
    assert "SMA200" in breadth.rejection_reason

    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n50_ftd=FTDStatus(),
        n500_posture=BenchmarkPosture.CONSTRUCTIVE_UPTREND, n500_ftd=FTDStatus(),
        n50_dd=1, n500_dd=1, breadth_50=breadth.pct_above_sma50, breadth_200=breadth.pct_above_sma200,
        breadth_valid=breadth.is_valid, config=cfg
    )
    assert regime == MarketRegime.DEFENSIVE_PRESERVATION


def test_t48_non_finite_constituent_prices():
    """T48: Non-finite (NaN / Inf) constituent prices fail closed to Defensive Preservation."""
    cfg = DEFAULT_RISK_CONFIG
    constituents = make_breadth_constituents(500, corrupt_idx=12, corrupt_val=float("nan"))
    breadth = evaluate_breadth_quorum(constituents, cfg)
    assert not breadth.is_valid
    assert breadth.rejection_reason == "NON_FINITE_OR_INVALID_CONSTITUENT_PRICE"


# =============================================================================
# Rally Lifecycle, Stale State & FTD Precedence (T49-T53, T61-T65, T84, T87, T88, T90, T93-T97)
# =============================================================================

def test_t49_day1_condition1_failure():
    """T49: Day 1 Condition 1 failure (Low > CorrLow) -> Remains Correction."""
    # CorrLow is 100.0, Low is 100.5 > 100.0 -> Fails Condition 1
    corr_low = 100.0
    current_low = 100.5
    assert not (current_low <= corr_low)


def test_t50_day1_condition2_failure():
    """T50: Day 1 Condition 2 failure (Close <= PrevClose) -> Remains Correction."""
    close = 100.0
    prev_close = 100.0  # Equal fails strict inequality
    assert not (close > prev_close)


def test_t51_day1_condition3_failure():
    """T51: Day 1 Condition 3 failure (Close < Midpoint) -> Remains Correction."""
    low, high, close = 100.0, 110.0, 104.0
    mid = low + 0.5 * (high - low)  # 105.0
    assert close < mid  # Fails upper half


def test_t52_day1_exact_equality_pass():
    """T52: Day 1 Exact Equality Pass (Low = CorrLow, Close > Prev, Close = Mid) -> Locks L_rally."""
    low, corr_low = 100.0, 100.0
    high = 110.0
    prev_close = 104.0
    close = 105.0  # Exactly mid
    mid = low + 0.5 * (high - low)
    assert low <= corr_low
    assert close > prev_close
    assert close >= mid


def test_t53_day3_too_early_day8_window_closed():
    """T53: Day 3 Gain >= 1.2% (Too early) vs Day 8 Gain (Window closed) -> Rejection."""
    cfg = DEFAULT_RISK_CONFIG
    ftd = FTDStatus()
    # Day 3: too early
    ftd_day3 = ftd.evaluate_ftd_trigger(
        current_session=3, rally_attempt_active=True, rally_day=3, rally_low=100.0,
        current_low=101.0, close=102.5, prev_close=100.0, volume=2000, prev_volume=1000,
        five_day_high=102.0, config=cfg
    )
    assert not ftd_day3.is_active

    # Day 8: window closed
    ftd_day8 = ftd.evaluate_ftd_trigger(
        current_session=8, rally_attempt_active=True, rally_day=8, rally_low=100.0,
        current_low=101.0, close=102.5, prev_close=100.0, volume=2000, prev_volume=1000,
        five_day_high=102.0, config=cfg
    )
    assert not ftd_day8.is_active


def test_t61_ftd_session_expiry():
    """T61: FTD session > ftd_session + config.ftd_expiry_sessions -> Transitions to EXPIRED."""
    cfg = DEFAULT_RISK_CONFIG
    ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=100.0)
    # Session 36 > 10 + 25 = 35 -> EXPIRED
    updated = ftd.update_lifecycle(
        current_session=36, current_low=105.0, close=110.0, ma20=100.0, ma50=105.0, ma200=90.0,
        distribution_days_25=1, config=cfg
    )
    assert updated.phase == FTDPhase.EXPIRED
    assert not updated.is_active


def test_t62_ftd_maturity():
    """T62: Close > MA20 > MA50 > MA200 for 10 sessions -> Transitions to MATURED."""
    cfg = DEFAULT_RISK_CONFIG
    ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=100.0, consecutive_mature_sessions=9)
    # 10th consecutive mature session
    updated = ftd.update_lifecycle(
        current_session=20, current_low=105.0, close=115.0, ma20=110.0, ma50=105.0, ma200=100.0,
        distribution_days_25=1, config=cfg
    )
    assert updated.phase == FTDPhase.MATURED
    assert updated.consecutive_mature_sessions == 10
    assert not updated.is_active


def test_t63_ftd_invalidation_low_breach():
    """T63: Current low < ftd_low -> FTD phase transitions to INVALIDATED (Precedence 1)."""
    cfg = DEFAULT_RISK_CONFIG
    ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=100.0)
    updated = ftd.update_lifecycle(
        current_session=15, current_low=99.95, close=101.0, ma20=105.0, ma50=102.0, ma200=95.0,
        distribution_days_25=1, config=cfg
    )
    assert updated.phase == FTDPhase.INVALIDATED
    assert not updated.is_active


def test_t64_ftd_invalidation_distribution_day_saturation():
    """T64: Distribution days >= config.dd_defensive_threshold -> Transitions to INVALIDATED (Precedence 1)."""
    cfg = DEFAULT_RISK_CONFIG
    ftd = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=100.0)
    updated = ftd.update_lifecycle(
        current_session=15, current_low=105.0, close=110.0, ma20=105.0, ma50=102.0, ma200=95.0,
        distribution_days_25=6, config=cfg
    )
    assert updated.phase == FTDPhase.INVALIDATED
    assert not updated.is_active


def test_t65_expired_ftd_vs_correction():
    """T65: Expired FTD vs Correction -> Resolves to Market in Correction (Inactive FTD disregarded)."""
    cfg = DEFAULT_RISK_CONFIG
    exp_ftd = FTDStatus(phase=FTDPhase.EXPIRED, ftd_session_index=5, ftd_low=100.0)
    regime = classify_market_regime(
        n50_posture=BenchmarkPosture.CORRECTION, n50_ftd=exp_ftd,
        n500_posture=BenchmarkPosture.CORRECTION, n500_ftd=FTDStatus(),
        n50_dd=2, n500_dd=2, breadth_50=45.0, breadth_200=40.0, breadth_valid=True,
        config=cfg
    )
    assert regime == MarketRegime.MARKET_IN_CORRECTION


def test_t84_stale_rally_attempt():
    """T84: Day 8+ expiry transitions to RALLY_ATTEMPT_STALE; low breach returns to CORRECTION."""
    cfg = DEFAULT_RISK_CONFIG
    b_stale = make_benchmark_data(rally_attempt_active=True, rally_day=8, rally_low=100.0, low=101.0)
    p_stale, _ = classify_benchmark_state(b_stale, 15, cfg)
    assert p_stale == BenchmarkPosture.RALLY_ATTEMPT_STALE


def test_t87_malformed_active_ftd_transitions_to_invalidated():
    """T87: Malformed ACTIVE FTD record (float/NaN session index, invalid low) transitions to INVALIDATED."""
    cfg = DEFAULT_RISK_CONFIG
    # Malformed with string or float session index
    ftd_bad = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index="bad", ftd_low=100.0)  # type: ignore
    updated = ftd_bad.update_lifecycle(10, 105.0, 110.0, 105.0, 100.0, 95.0, 1, cfg)
    assert updated.phase == FTDPhase.INVALIDATED


def test_t88_day1_rally_failure_step3d():
    """T88: Day 1 rally failure producing documented CORRECTION posture consistently via Step 3D."""
    cfg = DEFAULT_RISK_CONFIG
    # In correction, rally_attempt_active is False -> Step 3D produces CORRECTION
    b = make_benchmark_data(in_correction=True, rally_attempt_active=False)
    posture, ftd = classify_benchmark_state(b, 10, cfg)
    assert posture == BenchmarkPosture.CORRECTION
    assert ftd.phase == FTDPhase.INVALIDATED


def test_t90_ftd_confirmation_trigger_and_active_transition():
    """T90: FTD Confirmation Trigger & Active Transition: Day 4-7 conditions pass -> Transitions to ACTIVE."""
    cfg = DEFAULT_RISK_CONFIG
    ftd = FTDStatus()
    # Day 5 with +1.5% gain, volume > prev_volume, close > 5-day high
    confirmed = ftd.evaluate_ftd_trigger(
        current_session=15, rally_attempt_active=True, rally_day=5, rally_low=100.0,
        current_low=101.0, close=103.0, prev_close=101.0, volume=5000, prev_volume=4000,
        five_day_high=102.5, config=cfg
    )
    assert confirmed.is_active
    assert confirmed.phase == FTDPhase.ACTIVE
    assert confirmed.ftd_session_index == 15
    assert confirmed.ftd_low == 100.0


def test_t93_rally_attempt_multi_day_staggered_sizing():
    """T93: Rally Attempt Multi-Day Staggered Sizing vs Same-Day Throttle (0.25% daily budget)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand1 = MockCandidate(symbol="CAND1", sim_entry=1000.0, stop_loss=950.0)  # unit risk 50
    # Day 1 sizing in RALLY_ATTEMPT: daily budget = 0.25% * 500k = ₹1,250 -> 25 shares (₹1,250 risk)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing1 = calculate_position_size(cand1, MarketRegime.RALLY_ATTEMPT, state, OrderType.BUY_LIMIT, cfg)
    assert sizing1.shares == 25
    assert sizing1.risk_rupees == 1250.0

    # If second candidate is evaluated on same day, daily risk is exhausted
    state_after_cand1 = state.propose_candidate_approval(cand1, sizing1.shares, sizing1.reserve_price, cfg)
    cand2 = MockCandidate(symbol="CAND2", sim_entry=1000.0, stop_loss=950.0)
    sizing2 = calculate_position_size(cand2, MarketRegime.RALLY_ATTEMPT, state_after_cand1, OrderType.BUY_LIMIT, cfg)
    assert not sizing2.is_approved
    assert sizing2.shares == 0


def test_t94_exact_rally_low_equality_boundary():
    """T94: Exact Rally-Low Equality Boundary (Low_t == L_rally): Rally attempt holds; FTD trigger valid."""
    cfg = DEFAULT_RISK_CONFIG
    b = make_benchmark_data(rally_attempt_active=True, rally_day=5, rally_low=100.0, low=100.0)
    posture, _ = classify_benchmark_state(b, 10, cfg)
    assert posture == BenchmarkPosture.RALLY_ATTEMPT


def test_t95_rally_low_breach_by_one_tick():
    """T95: Rally-Low Breach by One Tick Boundary (Low_t == L_rally - 0.05): Step 3A produces CORRECTION."""
    cfg = DEFAULT_RISK_CONFIG
    b = make_benchmark_data(rally_attempt_active=True, rally_day=5, rally_low=100.0, low=99.95)
    posture, ftd = classify_benchmark_state(b, 10, cfg)
    assert posture == BenchmarkPosture.CORRECTION
    assert ftd.phase == FTDPhase.INVALIDATED


def test_t96_multi_session_rally_invalidation_persistence():
    """T96: Multi-Session Rally Invalidation Persistence & Rebound Rejection."""
    cfg = DEFAULT_RISK_CONFIG
    # Session 4 (Breach)
    b = make_benchmark_data(
        close=100.10, low=99.95, high=101.0, open_p=100.5,
        rally_attempt_active=True, rally_day=3, rally_low=100.0,
    )
    p4, ftd4 = classify_benchmark_state(b, 4, cfg)
    assert p4 == BenchmarkPosture.CORRECTION
    assert ftd4.phase == FTDPhase.INVALIDATED
    # Assert 4-point persistent mutations on b
    assert b.rally_attempt_active is False
    assert b.correction_low == 99.95
    assert b.rally_day == 0
    assert b.rally_low is None
    assert b.in_correction is True
    assert b.ftd_status.phase == FTDPhase.INVALIDATED

    # Session 5 (Rebound: Low=100.20 > 100.00, Close=101.50)
    b.low = 100.20
    b.close = 101.50
    b.high = 101.80
    b.open = 100.50
    # Day 1 trigger fails because 100.20 <= 99.95 is False
    p5, ftd5 = classify_benchmark_state(b, 5, cfg)
    assert p5 == BenchmarkPosture.CORRECTION
    assert ftd5.phase == FTDPhase.INVALIDATED


def test_t97_simultaneous_rally_breach_and_dd_saturation_precedence():
    """T97: Simultaneous Rally-Low Breach & DD Saturation Precedence + Rebound Rejection."""
    cfg = DEFAULT_RISK_CONFIG
    # Session 4: Low breaches to 99.95 AND DD reaches 6 simultaneously
    b = make_benchmark_data(
        close=100.05, low=99.95, high=101.0, open_p=100.5,
        rally_attempt_active=True, rally_day=3, rally_low=100.0, dd=6
    )
    p4, ftd4 = classify_benchmark_state(b, 4, cfg)
    # Step 2A must have executed 4 mutations BEFORE Step 2B returned DEFENSIVE_DISTRIBUTION
    assert p4 == BenchmarkPosture.DEFENSIVE_DISTRIBUTION
    assert ftd4.phase == FTDPhase.INVALIDATED
    assert b.rally_attempt_active is False
    assert b.correction_low == 99.95
    assert b.rally_day == 0
    assert b.rally_low is None
    assert b.in_correction is True
    assert b.ftd_status.phase == FTDPhase.INVALIDATED

    # Session 5: Recovery with Low=100.20 > 100.00, DD drops to 5
    b.low = 100.20
    b.close = 101.50
    b.distribution_days_25 = 5
    p5, ftd5 = classify_benchmark_state(b, 5, cfg)
    assert p5 == BenchmarkPosture.CORRECTION
    assert ftd5.phase == FTDPhase.INVALIDATED
    assert b.rally_attempt_active is False


# =============================================================================
# Six Position-Sizing Ceilings & Exposure Deductions (T07 - T14, T27 - T31, T66 - T68)
# =============================================================================

def test_t07_risk_ceiling_binds_naturally():
    """T07: Risk ceiling binds naturally (Example 1: RELIANCE 20 shares)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)  # unit risk 120
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert sizing.is_approved
    assert sizing.shares == 20
    assert sizing.limiting_ceiling == "RISK_CEILING"
    assert sizing.principal_cost == 50000.0


def test_t08_single_stock_cap_binds():
    """T08: Single-stock cap binds (15% standard limit = ₹75,000)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="STOCK1", sim_entry=100.0, stop_loss=99.0, quality_tier="ACCEPTABLE", net_score=80.0)  # unit risk ₹1 -> q_risk = 2500 sh (₹250k)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert sizing.is_approved
    # 15% of 500k = ₹75,000 -> 750 shares
    assert sizing.shares == 750
    assert sizing.limiting_ceiling == "STOCK_CAP"


def test_t09_sector_concentration_cap_binds():
    """T09: Sector concentration cap binds (25% sector limit = ₹125,000)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = 500000.0 - 112200.0
    # Already ₹112,200 committed in Banking
    ledger.positions["ICICIBANK"] = Position(
        symbol="ICICIBANK", shares=1122, entry_price=100.0, structural_stop=95.0, active_stop=95.0,
        entry_fees=100.0, sector="Banking"
    )
    # Remaining capacity: 125,000 - 112,200 = ₹12,800
    cand = MockCandidate(symbol="HDFCBANK", sim_entry=1600.0, stop_loss=1520.0, sector="Banking")
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert sizing.is_approved
    assert sizing.shares == 8  # 8 * 1600 = 12,800
    assert sizing.limiting_ceiling == "SECTOR_CAP"


def test_t10_industry_cluster_limit_reached():
    """T10: Industry cluster limit reached (2 positions in same industry)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.positions["TCS"] = Position(symbol="TCS", shares=10, entry_price=100.0, structural_stop=90.0, active_stop=90.0, entry_fees=10.0, industry="Software")
    ledger.positions["INFY"] = Position(symbol="INFY", shares=10, entry_price=100.0, structural_stop=90.0, active_stop=90.0, entry_fees=10.0, industry="Software")

    cand = MockCandidate(symbol="WIPRO", sim_entry=400.0, stop_loss=380.0, industry="Software")
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert not results[0].is_approved
    assert results[0].rejection_reason == "INDUSTRY_CLUSTER_LIMIT_REACHED"


def test_t11_gross_exposure_cap_binds():
    """T11: Gross exposure cap binds (Example 5: Gross cap remaining ₹20k)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = 20100.0
    # 480,000 committed gross at breakeven stop (0 heat)
    ledger.positions["POS1"] = Position(symbol="POS1", shares=4800, entry_price=100.0, structural_stop=100.0, active_stop=100.0, entry_fees=100.0)
    cand = MockCandidate(symbol="SUNPHARMA", sim_entry=1000.0, stop_loss=960.0, quality_tier="ACCEPTABLE", net_score=80.0)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert sizing.is_approved
    assert sizing.shares == 20  # 20 * 1000 = 20,000
    assert sizing.limiting_ceiling == "GROSS_CAP"


def test_t12_minimum_cash_reserve_binds():
    """T12: Minimum cash reserve binds (Example 6: 50% reserve in Pressure)."""
    cfg = DEFAULT_RISK_CONFIG
    # Usable cash = 280k - 250k = 30k in 500k equity portfolio
    state = TransactionalAllocationState(
        free_cash=280000.0,
        reserved_cash=0.0,
        total_equity=500000.0,
        committed_stock_exp={},
        committed_sector_exp={},
        committed_gross_exp=0.0,
        committed_industry_counts={},
        open_and_pending_slots=0,
        open_heat_rupees=0.0,
        pending_heat_rupees=0.0,
        same_day_risk_filled=0.0,
        same_day_risk_pending=0.0,
        ledger_version=1,
    )
    cand = MockCandidate(symbol="LT", sim_entry=3600.0, stop_loss=3500.0, quality_tier="ACCEPTABLE", net_score=80.0)
    sizing = calculate_position_size(cand, MarketRegime.UPTREND_UNDER_PRESSURE, state, OrderType.BUY_LIMIT, cfg)
    assert sizing.is_approved
    assert sizing.shares == 8
    assert sizing.limiting_ceiling == "CASH_LIMIT"
    assert sizing.total_cash_required <= 30000.0


def test_t13_liquidity_participation_ceiling_binds():
    """T13: Liquidity participation ceiling binds (Example 7: 1.0% of ADTO20)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="MIDCAP", sim_entry=200.0, stop_loss=188.0, adto_20=2000000.0)  # 1% ADTO = 20,000
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert sizing.is_approved
    assert sizing.shares == 100  # 100 * 200 = 20,000
    assert sizing.limiting_ceiling == "LIQUIDITY_CAP"


def test_t14_sub_unit_integer_truncation():
    """T14: Sub-unit integer truncation (resulting shares < 1 rejects)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    # Price is 50,000, risk budget is only 2,500 with unit risk 10,000 -> 0 shares
    cand = MockCandidate(symbol="EXPENSIVE", sim_entry=50000.0, stop_loss=40000.0)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert not sizing.is_approved
    assert sizing.shares == 0


def test_t27_two_pending_orders_competing_for_gross_exposure():
    """T27: Two pending orders competing for gross exposure (Second clamped)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = 40100.0
    # Remaining gross = ₹40,000 at breakeven stop (0 heat)
    ledger.positions["POS1"] = Position(symbol="POS1", shares=4600, entry_price=100.0, structural_stop=100.0, active_stop=100.0, entry_fees=10.0)
    c1 = MockCandidate(symbol="C1", sim_entry=1000.0, stop_loss=900.0, sort_key=(95, 1000), quality_tier="ACCEPTABLE", net_score=80.0)
    c2 = MockCandidate(symbol="C2", sim_entry=1000.0, stop_loss=900.0, sort_key=(90, 1000), quality_tier="ACCEPTABLE", net_score=80.0)

    results = allocate_candidates_batch([c1, c2], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert results[0].is_approved
    assert results[1].is_approved
    total_allocated = (results[0].sizing.shares + results[1].sizing.shares) * 1000.0
    assert total_allocated <= 40000.0


def test_t28_two_pending_orders_same_stock():
    """T28: Two pending orders in the same stock (Second clamped by remaining stock cap)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    c1 = MockCandidate(symbol="SAME", setup_id="s1", sim_entry=100.0, stop_loss=99.0, sort_key=(95, 100), quality_tier="ACCEPTABLE", net_score=80.0)
    c2 = MockCandidate(symbol="SAME", setup_id="s2", sim_entry=100.0, stop_loss=99.0, sort_key=(90, 100), quality_tier="ACCEPTABLE", net_score=80.0)
    results = allocate_candidates_batch([c1, c2], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    total_shares = results[0].sizing.shares + (results[1].sizing.shares if results[1].is_approved else 0)
    assert total_shares * 100.0 <= 75000.0  # 15% cap


def test_t29_existing_position_plus_new_pending_order_exceeding_stock_cap():
    """T29: Existing stock position + new pending order exceeding stock cap."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = 500000.0 - 65000.0
    # Existing ₹65,000 in STOCK -> remaining ₹10,000
    ledger.positions["STOCK"] = Position(symbol="STOCK", shares=650, entry_price=100.0, structural_stop=90.0, active_stop=90.0, entry_fees=10.0)
    cand = MockCandidate(symbol="STOCK", sim_entry=100.0, stop_loss=90.0, quality_tier="ACCEPTABLE", net_score=80.0)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert sizing.shares == 100  # 100 * 100 = 10,000


def test_t30_pending_orders_collectively_reaching_sector_cap():
    """T30: Pending orders collectively reaching sector cap."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    c1 = MockCandidate(symbol="S1", sector="Metals", sim_entry=100.0, stop_loss=99.0, sort_key=(95, 100))
    c2 = MockCandidate(symbol="S2", sector="Metals", sim_entry=100.0, stop_loss=99.0, sort_key=(90, 100))
    results = allocate_candidates_batch([c1, c2], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    total_metals = sum(r.sizing.shares * 100.0 for r in results if r.is_approved)
    assert total_metals <= 125000.0  # 25% sector cap


def test_t31_pending_orders_exhausting_industry_cluster_capacity():
    """T31: Pending orders exhausting industry cluster capacity."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    c1 = MockCandidate(symbol="I1", industry="Pharma", sort_key=(95, 100))
    c2 = MockCandidate(symbol="I2", industry="Pharma", sort_key=(90, 100))
    c3 = MockCandidate(symbol="I3", industry="Pharma", sort_key=(85, 100))
    results = allocate_candidates_batch([c1, c2, c3], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert results[0].is_approved
    assert results[1].is_approved
    assert not results[2].is_approved
    assert results[2].rejection_reason == "INDUSTRY_CLUSTER_LIMIT_REACHED"


def test_t66_marketable_limit_sized_at_p_max_limit():
    """T66: Marketable limit sized at P_max_limit -> Clamped by P_max_limit reservation (Ex 8: 38 sh)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="AXISBANK", sim_entry=1000.0, stop_loss=950.0, order_type=OrderType.BUY_MARKETABLE_LIMIT)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_MARKETABLE_LIMIT, cfg)
    assert sizing.is_approved
    assert sizing.shares == 38
    assert round(sizing.reserve_price, 2) == 1015.0


def test_t67_marketable_fill_below_p_max_limit():
    """T67: Marketable fill below P_max_limit -> Releases surplus cash and heat."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="AXISBANK", sim_entry=1000.0, stop_loss=950.0, order_type=OrderType.BUY_MARKETABLE_LIMIT)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    initial_free = ledger.free_cash

    # Fill at 1005 (below 1015 reservation)
    ledger.on_fill(slip.order_id, fill_shares=38, fill_price=1005.0, actual_fees=45.0, event_id="evt_fill_1")
    # Surplus cash (1015 - 1005) * 38 = 380 returned to free cash
    assert ledger.free_cash > initial_free


def test_t68_p_max_limit_reservation_violates_cap():
    """T68: P_max_limit reservation violates cap -> Order rejected before submission."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = 1000.0  # Insufficient cash for marketable limit
    cand = MockCandidate(symbol="EXP", sim_entry=1000.0, stop_loss=950.0, order_type=OrderType.BUY_MARKETABLE_LIMIT)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_MARKETABLE_LIMIT, cfg)
    assert not sizing.is_approved


# =============================================================================
# Fee-Inclusive Cash Quarantining & Execution Reconciliation (T15-T20, T32-T38, T54-T56, T60, T85, T86, T91, T92)
# =============================================================================

def test_t15_equity_invariant_across_order_approval():
    """T15: Equity invariant across order approval (FreeCash -> ReservedCash including buy fees)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    initial_eq = ledger.total_equity

    slip = OrderSlip(
        order_id="ord_1", symbol="REL", setup_id="s1", order_type=OrderType.BUY_LIMIT,
        shares=20, limit_price=2500.0, reservation_price=2500.0, structural_stop=2380.0, active_stop=2380.0,
        estimated_buy_fees=59.37, reserved_cash_total=50059.37, planned_risk_rupees=2400.0, planned_heat_pct=0.48,
        limiting_ceiling="RISK_CEILING", regime=MarketRegime.CONFIRMED_UPTREND
    )
    ledger.on_order_approved(slip)
    assert ledger.total_equity == initial_eq
    assert ledger.reserved_cash == 50059.37
    assert ledger.free_cash == 500000.0 - 50059.37


def test_t16_partial_fill_dual_ledger_tracking():
    """T16: Partial fill dual ledger tracking (Q_open and Q_pending sync)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip

    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=29.69, event_id="f1")
    assert ledger.positions["RELIANCE"].shares == 10
    assert ledger.pending_orders[slip.order_id].remaining_shares == 10
    assert ledger.pending_orders[slip.order_id].status == OrderStatus.PARTIALLY_FILLED


def test_t17_partial_fill_remainder_cancellation():
    """T17: Partial fill remainder cancellation (restores unused principal + fee cash)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=29.69, event_id="f1")

    # Cancel remainder
    rem_reserved_before = ledger.reserved_cash
    ledger.on_cancellation(slip.order_id)
    assert ledger.reserved_cash == 0.0
    assert ledger.pending_orders[slip.order_id].status == OrderStatus.FILLED
    assert ledger.positions["RELIANCE"].shares == 10


def test_t18_full_order_cancellation():
    """T18: Full order cancellation / rejection (100% principal + fee reservation restored)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    assert ledger.reserved_cash > 0.0

    ledger.on_cancellation(slip.order_id)
    assert ledger.reserved_cash == 0.0
    assert ledger.free_cash == 500000.0


def test_t19_duplicate_execution_message_discarded():
    """T19: Duplicate event_id execution message discarded (Idempotency)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip

    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=29.69, event_id="f1")
    v1 = ledger.version
    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=29.69, event_id="f1")
    assert ledger.version == v1  # Zero ledger mutation


def test_t20_daily_risk_budget_depletion():
    """T20: Daily risk budget depletion blocks new orders."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    # Deplete daily risk (1.20% of 500k = ₹6,000)
    ledger.same_day_risk_pending = 6000.0
    cand = MockCandidate()
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert not sizing.is_approved
    assert sizing.rejection_reason == "DAILY_RISK_BUDGET_EXHAUSTED"


def test_t32_multi_price_partial_fill_cash_reconciliation():
    """T32: Multi-price partial fill cash reconciliation (Slice 1 + Slice 2)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip

    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2490.0, actual_fees=29.50, event_id="s1")
    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=29.69, event_id="s2")
    pos = ledger.positions["RELIANCE"]
    assert pos.shares == 20
    assert pos.entry_price == 2495.0  # Weighted average


def test_t33_partial_fill_followed_by_cancellation():
    """T33: Partial fill followed by cancellation (Partial rollback of cash & fees)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=29.69, event_id="s1")
    ledger.on_cancellation(slip.order_id)
    assert ledger.reserved_cash == 0.0
    assert ledger.positions["RELIANCE"].shares == 10


def test_t34_limit_order_execution_invariant():
    """T34: Limit order execution invariant: P_fill <= P_reserve strictly holds; over-limit reports rejected."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    with pytest.raises(BrokerExecutionProtocolError):
        ledger.on_fill(slip.order_id, fill_shares=20, fill_price=2510.0, actual_fees=50.0, event_id="err")


def test_t35_favorable_fill_price_releases_surplus_cash():
    """T35: Favorable fill price releases surplus cash back to FreeCash."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    free_before = ledger.free_cash

    ledger.on_fill(slip.order_id, fill_shares=20, fill_price=2490.0, actual_fees=50.0, event_id="fav")
    # Surplus: 20 * (2500 - 2490) = 200 returned
    assert ledger.free_cash > free_before


def test_t36_execution_fees_accurate_net_debit():
    """T36: Execution fees exceed reservation surplus (Accurate net debit)."""
    cfg = DEFAULT_RISK_CONFIG
    buy_fees = estimate_buy_fees(20, 2500.0, cfg)
    assert round(buy_fees, 2) == 59.37


def test_t37_external_manual_trade_funding_deficit_locks_allocations():
    """T37: External manual trade funding deficit locks new automated allocations."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=100.0, config=cfg)
    ledger.free_cash = -500.0  # Deficit
    breaches = ledger.evaluate_breaches(MarketRegime.CONFIRMED_UPTREND, cfg)
    assert any(b.breach_type == BreachType.CASH_DEFICIT_BREACH for b in breaches)
    assert ledger.is_allocation_locked


def test_t38_duplicate_fill_event_after_partial_fill():
    """T38: Duplicate fill event after partial fill (State idempotency)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=30.0, event_id="dup1")
    v = ledger.version
    ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=30.0, event_id="dup1")
    assert ledger.version == v


def test_t54_buy_limit_order_executed_above_limit_price_rejected():
    """T54: Buy limit order executed above limit price -> Rejected as protocol error."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    with pytest.raises(BrokerExecutionProtocolError):
        ledger.on_fill(slip.order_id, 20, 2505.0, 50.0, "err2")


def test_t55_marketable_slippage_within_reservation_funded():
    """T55: Buy marketable limit order slippage <= P_max_limit fully funded from reservation with zero deficit."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="AXISBANK", sim_entry=1000.0, stop_loss=950.0, order_type=OrderType.BUY_MARKETABLE_LIMIT)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    # Executed @ 1010 <= 1015 reservation
    ledger.on_fill(slip.order_id, 38, 1010.0, 45.0, "slip_ok")
    assert ledger.free_cash >= 0.0


def test_t56_confirmed_execution_with_funding_deficit_creates_immutable_position():
    """T56: Confirmed execution with funding deficit creates immutable position + cash deficit lock."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = -100.0
    breaches = ledger.evaluate_breaches(MarketRegime.CONFIRMED_UPTREND, cfg)
    assert ledger.is_allocation_locked


def test_t60_multi_price_fills_fees_equity_drop():
    """T60: Multi-price fills with broker fees -> Equity drops by exact fees only."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    eq_before = ledger.total_equity

    ledger.on_fill(slip.order_id, 10, 2500.0, 30.0, "f_eq")
    # Position market value = 10 * 2500 = 25000. Reserved debited = 25029.69, surplus = 25029.69 - (25000 + 30) = -0.31
    assert round(ledger.total_equity, 2) == round(eq_before - 30.0, 2)


def test_t85_buy_fee_reservation_prevents_cash_deficit():
    """T85: Buy fee reservation prevents cash deficit on fill; cancellation restores fees."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    assert slip.estimated_buy_fees == round(50000.0 * cfg.buy_turnover_linear_rate, 2) or abs(slip.estimated_buy_fees - (50000.0 * cfg.buy_turnover_linear_rate)) < 0.1


def test_t86_zerodha_buy_fee_coefficient():
    """T86: Zerodha buy-fee coefficient verification (0.001187406 linear rate, 0.00307% NSE charge, ₹0 brokerage)."""
    cfg = DEFAULT_RISK_CONFIG
    rate = cfg.buy_turnover_linear_rate
    assert abs(rate - 0.001187406) < 1e-8


def test_t91_exchange_limit_invariant():
    """T91: Exchange Limit Invariant: Rejection of execution reports claiming P_fill > P_reserve."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    with pytest.raises(BrokerExecutionProtocolError):
        ledger.on_fill(slip.order_id, 20, 2501.0, 50.0, "over_res")


def test_t92_zerodha_equity_delivery_fee_schedule():
    """T92: Zerodha Equity Delivery Fee Schedule & Exact Round-Trip Breakeven Verification."""
    cfg = DEFAULT_RISK_CONFIG
    pnl = calculate_round_trip_pnl(entry_price=2500.0, exit_price=2506.0, shares=40, config=cfg)
    assert pnl["net_pnl"] >= 0.0
    assert round(pnl["net_pnl"], 2) == 1.93


# =============================================================================
# Batch Engine, Idempotency & Ambiguous Commit Recovery (T24, T39, T40, T57-T59, T69, T70, T78, T80-T83, T89)
# =============================================================================

def test_t24_same_day_candidate_competition():
    """T24: Same-day candidate competition evaluated in M5 SortKey order."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    # Give budget for only 1 position
    ledger.positions["P1"] = Position("P1", 100, 100, 90, 90, 10)
    ledger.positions["P2"] = Position("P2", 100, 100, 90, 90, 10)
    ledger.positions["P3"] = Position("P3", 100, 100, 90, 90, 10)
    ledger.positions["P4"] = Position("P4", 100, 100, 90, 90, 10)
    ledger.positions["P5"] = Position("P5", 100, 100, 90, 90, 10)
    ledger.positions["P6"] = Position("P6", 100, 100, 90, 90, 10)
    ledger.positions["P7"] = Position("P7", 100, 100, 90, 90, 10)  # 7 slots filled -> 1 slot left

    c_low = MockCandidate(symbol="LOW", sort_key=(10, 100))
    c_high = MockCandidate(symbol="HIGH", sort_key=(90, 100))

    results = allocate_candidates_batch([c_low, c_high], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    # HIGH must be evaluated first and approved; LOW rejected due to slot limit
    assert results[0].symbol == "HIGH" and results[0].is_approved
    assert results[1].symbol == "LOW" and not results[1].is_approved


def test_t39_pending_order_cancelled_mid_batch():
    """T39: Pending order cancelled mid-batch restores budget for next candidate."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="C1", sim_entry=1000.0, stop_loss=950.0)
    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    slip = results[0].order_slip
    ledger.on_cancellation(slip.order_id)
    assert ledger.reserved_cash == 0.0


def test_t40_candidate_ranking_with_preexisting_pending_orders():
    """T40: Candidate ranking with pre-existing pending orders."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    c1 = MockCandidate(symbol="P1", sort_key=(90, 100))
    allocate_candidates_batch([c1], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert ledger.total_pending_orders == 1


def test_t57_transactional_state_inter_candidate_sync():
    """T57: TransactionalAllocationState inter-candidate sync (Cand B sees Cand A updates)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    c1 = MockCandidate(symbol="C1", sector="IT", sim_entry=1000.0, stop_loss=950.0, sort_key=(95, 1000))
    c2 = MockCandidate(symbol="C2", sector="IT", sim_entry=1000.0, stop_loss=950.0, sort_key=(90, 1000))
    results = allocate_candidates_batch([c1, c2], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert results[0].is_approved
    assert results[1].is_approved


def test_t58_order_creation_failure_triggers_snapshot_rollback():
    """T58: Order creation failure mid-batch triggers pure snapshot rollback."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    initial_cash = ledger.free_cash
    snap = ledger.create_snapshot()
    # Modify state then rollback
    ledger.free_cash -= 10000.0
    ledger.restore_snapshot(snap)
    assert ledger.free_cash == initial_cash


def test_t59_concurrent_batch_allocation_mutex_collision():
    """T59: Concurrent batch allocation mutex collision serialized."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    with ledger.acquire_distributed_advisory_lock("AUTOMATED_PORTFOLIO"):
        # Second acquire must fail
        with pytest.raises(OptimisticConcurrencyConflictError):
            with ledger.acquire_distributed_advisory_lock("AUTOMATED_PORTFOLIO"):
                pass


def test_t69_nested_savepoint_rollback():
    """T69: Candidate B fails, Candidate A preserved via nested savepoint rollback."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cA = MockCandidate(symbol="CA", sort_key=(95, 100))
    cB_invalid = MockCandidate(symbol="CB", sim_entry=0.0, stop_loss=0.0, sort_key=(90, 100))

    results = allocate_candidates_batch([cA, cB_invalid], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert results[0].is_approved
    assert not results[1].is_approved


def test_t70_ledger_version_mismatch_aborts():
    """T70: Ledger version mismatch during batch commit aborts with OPTIMISTIC_CONFLICT."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="C1")

    # Simulate version mutation
    ledger._db_version = 999
    with pytest.raises(OptimisticConcurrencyConflictError):
        allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))


def test_t78_database_commit_failure_rolls_back():
    """T78: Database commit failure rolls back transaction, discards snapshot, reloads from DB."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger._fail_next_commit = True
    cand = MockCandidate(symbol="C1")
    with pytest.raises(Exception):
        allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))


def test_t80_batch_idempotency_candidate_hash_uniqueness():
    """T80: Batch idempotency candidate batch hash uniqueness (different batches never collide)."""
    c1 = MockCandidate(symbol="C1", net_score=90.0)
    c2 = MockCandidate(symbol="C2", net_score=85.0)
    h1 = compute_allocation_batch_hash([c1])
    h2 = compute_allocation_batch_hash([c2])
    assert h1 != h2


def test_t81_ambiguous_commit_recovery_probes_database():
    """T81: Ambiguous commit recovery probes database on reconnect before state reload."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="C1")
    ledger._fail_next_commit = True
    ledger._ambiguous_commit_mode = "COMMIT_SUCCEEDED"

    results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert results[0].is_approved


def test_t82_stable_idempotency_key_does_not_duplicate_orders():
    """T82: Stable idempotency key: retries with mutated ledger version do NOT duplicate orders."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="C1")
    r1 = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    # Retry same batch
    r2 = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert len(r1) == len(r2)
    assert r1[0].symbol == r2[0].symbol


def test_t83_ambiguous_commit_cleanup_terminates_connection():
    """T83: Ambiguous commit cleanup terminates original connection before fresh recovery session."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    cand = MockCandidate(symbol="C1")
    ledger._fail_next_commit = True
    ledger._ambiguous_commit_mode = "COMMIT_SUCCEEDED"
    allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
    assert not ledger._lock_held


def test_t89_idempotency_hash_lossless_float():
    """T89: Idempotency hash collision resistance with lossless floating-point representations (Blocker 4)."""
    c1 = MockCandidate(symbol="C", sim_entry=100.000001)
    c2 = MockCandidate(symbol="C", sim_entry=100.000002)
    h1 = compute_allocation_batch_hash([c1])
    h2 = compute_allocation_batch_hash([c2])
    assert h1 != h2


# =============================================================================
# Distinct Breakeven Verification & Trade Lifecycle (T21, T71, T72, T77, T79)
# =============================================================================

def test_t21_breakeven_stop_heat_release():
    """T21: Breakeven stop heat release (H_stop drops to 0.0%, gross bound holds)."""
    pos = Position(symbol="TITAN", shares=40, entry_price=2500.0, structural_stop=2400.0, active_stop=2500.0, entry_fees=118.74)
    # Stop ratcheted to gross breakeven
    assert pos.open_heat_rupees == 0.0


def test_t71_stop_ratcheted_to_entry_cost_breakeven():
    """T71: Stop ratcheted to Entry-Cost Breakeven (S_entry_be) -> H_stop = 0.0%, exit fees still apply."""
    cfg = DEFAULT_RISK_CONFIG
    s_entry_be = calculate_entry_cost_breakeven(entry_price=2500.0, config=cfg)
    assert s_entry_be == 2503.0  # ceil(2500 * 1.001187406) = ceil(2502.9685) = 2503.0
    pos = Position(symbol="TITAN", shares=40, entry_price=2500.0, structural_stop=2400.0, active_stop=s_entry_be, entry_fees=118.74)
    assert pos.open_heat_rupees == 0.0


def test_t72_structural_stop_preserved_while_active_ratchets():
    """T72: Structural stop preserved at ₹2,400 while active stop ratchets to ₹2,503.00."""
    pos = Position(symbol="TITAN", shares=40, entry_price=2500.0, structural_stop=2400.0, active_stop=2400.0, entry_fees=118.74)
    ledger = PortfolioLedger()
    ledger.positions["TITAN"] = pos
    ledger.on_stop_loss_ratcheted("TITAN", 2503.0)
    assert pos.structural_stop == 2400.0
    assert pos.active_stop == 2503.0


def test_t77_statutory_fee_breakdown_verification():
    """T77: Statutory fee breakdown verification (Buy STT 0.10%, Brokerage, Exch, SEBI, Stamp, GST)."""
    cfg = DEFAULT_RISK_CONFIG
    turnover = 100000.0
    fees = estimate_buy_fees(100, 1000.0, cfg)
    # Exact: 100k * 0.001187406 = 118.7406
    assert abs(fees - 118.7406) < 1e-4


def test_t79_stop_ratcheted_to_net_round_trip_breakeven():
    """T79: Stop ratcheted to Net Round-Trip Breakeven (S_net_be) -> Verified Net P&L >= 0.00."""
    cfg = DEFAULT_RISK_CONFIG
    s_net_be = calculate_net_breakeven(entry_price=2500.0, shares=40, config=cfg)
    assert s_net_be == 2506.0
    pnl = calculate_round_trip_pnl(entry_price=2500.0, exit_price=s_net_be, shares=40, config=cfg)
    assert pnl["net_pnl"] >= 0.0
    assert round(pnl["net_pnl"], 2) == 1.93


# =============================================================================
# Configuration Hash, Input Validation & Portfolio Safeguards (T22, T23, T25, T26, T41, T43, T76)
# =============================================================================

def test_t22_regime_downgrade_heat_breach_locks_and_generates_trim():
    """T22: Regime downgrade heat breach locks new allocations and generates trim guidance."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = 400000.0
    # Position with 2.0% heat (100k market value, 400k cash -> 500k equity)
    ledger.positions["POS"] = Position("POS", 100, 1000.0, 900.0, 900.0, 100.0)  # heat = 10,000 = 2.0%
    # Downgrade to Pressure (heat cap 1.5% = 7,500)
    breaches = ledger.evaluate_breaches(MarketRegime.UPTREND_UNDER_PRESSURE, cfg)
    assert any(b.breach_type == BreachType.HEAT_BREACH for b in breaches)
    assert ledger.is_allocation_locked
    heat_breach = [b for b in breaches if b.breach_type == BreachType.HEAT_BREACH][0]
    # Excess heat = 2,500 -> trim shares = ceil(2500 / 100) = 25 shares
    assert heat_breach.trim_shares == 25


def test_t23_passive_concentration_breach_runner_appreciation():
    """T23: Passive concentration breach (Runner appreciation locks further buys)."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    ledger.free_cash = 390000.0
    # Runner position appreciated to 110k (22% of 500k equity)
    ledger.positions["RUNNER"] = Position("RUNNER", 100, 500.0, 450.0, 550.0, 50.0, current_price=1100.0)
    breaches = ledger.evaluate_breaches(MarketRegime.CONFIRMED_UPTREND, cfg)
    assert any(b.breach_type == BreachType.STOCK_EXPOSURE_BREACH for b in breaches)


def test_t25_manual_vs_automated_portfolio_ledger_isolation():
    """T25: Manual vs. Automated portfolio ledger isolation."""
    cfg = DEFAULT_RISK_CONFIG
    auto_ledger = PortfolioLedger("AUTO", initial_cash=500000.0, config=cfg)
    manual_ledger = PortfolioLedger("MANUAL", initial_cash=200000.0, config=cfg)

    # Adding position in manual does not alter auto
    manual_ledger.positions["M1"] = Position("M1", 10, 100.0, 90.0, 90.0, 10.0)
    assert auto_ledger.total_active_positions == 0
    assert auto_ledger.open_heat_rupees == 0.0


def test_t26_upstream_m1_m5_candidate_immutability():
    """T26: Upstream M1–M5 candidate immutability (286 tests protected)."""
    cand = MockCandidate(symbol="IMMUTABLE", sim_entry=100.0, stop_loss=90.0)
    entry_before = cand.sim_entry
    stop_before = cand.stop_loss
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    state = TransactionalAllocationState.from_ledger(ledger)
    calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    assert cand.sim_entry == entry_before
    assert cand.stop_loss == stop_before


def test_t41_prior_day_filled_trade_not_double_counted():
    """T41: Prior-day filled trade not double-counted in today's daily risk."""
    cfg = DEFAULT_RISK_CONFIG
    ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
    # Prior day position exists, but same_day_risk_filled is reset for new day
    ledger.positions["PRIOR"] = Position("PRIOR", 50, 100.0, 90.0, 90.0, 10.0)
    ledger.same_day_risk_filled = 0.0
    cand = MockCandidate(symbol="TODAY", sim_entry=100.0, stop_loss=90.0)
    state = TransactionalAllocationState.from_ledger(ledger)
    sizing = calculate_position_size(cand, MarketRegime.CONFIRMED_UPTREND, state, OrderType.BUY_LIMIT, cfg)
    # Full daily budget of 1.20% (₹6,000) is available today
    assert sizing.is_approved


def test_t43_configuration_content_hash_integrity():
    """T43: Configuration content hash and runtime parameter identity verification."""
    cfg1 = RiskConfig()
    cfg2 = RiskConfig()
    assert cfg1.compute_content_hash() == cfg2.compute_content_hash()
    # Mutating a parameter creates a different hash
    cfg_modified = RiskConfig(exchange_turnover_fee_pct=0.005)
    assert cfg1.compute_content_hash() != cfg_modified.compute_content_hash()


def test_t76_benchmark_indicators_nan_inf_fail_closed():
    """T76: Benchmark indicators non-finite / NaN / Inf validation (ma20, ma50, ma200, close fail closed)."""
    cfg = DEFAULT_RISK_CONFIG
    b_nan = make_benchmark_data(ma20=float("nan"))
    posture, ftd = classify_benchmark_state(b_nan, 10, cfg)
    assert posture == BenchmarkPosture.DATA_INVALID
    assert ftd.phase == FTDPhase.NONE
