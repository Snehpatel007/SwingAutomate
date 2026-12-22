"""Honest structural pricing, stops, targets, and supply model partitioning.

Implements Sections 3 and 4 of Milestone 5:
- Actionable pivot selection (standard pivot vs early cheat pivot).
- Intended entry reference (+0.10% rounded to ₹0.05 tick).
- Simulated entry price (+0.20% slippage on trigger, Close on confirmed).
- Honest structural stop (never inflated; rounded down to ₹0.05 tick).
- Unit risk (R) and technical risk percentage (R%).
- Supply model partitioning (ATH Discovery, Blue Sky, Clean 52w, Trapped Overhead).
- Target pricing and reward-to-risk ratio (R:R).
- Universal non-negative overhead deduction sign convention.
"""

from __future__ import annotations

import math
from typing import Optional, Tuple

from swing_automate.scoring_engine.config import ScoringConfig
from swing_automate.scoring_engine.models import (
    PricingGeometry,
    SupplyRegime,
    TargetType,
)
from swing_automate.setup_engine.models import (
    BaseGeometry,
    SetupLifecycleState,
    SetupPatternResult,
)


def round_to_tick_up(price: float, tick: float = 0.05) -> float:
    """Round price UP to the nearest NSE tick (e.g. ₹0.05)."""
    return round(math.ceil(round(price / tick, 8)) * tick, 2)


def round_to_tick_down(price: float, tick: float = 0.05) -> float:
    """Round price DOWN to the nearest NSE tick (e.g. ₹0.05)."""
    return round(math.floor(round(price / tick, 8)) * tick, 2)


