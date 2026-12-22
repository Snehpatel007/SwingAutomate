"""Unit tests for EligibilityGateEvaluator and universal 11-gate fail-closed matrix.

Tests Section 7 of Milestone 5:
- All 11 gates evaluated individually.
- Universal precedence rule: REJECTED > WATCHLIST_ONLY > BUY_ELIGIBLE.
- Gate 9 liquidity threshold disambiguation:
  BUY >= ₹2.00 Cr, WATCHLIST ₹0.75 - ₹2.00 Cr, REJECTED < ₹0.75 Cr.
- Gate 11 benchmark & data sufficiency fail-closed policy.
- Full diagnostic transparency.
"""

from datetime import date
import pytest

from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from swing_automate.scoring_engine.eligibility import EligibilityGateEvaluator
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    CircuitBandUnit,
    EligibilityReport,
    EligibilityStatus,
    GateEvaluation,
    GateResult,
)
from swing_automate.setup_engine.models import (
    BaseLifecycleState,
    SetupLifecycleState,
    SetupQualityTier,
)


class TestIndividualGates:
    """Tests for each of the 11 gates in isolation."""

    def test_gate1_cycle_phase(self):
        # MARKUP + ACTIVE -> PASSED
        g1_pass = EligibilityGateEvaluator.evaluate_gate1_cycle_phase(
            CyclePhase.MARKUP, CycleResetStatus.ACTIVE
        )
        assert g1_pass.result == GateResult.PASSED

        # PENDING_RESET -> RESTRICTED
        g1_rest = EligibilityGateEvaluator.evaluate_gate1_cycle_phase(
            CyclePhase.MARKUP, CycleResetStatus.PENDING_CYCLE_RESET
        )
        assert g1_rest.result == GateResult.RESTRICTED

        # ACCUMULATION -> RESTRICTED
        g1_acc = EligibilityGateEvaluator.evaluate_gate1_cycle_phase(
            CyclePhase.ACCUMULATION, CycleResetStatus.ACTIVE
        )
        assert g1_acc.result == GateResult.RESTRICTED

        # DISTRIBUTION -> FAILED
        g1_fail = EligibilityGateEvaluator.evaluate_gate1_cycle_phase(
            CyclePhase.DISTRIBUTION, CycleResetStatus.ACTIVE
        )
        assert g1_fail.result == GateResult.FAILED

    def test_gate2_base_lifecycle(self):
        assert EligibilityGateEvaluator.evaluate_gate2_base_lifecycle(BaseLifecycleState.CONFIRMED_BREAKOUT).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate2_base_lifecycle(BaseLifecycleState.BREAKOUT_PENDING).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate2_base_lifecycle(BaseLifecycleState.FORMING).result == GateResult.RESTRICTED
        assert EligibilityGateEvaluator.evaluate_gate2_base_lifecycle(BaseLifecycleState.FAILED).result == GateResult.FAILED
        assert EligibilityGateEvaluator.evaluate_gate2_base_lifecycle(None).result == GateResult.FAILED

    def test_gate3_base_stage(self):
        # Stages 1, 2, 3 -> PASSED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(1).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(2).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(3).result == GateResult.PASSED
        # Stage 4 -> RESTRICTED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(4).result == GateResult.RESTRICTED
        # Stage >= 5 -> FAILED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(5).result == GateResult.FAILED
        # Booleans and invalid types -> FAILED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(True).result == GateResult.FAILED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(False).result == GateResult.FAILED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(0).result == GateResult.FAILED
        assert EligibilityGateEvaluator.evaluate_gate3_base_stage(None).result == GateResult.FAILED

    def test_gate4_setup_lifecycle(self):
        assert EligibilityGateEvaluator.evaluate_gate4_setup_lifecycle(SetupLifecycleState.NEAR_TRIGGER).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate4_setup_lifecycle(SetupLifecycleState.TRIGGERED).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate4_setup_lifecycle(SetupLifecycleState.CONFIRMED).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate4_setup_lifecycle(SetupLifecycleState.FORMING).result == GateResult.RESTRICTED
        assert EligibilityGateEvaluator.evaluate_gate4_setup_lifecycle(SetupLifecycleState.FAILED).result == GateResult.FAILED
        assert EligibilityGateEvaluator.evaluate_gate4_setup_lifecycle(SetupLifecycleState.EXPIRED).result == GateResult.FAILED

    def test_gate5_quality_tier(self):
        assert EligibilityGateEvaluator.evaluate_gate5_quality_tier(SetupQualityTier.EXEMPLARY).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate5_quality_tier(SetupQualityTier.ACCEPTABLE).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate5_quality_tier(SetupQualityTier.MARGINAL).result == GateResult.RESTRICTED
        assert EligibilityGateEvaluator.evaluate_gate5_quality_tier(SetupQualityTier.DISQUALIFIED).result == GateResult.FAILED

    def test_gate6_technical_risk(self):
        # <= 8.00% -> PASSED
        assert EligibilityGateEvaluator.evaluate_gate6_technical_risk(6.5, 93.5, 100.0).result == GateResult.PASSED
        # 8.00% < R <= 12.00% -> RESTRICTED
        assert EligibilityGateEvaluator.evaluate_gate6_technical_risk(10.0, 90.0, 100.0).result == GateResult.RESTRICTED
        # > 12.00% -> FAILED
        assert EligibilityGateEvaluator.evaluate_gate6_technical_risk(14.0, 86.0, 100.0).result == GateResult.FAILED
        # Inverted stop -> FAILED
        assert EligibilityGateEvaluator.evaluate_gate6_technical_risk(-2.0, 102.0, 100.0).result == GateResult.FAILED

    def test_gate7_reward_to_risk(self):
        assert EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(2.5).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(1.8).result == GateResult.RESTRICTED
        assert EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(1.2).result == GateResult.FAILED
        assert EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(None).result == GateResult.FAILED

    def test_gate8_close_vs_stop(self):
        assert EligibilityGateEvaluator.evaluate_gate8_close_vs_stop(100.0, 95.0, 120.0).result == GateResult.PASSED
        assert EligibilityGateEvaluator.evaluate_gate8_close_vs_stop(95.0, 95.0, 120.0).result == GateResult.FAILED  # At stop
        assert EligibilityGateEvaluator.evaluate_gate8_close_vs_stop(90.0, 95.0, 120.0).result == GateResult.FAILED  # Below stop
        assert EligibilityGateEvaluator.evaluate_gate8_close_vs_stop(100.0, 95.0, -1.0).result == GateResult.FAILED  # Invalid ATH

    def test_gate9_institutional_liquidity_tiers(self):
        """Disambiguated liquidity: >= ₹2.0 Cr PASS, ₹0.75-₹2.0 Cr WATCH, < ₹0.75 Cr REJECT."""
        # BUY_ELIGIBLE permitted
        g9_buy = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(2.50, n_valid_volume_bars=20)
        assert g9_buy.result == GateResult.PASSED

        # WATCHLIST_ONLY restricted
        g9_watch = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(1.25, n_valid_volume_bars=20)
        assert g9_watch.result == GateResult.RESTRICTED
        assert g9_watch.diagnostic == "THIN_LIQUIDITY_WATCHLIST_RESTRICTED"

        # REJECTED disqualified
        g9_rej = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(0.50, n_valid_volume_bars=20)
        assert g9_rej.result == GateResult.FAILED
        assert g9_rej.diagnostic == "LIQUIDITY_BELOW_0_75_CR"

        # Insufficient bars
        g9_bars = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(5.00, n_valid_volume_bars=12)
        assert g9_bars.result == GateResult.FAILED
        assert g9_bars.diagnostic == "INSUFFICIENT_LIQUIDITY_BARS"

    def test_gate10_circuit_band(self):
        c_pass = CircuitBandContract(symbol="TCS", trading_date=date(2025, 1, 15), circuit_band_pct=20.0, circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS)
        assert EligibilityGateEvaluator.evaluate_gate10_circuit_band(c_pass, date(2025, 1, 15), is_replay=True).result == GateResult.PASSED

        c_watch = CircuitBandContract(symbol="TCS", trading_date=date(2025, 1, 15), circuit_band_pct=7.5, circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS)
        assert EligibilityGateEvaluator.evaluate_gate10_circuit_band(c_watch, date(2025, 1, 15), is_replay=True).result == GateResult.RESTRICTED

        c_fail = CircuitBandContract(symbol="TCS", trading_date=date(2025, 1, 15), circuit_band_pct=5.0, circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS)
        assert EligibilityGateEvaluator.evaluate_gate10_circuit_band(c_fail, date(2025, 1, 15), is_replay=True).result == GateResult.FAILED

    def test_gate11_benchmark_sufficiency(self):
        g11_pass = EligibilityGateEvaluator.evaluate_gate11_benchmark_sufficiency(GateResult.PASSED, "BENCHMARK_INTACT")
        assert g11_pass.result == GateResult.PASSED

        g11_rest = EligibilityGateEvaluator.evaluate_gate11_benchmark_sufficiency(GateResult.RESTRICTED, "MATURE_STOCK_63D_ENDPOINT_RESTRICTED")
        assert g11_rest.result == GateResult.RESTRICTED

        g11_fail = EligibilityGateEvaluator.evaluate_gate11_benchmark_sufficiency(GateResult.FAILED, "BENCHMARK_UNAVAILABLE")
        assert g11_fail.result == GateResult.FAILED


