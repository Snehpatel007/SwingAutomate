"""Configurable policies for Earlier Entry, Adaptive Risk, Adaptive Targets, Trailing Stops & GTT Readiness."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Tuple


class BacktestVariant(str, Enum):
    """Comparative evaluation modes required across Sections 1-6."""

    MODE_A_BASELINE = "A_BASELINE"
    MODE_B_EARLIER_ENTRY = "B_EARLIER_ENTRY"
    MODE_C_EARLIER_ADAPTIVE_RISK_TARGET = "C_EARLIER_ADAPTIVE_RISK_TARGET"
    MODE_D_FULL_TRAILING = "D_FULL_TRAILING"
    # Controlled-risk isolated ablation variants (0.25% fixed baseline risk & uniform portfolio limits)
    MODE_C_CONTROLLED_ADAPTIVE_TARGET = "C_EARLIER_ADAPTIVE_TARGET"
    MODE_D_CONTROLLED_TRAILING = "D_EARLIER_TRAILING_STOPS"
    MODE_D_PERCENTAGE_TRAIL_1_TO_1 = "D_PERCENTAGE_TRAIL_1_TO_1"
    MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1 = "D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1"
    MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL = "D_V6_CHARTINK_TARGET_2R_PCT_TRAIL"
    MODE_D_V7_SETUP_QUALITY_EMA20 = "D_V7_SETUP_QUALITY_EMA20"
    MODE_D_V7_UNIVERSE_CLEANUP_2R = "D_V7_UNIVERSE_CLEANUP_2R"
    MODE_V8_CHARTINK_FAITHFUL = "V8_CHARTINK_FAITHFUL"
    MODE_V9_INDEX_REGIME_ADAPTIVE = "V9_INDEX_REGIME_ADAPTIVE"
    MODE_V10_PIT_MCAP_REGIME = "V10_PIT_MCAP_2STRAT_REGIME"
    MODE_E_FULL_ADAPTIVE = "E_FULL_ADAPTIVE_MANAGEMENT"


class TrailingStopMethod(str, Enum):
    """Alternative trailing-stop methodologies compared without cherry-picking."""

    FIXED_2R_EMA20_BASELINE = "FIXED_2R_EMA20_BASELINE"
    ATR_TRAIL = "ATR_TRAIL"
    SWING_LOW_TRAIL = "SWING_LOW_TRAIL"
    EMA20_TRAIL = "EMA20_TRAIL"
    HYBRID_STRUCTURAL = "HYBRID_STRUCTURAL"
    PERCENTAGE_TRAIL_1_TO_1 = "PERCENTAGE_TRAIL_1_TO_1"
    TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1 = "TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1"
    COST_STOP_AND_EMA20_RUNNER = "COST_STOP_AND_EMA20_RUNNER"
    COST_STOP_S_NET_BE_AND_EMA20_RUNNER = "COST_STOP_S_NET_BE_AND_EMA20_RUNNER"


class AdaptiveRiskTierName(str, Enum):
    """Discrete risk budget states governed by rolling closed-trade performance."""

    NORMAL = "NORMAL"
    REDUCED_3_LOSSES = "REDUCED_3_LOSSES"
    DEFENSIVE_4_LOSSES_SUSPENDED = "DEFENSIVE_4_LOSSES_SUSPENDED"
    DEFENSIVE_RECOVERY_STEP1 = "DEFENSIVE_RECOVERY_STEP1"
    DEFENSIVE_RECOVERY_STEP2 = "DEFENSIVE_RECOVERY_STEP2"


@dataclass(frozen=True)
class EarlierEntryConfig:
    """
    Configuration for causal pre-breakout stop-limit breakout entries.

    Daily OHLCV Limitation:
    Historical daily bars cannot prove whether intraday volume surge occurred at the
    moment price crossed `pivot * (1 + trigger_buffer_pct/100)` or whether High occurred
    before Low inside the same bar. Conservative daily-bar rules apply.
    """

    trigger_buffer_pct: float = 1.00         # Trigger entry ~1.0% above consolidation pivot
    max_chase_pct: float = 2.00              # Skip if price gaps or moves >2.0% above pivot
    conservative_fill_slippage_pct: float = 0.20  # Simulated fill slippage on trigger crossing
    gap_inside_chase_slippage_pct: float = 0.10   # Additional friction when open is in [trigger, max_chase]
    min_pre_breakout_proximity_pct: float = 8.0   # D-1 Close within 8% below pivot arms stop-limit order
    skip_on_same_bar_stop_touch: bool = True      # Fail closed if both trigger and stop touched on Day D
    allow_post_eod_fallback_if_within_chase: bool = True


@dataclass(frozen=True)
class RiskTierSpec:
    """Risk sizing & concurrency envelope for one adaptive risk tier."""

    tier: AdaptiveRiskTierName
    risk_per_trade_pct: float
    max_open_positions: int
    max_portfolio_heat_pct: float
    max_gross_exposure_pct: float
    allow_new_entries: bool = True


@dataclass(frozen=True)
class AdaptiveRiskConfig:
    """
    Rolling closed-trade performance sizing configuration.

    Prevents arbitrary quantity-only cuts: quantity is always calculated from
    `permitted_rupee_risk / initial_stop_distance` subject to cash/exposure ceilings.
    """

    rolling_window_trades: int = 4
    losses_for_reduced_tier: int = 3
    losses_for_defensive_tier: int = 4
    rolling_dd_reduced_trigger_pct: float = 4.0
    rolling_dd_defensive_trigger_pct: float = 7.5
    defensive_suspend_sessions: int = 5
    suspend_entries_on_4_of_4_losses: bool = True
    wins_required_per_recovery_step: int = 2
    min_recovery_avg_r: float = 0.0
    tier_normal: RiskTierSpec = field(
        default_factory=lambda: RiskTierSpec(
            tier=AdaptiveRiskTierName.NORMAL,
            risk_per_trade_pct=1.00,
            max_open_positions=8,
            max_portfolio_heat_pct=8.0,
            max_gross_exposure_pct=95.0,
            allow_new_entries=True,
        )
    )
    tier_reduced: RiskTierSpec = field(
        default_factory=lambda: RiskTierSpec(
            tier=AdaptiveRiskTierName.REDUCED_3_LOSSES,
            risk_per_trade_pct=0.50,
            max_open_positions=4,
            max_portfolio_heat_pct=4.0,
            max_gross_exposure_pct=50.0,
            allow_new_entries=True,
        )
    )
    tier_defensive_suspended: RiskTierSpec = field(
        default_factory=lambda: RiskTierSpec(
            tier=AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED,
            risk_per_trade_pct=0.25,
            max_open_positions=2,
            max_portfolio_heat_pct=1.5,
            max_gross_exposure_pct=25.0,
            allow_new_entries=False,
        )
    )
    tier_recovery_step1: RiskTierSpec = field(
        default_factory=lambda: RiskTierSpec(
            tier=AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1,
            risk_per_trade_pct=0.35,
            max_open_positions=3,
            max_portfolio_heat_pct=2.5,
            max_gross_exposure_pct=40.0,
            allow_new_entries=True,
        )
    )
    tier_recovery_step2: RiskTierSpec = field(
        default_factory=lambda: RiskTierSpec(
            tier=AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP2,
            risk_per_trade_pct=0.65,
            max_open_positions=5,
            max_portfolio_heat_pct=5.0,
            max_gross_exposure_pct=65.0,
            allow_new_entries=True,
        )
    )

    @classmethod
    def for_controlled_baseline(cls, env: "ControlledRiskEnvelope") -> "AdaptiveRiskConfig":
        """Build adaptive tier schedule strictly anchored at identical 0.25% NORMAL ceiling."""
        base_r = float(env.fixed_risk_per_trade_pct)
        base_pos = int(env.max_open_positions)
        base_heat = float(env.max_portfolio_heat_pct)
        base_gross = float(env.max_gross_exposure_pct)
        return cls(
            tier_normal=RiskTierSpec(
                tier=AdaptiveRiskTierName.NORMAL,
                risk_per_trade_pct=base_r,
                max_open_positions=base_pos,
                max_portfolio_heat_pct=base_heat,
                max_gross_exposure_pct=base_gross,
                allow_new_entries=True,
            ),
            tier_reduced=RiskTierSpec(
                tier=AdaptiveRiskTierName.REDUCED_3_LOSSES,
                risk_per_trade_pct=round(base_r * 0.50, 4),
                max_open_positions=max(1, base_pos // 2),
                max_portfolio_heat_pct=round(base_heat * 0.50, 4),
                max_gross_exposure_pct=round(base_gross * 0.50, 2),
                allow_new_entries=True,
            ),
            tier_defensive_suspended=RiskTierSpec(
                tier=AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED,
                risk_per_trade_pct=round(base_r * 0.40, 4),
                max_open_positions=1,
                max_portfolio_heat_pct=round(base_heat * 0.35, 4),
                max_gross_exposure_pct=round(base_gross * 0.40, 2),
                allow_new_entries=False,
            ),
            tier_recovery_step1=RiskTierSpec(
                tier=AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1,
                risk_per_trade_pct=round(base_r * 0.60, 4),
                max_open_positions=max(1, base_pos // 2),
                max_portfolio_heat_pct=round(base_heat * 0.65, 4),
                max_gross_exposure_pct=round(base_gross * 0.60, 2),
                allow_new_entries=True,
            ),
            tier_recovery_step2=RiskTierSpec(
                tier=AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP2,
                risk_per_trade_pct=round(base_r * 0.80, 4),
                max_open_positions=base_pos,
                max_portfolio_heat_pct=round(base_heat * 0.80, 4),
                max_gross_exposure_pct=round(base_gross * 0.80, 2),
                allow_new_entries=True,
            ),
        )


@dataclass(frozen=True)
class ControlledRiskEnvelope:
    """Identical risk, concurrency, cluster, sector & liquidity envelope across all controlled variants."""

    fixed_risk_per_trade_pct: float = 0.25
    daily_new_risk_budget_pct: float = 0.75
    max_portfolio_heat_pct: float = 0.75
    max_open_positions: int = 2
    max_gross_exposure_pct: float = 25.0
    min_cash_reserve_pct: float = 75.0
    max_single_stock_capital_pct: float = 15.0
    max_single_stock_exceptional_pct: float = 20.0
    max_sector_capital_pct: float = 25.0
    max_industry_cluster_positions: int = 2
    max_adto_participation_pct: float = 1.0
    disable_tier_and_stage_haircuts: bool = True


@dataclass(frozen=True)
class AdaptiveTargetConfig:
    """
    Adaptive initial profit target objectives without a hard exit cap on runners.

    Weak/defensive conditions book partial profits conservatively (~8-10%); strong
    conditions allow larger initial objectives when structural supply permits.
    """

    weak_regime_target_pct_min: float = 8.0
    weak_regime_target_pct_max: float = 10.0
    neutral_regime_target_r: float = 2.0
    strong_regime_target_r: float = 2.5
    strong_blue_sky_bonus_r: float = 0.5
    partial_book_fraction: float = 0.50
    min_reward_to_risk_ratio: float = 1.25
    atr_volatility_extension_threshold_pct: float = 4.0
    enable_dynamic_target_tightening_on_regime_drop: bool = True


@dataclass(frozen=True)
class TrailingStopConfig:
    """
    Dynamic stop-loss & profit protection rules (strictly non-decreasing for longs).
    """

    method: TrailingStopMethod = TrailingStopMethod.HYBRID_STRUCTURAL
    breakeven_trigger_pct: float = 5.0       # Move stop >= breakeven once +5% or +1.0R achieved
    breakeven_trigger_r: float = 1.0
    profit_lock_trigger_pct: float = 8.0     # Lock +2.5% / +0.5R once +8% / +1.5R achieved
    profit_lock_trigger_r: float = 1.5
    profit_lock_floor_r: float = 0.50
    profit_lock_floor_pct: float = 2.5
    atr_period: int = 14
    atr_multiplier: float = 2.0
    swing_low_lookback_bars: int = 10
    ema20_trail_close_confirmation: bool = True
    same_bar_stop_before_target: bool = True  # Conservative daily-bar ambiguity handling
    tick_size_fallback: float = 0.05
    partial_target_r_label: str = "2.5R"


@dataclass(frozen=True)
class SetupQualityOverhaulConfig:
    """Approved V7 Setup Quality Overhaul & Objective Operator-Risk Exclusion thresholds."""

    # Range & Volatility Contraction (evaluated on windows ending D-1)
    max_range_5d_pct: float = 8.00
    max_range_10d_pct: float = 11.50
    max_atr5_to_atr14_ratio: float = 1.00

    # Anti-Shock (preceding 15 sessions ending D-1)
    anti_shock_lookback: int = 15
    min_daily_return_15d_pct: float = -5.50
    max_daily_bar_range_15d_pct: float = 12.00

    # Upper-Wick Rejection (preceding 10 sessions ending D-1)
    wick_lookback: int = 10
    near_high_ratio: float = 0.97
    max_single_upper_wick_pct: float = 4.00
    max_rejection_candle_count: int = 4  # >= 4 qualifying rejection candles disqualifies
    rejection_candle_min_bar_range_pct: float = 1.50
    rejection_candle_min_wick_ratio: float = 0.40

    # Breakout Proximity & Consolidation Reference
    consolidation_lookback: int = 10
    max_breakout_proximity_pct: float = 4.50

    # Initial Stop-Loss Risk (enforced on actual sim_entry including slippage)
    max_initial_stop_loss_pct: float = 8.00

    # Objective Operator-Risk Exclusion
    circuit_downgrade_lookback: int = 45
    whipsaw_lookback: int = 60
    whipsaw_wide_range_threshold_pct: float = 7.00
    whipsaw_wide_range_min_days: int = 8
    whipsaw_flip_abs_ret_pct: float = 4.00
    whipsaw_flip_next_abs_ret_pct: float = 2.50
    whipsaw_flip_min_count: int = 4
    delivery_lookback: int = 20
    delivery_min_valid_days: int = 10
    delivery_warning_threshold_pct: float = 42.00

    # V7 Partial Profit & EMA20 Runner Exit
    partial_target_r_multiple: float = 2.5
    universe_cleanup_partial_target_r_multiple: float = 2.0
    universe_max_market_cap_cr: float = 70_000.0
    # V8 Chartink-Faithful Version Config (isolated from V6/V7)
    v8_partial_target_r_multiple: float = 2.0
    # V9 Index-Regime-Adaptive Config (isolated from V6/V7/V8)
    v9_partial_target_r_multiple: float = 2.0
    # V10 PIT Market-Cap 2-Strategy Config (isolated from V6/V7/V8/V9)
    v10_partial_target_r_multiple: float = 2.0


@dataclass(frozen=True)
class ResearchImprovementConfig:
    """Top-level configuration bundle for comparative Mode A/B/C/D evaluation."""

    initial_equity: float = 500_000.0
    entry: EarlierEntryConfig = field(default_factory=EarlierEntryConfig)
    adaptive_risk: AdaptiveRiskConfig = field(default_factory=AdaptiveRiskConfig)
    adaptive_target: AdaptiveTargetConfig = field(default_factory=AdaptiveTargetConfig)
    trailing_stop: TrailingStopConfig = field(default_factory=TrailingStopConfig)
    setup_quality_overhaul: SetupQualityOverhaulConfig = field(default_factory=SetupQualityOverhaulConfig)
    trailing_comparison_methods: Tuple[TrailingStopMethod, ...] = (
        TrailingStopMethod.ATR_TRAIL,
        TrailingStopMethod.SWING_LOW_TRAIL,
        TrailingStopMethod.EMA20_TRAIL,
        TrailingStopMethod.HYBRID_STRUCTURAL,
    )


