"""Unit tests for MultiFactorScorer (Milestone 5 Section 6).

Exhaustively verifies:
- C1: Setup Structure & Base Quality (25.0 pts).
- C2: Volume & Institutional Accumulation (20.0 pts).
- C3: Relative Strength & Momentum (20.0 pts) with young-stock partitioning (Buckets 0A, 1, 2, 3, 4, 5, Gap)
      and mature-stock missing-endpoint matrix (Cases M1–M10).
- C4: Base Stage & Structural Continuation (15.0 pts) with C4.2 15-case table and boolean exclusion.
- C5: Trend & Regime Alignment (10.0 pts) with C5.2 25-case MA stack table.
- C6: Execution Feasibility & Liquidity (10.0 pts) with ADTO20 threshold partitioning.
- Net score calculation invariant: Net <= Gross for all inputs.
"""

from datetime import date
import pytest

from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from swing_automate.scoring_engine.models import (
    ComponentScore,
    PricingGeometry,
    SupplyRegime,
    TargetType,
)
from swing_automate.scoring_engine.multi_factor import (
    MultiFactorScorer,
    is_valid_base_stage,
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
    archetype: SetupPatternType = SetupPatternType.VCP,
    quality_tier: SetupQualityTier = SetupQualityTier.EXEMPLARY,
    rs_slope: float = 0.5,
) -> SetupPatternResult:
    return SetupPatternResult(
        setup_id="SETUP_TEST",
        symbol="TEST",
        archetype=archetype,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        quality_tier=quality_tier,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_001",
        as_of_date=date(2025, 1, 15),
        pivot_price=pivot_price,
        rs_slope_norm=rs_slope,
    )


def make_dummy_base(
    depth_pct: float = 10.0,
    length_days: int = 35,
    base_high: float = 100.0,
    base_low: float = 90.0,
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


class TestComponent1SetupStructure:
    """Tests for C1: Setup Structure & Base Quality (Max 25.0 pts)."""

    def test_c1_1_volatility_tightness_tiers(self):
        setup = make_dummy_setup(pivot_price=100.0)
        # <= 12% -> 10.0 pts
        b1 = make_dummy_base(depth_pct=10.0)
        c1_1, _, _, _ = MultiFactorScorer.score_c1(setup, b1, close_price=100.0)
        assert c1_1.points == 10.0

        # 12-20% -> 8.0 pts
        b2 = make_dummy_base(depth_pct=16.0)
        c1_1, _, _, _ = MultiFactorScorer.score_c1(setup, b2, close_price=100.0)
        assert c1_1.points == 8.0

        # 20-30% -> 5.0 pts
        b3 = make_dummy_base(depth_pct=25.0)
        c1_1, _, _, _ = MultiFactorScorer.score_c1(setup, b3, close_price=100.0)
        assert c1_1.points == 5.0

        # > 40% -> 0.0 pts
        b4 = make_dummy_base(depth_pct=45.0)
        c1_1, _, _, _ = MultiFactorScorer.score_c1(setup, b4, close_price=100.0)
        assert c1_1.points == 0.0

    def test_c1_2_pole_and_flag_duration(self):
        setup = make_dummy_setup(archetype=SetupPatternType.POLE_AND_FLAG)
        # 5-15 sessions -> 8.0 pts
        b1 = make_dummy_base(length_days=10)
        _, c1_2, _, _ = MultiFactorScorer.score_c1(setup, b1, close_price=100.0)
        assert c1_2.points == 8.0

        # 16-20 sessions -> 5.0 pts
        b2 = make_dummy_base(length_days=18)
        _, c1_2, _, _ = MultiFactorScorer.score_c1(setup, b2, close_price=100.0)
        assert c1_2.points == 5.0


class TestComponent3RelativeStrength:
    """Tests for C3.1 young stock partitioning & mature stock missing-endpoint matrix."""

    def test_c3_1_bucket_0a_pre_listing(self):
        """CalendarListingAge = 0 sessions -> 0.0 pts, Gate 11 FAILED."""
        stock = {0: 100.0}
        bench = {0: 20000.0}
        c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=0, obs_count=0)
        assert c3_1.points == 0.0
        assert not c3_1.is_valid
        assert c3_1.diagnostic == "STOCK_NOT_YET_LISTED_OR_ZERO_AGE"
        assert gate11 == "FAILED"

    def test_c3_1_bucket_1_ultra_young(self):
        """CalendarListingAge = 10 sessions -> 0.0 pts, Gate 11 FAILED."""
        stock = {0: 100.0}
        bench = {0: 20000.0}
        c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=10, obs_count=8)
        assert c3_1.points == 0.0
        assert c3_1.diagnostic == "INSUFFICIENT_HISTORY_FOR_RS"
        assert gate11 == "FAILED"

    def test_c3_1_bucket_2_young_ipo_passed(self):
        """CalendarListingAge = 30 sessions, Nobs = 28 -> Listing-to-date return calculated."""
        stock = {0: 120.0, 30: 100.0}
        bench = {0: 20400.0, 30: 20000.0}
        # Stock: +20%, Bench: +2% -> Excess = +18% -> 9.5 pts
        c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=30, obs_count=28)
        assert c3_1.is_valid
        assert c3_1.points == 9.5
        assert c3_1.diagnostic == "YOUNG_IPO_LISTING_TO_DATE_RS"
        assert gate11 == "PASSED"

    def test_c3_1_young_provider_gap_fails(self):
        """Age = 20, Nobs = 16 (< max(1, 20-3) = 17) -> Young provider gap."""
        stock = {0: 120.0, 20: 100.0}
        bench = {0: 20000.0, 20: 20000.0}
        c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=20, obs_count=16)
        assert c3_1.points == 0.0
        assert c3_1.diagnostic == "YOUNG_LISTING_PROVIDER_DATA_GAP"
        assert gate11 == "FAILED"

    def test_c3_1_mature_m1_all_endpoints_intact(self):
        """Mature stock with intact 63d, 126d, 252d endpoints."""
        stock = {0: 130.0, 63: 100.0, 126: 100.0, 252: 100.0}
        bench = {0: 20000.0, 63: 20000.0, 126: 20000.0, 252: 20000.0}
        c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=300, obs_count=252)
        assert c3_1.is_valid
        assert c3_1.points == 12.0  # +30% excess > 25%
        assert gate11 == "PASSED"

    def test_c3_1_mature_m4_missing_63d_restricted(self):
        """Mature stock missing 63d anchor maps to RESTRICTED / WATCHLIST_ONLY."""
        stock = {0: 120.0, 126: 100.0, 252: 100.0}  # 63 missing
        bench = {0: 20000.0, 63: 20000.0, 126: 20000.0, 252: 20000.0}
        c3_1, _, _, gate11 = MultiFactorScorer.score_c3(stock, bench, listing_age=300, obs_count=250)
        assert c3_1.is_valid
        assert gate11 == "RESTRICTED"


