"""Category B Proposed Remediation & Boundary Tests (Milestone 5 Section 9.2).

Formally verifies all 10 Category B proposed tests:
1. test_r10_7_gate9_adto_buy_eligible
2. test_r10_7_gate9_adto_thin_watchlist
3. test_r10_7_gate9_adto_disqualified_reject
4. test_r10_7_gate11_benchmark_missing_eval_reject
5. test_r10_7_gate11_benchmark_missing_lookback_reject
6. test_r10_7_circuit_partial_lower_missing_reported_pct_used
7. test_r10_7_circuit_partial_upper_missing_reported_pct_used
8. test_r10_7_circuit_partial_limits_pct_missing_reject
9. test_r10_7_circuit_status_data_contradiction_reject
10. test_r10_7_age0_pre_listing
"""

from datetime import date
import pytest

from swing_automate.scoring_engine.circuit_filter import CircuitFilter
from swing_automate.scoring_engine.eligibility import EligibilityGateEvaluator
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    CircuitBandUnit,
    CircuitSourceStatus,
    GateResult,
    PricingGeometry,
    SupplyRegime,
    TargetType,
)
from swing_automate.scoring_engine.multi_factor import MultiFactorScorer


def test_r10_7_gate9_adto_buy_eligible():
    """Issue 1: ADTO20 = 2.50 Cr, Nvalid=20 -> C6.2 = 3.0 pts, Gate 9 = PASSED, BUY_ELIGIBLE permitted."""
    pricing = PricingGeometry(
        pivot_price=100.0, entry_ref=100.10, sim_entry=100.35, stop_loss=95.0,
        risk_unit=5.35, risk_pct=5.33, target_price=115.0,
        target_type=TargetType.BLUE_SKY_EXPANSION_TARGET, supply_regime=SupplyRegime.BLUE_SKY_EXPANSION,
        reward_to_risk=2.74, overhead_deduction=0.0, base_high=100.0, base_low=92.0, ath_lifetime=100.0
    )
    # Check C6.2 score points
    _, c6_2, _ = MultiFactorScorer.score_c6(pricing=pricing, adto_cr=2.50, n_volume_bars=20)
    assert c6_2.points == 3.0

    # Check Gate 9 evaluation
    g9 = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(adto_cr=2.50, n_valid_volume_bars=20)
    assert g9.result == GateResult.PASSED
    assert g9.diagnostic == "INSTITUTIONAL_LIQUIDITY_PASSED"


def test_r10_7_gate9_adto_thin_watchlist():
    """Issue 1: ADTO20 = 1.25 Cr, Nvalid=20 -> C6.2 = 1.5 pts, Gate 9 = RESTRICTED, WATCHLIST_ONLY."""
    pricing = PricingGeometry(
        pivot_price=100.0, entry_ref=100.10, sim_entry=100.35, stop_loss=95.0,
        risk_unit=5.35, risk_pct=5.33, target_price=115.0,
        target_type=TargetType.BLUE_SKY_EXPANSION_TARGET, supply_regime=SupplyRegime.BLUE_SKY_EXPANSION,
        reward_to_risk=2.74, overhead_deduction=0.0, base_high=100.0, base_low=92.0, ath_lifetime=100.0
    )
    # Check C6.2 score points
    _, c6_2, _ = MultiFactorScorer.score_c6(pricing=pricing, adto_cr=1.25, n_volume_bars=20)
    assert c6_2.points == 1.5

    # Check Gate 9 evaluation
    g9 = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(adto_cr=1.25, n_valid_volume_bars=20)
    assert g9.result == GateResult.RESTRICTED
    assert g9.diagnostic == "THIN_LIQUIDITY_WATCHLIST_RESTRICTED"


def test_r10_7_gate9_adto_disqualified_reject():
    """Issue 1: ADTO20 = 0.50 Cr, Nvalid=20 -> C6.2 = 0.0 pts, Gate 9 = FAILED, REJECTED."""
    pricing = PricingGeometry(
        pivot_price=100.0, entry_ref=100.10, sim_entry=100.35, stop_loss=95.0,
        risk_unit=5.35, risk_pct=5.33, target_price=115.0,
        target_type=TargetType.BLUE_SKY_EXPANSION_TARGET, supply_regime=SupplyRegime.BLUE_SKY_EXPANSION,
        reward_to_risk=2.74, overhead_deduction=0.0, base_high=100.0, base_low=92.0, ath_lifetime=100.0
    )
    # Check C6.2 score points
    _, c6_2, _ = MultiFactorScorer.score_c6(pricing=pricing, adto_cr=0.50, n_volume_bars=20)
    assert c6_2.points == 0.0

    # Check Gate 9 evaluation
    g9 = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(adto_cr=0.50, n_valid_volume_bars=20)
    assert g9.result == GateResult.FAILED
    assert g9.diagnostic == "LIQUIDITY_BELOW_0_75_CR"


