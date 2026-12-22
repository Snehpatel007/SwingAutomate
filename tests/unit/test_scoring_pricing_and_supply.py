r"""Unit tests for PricingEngine and structural supply model partitioning.

Tests Sections 3 and 4 of Milestone 5:
- ₹0.05 tick rounding invariants (ceil for entry, floor for structural stop).
- Pivot resolution (cheat pivot vs standard pivot).
- Intended entry and execution slippage simulation.
- Honest structural stop (no upward inflation; inverted stop rejection).
- 4-tier supply regime partitioning (ATH Discovery, Blue Sky, Clean 52w, Trapped Overhead).
- Asymmetric R:R calculation and universal non-negative overhead deduction ($D_{overhead} \in \{0.0, 5.0\}$).
"""

from datetime import date
import pytest

from swing_automate.scoring_engine.models import SupplyRegime, TargetType
from swing_automate.scoring_engine.pricing import (
    PricingEngine,
    round_to_tick_down,
    round_to_tick_up,
)
from swing_automate.setup_engine.models import (
    BaseGeometry,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)


def make_dummy_setup(
    pivot_price: float = 100.0,
    cheat_pivot: float = 0.0,
    is_early_cheat: bool = False,
    lifecycle: SetupLifecycleState = SetupLifecycleState.NEAR_TRIGGER,
    stop_ref: float = 95.0,
    inv_price: float = 93.0,
) -> SetupPatternResult:
    return SetupPatternResult(
        setup_id="SETUP_TEST_001",
        symbol="TEST",
        archetype=SetupPatternType.VCP,
        lifecycle_state=lifecycle,
        quality_tier=SetupQualityTier.EXEMPLARY,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_001",
        as_of_date=date(2025, 1, 15),
        pivot_price=pivot_price,
        cheat_pivot_price=cheat_pivot if cheat_pivot > 0 else None,
        is_early_cheat=is_early_cheat,
        trade_stop_reference=stop_ref,
        structural_invalidation_price=inv_price,
    )


def make_dummy_base(
    base_high: float = 100.0,
    base_low: float = 85.0,
    depth_pct: float = 15.0,
    length_days: int = 30,
) -> BaseGeometry:
    return BaseGeometry(
        base_id="BASE_001",
        symbol="TEST",
        start_date=date(2025, 1, 1),
        original_anchor_high=base_high,
        base_high=base_high,
        base_low=base_low,
        depth_pct=depth_pct,
        length_days=length_days,
        pivot_price=base_high,
    )


class TestTickRounding:
    """Tests for NSE ₹0.05 tick rounding invariants."""

    def test_round_to_tick_up(self):
        assert round_to_tick_up(100.01) == 100.05
        assert round_to_tick_up(100.05) == 100.05
        assert round_to_tick_up(100.051) == 100.10
        assert round_to_tick_up(100.00) == 100.00

    def test_round_to_tick_down(self):
        assert round_to_tick_down(100.04) == 100.00
        assert round_to_tick_down(100.05) == 100.05
        assert round_to_tick_down(100.09) == 100.05
        assert round_to_tick_down(100.00) == 100.00


class TestPricingAndStopGeometry:
    """Tests for Section 3: Pivot, entry, and honest structural stop."""

    def test_actionable_pivot_resolution(self):
        setup_std = make_dummy_setup(pivot_price=105.0, is_early_cheat=False)
        assert PricingEngine.resolve_actionable_pivot(setup_std) == 105.0

        setup_cheat = make_dummy_setup(pivot_price=105.0, cheat_pivot=102.5, is_early_cheat=True)
        assert PricingEngine.resolve_actionable_pivot(setup_cheat) == 102.5

    def test_entry_prices_near_trigger(self):
        """NEAR_TRIGGER adds +0.10% buffer for ref, and +0.20% slippage for simulated."""
        entry_ref, sim_entry = PricingEngine.calculate_entry_prices(
            pivot_price=100.0,
            lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        )
        # 100.0 * 1.001 = 100.10
        assert entry_ref == 100.10
        # 100.10 * 1.002 = 100.3002 -> rounded up to tick 100.35
        assert sim_entry == 100.35

    def test_entry_prices_confirmed_breakout_with_close(self):
        """CONFIRMED with close above ref executes at close."""
        entry_ref, sim_entry = PricingEngine.calculate_entry_prices(
            pivot_price=100.0,
            lifecycle_state=SetupLifecycleState.CONFIRMED,
            close_price=101.50,
        )
        assert entry_ref == 100.10
        assert sim_entry == 101.50

    def test_structural_stop_never_inflated(self):
        """Stop uses structural stop reference without inflation, rounded down."""
        setup = make_dummy_setup(stop_ref=94.73)
        base = make_dummy_base(base_high=100.0, base_low=92.0, depth_pct=8.0, length_days=25)
        stop = PricingEngine.calculate_structural_stop(setup, base, sim_entry=100.35)
        # 94.73 rounded down to 0.05 tick is 94.70
        assert stop == 94.70

    def test_inverted_stop_returns_none(self):
        """Stop at or above sim_entry is rejected as inverted geometry."""
        setup = make_dummy_setup(stop_ref=102.0, inv_price=101.0)
        base = make_dummy_base(base_high=100.0, base_low=102.0, depth_pct=8.0, length_days=25)
        stop = PricingEngine.calculate_structural_stop(setup, base, sim_entry=100.0)
        assert stop is None