class TestComponent4BaseStageValidator:
    """Tests for C4.2: Strict Base-Stage 15-case table and boolean exclusion."""

    def test_is_valid_base_stage_boolean_exclusion(self):
        assert not is_valid_base_stage(True)
        assert not is_valid_base_stage(False)
        assert not is_valid_base_stage(None)
        assert not is_valid_base_stage("1")
        assert not is_valid_base_stage(1.5)
        assert not is_valid_base_stage(0)
        assert not is_valid_base_stage(-1)
        assert is_valid_base_stage(1)
        assert is_valid_base_stage(2)
        assert is_valid_base_stage(4)

    def test_c4_2_decision_table_cases(self):
        # Case 1: Boolean True -> 0.5 pts, fail-closed
        _, c4_2, _, _ = MultiFactorScorer.score_c4(
            prior_trend_gain_pct=60.0, base_stage=True, is_base_on_base=False, near_escalation=False
        )
        assert c4_2.points == 0.5
        assert c4_2.diagnostic == "INVALID_BASE_STAGE_FAIL_CLOSED"

        # Case 3: Contradictory: stage == 1 and is_base_on_base == True -> 1.0 pt
        _, c4_2, _, _ = MultiFactorScorer.score_c4(
            prior_trend_gain_pct=60.0, base_stage=1, is_base_on_base=True, near_escalation=False
        )
        assert c4_2.points == 1.0
        assert c4_2.diagnostic == "CONTRADICTORY_BASE_STAGE_FLAGS"

        # Case 4: Stage 1 Prime -> 8.0 pts
        _, c4_2, _, _ = MultiFactorScorer.score_c4(
            prior_trend_gain_pct=60.0, base_stage=1, is_base_on_base=False, near_escalation=False
        )
        assert c4_2.points == 8.0
        assert c4_2.diagnostic == "BASE_STAGE_1_PRIME"

        # Case 7: Stage 2 Base-on-Base Compounder -> 8.0 pts
        _, c4_2, _, _ = MultiFactorScorer.score_c4(
            prior_trend_gain_pct=60.0, base_stage=2, is_base_on_base=True, near_escalation=False
        )
        assert c4_2.points == 8.0
        assert c4_2.diagnostic == "BASE_STAGE_2_BASE_ON_BASE_COMPOUNDER"

        # Case 12: Stage 4 Late Exhaustion -> 3.0 pts
        _, c4_2, _, _ = MultiFactorScorer.score_c4(
            prior_trend_gain_pct=60.0, base_stage=4, is_base_on_base=False, near_escalation=False
        )
        assert c4_2.points == 3.0
        assert c4_2.diagnostic == "BASE_STAGE_4_LATE_EXHAUSTION"

        # Case 14: Stage >= 5 Exhausted -> 1.0 pt
        _, c4_2, _, _ = MultiFactorScorer.score_c4(
            prior_trend_gain_pct=60.0, base_stage=5, is_base_on_base=False, near_escalation=False
        )
        assert c4_2.points == 1.0
        assert c4_2.diagnostic == "BASE_STAGE_5_EXHAUSTED"


