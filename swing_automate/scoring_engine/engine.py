"""Institutional Scoring & Eligibility Engine (Milestone 5).

Master orchestrator coordinating:
1. Honest structural pricing, stop calculation, and supply model partitioning (PricingEngine).
2. Multi-factor scoring model across 6 dimensions / 100.0 points total (MultiFactorScorer).
3. Universal 11-gate fail-closed eligibility decision framework (EligibilityGateEvaluator).
4. Canonical SHA-256 data hash and deterministic 9-tuple shortlist deduplication (DeduplicationEngine).
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from swing_automate.scoring_engine.circuit_filter import CircuitFilter
from swing_automate.scoring_engine.config import (
    DEFAULT_CONFIG_CONTENT_HASH,
    DEFAULT_SCORING_CONFIG,
    ScoringConfig,
)
from swing_automate.scoring_engine.deduplication import DeduplicationEngine
from swing_automate.scoring_engine.eligibility import EligibilityGateEvaluator
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    EligibilityReport,
    EligibilityStatus,
    GateEvaluation,
    GateResult,
    PricingGeometry,
    ScoreBreakdown,
    ScoredCandidate,
    SupplyRegime,
    TargetType,
)
from swing_automate.scoring_engine.multi_factor import MultiFactorScorer
from swing_automate.scoring_engine.pricing import PricingEngine
from swing_automate.setup_engine.models import (
    BaseGeometry,
    BaseLifecycleState,
    SetupLifecycleState,
    SetupPatternResult,
    SetupQualityTier,
)


_CONFIG_HASH_UNSET = object()


class ScoringEngine:
    """Master evaluator and ranker for Milestone 5 candidates."""

    @classmethod
    def evaluate_candidate(
        cls,
        symbol: str,
        eval_date: date,
        setup: SetupPatternResult,
        base_geometry: Optional[BaseGeometry] = None,
        ath_lifetime: float = 100.0,
        high_52w: Optional[float] = None,
        high_overhead: Optional[float] = None,
        close_price: Optional[float] = None,
        base_lifecycle_state: Optional[BaseLifecycleState] = None,
        base_stage: Any = 1,
        is_base_on_base: bool = False,
        near_escalation: bool = False,
        cycle_phase: Optional[CyclePhase] = None,
        cycle_reset_status: Optional[CycleResetStatus] = None,
        cycle_confidence: Optional[float] = None,
        stock_closes: Optional[Dict[int, float]] = None,
        benchmark_closes: Optional[Dict[int, float]] = None,
        calendar_listing_age: Optional[int] = 300,
        n_observations: Optional[int] = 252,
        up_down_ratio: Optional[float] = None,
        dry_up_ratio: Optional[float] = None,
        n_up_down_bars: int = 50,
        n_dry_up_bars: int = 20,
        prior_trend_gain_pct: Optional[float] = None,
        n_prior_trend_bars: int = 150,
        ema20: Optional[float] = None,
        sma50: Optional[float] = None,
        sma200: Optional[float] = None,
        slope50: Optional[str] = None,
        slope200: Optional[str] = None,
        n_obs_ma: Optional[int] = None,
        adto_cr: Optional[float] = None,
        n_volume_bars: int = 20,
        circuit_contract: Optional[CircuitBandContract] = None,
        is_replay: bool = False,
        enforce_circuit_replay: bool = False,
        config_content_hash: Any = _CONFIG_HASH_UNSET,
        scoring_config: Optional[ScoringConfig] = None,
        universe_id: str = "NIFTY_TOTAL_MARKET",
        corporate_actions: Optional[Any] = None,
        provider_metadata: Optional[Any] = None,
        benchmark_summary: Optional[Any] = None,
        stock_series_summary: Optional[Any] = None,
        historical_overhead_supply: Optional[Any] = None,
    ) -> ScoredCandidate:
        """Evaluate a single swing candidate across all pricing, scoring, and eligibility rules.

        Returns an authoritative ScoredCandidate with attached ScoreBreakdown, EligibilityReport,
        PricingGeometry, canonical data hash, and 9-tuple SortKey.
        """
        # Resolve reference close price
        eval_close = close_price if (close_price is not None and close_price > 0.0) else setup.pivot_price

        # Resolve scoring configuration and its content hash upfront for complete runtime consistency:
        # Case 1 (Both supplied): require exact match with scoring_config.compute_content_hash()
        # Case 2 (Only scoring_config): compute and use its content hash
        # Case 3 (Neither supplied): use DEFAULT_SCORING_CONFIG and DEFAULT_CONFIG_CONTENT_HASH
        # Case 4 (Only config_content_hash): reject evaluation with ValueError (hash alone cannot establish config)
        if config_content_hash is not _CONFIG_HASH_UNSET:
            if (
                config_content_hash is None
                or not isinstance(config_content_hash, str)
                or not config_content_hash.strip()
                or config_content_hash.strip().upper() == "DEFAULT_CONFIG"
            ):
                raise ValueError(
                    "CONFIG_CONTENT_HASH_UNAVAILABLE: Actual configuration content hash is required "
                    "and cannot be empty, None, or 'DEFAULT_CONFIG'."
                )
            if scoring_config is None:
                raise ValueError(
                    "CONFIG_CONTENT_HASH_WITHOUT_CONFIG: config_content_hash cannot be supplied without scoring_config. "
                    "A configuration hash alone cannot establish which configuration was used for runtime calculations."
                )
            expected_hash = scoring_config.compute_content_hash()
            if config_content_hash.strip() != expected_hash:
                raise ValueError(
                    f"CONFIG_HASH_MISMATCH: Provided config_content_hash '{config_content_hash.strip()}' "
                    f"does not match scoring_config content hash '{expected_hash}'."
                )
            active_config = scoring_config
            resolved_config_hash = expected_hash
        elif scoring_config is not None:
            active_config = scoring_config
            resolved_config_hash = scoring_config.compute_content_hash()
        else:
            active_config = DEFAULT_SCORING_CONFIG
            resolved_config_hash = DEFAULT_CONFIG_CONTENT_HASH

        # Construct fallback base geometry if not supplied
        if base_geometry is None:
            pivot_val = setup.pivot_price if setup.pivot_price > 0 else 100.0
            base_geometry = BaseGeometry(
                base_high=round(pivot_val, 2),
                base_low=round(pivot_val * 0.85, 2),
                depth_pct=15.0,
                length_days=30,
            )

        is_ipo = calendar_listing_age is not None and calendar_listing_age < 150

        # -------------------------------------------------------------
        # 1. Pricing Geometry, Stops, Targets, and Supply Regimes
        # -------------------------------------------------------------
        pricing, pricing_diag = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base_geometry,
            ath_lifetime=ath_lifetime,
            high_52w=high_52w,
            high_overhead=high_overhead,
            close_price=eval_close,
            config=active_config,
        )

        if pricing is None:
            # Construct fallback pricing geometry for fail-closed tracking
            pivot_p = setup.pivot_price if (setup.pivot_price and setup.pivot_price > 0) else 100.0
            pricing = PricingGeometry(
                pivot_price=round(pivot_p, 2),
                entry_ref=round(pivot_p * 1.001, 2),
                sim_entry=round(pivot_p * 1.003, 2),
                stop_loss=0.0,
                risk_unit=0.0,
                risk_pct=999.0,
                target_price=0.0,
                target_type=TargetType.OVERHEAD_SUPPLY_TARGET,
                supply_regime=SupplyRegime.TRAPPED_OVERHEAD_SUPPLY,
                reward_to_risk=None,
                overhead_deduction=0.0,
                base_high=round(base_geometry.base_high, 2),
                base_low=round(base_geometry.base_low, 2),
                ath_lifetime=round(ath_lifetime, 2) if ath_lifetime > 0 else 0.0,
                high_overhead=high_overhead,
                high_52w=high_52w,
            )

        # -------------------------------------------------------------
        # 2. Multi-Factor Scoring (100.0 Points Total)
        # -------------------------------------------------------------
        # C1: Setup Structure & Base Quality (25.0 pts)
        c1 = MultiFactorScorer.score_c1(
            setup=setup,
            base_geometry=base_geometry,
            close_price=eval_close,
        )

        # C2: Volume & Institutional Accumulation (20.0 pts)
        c2 = MultiFactorScorer.score_c2(
            up_down_ratio=up_down_ratio,
            dry_up_ratio=dry_up_ratio,
            n_up_down_bars=n_up_down_bars,
            n_dry_up_bars=n_dry_up_bars,
            is_ipo=is_ipo,
        )

        # C3: Relative Strength & Momentum (20.0 pts)
        s_closes = stock_closes or ({0: eval_close} if eval_close else {})
        b_closes = benchmark_closes or {}
        c3 = MultiFactorScorer.score_c3(
            stock_closes=s_closes,
            benchmark_closes=b_closes,
            listing_age=calendar_listing_age,
            obs_count=n_observations if n_observations is not None else 0,
            rs_slope_norm=setup.rs_slope_norm,
            config=active_config,
        )

        # C4: Base Stage & Continuation (15.0 pts)
        c4 = MultiFactorScorer.score_c4(
            prior_trend_gain_pct=prior_trend_gain_pct,
            base_stage=base_stage,
            is_base_on_base=is_base_on_base,
            near_escalation=near_escalation,
            listing_age=calendar_listing_age,
            n_obs=n_prior_trend_bars,
        )

        # C5: Trend & Regime Alignment (10.0 pts)
        c5 = MultiFactorScorer.score_c5(
            cycle_phase=cycle_phase,
            reset_status=cycle_reset_status,
            cycle_confidence=cycle_confidence,
            close_price=eval_close,
            ema20=ema20,
            sma50=sma50,
            sma200=sma200,
            slope50=slope50,
            slope200=slope200,
            listing_age=calendar_listing_age,
            n_obs=n_obs_ma,
        )

        # C6: Execution Feasibility & Liquidity (10.0 pts)
        c6 = MultiFactorScorer.score_c6(
            pricing=pricing,
            adto_cr=adto_cr,
            n_volume_bars=n_volume_bars,
            is_ipo=is_ipo,
            config=active_config,
        )

        score_breakdown = MultiFactorScorer.calculate_score_breakdown(
            c1=c1,
            c2=c2,
            c3=c3,
            c4=c4,
            c5=c5,
            c6=c6,
            overhead_deduction=pricing.overhead_deduction,
            config=active_config,
        )

        # -------------------------------------------------------------
        # 3. Universal 11-Gate Fail-Closed Eligibility Framework
        # -------------------------------------------------------------
        # Gate 1: Cycle Phase & Reset Status
        g1 = EligibilityGateEvaluator.evaluate_gate1_cycle_phase(
            phase=cycle_phase,
            reset_status=cycle_reset_status,
        )

        # Gate 2: Base Lifecycle State
        resolved_base_state = base_lifecycle_state
        if resolved_base_state is None:
            if setup.lifecycle_state in (
                SetupLifecycleState.CONFIRMED,
                "CONFIRMED_BREAKOUT",
            ):
                resolved_base_state = BaseLifecycleState.CONFIRMED_BREAKOUT
            elif setup.lifecycle_state in (
                SetupLifecycleState.NEAR_TRIGGER,
                SetupLifecycleState.TRIGGERED,
            ):
                resolved_base_state = BaseLifecycleState.BREAKOUT_PENDING
            elif setup.lifecycle_state == SetupLifecycleState.FORMING:
                resolved_base_state = BaseLifecycleState.FORMING
            else:
                resolved_base_state = BaseLifecycleState.FAILED
        g2 = EligibilityGateEvaluator.evaluate_gate2_base_lifecycle(resolved_base_state)

        # Gate 3: Base Stage Counter
        g3 = EligibilityGateEvaluator.evaluate_gate3_base_stage(base_stage)

        # Gate 4: Setup Lifecycle State
        g4 = EligibilityGateEvaluator.evaluate_gate4_setup_lifecycle(setup.lifecycle_state)

        # Gate 5: Setup Quality Tier
        g5 = EligibilityGateEvaluator.evaluate_gate5_quality_tier(setup.quality_tier)

        # Gate 6: Technical Risk (R%)
        g6 = EligibilityGateEvaluator.evaluate_gate6_technical_risk(
            risk_pct=pricing.risk_pct if pricing else None,
            stop_price=pricing.stop_loss if pricing else None,
            sim_entry=pricing.sim_entry if pricing else None,
            config=active_config,
        )

        # Gate 7: Reward-to-Risk (R:R)
        g7 = EligibilityGateEvaluator.evaluate_gate7_reward_to_risk(
            reward_to_risk=pricing.reward_to_risk if pricing else None,
            config=active_config,
        )

        # Gate 8: Close vs Stop Level
        g8 = EligibilityGateEvaluator.evaluate_gate8_close_vs_stop(
            close_price=eval_close,
            stop_price=pricing.stop_loss if pricing else None,
            ath_lifetime=ath_lifetime,
        )

        # Gate 9: Institutional Liquidity (ADTO20)
        g9 = EligibilityGateEvaluator.evaluate_gate9_institutional_liquidity(
            adto_cr=adto_cr,
            n_valid_volume_bars=n_volume_bars,
            is_ipo=is_ipo,
            config=active_config,
        )

        # Gate 10: Circuit-Band Gate
        g10 = EligibilityGateEvaluator.evaluate_gate10_circuit_band(
            contract=circuit_contract,
            eval_date=eval_date,
            is_replay=is_replay,
            enforce_circuit_replay=enforce_circuit_replay,
            config=active_config,
        )

        # Gate 11: Benchmark & Data Sufficiency
        gate11_result_str = c3[3]
        gate11_res = GateResult.FAILED
        if gate11_result_str == "PASSED":
            gate11_res = GateResult.PASSED
        elif gate11_result_str == "RESTRICTED":
            gate11_res = GateResult.RESTRICTED
        g11 = EligibilityGateEvaluator.evaluate_gate11_benchmark_sufficiency(
            gate11_result=gate11_res,
            diagnostic=c3[0].diagnostic or "BENCHMARK_EVALUATED",
            observed_value={"listing_age": calendar_listing_age, "observations": n_observations},
            config=active_config,
        )

        # Evaluate Universal Precedence
        all_gates = [g1, g2, g3, g4, g5, g6, g7, g8, g9, g10, g11]
        eligibility_report = EligibilityGateEvaluator.evaluate_all(all_gates)

        # -------------------------------------------------------------
        # 4. Canonical Data Hash and Deterministic SortKey
        # -------------------------------------------------------------
        # Resolve provenance dependencies for canonical data hash
        resolved_overhead_supply = historical_overhead_supply
        if resolved_overhead_supply is None:
            resolved_overhead_supply = {
                "high_overhead": high_overhead,
                "supply_regime": pricing.supply_regime.value if (pricing and pricing.supply_regime) else None,
                "overhead_deduction": pricing.overhead_deduction if pricing else 0.0,
            }

        resolved_stock_series = stock_series_summary
        if resolved_stock_series is None and stock_closes:
            resolved_stock_series = {
                "closes": stock_closes,
                "n_observations": n_observations,
            }

        resolved_benchmark = benchmark_summary
        if resolved_benchmark is None and benchmark_closes:
            resolved_benchmark = {
                "closes": benchmark_closes,
            }

        data_hash = DeduplicationEngine.compute_data_hash(
            symbol=symbol,
            eval_date=eval_date,
            setup=setup,
            pricing=pricing,
            score=score_breakdown,
            eligibility=eligibility_report,
            circuit_contract=circuit_contract,
            config_content_hash=resolved_config_hash,
            universe_id=universe_id,
            corporate_actions=corporate_actions,
            provider_metadata=provider_metadata,
            benchmark_summary=resolved_benchmark,
            stock_series_summary=resolved_stock_series,
            historical_overhead_supply=resolved_overhead_supply,
        )

        candidate = ScoredCandidate(
            symbol=symbol.strip().upper(),
            eval_date=eval_date,
            setup=setup,
            pricing=pricing,
            score=score_breakdown,
            eligibility=eligibility_report,
            data_hash=data_hash,
            sort_key=(),  # Will be populated immediately below
        )

        candidate.sort_key = DeduplicationEngine.build_sort_key(candidate)
        return candidate

    @classmethod
    def evaluate_shortlist(
        cls,
        candidates: List[ScoredCandidate],
    ) -> List[ScoredCandidate]:
        """Rank and deduplicate candidate setups into an institutional shortlist."""
        return DeduplicationEngine.rank_and_deduplicate(candidates)