def test_r10_7_gate11_benchmark_missing_eval_reject():
    """Issue 2: Benchmark missing on eval date T -> C3.1 = 0.0 pts, Gate 11 = FAILED, REJECTED."""
    stock = {0: 100.0, 63: 90.0, 126: 80.0, 252: 70.0}
    bench = {63: 20000.0, 126: 19500.0, 252: 19000.0}  # Missing 0 (T)
    c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=300, obs_count=252)
    assert c3_1.points == 0.0
    assert c3_1.diagnostic == "BENCHMARK_UNAVAILABLE"
    assert gate11 == "FAILED"

    g11 = EligibilityGateEvaluator.evaluate_gate11_benchmark_sufficiency(GateResult.FAILED, c3_1.diagnostic)
    assert g11.result == GateResult.FAILED
    assert g11.diagnostic == "BENCHMARK_UNAVAILABLE"


def test_r10_7_gate11_benchmark_missing_lookback_reject():
    """Issue 2: Benchmark missing on T-63 or T-126 -> C3.1 = 0.0 pts, Gate 11 = FAILED, REJECTED."""
    stock = {0: 100.0, 63: 90.0, 126: 80.0, 252: 70.0}
    bench = {0: 20500.0, 126: 19500.0, 252: 19000.0}  # Missing 63 (T-63)
    c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=300, obs_count=252)
    assert c3_1.points == 0.0
    assert c3_1.diagnostic == "BENCHMARK_UNAVAILABLE"
    assert gate11 == "FAILED"

    g11 = EligibilityGateEvaluator.evaluate_gate11_benchmark_sufficiency(GateResult.FAILED, c3_1.diagnostic)
    assert g11.result == GateResult.FAILED
    assert g11.diagnostic == "BENCHMARK_UNAVAILABLE"


def test_r10_7_circuit_partial_lower_missing_reported_pct_used():
    """Issue 3: Upper=100.0, Lower=None, reported pct=10.0%, unit=PERCENTAGE_POINTS -> Step 21: Active Band=10.0%, Gate 10 = PASSED."""
    contract = CircuitBandContract(
        symbol="ABC",
        trading_date=date(2025, 1, 15),
        upper_circuit_limit=100.0,
        lower_circuit_limit=None,
        circuit_band_pct=10.0,
        circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        status="AVAILABLE_VALID",
    )
    res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
    assert res == GateResult.PASSED
    assert band == 10.0
    assert diag == "CIRCUIT_PARTIAL_LOWER_MISSING_REPORTED_PCT_USED"


def test_r10_7_circuit_partial_upper_missing_reported_pct_used():
    """Issue 3: Upper=None, Lower=90.0, reported pct=10.0%, unit=PERCENTAGE_POINTS -> Step 22: Active Band=10.0%, Gate 10 = PASSED."""
    contract = CircuitBandContract(
        symbol="ABC",
        trading_date=date(2025, 1, 15),
        upper_circuit_limit=None,
        lower_circuit_limit=90.0,
        circuit_band_pct=10.0,
        circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        status="AVAILABLE_VALID",
    )
    res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
    assert res == GateResult.PASSED
    assert band == 10.0
    assert diag == "CIRCUIT_PARTIAL_UPPER_MISSING_REPORTED_PCT_USED"


def test_r10_7_circuit_partial_limits_pct_missing_reject():
    """Issue 3: Replay enforce=False, Upper=100.0, Lower=None, pct=None -> Step 23: Gate 10 = FAILED, REJECTED."""
    contract = CircuitBandContract(
        symbol="ABC",
        trading_date=date(2025, 1, 15),
        upper_circuit_limit=100.0,
        lower_circuit_limit=None,
        circuit_band_pct=None,
        status="AVAILABLE_VALID",
    )
    res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True, enforce_circuit_replay=False)
    assert res == GateResult.FAILED
    assert diag == "CIRCUIT_PARTIAL_LIMITS_PCT_MISSING"


def test_r10_7_circuit_status_data_contradiction_reject():
    """Issue 3: Replay enforce=False, status=AVAILABLE_VALID, all data None -> Step 26: Gate 10 = FAILED, REJECTED."""
    contract = CircuitBandContract(
        symbol="ABC",
        trading_date=date(2025, 1, 15),
        upper_circuit_limit=None,
        lower_circuit_limit=None,
        circuit_band_pct=None,
        status="AVAILABLE_VALID",
    )
    res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True, enforce_circuit_replay=False)
    assert res == GateResult.FAILED
    assert diag == "CIRCUIT_STATUS_DATA_CONTRADICTION"


def test_r10_7_age0_pre_listing():
    """Issue 2: CalendarListingAge = 0, Nobs = 0 -> Bucket 0A: C3.1 = 0.0, Gate 11 = REJECTED."""
    stock = {0: 100.0}
    bench = {0: 20000.0}
    c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=0, obs_count=0)
    assert c3_1.points == 0.0
    assert not c3_1.is_valid
    assert c3_1.diagnostic == "STOCK_NOT_YET_LISTED_OR_ZERO_AGE"
    assert gate11 == "FAILED"

    g11 = EligibilityGateEvaluator.evaluate_gate11_benchmark_sufficiency(GateResult.FAILED, c3_1.diagnostic)
    assert g11.result == GateResult.FAILED
    assert g11.diagnostic == "STOCK_NOT_YET_LISTED_OR_ZERO_AGE"