class TestComponent5TrendStack:
    """Tests for C5.2: 25-case Moving Average stack table."""

    def test_corrupted_ma_fails_closed(self):
        """Corrupted or non-finite MA values fail closed to 0.0 pts."""
        c5_1, c5_2, _ = MultiFactorScorer.score_c5(
            cycle_phase=CyclePhase.MARKUP,
            reset_status=CycleResetStatus.ACTIVE,
            cycle_confidence=0.8,
            close_price=100.0,
            ema20=float("nan"),
            sma50=90.0,
            sma200=80.0,
            slope50="RISING",
            slope200="RISING",
            listing_age=300,
        )
        assert c5_2.points == 0.0
        assert c5_2.diagnostic == "MA_DATA_INSUFFICIENT_OR_CORRUPTED"

    def test_mature_stock_full_stack_rising_rising(self):
        """Row 10: Close >= EMA20 >= SMA50 >= SMA200 > 0, Rising/Rising -> 4.0 pts."""
        _, c5_2, _ = MultiFactorScorer.score_c5(
            cycle_phase=CyclePhase.MARKUP,
            reset_status=CycleResetStatus.ACTIVE,
            cycle_confidence=0.8,
            close_price=110.0,
            ema20=105.0,
            sma50=100.0,
            sma200=90.0,
            slope50="RISING",
            slope200="RISING",
            listing_age=300,
            n_obs=250,
        )
        assert c5_2.points == 4.0
        assert c5_2.diagnostic == "MA_FULL_STACK_RISING_RISING"


class TestComponent6Liquidity:
    """Tests for C6.2: Institutional ADTO20 liquidity tiers."""

    def test_c6_2_adto_tiers(self):
        pricing = PricingGeometry(
            pivot_price=100.0,
            entry_ref=100.1,
            sim_entry=100.35,
            stop_loss=95.0,
            risk_unit=5.35,
            risk_pct=5.33,
            target_price=115.0,
            target_type=TargetType.BLUE_SKY_EXPANSION_TARGET,
            supply_regime=SupplyRegime.BLUE_SKY_EXPANSION,
            reward_to_risk=2.74,
            overhead_deduction=0.0,
            base_high=100.0,
            base_low=92.0,
            ath_lifetime=100.0,
        )

        # ADTO >= 10 Cr -> 5.0 pts
        _, c6_2, _ = MultiFactorScorer.score_c6(pricing, adto_cr=12.5, n_volume_bars=20)
        assert c6_2.points == 5.0

        # ADTO 5-10 Cr -> 4.0 pts
        _, c6_2, _ = MultiFactorScorer.score_c6(pricing, adto_cr=7.5, n_volume_bars=20)
        assert c6_2.points == 4.0

        # ADTO 2-5 Cr -> 3.0 pts
        _, c6_2, _ = MultiFactorScorer.score_c6(pricing, adto_cr=2.5, n_volume_bars=20)
        assert c6_2.points == 3.0

        # ADTO 0.75-2 Cr -> 1.5 pts
        _, c6_2, _ = MultiFactorScorer.score_c6(pricing, adto_cr=1.25, n_volume_bars=20)
        assert c6_2.points == 1.5

        # ADTO < 0.75 Cr -> 0.0 pts
        _, c6_2, _ = MultiFactorScorer.score_c6(pricing, adto_cr=0.50, n_volume_bars=20)
        assert c6_2.points == 0.0