class TestSupplyRegimesAndDeductions:
    """Tests for Section 4: 4-tier supply regimes and non-negative overhead deduction."""

    def test_ath_discovery_regime(self):
        """When pivot is within 2.0% of Lifetime ATH, regime is ATH Discovery."""
        setup = make_dummy_setup(pivot_price=99.0, stop_ref=95.0)
        base = make_dummy_base(base_high=99.0, base_low=90.0, depth_pct=9.1, length_days=30)
        pricing, diag = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=100.0,  # 99.0 >= 0.98 * 100.0
        )
        assert pricing is not None
        assert pricing.supply_regime == SupplyRegime.ALL_TIME_HIGH_DISCOVERY
        assert pricing.target_type == TargetType.BLUE_SKY_EXPANSION_TARGET
        assert pricing.overhead_deduction == 0.0
        assert pricing.reward_to_risk is not None and pricing.reward_to_risk >= 2.0

    def test_blue_sky_expansion_regime(self):
        """When pivot clears Lifetime ATH, regime is Blue Sky Expansion."""
        setup = make_dummy_setup(pivot_price=105.0, stop_ref=100.0)
        base = make_dummy_base(base_high=105.0, base_low=95.0, depth_pct=9.5, length_days=30)
        pricing, diag = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=100.0,  # 105.0 > 100.0
        )
        assert pricing is not None
        assert pricing.supply_regime == SupplyRegime.BLUE_SKY_EXPANSION
        assert pricing.target_type == TargetType.BLUE_SKY_EXPANSION_TARGET
        assert pricing.overhead_deduction == 0.0

    def test_clean_52w_high_structural(self):
        """When pivot clears 52w high but below ATH, targets ATH retest."""
        setup = make_dummy_setup(pivot_price=80.0, stop_ref=75.0)
        base = make_dummy_base(base_high=80.0, base_low=72.0, depth_pct=10.0, length_days=30)
        pricing, diag = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=100.0,
            high_52w=79.0,  # Clears 52w high
            high_overhead=None,
        )
        assert pricing is not None
        assert pricing.supply_regime == SupplyRegime.CLEAN_52W_HIGH_STRUCTURAL
        assert pricing.target_price == 100.0  # ATH retest
        assert pricing.overhead_deduction == 0.0

    def test_trapped_overhead_supply_with_large_depth(self):
        """When overhead peak exists with depth > 25%, deduction is 5.0 points."""
        setup = make_dummy_setup(pivot_price=70.0, stop_ref=66.0)
        base = make_dummy_base(base_high=70.0, base_low=63.0, depth_pct=10.0, length_days=30)
        # Overhead peak at 100.0: depth = (100 - 70) / 100 = 30.0% > 25.0%
        pricing, diag = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=120.0,
            high_52w=75.0,
            high_overhead=100.0,
        )
        assert pricing is not None
        assert pricing.supply_regime == SupplyRegime.TRAPPED_OVERHEAD_SUPPLY
        assert pricing.target_price == 100.0
        assert pricing.overhead_deduction == 5.0

    def test_trapped_overhead_supply_with_shallow_depth(self):
        """When overhead peak exists with depth <= 25%, deduction is 0.0 points."""
        setup = make_dummy_setup(pivot_price=85.0, stop_ref=80.0)
        base = make_dummy_base(base_high=85.0, base_low=78.0, depth_pct=8.2, length_days=30)
        # Overhead peak at 100.0: depth = (100 - 85) / 100 = 15.0% <= 25.0%
        pricing, diag = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=120.0,
            high_52w=90.0,
            high_overhead=100.0,
        )
        assert pricing is not None
        assert pricing.supply_regime == SupplyRegime.TRAPPED_OVERHEAD_SUPPLY
        assert pricing.target_price == 100.0
        assert pricing.overhead_deduction == 0.0


class TestPricingEngineConfiguration:
    """Tests wiring of ScoringConfig into entry buffer and slippage calculations."""

    def test_default_config_matches_hardcoded_buffers(self):
        setup = make_dummy_setup(pivot_price=100.0, stop_ref=95.0)
        base = make_dummy_base(base_high=100.0, base_low=90.0)

        p_none, _ = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=110.0,
            config=None,
        )
        from swing_automate.scoring_engine.config import DEFAULT_SCORING_CONFIG, ScoringConfig
        p_def, _ = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=110.0,
            config=DEFAULT_SCORING_CONFIG,
        )

        assert p_none.entry_ref == p_def.entry_ref == 100.10
        assert p_none.sim_entry == p_def.sim_entry == 100.35
        assert p_none.risk_pct == p_def.risk_pct

    def test_custom_config_buffers_alter_pricing(self):
        from swing_automate.scoring_engine.config import ScoringConfig
        setup = make_dummy_setup(pivot_price=100.0, stop_ref=95.0)
        base = make_dummy_base(base_high=100.0, base_low=90.0)

        custom_cfg = ScoringConfig(entry_buffer_pct=0.50, sim_entry_buffer_pct=1.00)
        p_custom, _ = PricingEngine.calculate_pricing_geometry(
            setup=setup,
            base_geometry=base,
            ath_lifetime=110.0,
            config=custom_cfg,
        )

        # raw_ref = 100.0 * 1.0050 = 100.50 -> entry_ref = 100.50
        # raw_sim = 100.50 * 1.0100 = 101.505 -> sim_entry = 101.55 (tick rounded up)
        assert p_custom.entry_ref == 100.50
        assert p_custom.sim_entry == 101.55
        assert p_custom.risk_pct > 5.33