class TestUniversalPrecedence:
    """Tests for universal fail-closed precedence resolution."""

    def test_all_11_pass_results_in_buy_eligible(self):
        gates = [
            GateEvaluation(gate_number=i, gate_name=f"Gate {i}", result=GateResult.PASSED, diagnostic="PASS", observed_value=None, threshold_rule="PASS")
            for i in range(1, 12)
        ]
        report = EligibilityGateEvaluator.evaluate_all(gates)
        assert report.status == EligibilityStatus.BUY_ELIGIBLE
        assert report.passed_all_gates
        assert len(report.failing_gates) == 0
        assert len(report.restricting_gates) == 0

    def test_one_restricted_results_in_watchlist_only(self):
        gates = [
            GateEvaluation(gate_number=i, gate_name=f"Gate {i}", result=GateResult.PASSED, diagnostic="PASS", observed_value=None, threshold_rule="PASS")
            for i in range(1, 12)
        ]
        # Gate 6 restricted (8-12% risk)
        gates[5] = GateEvaluation(gate_number=6, gate_name="Technical Risk", result=GateResult.RESTRICTED, diagnostic="TECHNICAL_RISK_WIDE_WATCHLIST_ONLY", observed_value=10.0, threshold_rule="RESTRICT")
        report = EligibilityGateEvaluator.evaluate_all(gates)
        assert report.status == EligibilityStatus.WATCHLIST_ONLY
        assert not report.passed_all_gates
        assert report.restricting_gates == [6]
        assert len(report.failing_gates) == 0

    def test_one_failed_results_in_rejected_even_with_restrictions(self):
        gates = [
            GateEvaluation(gate_number=i, gate_name=f"Gate {i}", result=GateResult.PASSED, diagnostic="PASS", observed_value=None, threshold_rule="PASS")
            for i in range(1, 12)
        ]
        # Gate 9 restricted (thin liquidity)
        gates[8] = GateEvaluation(gate_number=9, gate_name="Liquidity", result=GateResult.RESTRICTED, diagnostic="THIN_LIQUIDITY_WATCHLIST_RESTRICTED", observed_value=1.5, threshold_rule="RESTRICT")
        # Gate 3 failed (invalid stage)
        gates[2] = GateEvaluation(gate_number=3, gate_name="Base Stage", result=GateResult.FAILED, diagnostic="INVALID_BASE_STAGE_FAIL_CLOSED", observed_value=True, threshold_rule="FAIL")

        report = EligibilityGateEvaluator.evaluate_all(gates)
        assert report.status == EligibilityStatus.REJECTED
        assert not report.passed_all_gates
        assert report.failing_gates == [3]
        assert report.restricting_gates == [9]
        assert report.primary_diagnostic == "INVALID_BASE_STAGE_FAIL_CLOSED"