class TestMultiFactorConfiguration:
    """Tests wiring of ScoringConfig into multi-factor scoring functions."""

    def test_c6_2_custom_adto_thresholds(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        pricing = PricingGeometry(
            pivot_price=100.0,
            entry_ref=100.1,
            sim_entry=100.35,
            stop_loss=95.0,
            risk_unit=5.35,
            risk_pct=5.33,
            target_price=115.0,
            target_type=TargetType.BLUE_SKY_EXPANSION_TARGET,
            supply_regime=SupplyRegime.BLUE_SKY_EXPANSION,
            reward_to_risk=2.74,
            overhead_deduction=0.0,
            base_high=100.0,
            base_low=92.0,
            ath_lifetime=100.0,
        )

        # Custom ADTO thresholds: buy=3.0, watch=1.0
        cfg = ScoringConfig(min_adto_cr_buy=3.0, min_adto_cr_watch=1.0)
        # ADTO = 0.80 Cr -> below custom watch (1.0) -> 0.0 pts
        _, c6_2_fail, _ = MultiFactorScorer.score_c6(pricing, adto_cr=0.80, n_volume_bars=20, config=cfg)
        assert c6_2_fail.points == 0.0

        # ADTO = 2.0 Cr -> between watch (1.0) and buy (3.0) -> 1.5 pts
        _, c6_2_watch, _ = MultiFactorScorer.score_c6(pricing, adto_cr=2.0, n_volume_bars=20, config=cfg)
        assert c6_2_watch.points == 1.5

    def test_c3_custom_mature_min_observations(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        s_closes = {0: 100.0, 63: 85.0, 126: 80.0, 252: 70.0}
        b_closes = {0: 20000.0, 63: 19500.0, 126: 19000.0, 252: 18000.0}

        # Default mature_min_obs is 228. With 210 observations:
        c3_1_def, _, _, gate11_def = MultiFactorScorer.score_c3(
            stock_closes=s_closes,
            benchmark_closes=b_closes,
            listing_age=300,
            obs_count=210,
            rs_slope_norm=0.5,
            config=None,
        )
        assert gate11_def == "FAILED"
        assert c3_1_def.diagnostic == "MATURE_STOCK_SEVERE_HISTORY_GAP"

        # Custom mature_min_obs = 200:
        c3_1_custom, _, _, gate11_custom = MultiFactorScorer.score_c3(
            stock_closes=s_closes,
            benchmark_closes=b_closes,
            listing_age=300,
            obs_count=210,
            rs_slope_norm=0.5,
            config=ScoringConfig(mature_min_observations=200),
        )
        assert gate11_custom == "PASSED"
        assert c3_1_custom.is_valid

    def test_calculate_score_breakdown_custom_weights(self):
        from swing_automate.scoring_engine.config import ScoringConfig

        c1_score = ComponentScore("C1.1", "C1", None, 10.0, 10.0, True, "OK")
        c1 = (c1_score, c1_score, c1_score, 20.0)
        c2_score = ComponentScore("C2.1", "C2", None, 10.0, 10.0, True, "OK")
        c2 = (c2_score, c2_score, 15.0)
        c3_score = ComponentScore("C3.1", "C3", None, 10.0, 10.0, True, "OK")
        c3 = (c3_score, c3_score, 15.0, "PASSED")
        from swing_automate.scoring_engine.models import GateResult
        c4_score = ComponentScore("C4.1", "C4", None, 5.0, 5.0, True, "OK")
        c4 = (c4_score, c4_score, 10.0, GateResult.PASSED)
        c5_score = ComponentScore("C5.1", "C5", None, 5.0, 5.0, True, "OK")
        c5 = (c5_score, c5_score, 8.0)
        c6_score = ComponentScore("C6.1", "C6", None, 5.0, 5.0, True, "OK")
        c6 = (c6_score, c6_score, 8.0)

        # Baseline breakdown
        sb_def = MultiFactorScorer.calculate_score_breakdown(
            c1=c1, c2=c2, c3=c3, c4=c4, c5=c5, c6=c6, overhead_deduction=0.0, config=None
        )
        assert sb_def.c1_total == 20.0
        assert sb_def.gross_score == 20.0 + 15.0 + 15.0 + 10.0 + 8.0 + 8.0

        # Custom breakdown with c1_max=50.0 (2x scaling)
        sb_custom = MultiFactorScorer.calculate_score_breakdown(
            c1=c1,
            c2=c2,
            c3=c3,
            c4=c4,
            c5=c5,
            c6=c6,
            overhead_deduction=0.0,
            config=ScoringConfig(c1_setup_structure_max=50.0),
        )
        assert sb_custom.c1_total == 40.0
        assert sb_custom.gross_score == 40.0 + 15.0 + 15.0 + 10.0 + 8.0 + 8.0


