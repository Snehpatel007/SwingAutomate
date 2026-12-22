"""Unit tests for CircuitFilter and CircuitBandContract exhaustive decision matrix.

Covers the complete 30-case decision framework from Milestone 5 (§5):
- Mandatory source-unit metadata normalization (PERCENTAGE_POINTS, DECIMAL_FRACTION).
- Two-phase reported percentage validation (strict boolean exclusion, bounds check).
- Exact derived formula ((Upper - Lower) / (Upper + Lower)) * 100% and 0.50% points tolerance.
- Permissive replay semantics vs live staleness/timestamp checks.
- Band width classification (Narrow <= 5%, Intermediate 5%-10%, Wide >= 10%).
"""

import math
from datetime import date, datetime, timedelta

import pytest
from swing_automate.scoring_engine.circuit_filter import CircuitFilter
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    CircuitBandUnit,
    CircuitSourceStatus,
    GateResult,
)


class TestCircuitFilterUnitValidation:
    """Tests for Section 5.1 & 5.2: Unit metadata and two-phase percentage validation."""

    def test_missing_unit_metadata_fails_closed(self):
        """When circuit_band_pct is present but unit is missing, must fail closed."""
        contract = CircuitBandContract(
            symbol="RELIANCE",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=10.0,
            circuit_band_pct_unit=None,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert diag == "CIRCUIT_PERCENTAGE_UNIT_MISSING_OR_INVALID"

    def test_boolean_reported_pct_fails_closed(self):
        """Strict boolean exclusion: True/False must fail closed."""
        contract = CircuitBandContract(
            symbol="RELIANCE",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=True,  # type: ignore
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert diag == "INVALID_RAW_CIRCUIT_PERCENTAGE"

    def test_non_finite_reported_pct_fails_closed(self):
        """NaN or Inf reported percentage must fail closed."""
        contract = CircuitBandContract(
            symbol="RELIANCE",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=float("nan"),
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert diag == "INVALID_RAW_CIRCUIT_PERCENTAGE"

    def test_zero_or_negative_reported_pct_fails_closed(self):
        """Zero or negative percentage must fail closed."""
        contract = CircuitBandContract(
            symbol="RELIANCE",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=0.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert diag == "INVALID_RAW_CIRCUIT_PERCENTAGE"

    def test_decimal_fraction_normalization(self):
        """Decimal fraction (e.g. 0.10) must normalize to 10.0% points."""
        contract = CircuitBandContract(
            symbol="RELIANCE",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=0.10,
            circuit_band_pct_unit=CircuitBandUnit.DECIMAL_FRACTION,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.PASSED
        assert band == pytest.approx(10.0)

    def test_percentage_points_normalization(self):
        """Percentage points (e.g. 10.0) stays 10.0% points."""
        contract = CircuitBandContract(
            symbol="RELIANCE",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=10.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.PASSED
        assert band == pytest.approx(10.0)


    def test_raw_percentage_unit_rejected(self):
        """RAW_PERCENTAGE unit is excluded from approved specification and must fail closed."""
        contract = CircuitBandContract(
            symbol="RELIANCE",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=10.0,
            circuit_band_pct_unit="RAW_PERCENTAGE",  # type: ignore
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert diag == "CIRCUIT_PERCENTAGE_UNIT_MISSING_OR_INVALID"

    def test_circuit_band_unit_enum_members(self):
        """Verify CircuitBandUnit enum contains strictly PERCENTAGE_POINTS and DECIMAL_FRACTION."""
        assert hasattr(CircuitBandUnit, "PERCENTAGE_POINTS")
        assert hasattr(CircuitBandUnit, "DECIMAL_FRACTION")
        assert not hasattr(CircuitBandUnit, "RAW_PERCENTAGE")
        valid_values = {e.value for e in CircuitBandUnit}
        assert valid_values == {"PERCENTAGE_POINTS", "DECIMAL_FRACTION"}


class TestCircuitFilterDiscrepancyAndLimits:
    """Tests for Section 5.3: Exact derived formula and discrepancy guard."""

    def test_exact_derived_formula_computation(self):
        """Verify derived band formula: abs(upper - lower) / (upper + lower) * 200.0."""
        # Case 1: Upper=105, Lower=95 -> abs(10)/200 * 200 = 10.0%
        contract1 = CircuitBandContract(
            symbol="TEST1",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=105.0,
            lower_circuit_limit=95.0,
        )
        res1, band1, diag1 = CircuitFilter.evaluate(contract1, eval_date=date(2025, 1, 15), is_replay=True)
        assert res1 == GateResult.PASSED
        assert band1 == pytest.approx(10.0)
        assert diag1 == "CIRCUIT_DERIVED_FROM_LIMITS_REPORTED_PCT_MISSING"

        # Case 2: Upper=110, Lower=90 -> abs(20)/200 * 200 = 20.0%
        contract2 = CircuitBandContract(
            symbol="TEST2",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=110.0,
            lower_circuit_limit=90.0,
        )
        res2, band2, diag2 = CircuitFilter.evaluate(contract2, eval_date=date(2025, 1, 15), is_replay=True)
        assert res2 == GateResult.PASSED
        assert band2 == pytest.approx(20.0)

        # Case 3: Upper=102.5, Lower=97.5 -> abs(5)/200 * 200 = 5.0% (Narrow band -> FAILED)
        contract3 = CircuitBandContract(
            symbol="TEST3",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=102.5,
            lower_circuit_limit=97.5,
        )
        res3, band3, diag3 = CircuitFilter.evaluate(contract3, eval_date=date(2025, 1, 15), is_replay=True)
        assert res3 == GateResult.FAILED
        assert band3 == pytest.approx(5.0)
        assert diag3 == "CIRCUIT_BAND_TOO_NARROW"

    def test_aligned_limits_and_reported_pct(self):
        """Limits Upper=105, Lower=95 derive 10.0%, matching reported 10.0%."""
        contract = CircuitBandContract(
            symbol="TCS",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=105.0,
            lower_circuit_limit=95.0,
            circuit_band_pct=10.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.PASSED
        assert band == pytest.approx(10.0)
        assert diag == "CIRCUIT_LIMITS_AND_REPORTED_PCT_ALIGNED"

    def test_discrepancy_exceeding_tolerance_fails_closed(self):
        """Derived is 10.0%, reported is 11.0% (diff 1.0 > 0.50% points) fails closed."""
        contract = CircuitBandContract(
            symbol="TCS",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=105.0,
            lower_circuit_limit=95.0,
            circuit_band_pct=11.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert diag == "CIRCUIT_PERCENTAGE_LIMITS_DISCREPANCY"

    def test_discrepancy_within_tolerance_passes(self):
        """Derived is 10.0%, reported is 10.30% (diff 0.30 <= 0.50% points) passes."""
        contract = CircuitBandContract(
            symbol="TCS",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=105.0,
            lower_circuit_limit=95.0,
            circuit_band_pct=10.30,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.PASSED
        assert band == pytest.approx(10.0)

    def test_inverted_limits_fail_closed(self):
        """Upper <= Lower must fail closed."""
        contract = CircuitBandContract(
            symbol="INFY",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=90.0,
            lower_circuit_limit=110.0,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert diag == "INVALID_CIRCUIT_LIMIT_INVERSION"


class TestCircuitFilterReplayAndLiveSemantics:
    """Tests for Section 5.4 & 5.5: Permissive replay, strict replay, and live freshness."""

    def test_null_contract_in_live_fails_closed(self):
        """Missing contract in live mode fails closed."""
        res, band, diag = CircuitFilter.evaluate(None, eval_date=date(2025, 1, 15), is_replay=False)
        assert res == GateResult.FAILED
        assert diag == "LIVE_CIRCUIT_CONTRACT_MISSING"

    def test_null_contract_in_strict_replay_fails_closed(self):
        """Missing contract in strict replay fails closed."""
        res, band, diag = CircuitFilter.evaluate(None, eval_date=date(2025, 1, 15), is_replay=True, enforce_circuit_replay=True)
        assert res == GateResult.FAILED
        assert diag == "HISTORICAL_CIRCUIT_REQUIRED_BUT_UNAVAILABLE"

    def test_null_contract_in_permissive_replay_permitted(self):
        """Missing contract in permissive replay passes."""
        res, band, diag = CircuitFilter.evaluate(None, eval_date=date(2025, 1, 15), is_replay=True, enforce_circuit_replay=False)
        assert res == GateResult.PASSED
        assert diag == "CIRCUIT_HISTORICAL_UNAVAILABLE_PERMITTED"

    def test_skipped_historical_in_live_fails_closed(self):
        """Skipped historical status is invalid for live execution."""
        contract = CircuitBandContract(
            symbol="HDFC",
            trading_date=date(2025, 1, 15),
            status="SKIPPED_HISTORICAL_DATA_UNAVAILABLE",
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=False)
        assert res == GateResult.FAILED
        assert diag == "CIRCUIT_STATUS_INVALID_FOR_LIVE"

    def test_skipped_historical_in_permissive_replay_passes(self):
        """Skipped historical in permissive replay passes."""
        contract = CircuitBandContract(
            symbol="HDFC",
            trading_date=date(2025, 1, 15),
            status="SKIPPED_HISTORICAL_DATA_UNAVAILABLE",
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True, enforce_circuit_replay=False)
        assert res == GateResult.PASSED
        assert diag == "CIRCUIT_HISTORICAL_UNAVAILABLE_PERMITTED"


class TestCircuitFilterBandClassification:
    """Tests for band width thresholds: <= 5% (REJECT), 5-10% (WATCH), >= 10% (BUY)."""

    def test_narrow_band_fails_closed(self):
        """5.0% band fails closed as too narrow."""
        contract = CircuitBandContract(
            symbol="SML",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=5.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.FAILED
        assert band == 5.0
        assert diag == "CIRCUIT_BAND_TOO_NARROW"

    def test_intermediate_band_restricted(self):
        """7.5% band is restricted to WATCHLIST_ONLY."""
        contract = CircuitBandContract(
            symbol="MID",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=7.5,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.RESTRICTED
        assert band == 7.5

    def test_standard_wide_band_passed(self):
        """20.0% band passes for BUY."""
        contract = CircuitBandContract(
            symbol="LRG",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=20.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        res, band, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res == GateResult.PASSED
        assert band == 20.0


class TestCircuitFilterConfiguration:
    """Tests wiring of ScoringConfig into circuit band and tolerance evaluation."""

    def test_custom_circuit_thresholds(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        contract = CircuitBandContract(
            symbol="TEST",
            trading_date=date(2025, 1, 15),
            circuit_band_pct=8.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        # Default: narrow=5.0, wide=10.0 -> 8.0% is intermediate (RESTRICTED)
        res_def, _, _ = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res_def == GateResult.RESTRICTED

        # Custom wide=7.0 -> 8.0% is >= 7.0 (PASSED)
        cfg_wide7 = ScoringConfig(circuit_wide_band_pct=7.0)
        res_custom, _, _ = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True, config=cfg_wide7)
        assert res_custom == GateResult.PASSED

        # Custom narrow=8.0 -> 8.0% is <= 8.0 (FAILED)
        cfg_narrow8 = ScoringConfig(circuit_narrow_band_pct=8.0)
        res_fail, _, diag = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True, config=cfg_narrow8)
        assert res_fail == GateResult.FAILED
        assert diag == "CIRCUIT_BAND_TOO_NARROW"

    def test_custom_discrepancy_tolerance(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        # Upper = 120, Lower = 100 -> derived = (20 / 220) * 200 = 18.1818%
        # Reported = 18.0% -> discrepancy = 0.1818% points
        contract = CircuitBandContract(
            symbol="TEST",
            trading_date=date(2025, 1, 15),
            upper_circuit_limit=120.0,
            lower_circuit_limit=100.0,
            circuit_band_pct=18.0,
            circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        )
        # Default tolerance is 0.50 -> 0.1818 <= 0.50 -> PASSED
        res_def, _, diag_def = CircuitFilter.evaluate(contract, eval_date=date(2025, 1, 15), is_replay=True)
        assert res_def == GateResult.PASSED
        assert diag_def == "CIRCUIT_LIMITS_AND_REPORTED_PCT_ALIGNED"

        # Strict tolerance = 0.10 -> 0.1818 > 0.10 -> FAILED
        cfg_strict_tol = ScoringConfig(circuit_discrepancy_tolerance=0.10)
        res_strict, _, diag_strict = CircuitFilter.evaluate(
            contract,
            eval_date=date(2025, 1, 15),
            is_replay=True,
            config=cfg_strict_tol,
        )
        assert res_strict == GateResult.FAILED
        assert diag_strict == "CIRCUIT_PERCENTAGE_LIMITS_DISCREPANCY"


