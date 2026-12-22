"""Universal 11-gate fail-closed eligibility framework.

Implements Section 7 of Milestone 5:
- All 11 gates evaluated independently for full diagnostic traceability.
- Universal precedence rule: REJECTED if any gate fails, else WATCHLIST_ONLY
  if any gate is restricted, BUY_ELIGIBLE if and only if all 11 gates pass.
- Disambiguated Gate 9 liquidity tiers (BUY >= ₹2.0 Cr, WATCH ₹0.75 - ₹2.0 Cr, REJECT < ₹0.75 Cr).
- Reconciled Gate 11 benchmark sufficiency fail-closed policy.
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Tuple

from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from swing_automate.scoring_engine.circuit_filter import CircuitFilter
from swing_automate.scoring_engine.config import ScoringConfig
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    EligibilityReport,
    EligibilityStatus,
    GateEvaluation,
    GateResult,
    PricingGeometry,
)
from swing_automate.scoring_engine.multi_factor import is_valid_base_stage
from swing_automate.setup_engine.models import (
    BaseLifecycleState,
    SetupLifecycleState,
    SetupQualityTier,
)


class EligibilityGateEvaluator:
    """Evaluates candidates across all 11 universal fail-closed eligibility gates."""

    @classmethod
    def evaluate_gate1_cycle_phase(
        cls,
        phase: Optional[CyclePhase],
        reset_status: Optional[CycleResetStatus],
    ) -> GateEvaluation:
        """Gate 1: Stock Cycle Phase & Reset Status."""
        if phase is None or reset_status is None:
            return GateEvaluation(
                gate_number=1,
                gate_name="Stock Cycle Phase",
                result=GateResult.FAILED,
                diagnostic="CYCLE_DATA_MISSING_OR_CORRUPTED",
                observed_value={"phase": str(phase), "reset_status": str(reset_status)},
                threshold_rule="MARKUP + ACTIVE for BUY; PENDING_RESET or ACCUMULATION/TRANSITION for WATCHLIST",
            )

        if phase == CyclePhase.MARKUP and reset_status == CycleResetStatus.ACTIVE:
            return GateEvaluation(
                gate_number=1,
                gate_name="Stock Cycle Phase",
                result=GateResult.PASSED,
                diagnostic="CYCLE_PHASE_MARKUP_ACTIVE",
                observed_value={"phase": phase.value, "reset_status": reset_status.value},
                threshold_rule="MARKUP + ACTIVE for BUY",
            )

        if (
            reset_status == CycleResetStatus.PENDING_CYCLE_RESET
            or phase in (CyclePhase.ACCUMULATION, CyclePhase.TRANSITION)
        ):
            diag = (
                "CYCLE_PENDING_RESET_RESTRICTED"
                if reset_status == CycleResetStatus.PENDING_CYCLE_RESET
                else "CYCLE_ACCUMULATION_TRANSITION_RESTRICTED"
            )
            return GateEvaluation(
                gate_number=1,
                gate_name="Stock Cycle Phase",
                result=GateResult.RESTRICTED,
                diagnostic=diag,
                observed_value={"phase": phase.value, "reset_status": reset_status.value},
                threshold_rule="PENDING_RESET or ACCUMULATION/TRANSITION maps to WATCHLIST_ONLY",
            )

        # Fail closed for DISTRIBUTION, MARKDOWN, UNKNOWN
        diag = f"CYCLE_{phase.value}_REJECTED"
        return GateEvaluation(
            gate_number=1,
            gate_name="Stock Cycle Phase",
            result=GateResult.FAILED,
            diagnostic=diag,
            observed_value={"phase": phase.value, "reset_status": reset_status.value},
            threshold_rule="DISTRIBUTION, MARKDOWN, UNKNOWN disqualified",
        )

    @classmethod
    def evaluate_gate2_base_lifecycle(
        cls,
        state: Optional[BaseLifecycleState],
    ) -> GateEvaluation:
        """Gate 2: Base Lifecycle State."""
        if state is None:
            return GateEvaluation(
                gate_number=2,
                gate_name="Base Lifecycle State",
                result=GateResult.FAILED,
                diagnostic="BASE_STATE_MISSING",
                observed_value=None,
                threshold_rule="BREAKOUT_PENDING or CONFIRMED_BREAKOUT for BUY",
            )

        if state in (
            BaseLifecycleState.BREAKOUT_PENDING,
            BaseLifecycleState.CONFIRMED_BREAKOUT,
        ):
            return GateEvaluation(
                gate_number=2,
                gate_name="Base Lifecycle State",
                result=GateResult.PASSED,
                diagnostic="BASE_BREAKOUT_ACTIONABLE",
                observed_value=state.value,
                threshold_rule="BREAKOUT_PENDING or CONFIRMED_BREAKOUT for BUY",
            )

        if state == BaseLifecycleState.FORMING:
            return GateEvaluation(
                gate_number=2,
                gate_name="Base Lifecycle State",
                result=GateResult.RESTRICTED,
                diagnostic="BASE_FORMING_WATCHLIST_ONLY",
                observed_value=state.value,
                threshold_rule="FORMING bases restricted to WATCHLIST_ONLY",
            )

        # FAILED or INVALIDATED
        return GateEvaluation(
            gate_number=2,
            gate_name="Base Lifecycle State",
            result=GateResult.FAILED,
            diagnostic=f"BASE_{state.value}_REJECTED",
            observed_value=state.value,
            threshold_rule="FAILED or INVALIDATED bases disqualified",
        )

    @classmethod
    def evaluate_gate3_base_stage(
        cls,
        stage: Any,
    ) -> GateEvaluation:
        """Gate 3: Base Stage Counter with strict boolean and type validation."""
        if not is_valid_base_stage(stage):
            return GateEvaluation(
                gate_number=3,
                gate_name="Base Stage Counter",
                result=GateResult.FAILED,
                diagnostic="INVALID_BASE_STAGE_FAIL_CLOSED",
                observed_value=str(stage),
                threshold_rule="Base stage must be genuine positive integer 1-3 for BUY, 4 for WATCHLIST",
            )

        stage_int = int(stage)
        if stage_int in (1, 2, 3):
            return GateEvaluation(
                gate_number=3,
                gate_name="Base Stage Counter",
                result=GateResult.PASSED,
                diagnostic="BASE_STAGE_CONSTRUCTIVE_PASSED",
                observed_value=stage_int,
                threshold_rule="Stages 1, 2, 3 valid for BUY_ELIGIBLE",
            )

        if stage_int == 4:
            return GateEvaluation(
                gate_number=3,
                gate_name="Base Stage Counter",
                result=GateResult.RESTRICTED,
                diagnostic="BASE_STAGE_4_WATCHLIST_RESTRICTED",
                observed_value=stage_int,
                threshold_rule="Stage 4 late exhaustion restricted to WATCHLIST_ONLY",
            )

        # Stage >= 5
        return GateEvaluation(
            gate_number=3,
            gate_name="Base Stage Counter",
            result=GateResult.FAILED,
            diagnostic="BASE_STAGE_EXHAUSTED_REJECTED",
            observed_value=stage_int,
            threshold_rule="Stage >= 5 exhausted and disqualified",
        )

    @classmethod
    def evaluate_gate4_setup_lifecycle(
        cls,
        state: Optional[SetupLifecycleState],
    ) -> GateEvaluation:
        """Gate 4: Setup Lifecycle State."""
        if state is None:
            return GateEvaluation(
                gate_number=4,
                gate_name="Setup Lifecycle State",
                result=GateResult.FAILED,
                diagnostic="SETUP_STATE_MISSING",
                observed_value=None,
                threshold_rule="NEAR_TRIGGER, TRIGGERED, or CONFIRMED for BUY",
            )

        if state in (
            SetupLifecycleState.NEAR_TRIGGER,
            SetupLifecycleState.TRIGGERED,
            SetupLifecycleState.CONFIRMED,
        ):
            return GateEvaluation(
                gate_number=4,
                gate_name="Setup Lifecycle State",
                result=GateResult.PASSED,
                diagnostic="SETUP_ACTIONABLE_PASSED",
                observed_value=state.value,
                threshold_rule="NEAR_TRIGGER, TRIGGERED, CONFIRMED actionable for BUY",
            )

        if state == SetupLifecycleState.FORMING:
            return GateEvaluation(
                gate_number=4,
                gate_name="Setup Lifecycle State",
                result=GateResult.RESTRICTED,
                diagnostic="SETUP_FORMING_WATCHLIST_ONLY",
                observed_value=state.value,
                threshold_rule="FORMING setups restricted to WATCHLIST_ONLY",
            )

        # FAILED or EXPIRED
        return GateEvaluation(
            gate_number=4,
            gate_name="Setup Lifecycle State",
            result=GateResult.FAILED,
            diagnostic=f"SETUP_{state.value}_REJECTED",
            observed_value=state.value,
            threshold_rule="FAILED or EXPIRED setups disqualified",
        )

    @classmethod
    def evaluate_gate5_quality_tier(
        cls,
        tier: Optional[SetupQualityTier],
    ) -> GateEvaluation:
        """Gate 5: Setup Quality Tier."""
        if tier is None:
            return GateEvaluation(
                gate_number=5,
                gate_name="Setup Quality Tier",
                result=GateResult.FAILED,
                diagnostic="SETUP_QUALITY_MISSING",
                observed_value=None,
                threshold_rule="EXEMPLARY or ACCEPTABLE for BUY; MARGINAL for WATCHLIST",
            )

        if tier in (SetupQualityTier.EXEMPLARY, SetupQualityTier.ACCEPTABLE):
            return GateEvaluation(
                gate_number=5,
                gate_name="Setup Quality Tier",
                result=GateResult.PASSED,
                diagnostic="SETUP_QUALITY_PRIME_PASSED",
                observed_value=tier.value,
                threshold_rule="EXEMPLARY or ACCEPTABLE qualifies for BUY",
            )

        if tier == SetupQualityTier.MARGINAL:
            return GateEvaluation(
                gate_number=5,
                gate_name="Setup Quality Tier",
                result=GateResult.RESTRICTED,
                diagnostic="SETUP_QUALITY_MARGINAL_WATCHLIST_ONLY",
                observed_value=tier.value,
                threshold_rule="MARGINAL quality restricted to WATCHLIST_ONLY",
            )

        # DISQUALIFIED
        return GateEvaluation(
            gate_number=5,
            gate_name="Setup Quality Tier",
            result=GateResult.FAILED,
            diagnostic="SETUP_QUALITY_DISQUALIFIED_REJECTED",
            observed_value=tier.value,
            threshold_rule="DISQUALIFIED tier rejected",
        )

    @classmethod
    def evaluate_gate6_technical_risk(
        cls,
        risk_pct: Optional[float],
        stop_price: Optional[float],
        sim_entry: Optional[float],
        config: Optional[ScoringConfig] = None,
    ) -> GateEvaluation:
        """Gate 6: Technical Risk (R%)."""
        max_buy = config.max_risk_pct_buy if config else 8.00
        max_watch = config.max_risk_pct_watch if config else 12.00

        if (
            risk_pct is None
            or not math.isfinite(risk_pct)
            or stop_price is None
            or sim_entry is None
            or not math.isfinite(stop_price)
            or not math.isfinite(sim_entry)
            or stop_price >= sim_entry
            or stop_price <= 0.0
            or sim_entry <= 0.0
        ):
            return GateEvaluation(
                gate_number=6,
                gate_name="Technical Risk",
                result=GateResult.FAILED,
                diagnostic="INVALID_STOP_GEOMETRY",
                observed_value={"risk_pct": risk_pct, "stop": stop_price, "entry": sim_entry},
                threshold_rule="Stop must be strictly below entry price (>0)",
            )

        if risk_pct <= max_buy:
            return GateEvaluation(
                gate_number=6,
                gate_name="Technical Risk",
                result=GateResult.PASSED,
                diagnostic="TECHNICAL_RISK_COMPLIANT_PASSED",
                observed_value=round(risk_pct, 4),
                threshold_rule=f"R% <= {max_buy:.2f}% qualifies for BUY",
            )

        if risk_pct <= max_watch:
            return GateEvaluation(
                gate_number=6,
                gate_name="Technical Risk",
                result=GateResult.RESTRICTED,
                diagnostic="TECHNICAL_RISK_WIDE_WATCHLIST_ONLY",
                observed_value=round(risk_pct, 4),
                threshold_rule=f"{max_buy:.2f}% < R% <= {max_watch:.2f}% restricted to WATCHLIST_ONLY",
            )

        # risk_pct > max_watch
        return GateEvaluation(
            gate_number=6,
            gate_name="Technical Risk",
            result=GateResult.FAILED,
            diagnostic="TECHNICAL_RISK_EXCEEDS_12PCT",
            observed_value=round(risk_pct, 4),
            threshold_rule=f"R% > {max_watch:.2f}% hard disqualified",
        )

    @classmethod
    def evaluate_gate7_reward_to_risk(
        cls,
        reward_to_risk: Optional[float],
        config: Optional[ScoringConfig] = None,
    ) -> GateEvaluation:
        """Gate 7: Reward-to-Risk Ratio (R:R)."""
        min_buy = config.min_rr_buy if config else 2.00
        min_watch = config.min_rr_watch if config else 1.50

        if reward_to_risk is None or not math.isfinite(reward_to_risk):
            return GateEvaluation(
                gate_number=7,
                gate_name="Reward-to-Risk",
                result=GateResult.FAILED,
                diagnostic="REWARD_TO_RISK_MISSING_FAIL_CLOSED",
                observed_value=None,
                threshold_rule=f"R:R must be finite positive >= {min_buy:.2f} for BUY, >= {min_watch:.2f} for WATCHLIST",
            )

        if reward_to_risk >= min_buy:
            return GateEvaluation(
                gate_number=7,
                gate_name="Reward-to-Risk",
                result=GateResult.PASSED,
                diagnostic="REWARD_TO_RISK_PRIME_PASSED",
                observed_value=round(reward_to_risk, 4),
                threshold_rule=f"R:R >= {min_buy:.2f} qualifies for BUY",
            )

        if reward_to_risk >= min_watch:
            return GateEvaluation(
                gate_number=7,
                gate_name="Reward-to-Risk",
                result=GateResult.RESTRICTED,
                diagnostic="REWARD_TO_RISK_MODERATE_WATCHLIST_ONLY",
                observed_value=round(reward_to_risk, 4),
                threshold_rule=f"{min_watch:.2f} <= R:R < {min_buy:.2f} restricted to WATCHLIST_ONLY",
            )

        # R:R < min_watch
        return GateEvaluation(
            gate_number=7,
            gate_name="Reward-to-Risk",
            result=GateResult.FAILED,
            diagnostic="REWARD_TO_RISK_INSUFFICIENT_REJECTED",
            observed_value=round(reward_to_risk, 4),
            threshold_rule=f"R:R < {min_watch:.2f} disqualified",
        )

    @classmethod
    def evaluate_gate8_close_vs_stop(
        cls,
        close_price: Optional[float],
        stop_price: Optional[float],
        ath_lifetime: Optional[float],
    ) -> GateEvaluation:
        """Gate 8: Close vs Stop Level and Lifetime ATH validity."""
        if (
            ath_lifetime is None
            or not math.isfinite(ath_lifetime)
            or ath_lifetime <= 0.0
        ):
            return GateEvaluation(
                gate_number=8,
                gate_name="Close vs Stop Level",
                result=GateResult.FAILED,
                diagnostic="LIFETIME_ATH_INVALID_FAIL_CLOSED",
                observed_value={"ath": ath_lifetime},
                threshold_rule="Lifetime ATH must be finite positive float > 0.0",
            )

        if (
            close_price is None
            or stop_price is None
            or not math.isfinite(close_price)
            or not math.isfinite(stop_price)
            or close_price <= 0.0
            or stop_price <= 0.0
        ):
            return GateEvaluation(
                gate_number=8,
                gate_name="Close vs Stop Level",
                result=GateResult.FAILED,
                diagnostic="STOP_PRICE_OR_ATH_INVALID_FAIL_CLOSED",
                observed_value={"close": close_price, "stop": stop_price},
                threshold_rule="Close and Stop must be finite positive floats",
            )

        if close_price <= stop_price:
            return GateEvaluation(
                gate_number=8,
                gate_name="Close vs Stop Level",
                result=GateResult.FAILED,
                diagnostic="CLOSE_AT_OR_BELOW_STOP_REJECTED",
                observed_value={"close": close_price, "stop": stop_price},
                threshold_rule="Close must be strictly above structural stop level",
            )

        return GateEvaluation(
            gate_number=8,
            gate_name="Close vs Stop Level",
            result=GateResult.PASSED,
            diagnostic="CLOSE_ABOVE_STRUCTURAL_STOP_PASSED",
            observed_value={"close": close_price, "stop": stop_price},
            threshold_rule="Close > Stop satisfies integrity check",
        )

    @classmethod
    def evaluate_gate9_institutional_liquidity(
        cls,
        adto_cr: Optional[float],
        n_valid_volume_bars: int,
        is_ipo: bool = False,
        config: Optional[ScoringConfig] = None,
    ) -> GateEvaluation:
        """Gate 9: Institutional Liquidity (ADTO20) with strict threshold partitioning."""
        min_bars_mature = config.min_volume_bars_mature if config else 15
        min_bars_ipo = config.min_volume_bars_ipo if config else 10
        min_bars = min_bars_ipo if is_ipo else min_bars_mature

        min_watch = config.min_adto_cr_watch if config else 0.75
        min_buy = config.min_adto_cr_buy if config else 2.00

        if n_valid_volume_bars < min_bars:
            return GateEvaluation(
                gate_number=9,
                gate_name="Institutional Liquidity",
                result=GateResult.FAILED,
                diagnostic="INSUFFICIENT_LIQUIDITY_BARS",
                observed_value={"bars": n_valid_volume_bars, "min_required": min_bars},
                threshold_rule=f"Requires >= {min_bars} valid volume bars",
            )

        if adto_cr is None or not math.isfinite(adto_cr):
            return GateEvaluation(
                gate_number=9,
                gate_name="Institutional Liquidity",
                result=GateResult.FAILED,
                diagnostic="ADTO_MISSING_FAIL_CLOSED",
                observed_value=None,
                threshold_rule="ADTO20 must be finite positive float in ₹ Crore",
            )

        if adto_cr < min_watch:
            return GateEvaluation(
                gate_number=9,
                gate_name="Institutional Liquidity",
                result=GateResult.FAILED,
                diagnostic="LIQUIDITY_BELOW_0_75_CR",
                observed_value=round(adto_cr, 4),
                threshold_rule=f"ADTO20 < ₹{min_watch:.2f} Cr fails closed to REJECTED",
            )

        if adto_cr < min_buy:
            return GateEvaluation(
                gate_number=9,
                gate_name="Institutional Liquidity",
                result=GateResult.RESTRICTED,
                diagnostic="THIN_LIQUIDITY_WATCHLIST_RESTRICTED",
                observed_value=round(adto_cr, 4),
                threshold_rule=f"₹{min_watch:.2f} Cr <= ADTO20 < ₹{min_buy:.2f} Cr restricted to WATCHLIST_ONLY",
            )

        # adto_cr >= min_buy
        return GateEvaluation(
            gate_number=9,
            gate_name="Institutional Liquidity",
            result=GateResult.PASSED,
            diagnostic="INSTITUTIONAL_LIQUIDITY_PASSED",
            observed_value=round(adto_cr, 4),
            threshold_rule=f"ADTO20 >= ₹{min_buy:.2f} Cr qualifies for BUY_ELIGIBLE",
        )

    @classmethod
    def evaluate_gate10_circuit_band(
        cls,
        contract: Optional[CircuitBandContract],
        eval_date: Any,
        is_replay: bool = False,
        enforce_circuit_replay: bool = False,
        config: Optional[ScoringConfig] = None,
    ) -> GateEvaluation:
        """Gate 10: Circuit-Band Gate via CircuitFilter."""
        gate_res, active_band, diag = CircuitFilter.evaluate(
            contract=contract,
            eval_date=eval_date,
            is_replay=is_replay,
            enforce_circuit_replay=enforce_circuit_replay,
            config=config,
        )

        narrow_str = f"{config.circuit_narrow_band_pct:.1f}%" if config else "5.0%"
        wide_str = f"{config.circuit_wide_band_pct:.1f}%" if config else "10.0%"
        return GateEvaluation(
            gate_number=10,
            gate_name="Circuit Band Gate",
            result=gate_res,
            diagnostic=diag,
            observed_value=active_band,
            threshold_rule=f"Circuit band >= {wide_str} for BUY, {narrow_str}-{wide_str} for WATCHLIST, <= {narrow_str} or corrupted REJECTED",
        )

    @classmethod
    def evaluate_gate11_benchmark_sufficiency(
        cls,
        gate11_result: GateResult,
        diagnostic: str,
        observed_value: Any = None,
        config: Optional[ScoringConfig] = None,
    ) -> GateEvaluation:
        """Gate 11: Benchmark & Data Sufficiency."""
        return GateEvaluation(
            gate_number=11,
            gate_name="Benchmark & Data Sufficiency",
            result=gate11_result,
            diagnostic=diagnostic,
            observed_value=observed_value,
            threshold_rule="Nifty 500 benchmark and required stock endpoints intact for BUY",
        )

    @classmethod
    def evaluate_all(
        cls,
        gates: List[GateEvaluation],
    ) -> EligibilityReport:
        """Apply universal precedence across all 11 evaluated gates.

        Precedence:
        1. If ANY gate results in FAILED -> REJECTED
        2. Else if ANY gate results in RESTRICTED -> WATCHLIST_ONLY
        3. If ALL gates result in PASSED -> BUY_ELIGIBLE
        """
        failing_gates: List[int] = []
        restricting_gates: List[int] = []
        primary_diag: Optional[str] = None

        for g in gates:
            if g.result == GateResult.FAILED:
                failing_gates.append(g.gate_number)
                if primary_diag is None:
                    primary_diag = g.diagnostic
            elif g.result == GateResult.RESTRICTED:
                restricting_gates.append(g.gate_number)
                if primary_diag is None and not failing_gates:
                    primary_diag = g.diagnostic

        if failing_gates:
            status = EligibilityStatus.REJECTED
        elif restricting_gates:
            status = EligibilityStatus.WATCHLIST_ONLY
        else:
            status = EligibilityStatus.BUY_ELIGIBLE
            primary_diag = "ALL_GATES_PASSED"

        passed_all = status == EligibilityStatus.BUY_ELIGIBLE

        return EligibilityReport(
            status=status,
            gates=gates,
            failing_gates=failing_gates,
            restricting_gates=restricting_gates,
            passed_all_gates=passed_all,
            primary_diagnostic=primary_diag or "UNKNOWN_STATUS",
        )