class TestConfigurableEligibilityGates:
    """Tests wiring of ScoringConfig into individual gate evaluations."""

    def test_gate6_configurable_thresholds(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        # risk = 9.0%:
        # Under default (max_buy=8.0, max_watch=12.0) -> RESTRICTED
        g6_def = EligibilityGateEvaluator.evaluate_gate6_technical_risk(
            risk_pct=9.0, stop_price=91.0, sim_entry=100.0, config=None
        )
        assert g6_def.result == GateResult.RESTRICTED

        # Custom max_buy=10.0 -> PASSED
        cfg_lenient_buy = ScoringConfig(max_risk_pct_buy=10.0)
        g6_pass = EligibilityGateEvaluator.evaluate_gate6_technical_risk(
            risk_pct=9.0, stop_price=91.0, sim_entry=100.0, config=cfg_lenient_buy
        )
        assert g6_pass.result == GateResult.PASSED

        # Custom max_watch=8.5 -> FAILED
        cfg_tight_watch = ScoringConfig(max_risk_pct_watch=8.5)
        g6_fail = EligibilityGateEvaluator.evaluate_gate6_technical_risk(
            risk_pct=9.0, stop_price=91.0, sim_entry=100.0, config=cfg_tight_watch
        )
        assert g6_fail.result == GateResult.FAILED

    def test_gate7_configurable_thresholds(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        # rr = 1.80:
        # Under default (min_buy=2.00, min_watch=1.50) -> RESTRICTED
        g7_def = EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(
            reward_to_risk=1.80, config=None
        )
        assert g7_def.result == GateResult.RESTRICTED

        # Custom min_buy=1.75 -> PASSED
        cfg_buy175 = ScoringConfig(min_rr_buy=1.75)
        g7_pass = EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(
            reward_to_risk=1.80, config=cfg_buy175
        )
        assert g7_pass.result == GateResult.PASSED

        # Custom min_watch=1.85 -> FAILED
        cfg_watch185 = ScoringConfig(min_rr_watch=1.85)
        g7_fail = EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(
            reward_to_risk=1.80, config=cfg_watch185
        )
        assert g7_fail.result == GateResult.FAILED

    def test_gate9_configurable_thresholds(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        # adto = 1.5 Cr:
        # Under default (min_buy=2.00, min_watch=0.75) -> RESTRICTED
        g9_def = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(
            adto_cr=1.5, n_valid_volume_bars=20, config=None
        )
        assert g9_def.result == GateResult.RESTRICTED

        # Custom min_buy=1.20 -> PASSED
        cfg_buy120 = ScoringConfig(min_adto_cr_buy=1.20)
        g9_pass = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(
            adto_cr=1.5, n_valid_volume_bars=20, config=cfg_buy120
        )
        assert g9_pass.result == GateResult.PASSED

        # Custom min_watch=1.60 -> FAILED
        cfg_watch160 = ScoringConfig(min_adto_cr_watch=1.60)
        g9_fail = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(
            adto_cr=1.5, n_valid_volume_bars=20, config=cfg_watch160
        )
        assert g9_fail.result == GateResult.FAILED

        # Volume bars sufficiency
        cfg_bars = ScoringConfig(min_volume_bars_mature=25)
        g9_bars = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(
            adto_cr=3.0, n_valid_volume_bars=20, config=cfg_bars
        )
        assert g9_bars.result == GateResult.FAILED
        assert g9_bars.diagnostic == "INSUFFICIENT_LIQUIDITY_BARS"