class PricingEngine:
    """Computes execution entry, honest structural stop, supply regimes, and targets."""

    TICK_SIZE: float = 0.05  # Standard NSE equity tick size in ₹
    TICK_BUFFER: float = 0.0010  # +0.10% breakout trigger buffer
    SLIPPAGE: float = 0.0020  # +0.20% execution friction

    @classmethod
    def resolve_actionable_pivot(
        cls,
        setup: SetupPatternResult,
    ) -> Optional[float]:
        """Resolve actionable pivot price per §3.1."""
        if (
            setup.is_early_cheat
            and setup.cheat_pivot_price is not None
            and math.isfinite(setup.cheat_pivot_price)
            and setup.cheat_pivot_price > 0.0
        ):
            return setup.cheat_pivot_price
        if (
            setup.pivot_price is not None
            and math.isfinite(setup.pivot_price)
            and setup.pivot_price > 0.0
        ):
            return setup.pivot_price
        return None

    @classmethod
    def calculate_entry_prices(
        cls,
        pivot_price: float,
        lifecycle_state: SetupLifecycleState,
        close_price: Optional[float] = None,
        config: Optional[ScoringConfig] = None,
    ) -> Tuple[float, float]:
        """Calculate intended entry ref and simulated entry price per §3.2.

        Returns:
            Tuple[entry_ref, sim_entry]
        """
        tick_buffer = (config.entry_buffer_pct / 100.0) if config else cls.TICK_BUFFER
        slippage = (config.sim_entry_buffer_pct / 100.0) if config else cls.SLIPPAGE

        raw_ref = pivot_price * (1.0 + tick_buffer)
        entry_ref = round_to_tick_up(raw_ref, cls.TICK_SIZE)

        state_val = lifecycle_state.value if hasattr(lifecycle_state, "value") else str(lifecycle_state)
        if state_val in (SetupLifecycleState.CONFIRMED.value, "CONFIRMED_BREAKOUT"):
            if close_price is not None and math.isfinite(close_price) and close_price >= entry_ref:
                sim_entry = close_price
            else:
                sim_entry = entry_ref
        elif state_val in (
            SetupLifecycleState.NEAR_TRIGGER.value,
            SetupLifecycleState.TRIGGERED.value,
        ):
            raw_sim = entry_ref * (1.0 + slippage)
            sim_entry = round_to_tick_up(raw_sim, cls.TICK_SIZE)
        else:
            sim_entry = entry_ref

        return entry_ref, sim_entry

    @classmethod
    def calculate_structural_stop(
        cls,
        setup: SetupPatternResult,
        base_geometry: Optional[BaseGeometry],
        sim_entry: float,
    ) -> Optional[float]:
        """Calculate honest structural technical stop per §3.3.

        Never inflated or clamped upward. Must be strictly below sim_entry.
        """
        stop_raw: Optional[float] = None

        # Primary: setup stop reference (trade_stop_reference or structural_invalidation_price)
        if (
            setup.trade_stop_reference > 0.0
            and math.isfinite(setup.trade_stop_reference)
            and setup.trade_stop_reference < sim_entry
        ):
            stop_raw = setup.trade_stop_reference
        elif (
            setup.structural_invalidation_price > 0.0
            and math.isfinite(setup.structural_invalidation_price)
            and setup.structural_invalidation_price < sim_entry
        ):
            stop_raw = setup.structural_invalidation_price
        elif (
            base_geometry is not None
            and base_geometry.base_low > 0.0
            and math.isfinite(base_geometry.base_low)
            and base_geometry.base_low < sim_entry
        ):
            stop_raw = base_geometry.base_low

        if stop_raw is None or stop_raw >= sim_entry or stop_raw <= 0.0:
            return None

        return round_to_tick_down(stop_raw, cls.TICK_SIZE)

    @classmethod
    def calculate_pricing_geometry(
        cls,
        setup: SetupPatternResult,
        base_geometry: BaseGeometry,
        ath_lifetime: float,
        high_52w: Optional[float] = None,
        high_overhead: Optional[float] = None,
        close_price: Optional[float] = None,
        config: Optional[ScoringConfig] = None,
    ) -> Tuple[Optional[PricingGeometry], Optional[str]]:
        """Calculate complete pricing geometry, supply regime, and target.

        Returns:
            Tuple[Optional[PricingGeometry], Optional[diagnostic_code]]
        """
        # Validate BaseGeometry structural invariant: BaseHigh > BaseLow > 0
        if (
            base_geometry.base_high <= 0.0
            or base_geometry.base_low <= 0.0
            or base_geometry.base_high <= base_geometry.base_low
            or not math.isfinite(base_geometry.base_high)
            or not math.isfinite(base_geometry.base_low)
        ):
            return None, "INVALID_BASE_GEOMETRY_FAIL_CLOSED"

        # Validate ATH Lifetime
        if ath_lifetime <= 0.0 or not math.isfinite(ath_lifetime):
            return None, "INVALID_ATH_LIFETIME"

        # 1. Resolve Actionable Pivot
        pivot = cls.resolve_actionable_pivot(setup)
        if pivot is None or pivot <= 0.0 or not math.isfinite(pivot):
            return None, "INVALID_OR_MISSING_PIVOT"

        # 2. Entry References
        entry_ref, sim_entry = cls.calculate_entry_prices(
            pivot_price=pivot,
            lifecycle_state=setup.lifecycle_state,
            close_price=close_price,
            config=config,
        )

        # 3. Structural Stop
        stop_price = cls.calculate_structural_stop(
            setup=setup,
            base_geometry=base_geometry,
            sim_entry=sim_entry,
        )
        if stop_price is None or stop_price <= 0.0 or stop_price >= sim_entry:
            return None, "INVALID_STOP_GEOMETRY"

        # 4. Risk calculations
        risk_unit = sim_entry - stop_price
        risk_pct = (risk_unit / sim_entry) * 100.0

        # 5. Supply Model & Target Determination (§4.2)
        base_high = base_geometry.base_high
        base_low = base_geometry.base_low
        p_mm = sim_entry + (base_high - base_low)
        p_expansion = sim_entry + max(2.5 * risk_unit, p_mm - sim_entry)

        supply_regime: SupplyRegime
        target_price: float
        target_type: TargetType
        overhead_deduction: float

        # Case 1: Blue Sky Expansion (BaseHigh or Pivot clears Lifetime ATH)
        if pivot >= ath_lifetime or base_high >= ath_lifetime:
            supply_regime = SupplyRegime.BLUE_SKY_EXPANSION
            target_price = p_expansion
            target_type = TargetType.BLUE_SKY_EXPANSION_TARGET
            overhead_deduction = 0.0

        # Case 2: ATH Discovery (BaseHigh or Pivot within 2.0% below Lifetime ATH)
        elif pivot >= 0.98 * ath_lifetime or base_high >= 0.98 * ath_lifetime:
            supply_regime = SupplyRegime.ALL_TIME_HIGH_DISCOVERY
            target_price = p_expansion
            target_type = TargetType.BLUE_SKY_EXPANSION_TARGET
            overhead_deduction = 0.0

        # Case 3: Clean 52w High (Pivot clears 52w high, below Lifetime ATH, no overhead peak)
        elif (
            high_52w is not None
            and pivot >= high_52w
            and (high_overhead is None or high_overhead <= pivot)
        ):
            supply_regime = SupplyRegime.CLEAN_52W_HIGH_STRUCTURAL
            target_price = ath_lifetime
            target_type = TargetType.ATH_RETEST_TARGET
            overhead_deduction = 0.0

        # Case 4: Trapped Overhead Supply
        elif high_overhead is not None and high_overhead > pivot:
            supply_regime = SupplyRegime.TRAPPED_OVERHEAD_SUPPLY
            target_price = high_overhead
            target_type = TargetType.OVERHEAD_SUPPLY_TARGET
            depth_overhead = ((high_overhead - pivot) / high_overhead) * 100.0
            overhead_deduction = 5.0 if depth_overhead > 25.0 else 0.0

        else:
            # Fallback to Lifetime ATH retest if no specific fractal overhead identified
            supply_regime = SupplyRegime.CLEAN_52W_HIGH_STRUCTURAL
            target_price = ath_lifetime
            target_type = TargetType.ATH_RETEST_TARGET
            overhead_deduction = 0.0

        # 6. Reward-to-Risk Calculation
        reward_to_risk: Optional[float] = None
        if target_price > sim_entry and risk_unit > 0.0:
            reward_to_risk = round((target_price - sim_entry) / risk_unit, 2)

        pricing = PricingGeometry(
            pivot_price=round(pivot, 2),
            entry_ref=round(entry_ref, 2),
            sim_entry=round(sim_entry, 2),
            stop_loss=round(stop_price, 2),
            risk_unit=round(risk_unit, 2),
            risk_pct=round(risk_pct, 2),
            target_price=round(target_price, 2),
            target_type=target_type,
            supply_regime=supply_regime,
            reward_to_risk=reward_to_risk,
            overhead_deduction=overhead_deduction,
            base_high=round(base_high, 2),
            base_low=round(base_low, 2),
            ath_lifetime=round(ath_lifetime, 2),
            high_overhead=round(high_overhead, 2) if high_overhead else None,
            high_52w=round(high_52w, 2) if high_52w else None,
        )

        return pricing, None
