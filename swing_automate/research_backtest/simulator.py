"""Isolated per-strategy ₹500,000 Portfolio Simulator supporting comparative Modes A/B/C/D,
Adaptive Risk/Targets, Dynamic Trailing Stops, and Dry-Run Kite GTT Reconciliation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta
import math
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import zoneinfo

import pandas as pd

from swing_automate.backtest_engine.calendar_engine import TickSizeEngine
from swing_automate.backtest_engine.data_universe import (
    BarIntegrityValidator,
    M7EffectiveCloseSeries,
    PITCorporateActionAdjuster,
)
from swing_automate.backtest_engine.execution_sim import (
    AdaptedCandidate,
    EntryExecutionOutcome,
    MicrostructureExecutionSimulator,
    SessionMarketSnapshot,
)
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import (
    M7PortfolioLedger,
    MetricsCalculator,
    Mode2AuditLogger,
)
from swing_automate.backtest_engine.models import (
    AblationMode,
    BacktestConfig,
    CorporateActionEvent,
    CorporateActionType,
    DailyEquityRecord,
    ExecutionClassification,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    PerformanceSummary,
    PriceBasisMode,
    SimulatedOrder,
    SimulatedTrade,
    SimulationMode,
    TrancheRecord,
    UniverseScope,
)
from swing_automate.research_backtest.adaptive_risk import (
    AdaptivePositionSizer,
    AdaptiveTargetEngine,
    ClosedTradeOutcome,
    RollingPerformanceTracker,
    TargetAdjustmentRecord,
)
from swing_automate.research_backtest.config import (
    AdaptiveRiskConfig,
    BacktestVariant,
    ControlledRiskEnvelope,
    ResearchImprovementConfig,
    TrailingStopConfig,
    TrailingStopMethod,
)
from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle
from swing_automate.research_backtest.kite_gtt import (
    GTTAuditEntry,
    KiteGTTReconciler,
    SimulatedBrokerGTTClient,
)
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    HistoricalFoundationCalendar,
    STRATEGY_NAMES,
    SignalScanResult,
    _precompute_indicators,
)
from swing_automate.research_backtest.trailing_stop import (
    DynamicTrailingStopEngine,
    StopAdjustmentRecord,
    TrailingPositionState,
)
from swing_automate.research_backtest.v7_quality import compute_target_at_r_multiple
from swing_automate.research_backtest.v9_quality import (
    V9QualityConfig,
    V9SizingConfig,
    compute_uptrend_position_pct,
)
from swing_automate.research_backtest.v9_regime import (
    TierIndexRegime,
    TierIndexRegimeTable,
)
from swing_automate.research_backtest.pit_mcap_provider import PitAnnualMarketCapProvider
from swing_automate.research_backtest.universe_cleanup import (
    CommonEquityUniverseEvaluator,
    UniverseAuditSummary,
    SecurityUniverseClassification,
)
from swing_automate.risk_engine.config import RiskConfig
from swing_automate.risk_engine.engine import RiskEngine
from swing_automate.risk_engine.models import MarketRegime
from swing_automate.scoring_engine.pricing import round_to_tick_down, round_to_tick_up

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


@dataclass
class EvaluatedTradeRecord:
    """Trade outcome enriched with entry delay, chase %, adaptive sizing/targets, trailing stops & MFE/MAE."""

    trade_id: str
    strategy: str
    canonical_isin: str
    symbol: str
    company_name: str
    entry_date: date
    exit_date: Optional[date]
    is_closed: bool
    initial_shares: int
    remaining_shares: int
    entry_price: float
    initial_stop: float
    risk_per_share: float
    exit_price_weighted: Optional[float]
    realized_net_pnl: float
    mtm_total_pnl: float
    r_multiple: float
    mfe_r: float
    mae_r: float
    mfe_pct: float
    mae_pct: float
    hold_days: int
    total_fees: float
    dp_charges: float
    level1_regime_at_entry: str
    execution_classification: str
    exit_reason: str
    signal_id: str
    variant: str = BacktestVariant.MODE_A_BASELINE.value
    signal_mode: str = "POST_EOD_CONFIRMED"
    breakout_date: Optional[date] = None
    signal_decision_date: Optional[date] = None
    pivot_price: Optional[float] = None
    trigger_price: Optional[float] = None
    max_chase_limit: Optional[float] = None
    entry_delay_sessions: int = 1
    entry_slippage_from_trigger: float = 0.0
    chase_above_pivot_pct: float = 0.0
    initial_target_price: Optional[float] = None
    initial_target_pct: Optional[float] = None
    initial_target_r: Optional[float] = None
    target_rationale: str = ""
    rupee_risk: float = 0.0
    rolling_tier_at_entry: str = "FIXED_BASELINE"
    stop_adjustments: List[StopAdjustmentRecord] = field(default_factory=list)
    target_adjustments: List[TargetAdjustmentRecord] = field(default_factory=list)
    gtt_sync_status: str = "NOT_APPLICABLE"
    target_calculation: str = ""
    profit_lock_floor_price: Optional[float] = None
    s_net_be_price: Optional[float] = None
    partial_target_hit_date: Optional[date] = None
    partial_exit_price: Optional[float] = None
    partial_qty_booked: int = 0
    partial_pct_booked: float = 0.0
    partial_exit_reason: str = ""
    partial_realized_pnl: float = 0.0
    stop_before_partial: Optional[float] = None
    stop_after_partial: Optional[float] = None
    highest_price_since_entry: Optional[float] = None
    final_exit_date: Optional[date] = None
    final_exit_price: Optional[float] = None
    final_exit_qty: int = 0
    final_exit_reason: str = ""
    execution_tags: List[str] = field(default_factory=list)
    tranches: List[TrancheRecord] = field(default_factory=list)


@dataclass
class StrategySimulationResult:
    """Complete isolated ₹500,000 backtest output for a single setup strategy and variant."""

    strategy: str
    config: BacktestConfig
    equity_curve: List[DailyEquityRecord]
    level1_regimes_by_date: Dict[date, str]
    trades: List[EvaluatedTradeRecord]
    raw_simulated_trades: List[SimulatedTrade]
    linked_breakouts: List[BreakoutSignalRecord]
    overall_summary: PerformanceSummary
    yearly_summaries: Dict[str, PerformanceSummary]
    verified_fill_count: int
    assumed_fill_count: int
    ca_events_executed: int
    disclosures: List[str]
    variant: str = BacktestVariant.MODE_A_BASELINE.value
    trailing_method: str = TrailingStopMethod.FIXED_2R_EMA20_BASELINE.value
    skipped_max_chase_count: int = 0
    skipped_defensive_risk_count: int = 0
    skipped_ambiguous_daily_bar_count: int = 0
    skipped_chartink_quality_count: int = 0
    skipped_v7_quality_count: int = 0
    skipped_v7_sl_fill_count: int = 0
    skipped_universe_count: int = 0
    skipped_v8_quality_count: int = 0
    skipped_v9_downtrend_count: int = 0
    skipped_v9_uptrend_quality_count: int = 0
    skipped_v9_sideways_cooldown_count: int = 0
    daily_bar_close_exceeded_chase_fills: int = 0
    rolling_tier_transitions: List[Dict[str, object]] = field(default_factory=list)
    gtt_audit_log: List[GTTAuditEntry] = field(default_factory=list)
    avg_entry_delay_sessions: Optional[float] = None
    avg_chase_above_pivot_pct: Optional[float] = None
    avg_exposure_pct: Optional[float] = None
    max_simultaneous_positions: int = 0
    avg_deployed_capital_rupees: float = 0.0
    skip_reason_counts: Dict[str, int] = field(default_factory=dict)
    controlled_risk_envelope: Optional[Dict[str, Any]] = None
    ambiguous_events: List[Dict[str, Any]] = field(default_factory=list)
    universe_audit: Optional[UniverseAuditSummary] = None


class IsolatedStrategySimulator:
    """
    Executes isolated ₹500,000 simulations per strategy using frozen M7 ledger/fees/ticks/CAs.
    Supports both exploratory comparative variants and strict controlled-risk ablations (0.25% equal risk).
    """

    def __init__(
        self,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        *,
        initial_equity: float = 500_000.0,
        variant: BacktestVariant = BacktestVariant.MODE_A_BASELINE,
        improvement_config: Optional[ResearchImprovementConfig] = None,
        trailing_method_override: Optional[TrailingStopMethod] = None,
        enable_gtt_reconciliation: bool = False,
        controlled_risk_envelope: Optional[ControlledRiskEnvelope] = None,
        enforce_chartink_quality_filters: Optional[bool] = None,
        enforce_v7_quality_filters: Optional[bool] = None,
        universe_cleanup_evaluator: Optional[CommonEquityUniverseEvaluator] = None,
        universe_filter_mode: Optional[str] = None,
        partial_target_r_override: Optional[float] = None,
        v9_tier_regime_table: Optional[TierIndexRegimeTable] = None,
        v9_quality_config: Optional[V9QualityConfig] = None,
        v9_sizing_config: Optional[V9SizingConfig] = None,
        v10_pit_mcap_provider: Optional[PitAnnualMarketCapProvider] = None,
    ) -> None:
        self.bundle = bundle
        self.scan_result = scan_result
        self.initial_equity = float(initial_equity)
        self.variant = variant
        self.controlled_risk_envelope = controlled_risk_envelope
        self._is_v7_cost_ema20_variant = variant in (
            BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
            BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
            BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
            BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
            BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        )
        self._use_v7_consolidation_anchor = variant in (
            BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
            BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
        )
        self.enforce_chartink_quality_filters = (
            (
                variant
                in (
                    BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
                    BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
                    BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
                    BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
                    BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
                    BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
                )
            )
            if enforce_chartink_quality_filters is None
            else bool(enforce_chartink_quality_filters)
        )
        self.enforce_v7_quality_filters = (
            (
                variant
                in (
                    BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
                    BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
                )
            )
            if enforce_v7_quality_filters is None
            else bool(enforce_v7_quality_filters)
        )
        self.enforce_v8_quality_filters = (variant == BacktestVariant.MODE_V8_CHARTINK_FAITHFUL)
        self.v10_pit_mcap_provider: Optional[PitAnnualMarketCapProvider] = v10_pit_mcap_provider
        if variant == BacktestVariant.MODE_V10_PIT_MCAP_REGIME:
            if self.v10_pit_mcap_provider is None:
                self.v10_pit_mcap_provider = PitAnnualMarketCapProvider.from_amfi_vault()
            self.universe_filter_mode = "PIT_ANNUAL_AMFI_UNIVERSE"
        elif universe_filter_mode is not None:
            self.universe_filter_mode = str(universe_filter_mode)
        elif variant in (
            BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
            BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
            BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
        ):
            self.universe_filter_mode = "FULL_COMMON_EQUITY_70K"
        else:
            self.universe_filter_mode = "NONE"

        self.universe_cleanup_evaluator: Optional[CommonEquityUniverseEvaluator] = universe_cleanup_evaluator
        self._universe_audit: Optional[UniverseAuditSummary] = None
        self._universe_classifications: Dict[str, Any] = {}
        if self.universe_filter_mode not in ("NONE", "PIT_ANNUAL_AMFI_UNIVERSE"):
            if self.universe_cleanup_evaluator is None:
                self.universe_cleanup_evaluator = CommonEquityUniverseEvaluator()
            self._universe_classifications, self._universe_audit = self.universe_cleanup_evaluator.evaluate_all(
                self.bundle.securities.values()
            )
        elif self.universe_cleanup_evaluator is not None:
            self._universe_classifications, _ = self.universe_cleanup_evaluator.evaluate_all(
                self.bundle.securities.values()
            )

        self.v9_tier_regime_table = v9_tier_regime_table
        self.v9_quality_config = v9_quality_config or V9QualityConfig()
        self.v9_sizing_config = v9_sizing_config or V9SizingConfig()
        self._is_v9_regime_family = variant in (
            BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
            BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        )
        if self._is_v9_regime_family and self.v9_tier_regime_table is None:
            raise ValueError(
                f"{variant.value} requires v9_tier_regime_table "
                "(CNX Smallcap / CNX Midcap / Nifty 500 causal 20DMA lookup)."
            )

        self.imp_cfg = improvement_config or ResearchImprovementConfig(initial_equity=float(initial_equity))
        if controlled_risk_envelope is not None and improvement_config is None:
            self.imp_cfg = replace(
                self.imp_cfg,
                adaptive_risk=AdaptiveRiskConfig.for_controlled_baseline(controlled_risk_envelope),
            )
        if variant in (
            BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
            BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
            BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        ) and (
            trailing_method_override is not None
            and trailing_method_override != TrailingStopMethod.COST_STOP_S_NET_BE_AND_EMA20_RUNNER
        ):
            raise ValueError(
                f"{variant.value} forbids legacy trailing/exit overrides (got {trailing_method_override.value}); "
                "enforces COST_STOP_S_NET_BE_AND_EMA20_RUNNER universally."
            )
        if partial_target_r_override is not None:
            if variant in (
                BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
                BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
                BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
            ) and abs(float(partial_target_r_override) - 2.0) > 1e-6:
                raise ValueError(f"{variant.value} enforces +2.0R partial profit target exclusively.")
            self._partial_r_multiple = float(partial_target_r_override)
        elif variant == BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R:
            self._partial_r_multiple = self.imp_cfg.setup_quality_overhaul.universe_cleanup_partial_target_r_multiple
        elif variant == BacktestVariant.MODE_V8_CHARTINK_FAITHFUL:
            self._partial_r_multiple = self.imp_cfg.setup_quality_overhaul.v8_partial_target_r_multiple
        elif variant == BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE:
            self._partial_r_multiple = self.imp_cfg.setup_quality_overhaul.v9_partial_target_r_multiple
        elif variant == BacktestVariant.MODE_V10_PIT_MCAP_REGIME:
            self._partial_r_multiple = self.imp_cfg.setup_quality_overhaul.v10_partial_target_r_multiple
        else:
            self._partial_r_multiple = self.imp_cfg.setup_quality_overhaul.partial_target_r_multiple

        r_label_auto = f"{self._partial_r_multiple:.1f}R"
        if trailing_method_override is not None:
            self.imp_cfg = replace(
                self.imp_cfg,
                trailing_stop=replace(
                    self.imp_cfg.trailing_stop,
                    method=trailing_method_override,
                    partial_target_r_label=r_label_auto,
                ),
            )
        elif variant == BacktestVariant.MODE_D_PERCENTAGE_TRAIL_1_TO_1:
            self.imp_cfg = replace(
                self.imp_cfg,
                trailing_stop=replace(self.imp_cfg.trailing_stop, method=TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1),
            )
        elif variant in (
            BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1,
            BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
        ):
            self.imp_cfg = replace(
                self.imp_cfg,
                trailing_stop=replace(
                    self.imp_cfg.trailing_stop,
                    method=TrailingStopMethod.TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1,
                ),
            )
        elif variant == BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20:
            self.imp_cfg = replace(
                self.imp_cfg,
                trailing_stop=replace(
                    self.imp_cfg.trailing_stop,
                    method=TrailingStopMethod.COST_STOP_AND_EMA20_RUNNER,
                    partial_target_r_label=r_label_auto,
                ),
            )
        elif variant in (
            BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
            BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
            BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
            BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        ):
            self.imp_cfg = replace(
                self.imp_cfg,
                trailing_stop=replace(
                    self.imp_cfg.trailing_stop,
                    method=TrailingStopMethod.COST_STOP_S_NET_BE_AND_EMA20_RUNNER,
                    partial_target_r_label=r_label_auto,
                ),
            )
        self.enable_gtt_reconciliation = enable_gtt_reconciliation or (
            variant
            in (
                BacktestVariant.MODE_D_FULL_TRAILING,
                BacktestVariant.MODE_D_CONTROLLED_TRAILING,
                BacktestVariant.MODE_D_PERCENTAGE_TRAIL_1_TO_1,
                BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1,
                BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
                BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
                BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
                BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
                BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
                BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
                BacktestVariant.MODE_E_FULL_ADAPTIVE,
            )
        )
        self.calendar = HistoricalFoundationCalendar(bundle.all_trading_dates)
        self.tick_engine = TickSizeEngine(calendar=self.calendar)

    def run_all_strategies(
        self,
        strategies: Sequence[str] = STRATEGY_NAMES,
    ) -> Dict[str, StrategySimulationResult]:
        out: Dict[str, StrategySimulationResult] = {}
        for strat in strategies:
            out[strat] = self.run_strategy(strat)
        return out

    def _simulate_early_stop_limit_entry(
        self,
        order: SimulatedOrder,
        bar: SessionMarketSnapshot,
        sim: MicrostructureExecutionSimulator,
    ) -> Tuple[EntryExecutionOutcome, bool]:
        """
        Conservative daily-bar approximation for pre-placed BUY_STOP_LIMIT (`trigger = P*1.01`, `limit = P*1.02`).
        Returns (EntryExecutionOutcome, close_exceeded_max_chase_flag).
        """
        sched = self.calendar.get_session_schedule(bar.session_date)
        assert sched is not None
        t_cont_open = datetime.combine(bar.session_date, sched.t_cont_open, tzinfo=IST)
        t_expiry = datetime.combine(bar.session_date, sched.t_cont_close, tzinfo=IST)
        e_cfg = self.imp_cfg.entry

        # 1. Overnight gap below stop -> cancelled
        if bar.open_price <= order.stop_price:
            order.status = OrderLifecycleStatus.CANCELLED
            return (
                EntryExecutionOutcome(
                    order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_cont_open, "GAP_BELOW_STOP_CANCEL"
                ),
                False,
            )

        # 2. Gap open strictly beyond maximum chase limit -> skip trade cleanly
        if bar.open_price > order.limit_price + 1e-6:
            order.status = OrderLifecycleStatus.CANCELLED
            return (
                EntryExecutionOutcome(
                    order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_cont_open, "GAP_BEYOND_MAX_CHASE"
                ),
                False,
            )

        # 3. Never reached trigger price -> expired unfilled
        if bar.high_price < order.trigger_price:
            order.status = OrderLifecycleStatus.EXPIRED
            return (
                EntryExecutionOutcome(
                    order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "EOD_EXPIRY_UNFILLED"
                ),
                False,
            )

        # 4. Daily-bar ambiguity: both trigger AND stop breached inside same candle -> skip conservatively
        if e_cfg.skip_on_same_bar_stop_touch and bar.low_price <= order.stop_price:
            order.status = OrderLifecycleStatus.CANCELLED
            return (
                EntryExecutionOutcome(
                    order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "AMBIGUOUS_DAILY_BAR_STOP"
                ),
                False,
            )

        q_req = min(order.remaining_quantity, sim.compute_causal_entry_cap(bar.adv20_prev))
        if q_req <= 0:
            order.status = OrderLifecycleStatus.EXPIRED
            return (
                EntryExecutionOutcome(
                    order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "ADV20_CAP_ZERO"
                ),
                False,
            )

        # 5. Open landed inside [trigger_price, max_chase_limit] -> fill at open + conservative slippage capped at limit
        if bar.open_price >= order.trigger_price:
            fill_p = min(
                order.limit_price,
                round_to_tick_up(bar.open_price * (1.0 + e_cfg.gap_inside_chase_slippage_pct / 100.0), order.tick_size),
            )
            reason = "EARLY_OPEN_INSIDE_CHASE_ZONE"
            ts_exec = t_cont_open
        else:
            # 6. Intraday cross: conservative daily-bar stop-limit fill at trigger + slippage capped by max_chase_limit
            fill_p = min(
                order.limit_price,
                round_to_tick_up(
                    order.trigger_price * (1.0 + e_cfg.conservative_fill_slippage_pct / 100.0),
                    order.tick_size,
                ),
            )
            reason = "DAILY_BAR_APPROX_STOP_LIMIT_FILL"
            ts_exec = t_cont_open + timedelta(minutes=15)

        close_over_limit = bar.close_price > order.limit_price + 1e-6
        order.status = (
            OrderLifecycleStatus.FILLED if q_req == order.remaining_quantity else OrderLifecycleStatus.PARTIALLY_FILLED
        )
        return (
            EntryExecutionOutcome(
                order,
                q_req,
                round(fill_p, 2),
                ExecutionClassification.ASSUMED_SIMULATION_FILL,
                ts_exec,
                ts_exec,
                reason,
                remainder_shares=order.remaining_quantity - q_req,
            ),
            close_over_limit,
        )

    def run_strategy(self, strategy_name: str) -> StrategySimulationResult:
        cfg = BacktestConfig(
            initial_equity=self.initial_equity,
            simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL,
            ablation_mode=AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING,
            universe_scope=UniverseScope.ALL_NSE_EQ_PIT,
            price_basis_mode=PriceBasisMode.RAW_UNADJUSTED_WITH_PIT_CA,
            enforce_circuit_replay=True,
        )
        fee_engine = FourEraFeeEngine(
            slab_mode=cfg.fee_slab_mode,
            dp_charge_total=cfg.dp_charge_total,
            historical_pre_oct2024_dp_charge=cfg.historical_pre_oct2024_dp_charge,
            round_per_side=cfg.round_fees_per_side,
            brokerage_pct=cfg.brokerage_pct,
        )
        fee_engine.reset_for_new_run()
        audit = Mode2AuditLogger()
        ledger = M7PortfolioLedger(cfg, fee_engine, audit)
        sim = MicrostructureExecutionSimulator(cfg, self.calendar, self.tick_engine, fee_engine)
        eff_closes = M7EffectiveCloseSeries()

        env = self.controlled_risk_envelope
        if env is not None:
            t_mult_acc = 1.0 if env.disable_tier_and_stage_haircuts else 0.85
            s_mult_3 = 1.0 if env.disable_tier_and_stage_haircuts else 0.75
            risk_cfg = RiskConfig(
                total_equity_capital=self.initial_equity,
                base_trade_risk_confirmed_uptrend=env.fixed_risk_per_trade_pct,
                base_trade_risk_uptrend_under_pressure=env.fixed_risk_per_trade_pct,
                base_trade_risk_rally_attempt=env.fixed_risk_per_trade_pct,
                base_trade_risk_market_in_correction=env.fixed_risk_per_trade_pct,
                base_trade_risk_defensive_preservation=env.fixed_risk_per_trade_pct,
                daily_risk_confirmed_uptrend=env.daily_new_risk_budget_pct,
                daily_risk_uptrend_under_pressure=env.daily_new_risk_budget_pct,
                daily_risk_rally_attempt=env.daily_new_risk_budget_pct,
                daily_risk_market_in_correction=env.daily_new_risk_budget_pct,
                daily_risk_defensive_preservation=env.daily_new_risk_budget_pct,
                heat_cap_confirmed_uptrend=env.max_portfolio_heat_pct,
                heat_cap_uptrend_under_pressure=env.max_portfolio_heat_pct,
                heat_cap_rally_attempt=env.max_portfolio_heat_pct,
                heat_cap_market_in_correction=env.max_portfolio_heat_pct,
                heat_cap_defensive_preservation=env.max_portfolio_heat_pct,
                max_positions_confirmed_uptrend=env.max_open_positions,
                max_positions_uptrend_under_pressure=env.max_open_positions,
                max_positions_rally_attempt=env.max_open_positions,
                max_positions_market_in_correction=env.max_open_positions,
                max_positions_defensive_preservation=env.max_open_positions,
                gross_exposure_confirmed_uptrend=env.max_gross_exposure_pct,
                gross_exposure_uptrend_under_pressure=env.max_gross_exposure_pct,
                gross_exposure_rally_attempt=env.max_gross_exposure_pct,
                gross_exposure_market_in_correction=env.max_gross_exposure_pct,
                gross_exposure_defensive_preservation=env.max_gross_exposure_pct,
                cash_reserve_confirmed_uptrend=env.min_cash_reserve_pct,
                cash_reserve_uptrend_under_pressure=env.min_cash_reserve_pct,
                cash_reserve_rally_attempt=env.min_cash_reserve_pct,
                cash_reserve_market_in_correction=env.min_cash_reserve_pct,
                cash_reserve_defensive_preservation=env.min_cash_reserve_pct,
                max_single_stock_capital_pct=env.max_single_stock_capital_pct,
                max_single_stock_exceptional_pct=env.max_single_stock_exceptional_pct,
                max_sector_capital_pct=env.max_sector_capital_pct,
                max_industry_cluster_positions=env.max_industry_cluster_positions,
                max_adto_participation_pct=env.max_adto_participation_pct,
                multiplier_tier_acceptable=t_mult_acc,
                multiplier_stage_3=s_mult_3,
            )
            risk_engine = RiskEngine(config=risk_cfg)
            pilot_risk_engine = risk_engine
        else:
            risk_cfg = RiskConfig(
                total_equity_capital=self.initial_equity,
                base_trade_risk_market_in_correction=0.25,
                daily_risk_market_in_correction=0.25,
                heat_cap_market_in_correction=0.75,
                max_positions_market_in_correction=2,
                gross_exposure_market_in_correction=25.0,
                cash_reserve_market_in_correction=75.0,
                base_trade_risk_defensive_preservation=0.25,
                daily_risk_defensive_preservation=0.25,
                heat_cap_defensive_preservation=0.75,
                max_positions_defensive_preservation=2,
                gross_exposure_defensive_preservation=25.0,
                cash_reserve_defensive_preservation=75.0,
            )
            risk_engine = RiskEngine(config=risk_cfg)
            pilot_risk_engine = RiskEngine(
                config=RiskConfig(
                    total_equity_capital=self.initial_equity,
                    base_trade_risk_rally_attempt=0.25,
                    daily_risk_rally_attempt=0.25,
                    heat_cap_rally_attempt=0.75,
                    max_positions_rally_attempt=2,
                    gross_exposure_rally_attempt=25.0,
                    cash_reserve_rally_attempt=75.0,
                )
            )

        use_early_entry = self.variant != BacktestVariant.MODE_A_BASELINE
        use_adaptive_sizing = self.variant in (
            BacktestVariant.MODE_C_EARLIER_ADAPTIVE_RISK_TARGET,
            BacktestVariant.MODE_D_FULL_TRAILING,
            BacktestVariant.MODE_E_FULL_ADAPTIVE,
        )
        use_adaptive_targets = self.variant in (
            BacktestVariant.MODE_C_EARLIER_ADAPTIVE_RISK_TARGET,
            BacktestVariant.MODE_C_CONTROLLED_ADAPTIVE_TARGET,
            BacktestVariant.MODE_D_FULL_TRAILING,
            BacktestVariant.MODE_E_FULL_ADAPTIVE,
        )
        use_trailing = self.variant in (
            BacktestVariant.MODE_D_FULL_TRAILING,
            BacktestVariant.MODE_D_CONTROLLED_TRAILING,
            BacktestVariant.MODE_D_PERCENTAGE_TRAIL_1_TO_1,
            BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1,
            BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
            BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
            BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
            BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
            BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
            BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
            BacktestVariant.MODE_E_FULL_ADAPTIVE,
        )
        use_tracker = use_adaptive_sizing or use_adaptive_targets

        tracker = RollingPerformanceTracker(self.imp_cfg.adaptive_risk) if use_tracker else None
        target_engine = AdaptiveTargetEngine(self.imp_cfg.adaptive_target) if use_adaptive_targets else None
        trail_engine = DynamicTrailingStopEngine(self.imp_cfg.trailing_stop) if use_trailing else None
        gtt_reconciler = (
            KiteGTTReconciler(SimulatedBrokerGTTClient(), dry_run=True)
            if (self.enable_gtt_reconciliation and use_trailing)
            else None
        )

        post_bos = [replace(b) for b in self.scan_result.breakout_signals if b.strategy == strategy_name]
        if use_early_entry:
            raw_early = (
                self.scan_result.v7_early_breakout_signals
                if self._use_v7_consolidation_anchor
                else self.scan_result.early_breakout_signals
            )
            early_bos = [replace(b) for b in raw_early if b.strategy == strategy_name]
        else:
            early_bos = []

        # Combine signals cleanly; Mode B/C/D index by decision_date (`D-1` for pre-breakout, `D` for post-EOD)
        all_strat_signals: List[BreakoutSignalRecord] = []
        if use_early_entry:
            # Prefer early pre-breakout signals first on same date; deduplicate post-EOD on same (isin, base_id)
            all_strat_signals.extend(early_bos)
            all_strat_signals.extend(post_bos)
        else:
            all_strat_signals.extend(post_bos)

        signals_by_dec_date: Dict[date, List[BreakoutSignalRecord]] = {}
        for b in all_strat_signals:
            dec_dt = b.signal_decision_date if (use_early_entry and b.signal_decision_date is not None) else b.breakout_date
            signals_by_dec_date.setdefault(dec_dt, []).append(b)
            if self.universe_filter_mode == "PIT_ANNUAL_AMFI_UNIVERSE" and self.v10_pit_mcap_provider is not None:
                u_ok, u_reas, _, _, _ = self.v10_pit_mcap_provider.check_isin_for_year(
                    b.canonical_isin,
                    dec_dt.year,
                    sec_meta=self.bundle.securities.get(b.canonical_isin),
                )
                b.universe_passed = u_ok
                b.universe_exclusion_reason = u_reas
            elif self.universe_cleanup_evaluator is not None and self.universe_filter_mode != "NONE":
                u_ok, u_reas = self.universe_cleanup_evaluator.check_isin(
                    b.canonical_isin, mode=self.universe_filter_mode
                )
                b.universe_passed = u_ok
                b.universe_exclusion_reason = u_reas
            else:
                b.universe_passed = True
                b.universe_exclusion_reason = None

            if not b.universe_passed:
                if b.signal_status == "BUY_ELIGIBLE":
                    b.signal_status = "UNIVERSE_REJECTED"
                b.trade_execution_status = f"SKIPPED_UNIVERSE:{b.universe_exclusion_reason or 'EXCLUDED'}"
            elif self.enforce_chartink_quality_filters and not b.chartink_passed:
                if b.signal_status == "BUY_ELIGIBLE":
                    b.signal_status = "CHARTINK_REJECTED"
                b.trade_execution_status = (
                    f"SKIPPED_CHARTINK_QUALITY:{b.chartink_failed_conditions[0]}"
                    if b.chartink_failed_conditions
                    else "SKIPPED_CHARTINK_QUALITY"
                )
            elif self.enforce_v7_quality_filters and not b.v7_passed:
                if b.signal_status == "BUY_ELIGIBLE":
                    b.signal_status = "V7_REJECTED"
                b.trade_execution_status = (
                    f"SKIPPED_V7_QUALITY:{b.v7_failed_conditions[0]}"
                    if b.v7_failed_conditions
                    else "SKIPPED_V7_QUALITY"
                )
            elif self.enforce_v8_quality_filters and not b.v8_passed:
                if b.signal_status == "BUY_ELIGIBLE":
                    b.signal_status = "V8_REJECTED"
                b.trade_execution_status = (
                    f"SKIPPED_V8_QUALITY:{b.v8_failed_conditions[0]}"
                    if b.v8_failed_conditions
                    else "SKIPPED_V8_QUALITY"
                )
            elif b.adapted_candidate is None and not self._is_v9_regime_family:
                b.trade_execution_status = f"NOT_SUBMITTED_{b.signal_status}"

        active_isins = {b.canonical_isin for b in all_strat_signals}
        raw_bar_lookup: Dict[str, Dict[date, Tuple[float, float, float, float, int, float]]] = {}
        raw_close_lookup: Dict[str, Dict[date, float]] = {}
        causal_ref_closes: Dict[str, Dict[date, float]] = {}
        working_df: Dict[str, pd.DataFrame] = {}
        ema20_lookup: Dict[str, Dict[date, Optional[float]]] = {}
        atr14_lookup: Dict[str, Dict[date, Optional[float]]] = {}
        swing_low10_lookup: Dict[str, Dict[date, Optional[float]]] = {}

        def _populate_indicator_maps(isin_k: str, w_df: pd.DataFrame) -> None:
            pc = _precompute_indicators(w_df)
            dl = [idx.date() for idx in w_df.index]
            ema20_lookup[isin_k] = {dd: (None if pd.isna(v) else float(v)) for dd, v in zip(dl, pc["EMA20"].to_numpy(dtype=float))}
            atr14_lookup[isin_k] = {dd: (None if pd.isna(v) else float(v)) for dd, v in zip(dl, pc["ATR14"].to_numpy(dtype=float))}
            swing_low10_lookup[isin_k] = {
                dd: (None if pd.isna(v) else float(v)) for dd, v in zip(dl, pc["SWING_LOW10"].to_numpy(dtype=float))
            }

        for isin in active_isins:
            rdf = self.bundle.raw_bars_by_isin.get(isin)
            if rdf is None:
                continue
            d_list = [idx.date() for idx in rdf.index]
            op_a = rdf["Open"].to_numpy(dtype=float)
            hi_a = rdf["High"].to_numpy(dtype=float)
            lo_a = rdf["Low"].to_numpy(dtype=float)
            cl_a = rdf["Close"].to_numpy(dtype=float)
            vo_a = rdf["Volume"].to_numpy(dtype=int)

            raw_close_lookup[isin] = dict(zip(d_list, map(float, cl_a)))
            causal_ref_closes[isin] = dict(raw_close_lookup[isin])
            adv20_s = pd.Series(vo_a, index=rdf.index, dtype=float).rolling(20, min_periods=10).mean().shift(1)
            adv_a = adv20_s.to_numpy(dtype=float)
            raw_bar_lookup[isin] = {
                dd: (float(o), float(h), float(l), float(c), int(v), float(v) if math.isnan(av) or av <= 0 else float(av))
                for dd, o, h, l, c, v, av in zip(d_list, op_a, hi_a, lo_a, cl_a, vo_a, adv_a)
            }
            w = rdf[["Open", "High", "Low", "Close", "Volume", "Turnover"]].copy()
            working_df[isin] = w
            _populate_indicator_maps(isin, w)

        _ca_prio = {
            CorporateActionType.SPLIT: 0,
            CorporateActionType.BONUS: 1,
            CorporateActionType.REVERSE_SPLIT: 2,
            CorporateActionType.CASH_DIVIDEND: 3,
            CorporateActionType.UNSUPPORTED_RESTRUCTURING: 4,
        }
        ca_by_isin_date: Dict[Tuple[str, date], List[CorporateActionEvent]] = {}
        for (isin, ex_dt), evs in self.bundle.verified_ca_by_isin_date.items():
            if isin in active_isins:
                ca_by_isin_date[(isin, ex_dt)] = sorted(
                    evs, key=lambda e: (_ca_prio.get(e.action_type, 9), e.action_type.value)
                )

        eval_dates = self.bundle.eval_trading_dates
        pre_eval_ca = sorted(
            ((isin, ex_dt) for (isin, ex_dt) in ca_by_isin_date if ex_dt < eval_dates[0]),
            key=lambda x: x[1],
        )
        for isin, ex_dt in pre_eval_ca:
            for ca in ca_by_isin_date[(isin, ex_dt)]:
                if ca.action_type in (
                    CorporateActionType.SPLIT,
                    CorporateActionType.BONUS,
                    CorporateActionType.REVERSE_SPLIT,
                ):
                    working_df[isin] = PITCorporateActionAdjuster.apply_ex_date_adjustment(
                        working_df[isin], ex_dt, ca.multiplier
                    )
                    _populate_indicator_maps(isin, working_df[isin])
                    causal_ref_closes[isin] = {
                        dt_k: (px_v / ca.multiplier if dt_k < ex_dt else px_v)
                        for dt_k, px_v in causal_ref_closes[isin].items()
                    }

        pending_ema20_exits: Dict[str, int] = {}
        pending_open_exit_reasons: Dict[str, str] = {}
        order_to_signal: Dict[str, BreakoutSignalRecord] = {}
        order_meta: Dict[str, Dict[str, Any]] = {}
        trade_to_signal: Dict[str, BreakoutSignalRecord] = {}
        trade_meta: Dict[str, Dict[str, Any]] = {}
        trailing_states: Dict[str, TrailingPositionState] = {}
        excursion_tracker: Dict[str, Dict[str, Any]] = {}
        trade_exec_tags: Dict[str, List[str]] = {}
        ambiguous_events: List[Dict[str, Any]] = []
        handled_early_bases: Set[Tuple[str, str]] = set()
        recorded_closed_trade_ids: Set[str] = set()

        equity_curve: List[DailyEquityRecord] = []
        l1_by_date: Dict[date, str] = {}
        peak_eq = self.initial_equity
        prev_eq = self.initial_equity
        order_seq = 0
        ca_events_executed = 0

        skipped_max_chase_count = 0
        skipped_defensive_risk_count = 0
        skipped_ambiguous_daily_bar_count = 0
        skipped_chartink_quality_count = 0
        skipped_v7_quality_count = 0
        skipped_v7_sl_fill_count = 0
        skipped_universe_count = 0
        skipped_v8_quality_count = 0
        skipped_v9_downtrend_count = 0
        skipped_v9_uptrend_quality_count = 0
        skipped_v9_sideways_cooldown_count = 0
        last_sideways_entry_idx: Optional[int] = None
        daily_bar_close_exceeded_chase_fills = 0

        def _sync_closed_trades_to_tracker() -> None:
            if tracker is None:
                return
            for ctrd in ledger.closed_trades:
                if ctrd.trade_id not in recorded_closed_trade_ids and ctrd.exit_tranches:
                    recorded_closed_trade_ids.add(ctrd.trade_id)
                    tracker.record_closed_trade(
                        ClosedTradeOutcome(
                            trade_id=ctrd.trade_id,
                            symbol=ctrd.symbol,
                            close_date=ctrd.exit_tranches[-1].exit_date,
                            realized_net_pnl=ctrd.realized_net_pnl,
                            r_multiple=ctrd.realized_r_multiple,
                        )
                    )

        for day_idx, d in enumerate(eval_dates):
            sched = self.calendar.get_session_schedule(d)
            if sched is None or not sched.is_trading_day:
                continue
            fee_engine.ensure_session_month(d)
            pre_market_dt = datetime.combine(d, sched.t_pre_market, tzinfo=IST)
            cont_open_dt = datetime.combine(d, sched.t_cont_open, tzinfo=IST)
            eod_dt = datetime.combine(d, sched.t_eod, tzinfo=IST)
            next_d = eval_dates[day_idx + 1] if day_idx + 1 < len(eval_dates) else None

            l1_rec = self.scan_result.level1_regimes.get(d)
            l1_label = l1_rec.combined_l1_regime if l1_rec else "L1_OTHER"
            l1_by_date[d] = l1_label

            # Phase 1: Bar lookup & Ex-Date Corporate Actions
            today_raw_closes: Dict[str, float] = {}
            today_bars: Dict[str, SessionMarketSnapshot] = {}

            for isin in active_isins:
                bt = raw_bar_lookup.get(isin, {}).get(d)
                if bt is None:
                    continue
                op, hi, lo, cl, vol, adv20_prev = bt
                integ = BarIntegrityValidator.validate_bar(
                    isin, d, op, hi, lo, cl, vol, SimulationMode.MODE_B_FORWARD_CAUSAL, has_exchange_halt_log=(vol == 0)
                )
                if not integ.is_valid:
                    if isin in ledger.open_trades:
                        ledger.quarantine_position(isin, d, integ.reason_code)
                    continue
                if vol > 0 and isin in ledger.open_trades and ledger.open_trades[isin].quarantined:
                    ledger.unquarantine_position(isin, d, cl)

                today_raw_closes[isin] = cl
                today_bars[isin] = SessionMarketSnapshot(
                    symbol=isin,
                    session_date=d,
                    open_price=op,
                    high_price=hi,
                    low_price=lo,
                    close_price=cl,
                    volume=vol,
                    adv20_prev=adv20_prev,
                )

            # Ex-date CAs
            for (isin, ex_dt) in sorted(k for k in ca_by_isin_date if k[1] == d):
                prev_td = self.calendar.get_previous_trading_day(d)
                base_t_cum = eff_closes.get_effective_close(
                    isin, prev_td, raw_close_lookup.get(isin, {}).get(prev_td, 100.0)
                )
                prior_k = 1.0
                for ca in ca_by_isin_date[(isin, ex_dt)]:
                    ca_events_executed += 1
                    t_cum_for_ev = base_t_cum / prior_k
                    if ca.action_type in (
                        CorporateActionType.BONUS,
                        CorporateActionType.SPLIT,
                        CorporateActionType.REVERSE_SPLIT,
                    ):
                        working_df[isin] = PITCorporateActionAdjuster.apply_ex_date_adjustment(
                            working_df[isin], ex_dt, ca.multiplier
                        )
                        _populate_indicator_maps(isin, working_df[isin])
                        causal_ref_closes[isin] = {
                            dt_k: (px_v / ca.multiplier if dt_k < ex_dt else px_v)
                            for dt_k, px_v in causal_ref_closes[isin].items()
                        }
                        if isin in pending_ema20_exits:
                            sq = math.floor(pending_ema20_exits[isin] * ca.multiplier)
                            if sq > 0:
                                pending_ema20_exits[isin] = sq
                            else:
                                pending_ema20_exits.pop(isin, None)
                        if isin in ledger.open_trades:
                            ot = ledger.open_trades[isin]
                            if ot.trade_id in excursion_tracker:
                                et = excursion_tracker[ot.trade_id]
                                et["entry_adj"] /= ca.multiplier
                                et["risk_adj"] /= ca.multiplier
                                et["max_high"] /= ca.multiplier
                                et["min_low"] /= ca.multiplier
                            if ot.trade_id in trailing_states and trail_engine is not None:
                                _, tmp_tick = self.tick_engine.resolve_ex_date_tick_size(d, base_t_cum, prior_k * ca.multiplier)
                                DynamicTrailingStopEngine.rebase_for_split(trailing_states[ot.trade_id], ca.multiplier, tmp_tick)
                        prior_k *= ca.multiplier
                    elif ca.action_type == CorporateActionType.UNSUPPORTED_RESTRUCTURING and isin in ledger.open_trades:
                        pending_ema20_exits[isin] = ledger.open_trades[isin].remaining_shares

                    _, new_tick = self.tick_engine.resolve_ex_date_tick_size(d, base_t_cum, prior_k)
                    sim.apply_corporate_action_to_holding(ledger, ca, t_cum_for_ev, new_tick)
                    sim.handle_pending_orders_on_ex_date(ledger, ca, new_tick, pre_market_dt)
            _sync_closed_trades_to_tracker()

            # Compute start-of-session equity snapshot for rolling tracker
            eq_open_approx = ledger.compute_net_liquidation_equity(d, today_raw_closes, eff_closes)
            snap_today = tracker.on_session_start(d, eq_open_approx) if tracker is not None else None

            # Phase 2 & 3: Scheduled open exits (EMA20 / Restructuring)
            settle_dt = self.calendar.get_next_trading_day(d)
            for isin in list(pending_ema20_exits.keys()):
                bar = today_bars.get(isin)
                trd = ledger.open_trades.get(isin)
                qty_exit = pending_ema20_exits.pop(isin)
                open_exit_reason = pending_open_exit_reasons.pop(isin, "EMA20_TRAILING_EXIT")
                if bar is None or trd is None or trd.remaining_shares <= 0:
                    continue
                if self._is_v7_cost_ema20_variant:
                    ts_open = trailing_states.get(trd.trade_id)
                    eff_stop_open = max(trd.active_stop, ts_open.active_stop if ts_open is not None else trd.active_stop)
                    if bar.open_price <= eff_stop_open:
                        open_exit_reason = (
                            "GAP_THROUGH_COST_STOP"
                            if (ts_open is not None and ts_open.partial_booked)
                            else "GAP_THROUGH_STOP"
                        )
                cap_q = sim.compute_causal_exit_cap(bar.adv20_prev)
                fill_q = min(trd.remaining_shares, qty_exit, cap_q)
                if fill_q > 0:
                    ledger.apply_exit_fill(
                        isin, fill_q, bar.open_price, d, settle_dt, open_exit_reason, ExecutionClassification.ASSUMED_SIMULATION_FILL
                    )
                    order_seq += 1
                    oid = f"EX_{isin}_{d.strftime('%Y%m%d')}_{order_seq:05d}"
                    audit.log_event(
                        d, oid, trd.trade_id, isin,
                        OrderLifecycleStatus.FILLED if trd.remaining_shares == 0 else OrderLifecycleStatus.PARTIALLY_FILLED,
                        ExecutionClassification.ASSUMED_SIMULATION_FILL,
                        qty_exit, fill_q, bar.open_price,
                        pre_market_dt - timedelta(days=1), pre_market_dt, cont_open_dt, cont_open_dt, f"{open_exit_reason}_FILL",
                    )
                if isin in ledger.open_trades and ledger.open_trades[isin].remaining_shares > 0:
                    pending_ema20_exits[isin] = ledger.open_trades[isin].remaining_shares
                    pending_open_exit_reasons[isin] = open_exit_reason
            _sync_closed_trades_to_tracker()

            # Pending Entry Orders
            entered_today_proven_open: Set[str] = set()
            entered_today_intraday: Set[str] = set()
            for oid, ord_obj in list(ledger.pending_orders.items()):
                if ord_obj.side != OrderSide.BUY or ord_obj.created_date >= d:
                    continue
                sig = order_to_signal.get(oid)
                ometa = order_meta.get(oid, {})
                if ord_obj.status == OrderLifecycleStatus.CANCELLED:
                    if sig is not None:
                        sig.trade_execution_status = "CANCELLED_EX_DATE_CA"
                    ledger.pending_orders.pop(oid, None)
                    continue
                bar = today_bars.get(ord_obj.symbol)
                if bar is None:
                    ledger.release_order_reservation(oid, "NO_BAR_EXPIRED")
                    ord_obj.status = OrderLifecycleStatus.EXPIRED
                    audit.log_event(
                        d, oid, None, ord_obj.symbol, OrderLifecycleStatus.EXPIRED, ExecutionClassification.UNPROVEN_UNFILLED,
                        ord_obj.ordered_quantity, 0, None, ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, cont_open_dt, "NO_SESSION_BAR",
                    )
                    if sig is not None:
                        sig.trade_execution_status = "ORDER_EXPIRED_NO_BAR"
                    ledger.pending_orders.pop(oid, None)
                    continue

                is_early_ord = bool(ometa.get("is_early_stop_limit", False))
                close_over_chase = False
                if is_early_ord:
                    outcome, close_over_chase = self._simulate_early_stop_limit_entry(ord_obj, bar, sim)
                elif ord_obj.order_class == OrderClass.CLASS_A_STOP_LIMIT:
                    outcome = sim.simulate_class_a_entry(ord_obj, bar)
                else:
                    outcome = sim.simulate_class_b_entry(ord_obj, bar)

                if outcome.filled_shares > 0 and outcome.fill_price is not None:
                    if self.enforce_v7_quality_filters:
                        fill_sl_pct = (
                            ((outcome.fill_price - ord_obj.stop_price) / outcome.fill_price) * 100.0
                            if outcome.fill_price > 0
                            else 999.0
                        )
                        if (
                            ord_obj.stop_price <= 0
                            or outcome.fill_price <= ord_obj.stop_price
                            or fill_sl_pct > self.imp_cfg.setup_quality_overhaul.max_initial_stop_loss_pct + 1e-9
                        ):
                            skipped_v7_sl_fill_count += 1
                            ledger.release_order_reservation(oid, "V7_FILL_SL_EXCEEDS_8PCT")
                            ord_obj.status = OrderLifecycleStatus.CANCELLED
                            audit.log_event(
                                d, oid, None, ord_obj.symbol, OrderLifecycleStatus.CANCELLED, ExecutionClassification.UNPROVEN_UNFILLED,
                                ord_obj.ordered_quantity, 0, outcome.fill_price,
                                ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, outcome.terminal_timestamp, "V7_FILL_SL_EXCEEDS_8PCT",
                            )
                            if sig is not None:
                                sig.trade_execution_status = "UNFILLED_V7_FILL_SL_EXCEEDS_8PCT"
                            ledger.pending_orders.pop(oid, None)
                            continue
                    if close_over_chase:
                        daily_bar_close_exceeded_chase_fills += 1
                    trd = ledger.apply_entry_fill(ord_obj, outcome.filled_shares, outcome.fill_price, d, ord_obj.tick_size)
                    audit.log_event(
                        d, oid, trd.trade_id, ord_obj.symbol, ord_obj.status, outcome.classification,
                        ord_obj.ordered_quantity, outcome.filled_shares, outcome.fill_price,
                        ord_obj.decision_timestamp, ord_obj.submission_timestamp, outcome.execution_timestamp, outcome.terminal_timestamp, outcome.reason_code,
                    )
                    if sig is not None:
                        sig.trade_execution_status = "FILLED_ASSUMED_SIMULATION"
                        sig.execution_classification = outcome.classification.value
                        trade_to_signal[trd.trade_id] = sig

                    # Compute fee-inclusive ex-ante target (+2.5R or +2.0R for V7/Cleanup, +2.0R for prior modes) & breakeven references
                    t_adj_list: List[TargetAdjustmentRecord] = []
                    if self._is_v7_cost_ema20_variant:
                        r_mult_v7 = self._partial_r_multiple
                        r_u, r_tot, s_be, p_tgt = compute_target_at_r_multiple(
                            fee_engine, trd.entry_date, trd.initial_shares, trd.entry_price, trd.initial_stop, ord_obj.tick_size,
                            r_multiple=r_mult_v7,
                        )
                        trd.target_2r_price = p_tgt
                        if self.imp_cfg.trailing_stop.method == TrailingStopMethod.COST_STOP_S_NET_BE_AND_EMA20_RUNNER:
                            raw_cs = round_to_tick_down(trd.entry_price + 1e-9, ord_obj.tick_size)
                            lock_floor_p = max(raw_cs, round_to_tick_up(s_be, ord_obj.tick_size) if s_be > 0.0 else raw_cs)
                        else:
                            lock_floor_p = round_to_tick_down(trd.entry_price, ord_obj.tick_size)
                        t_calc_str = (
                            f"P_+{r_mult_v7:.1f}R_net=round_up((E*(1+ab)+({r_mult_v7:.1f}*R_tot+DP)/Q)/(1-as),{ord_obj.tick_size:.2f})="
                            f"{p_tgt:.2f} [R_u={r_u:.4f}, R_tot={r_tot:.2f}, CostStop={lock_floor_p:.2f}, S_net_be={s_be:.2f}]"
                        )
                        t_rationale = f"FIXED_{r_mult_v7:.1f}R_NET_FEE_INCLUSIVE"
                        init_target_p = p_tgt
                        init_target_r = r_mult_v7
                    else:
                        r_u, r_tot, s_be, p_2r = fee_engine.compute_ex_ante_risk_and_targets(
                            trd.entry_date, trd.initial_shares, trd.entry_price, trd.initial_stop, ord_obj.tick_size
                        )
                        lock_floor_p = round_to_tick_down(
                            trd.entry_price * (1.0 + self.imp_cfg.trailing_stop.profit_lock_floor_pct / 100.0),
                            ord_obj.tick_size,
                        )
                        t_calc_str = (
                            f"P_+2R_net=round_up((E*(1+ab)+(2*R_tot+DP)/Q)/(1-as),{ord_obj.tick_size:.2f})="
                            f"{p_2r:.2f} [R_u={r_u:.4f}, R_tot={r_tot:.2f}, S_net_be={s_be:.2f}]"
                        )
                        t_rationale = "FIXED_2.0R_NET_FEE_INCLUSIVE"
                        init_target_p = trd.target_2r_price
                        init_target_r = 2.0
                    init_target_pct = round(((init_target_p - trd.entry_price) / max(1e-6, trd.entry_price)) * 100.0, 2)
                    partial_frac = 0.50

                    if use_adaptive_targets and target_engine is not None and snap_today is not None:
                        plan = target_engine.compute_initial_target(
                            entry_price=trd.entry_price,
                            stop_price=trd.initial_stop,
                            l1_regime=l1_label,
                            rolling_snapshot=snap_today,
                            supply_regime=sig.supply_regime if sig else "UNKNOWN",
                            high_overhead=sig.high_overhead if sig else None,
                            ath_lifetime=sig.ath_lifetime if sig else None,
                            atr_pct=sig.atr_pct_at_signal if sig else None,
                            tick_size=ord_obj.tick_size,
                        )
                        init_target_p = plan.initial_target_price
                        init_target_r = plan.initial_target_r
                        init_target_pct = plan.initial_target_pct
                        t_rationale = plan.rationale
                        t_calc_str = f"ADAPTIVE:{plan.rationale}={init_target_p:.2f} ({init_target_r:.2f}R, S_net_be={s_be:.2f})"
                        partial_frac = plan.partial_book_fraction
                        trd.target_2r_price = init_target_p
                        t_adj_list.append(
                            TargetAdjustmentRecord(
                                timestamp=d.isoformat(),
                                symbol=sig.symbol if sig else ord_obj.symbol,
                                previous_target=None,
                                new_target=init_target_p,
                                target_pct=init_target_pct,
                                target_r=init_target_r,
                                reason=t_rationale,
                            )
                        )

                    if trail_engine is not None:
                        ts_obj = trail_engine.init_state(
                            trade_id=trd.trade_id,
                            symbol=ord_obj.symbol,
                            entry_price=trd.entry_price,
                            initial_stop=trd.initial_stop,
                            target_price=init_target_p,
                            partial_book_fraction=partial_frac,
                            target_calculation=t_calc_str,
                            s_net_be_price=round(s_be, 4),
                            tick_size=ord_obj.tick_size,
                        )
                        trailing_states[trd.trade_id] = ts_obj

                    if gtt_reconciler is not None:
                        gtt_reconciler.ensure_stop_gtt(
                            trade_id=trd.trade_id,
                            canonical_isin=ord_obj.symbol,
                            symbol=sig.symbol if sig else ord_obj.symbol,
                            desired_stop=trd.initial_stop,
                            quantity=trd.remaining_shares,
                            last_price=bar.close_price,
                            reason="INITIAL_ENTRY_STOP_ARMED",
                            tick_size=ord_obj.tick_size,
                            timestamp=cont_open_dt,
                        )

                    bo_d = sig.breakout_date if sig else d
                    delay_s = max(0, len(self.calendar.get_trading_days(bo_d, d)) - 1) if d >= bo_d else 0
                    piv_v = sig.pivot_price if sig else ord_obj.trigger_price
                    trig_v = (sig.trigger_price or ord_obj.trigger_price) if sig else ord_obj.trigger_price
                    chase_pct_v = round(((trd.entry_price - piv_v) / piv_v) * 100.0, 2) if piv_v > 0 else 0.0
                    slip_v = round(trd.entry_price - trig_v, 4)

                    trade_meta[trd.trade_id] = {
                        "signal_mode": sig.signal_mode if sig else "POST_EOD_CONFIRMED",
                        "breakout_date": bo_d,
                        "signal_decision_date": sig.signal_decision_date if sig else ord_obj.created_date,
                        "pivot_price": piv_v,
                        "trigger_price": trig_v,
                        "max_chase_limit": sig.max_chase_limit if sig else None,
                        "entry_delay_sessions": delay_s,
                        "entry_slippage_from_trigger": slip_v,
                        "chase_above_pivot_pct": chase_pct_v,
                        "initial_target_price": init_target_p,
                        "initial_target_pct": init_target_pct,
                        "initial_target_r": init_target_r,
                        "target_rationale": t_rationale,
                        "target_calculation": t_calc_str,
                        "profit_lock_floor_price": lock_floor_p,
                        "s_net_be_price": round(s_be, 4),
                        "rupee_risk": round(trd.initial_shares * max(0.0, trd.entry_price - trd.initial_stop), 2),
                        "rolling_tier_at_entry": str(ometa.get("rolling_tier", "FIXED_BASELINE")),
                        "target_adjustments": t_adj_list,
                    }

                    risk_sh = max(0.01, trd.entry_price - trd.initial_stop)
                    excursion_tracker[trd.trade_id] = {
                        "entry_adj": trd.entry_price,
                        "risk_adj": risk_sh,
                        "max_high": max(trd.entry_price, bar.high_price),
                        "min_low": min(trd.entry_price, bar.low_price),
                        "l1_regime": ord_obj.regime_at_entry,
                    }
                    if ometa.get("v9_tags"):
                        trade_exec_tags.setdefault(trd.trade_id, []).extend(list(ometa["v9_tags"]))
                    if "A2_" in outcome.reason_code or outcome.order.order_class == OrderClass.CLASS_B_BUY_LIMIT or "OPEN_INSIDE_CHASE" in outcome.reason_code:
                        entered_today_proven_open.add(ord_obj.symbol)
                    else:
                        entered_today_intraday.add(ord_obj.symbol)
                    if outcome.remainder_shares > 0:
                        ledger.release_order_reservation(oid, "REMAINDER_EXPIRED")
                else:
                    if outcome.reason_code == "GAP_BEYOND_MAX_CHASE":
                        skipped_max_chase_count += 1
                    elif outcome.reason_code == "AMBIGUOUS_DAILY_BAR_STOP":
                        skipped_ambiguous_daily_bar_count += 1
                    ledger.release_order_reservation(oid, outcome.reason_code)
                    audit.log_event(
                        d, oid, None, ord_obj.symbol, ord_obj.status, outcome.classification,
                        ord_obj.ordered_quantity, 0, None,
                        ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, outcome.terminal_timestamp, outcome.reason_code,
                    )
                    if sig is not None:
                        sig.trade_execution_status = f"UNFILLED_{outcome.reason_code}"
                ledger.pending_orders.pop(oid, None)

            # Evaluate intraday exits on open positions (M7 fixed or DynamicTrailingStopEngine)
            for isin in list(ledger.open_trades.keys()):
                trd = ledger.open_trades.get(isin)
                bar = today_bars.get(isin)
                if trd is None or bar is None or trd.quarantined:
                    continue
                if trd.trade_id in excursion_tracker and isin not in entered_today_proven_open and isin not in entered_today_intraday:
                    excursion_tracker[trd.trade_id]["max_high"] = max(excursion_tracker[trd.trade_id]["max_high"], bar.high_price)
                    excursion_tracker[trd.trade_id]["min_low"] = min(excursion_tracker[trd.trade_id]["min_low"], bar.low_price)

                ref_p = self.tick_engine.resolve_reference_price(d, causal_ref_closes.get(isin)) or bar.open_price
                t_sz = self.tick_engine.get_tick_size(d, ref_p)

                if trail_engine is not None and trd.trade_id in trailing_states:
                    tstate = trailing_states[trd.trade_id]
                    cap_sh = sim.compute_causal_exit_cap(bar.adv20_prev)
                    tranches, ex_tags = trail_engine.evaluate_session_exits(
                        trade=trd,
                        tstate=tstate,
                        bar=bar,
                        ledger=ledger,
                        fee_engine=fee_engine,
                        settle_date=settle_dt,
                        cap_shares=cap_sh,
                        tick_size=t_sz,
                        entered_today_as_proven_open=(isin in entered_today_proven_open),
                        entered_today_intraday=(isin in entered_today_intraday),
                    )
                    if tranches and gtt_reconciler is not None and trd.remaining_shares > 0:
                        gtt_reconciler.ensure_stop_gtt(
                            trade_id=trd.trade_id,
                            canonical_isin=isin,
                            symbol=trade_to_signal[trd.trade_id].symbol if trd.trade_id in trade_to_signal else isin,
                            desired_stop=tstate.active_stop,
                            quantity=trd.remaining_shares,
                            last_price=bar.close_price,
                            reason=tstate.partial_exit_reason or "POST_PARTIAL_STOP_LOCK",
                            tick_size=t_sz,
                            timestamp=cont_open_dt + timedelta(minutes=30),
                        )
                else:
                    tranches, ex_tags = sim.evaluate_position_session_exits(
                        trd, bar, ledger, t_sz,
                        entered_today_as_proven_open=(isin in entered_today_proven_open),
                        entered_today_intraday=(isin in entered_today_intraday),
                    )
                for tg in ex_tags:
                    trade_exec_tags.setdefault(trd.trade_id, []).append(f"{d.isoformat()}:{tg}")
                    if "AMBIGUOUS" in tg:
                        ambiguous_events.append(
                            {
                                "date": d.isoformat(),
                                "trade_id": trd.trade_id,
                                "symbol": trade_to_signal[trd.trade_id].symbol if trd.trade_id in trade_to_signal else isin,
                                "isin": isin,
                                "strategy": strategy_name,
                                "variant": self.variant.value,
                                "tag": tg,
                                "open": bar.open_price,
                                "high": bar.high_price,
                                "low": bar.low_price,
                                "close": bar.close_price,
                                "active_stop": round(trd.active_stop, 4),
                                "target_price": round(trd.target_2r_price, 4),
                                "final_exit_reason": tranches[-1].exit_reason if tranches else "HELD_OPEN",
                            }
                        )
                for tc in tranches:
                    order_seq += 1
                    oid = f"EX_{isin}_{d.strftime('%Y%m%d')}_{order_seq:05d}"
                    audit.log_event(
                        d, oid, trd.trade_id, isin, OrderLifecycleStatus.FILLED, tc.execution_classification,
                        tc.shares, tc.shares, tc.exit_price, pre_market_dt, pre_market_dt + timedelta(seconds=1),
                        cont_open_dt + timedelta(minutes=30), cont_open_dt + timedelta(minutes=30), tc.exit_reason,
                    )

            _sync_closed_trades_to_tracker()
            sim.settle_due_receivables(ledger, d, today_raw_closes, eff_closes)

            # Phase 4: EOD trailing stop updates / EMA20 exit checks + Adaptive Target Adjustment
            snap_eod = tracker.snapshot(d) if tracker is not None else None
            for isin, trd in list(ledger.open_trades.items()):
                if trd.quarantined:
                    continue
                raw_c = today_raw_closes.get(isin)
                bar = today_bars.get(isin)
                ref_p = self.tick_engine.resolve_reference_price(d, causal_ref_closes.get(isin)) or (raw_c or trd.entry_price)
                t_sz = self.tick_engine.get_tick_size(d, ref_p)

                # Dynamic target adjustment on severe regime shift (Mode C / Mode D)
                if use_adaptive_targets and target_engine is not None and snap_eod is not None and trd.trade_id in trade_meta:
                    tstate = trailing_states.get(trd.trade_id)
                    part_done = tstate.partial_booked if tstate is not None else (trd.remaining_shares < trd.initial_shares)
                    new_tgt, adj_rec = target_engine.evaluate_target_adjustment(
                        symbol=trade_to_signal[trd.trade_id].symbol if trd.trade_id in trade_to_signal else isin,
                        session_date=d,
                        entry_price=trd.entry_price,
                        risk_unit=max(t_sz, trd.entry_price - trd.initial_stop),
                        current_target=trd.target_2r_price,
                        partial_already_booked=part_done,
                        l1_regime=l1_label,
                        rolling_snapshot=snap_eod,
                        tick_size=t_sz,
                    )
                    if adj_rec is not None:
                        trd.target_2r_price = new_tgt
                        if tstate is not None:
                            tstate.target_price = new_tgt
                        trade_meta[trd.trade_id]["target_adjustments"].append(adj_rec)

                # EOD trailing stop ratchet (Mode D) or EMA20 EOD exit (Modes A/B/C)
                if trail_engine is not None and trd.trade_id in trailing_states and bar is not None and raw_c is not None:
                    tstate = trailing_states[trd.trade_id]
                    atr14_v = atr14_lookup.get(isin, {}).get(d)
                    sw10_v = swing_low10_lookup.get(isin, {}).get(d)
                    e20_v = ema20_lookup.get(isin, {}).get(d)
                    adj_stop = trail_engine.update_eod_trailing_stop(
                        trade=trd,
                        tstate=tstate,
                        session_date=d,
                        high_today=bar.high_price,
                        close_today=raw_c,
                        atr14=atr14_v,
                        swing_low=sw10_v,
                        ema20=e20_v,
                        fee_engine=fee_engine,
                        tick_size=t_sz,
                        next_session_date=next_d,
                    )
                    if adj_stop is not None and gtt_reconciler is not None and trd.remaining_shares > 0:
                        gtt_reconciler.ensure_stop_gtt(
                            trade_id=trd.trade_id,
                            canonical_isin=isin,
                            symbol=trade_to_signal[trd.trade_id].symbol if trd.trade_id in trade_to_signal else isin,
                            desired_stop=adj_stop.new_stop,
                            quantity=trd.remaining_shares,
                            last_price=raw_c,
                            reason=adj_stop.reason,
                            tick_size=t_sz,
                            timestamp=eod_dt,
                        )
                    if (
                        self._is_v7_cost_ema20_variant
                        and tstate.partial_booked
                        and trd.remaining_shares > 0
                        and e20_v is not None
                        and sim.evaluate_ema20_eod_signal(trd, raw_c, e20_v)
                    ):
                        pending_ema20_exits[isin] = trd.remaining_shares
                        pending_open_exit_reasons[isin] = "EMA20_RUNNER_EXIT"
                else:
                    e20 = ema20_lookup.get(isin, {}).get(d)
                    if raw_c is not None and e20 is not None:
                        if sim.evaluate_ema20_eod_signal(trd, raw_c, e20):
                            pending_ema20_exits[isin] = trd.remaining_shares

            # Daily Equity Curve
            eq_now = ledger.compute_net_liquidation_equity(d, today_raw_closes, eff_closes)
            if eq_now > peak_eq:
                peak_eq = eq_now
            dd_pct = ((peak_eq - eq_now) / peak_eq) * 100.0 if peak_eq > 0 else 0.0
            daily_ret = ((eq_now - prev_eq) / prev_eq) if prev_eq > 0 else 0.0
            prev_eq = eq_now

            equity_curve.append(
                DailyEquityRecord(
                    session_date=d,
                    free_cash=ledger.free_cash,
                    reserved_cash=ledger.reserved_cash,
                    receivables=ledger.receivables_total,
                    active_holdings_value=round(ledger.active_holdings_value(d, today_raw_closes, eff_closes), 2),
                    quarantined_value=round(ledger.quarantined_value, 2),
                    accrued_liabilities=ledger.accrued_liabilities,
                    e_accounting=eq_now,
                    e_net_liquidation=eq_now,
                    e_cleaned=eq_now,
                    regime=l1_label,
                    open_positions_count=len(ledger.open_trades),
                    daily_return=daily_ret,
                    drawdown_pct=round(dd_pct, 4),
                )
            )

            if next_d is None:
                continue

            todays_signals = signals_by_dec_date.get(d, [])
            if not todays_signals:
                continue

            pending_isins = {o.symbol for o in ledger.pending_orders.values()}

            if self._is_v9_regime_family:
                assert self.v9_tier_regime_table is not None
                v9_s = self.v9_sizing_config
                v9_q = self.v9_quality_config
                sizing_cap = float(eq_now) if v9_s.compound_capital else float(v9_s.fixed_capital_inr)

                # Rolling Sideways feedback on last N closed trades (strictly up to D, zero lookahead)
                recent_closed = ledger.closed_trades[-v9_s.sideways_rolling_window :]
                wins_recent = sum(1 for ctrd in recent_closed if ctrd.realized_net_pnl > 0.0)
                net_r_recent = sum(ctrd.realized_r_multiple for ctrd in recent_closed)
                sideways_is_moderate = (
                    len(recent_closed) >= 2
                    and wins_recent >= v9_s.sideways_moderate_min_wins
                    and net_r_recent > v9_s.sideways_moderate_min_net_r
                )

                v9_candidates: List[Tuple[BreakoutSignalRecord, AdaptedCandidate, str, str, TierIndexRegime, float, Optional[float], Optional[int]]] = []
                seen_v9_isins: Set[str] = set()
                for b in todays_signals:
                    if not b.universe_passed:
                        b.trade_execution_status = f"SKIPPED_UNIVERSE:{b.universe_exclusion_reason or 'EXCLUDED'}"
                        skipped_universe_count += 1
                        continue
                    if not b.chartink_passed:
                        if b.signal_status == "BUY_ELIGIBLE":
                            b.signal_status = "CHARTINK_REJECTED"
                        b.trade_execution_status = (
                            f"SKIPPED_CHARTINK_QUALITY:{b.chartink_failed_conditions[0]}"
                            if b.chartink_failed_conditions
                            else "SKIPPED_CHARTINK_QUALITY"
                        )
                        skipped_chartink_quality_count += 1
                        continue

                    pit_rank_v: Optional[int] = None
                    pit_tier_lbl_v: Optional[str] = None
                    if self.variant == BacktestVariant.MODE_V10_PIT_MCAP_REGIME and self.v10_pit_mcap_provider is not None:
                        _, _, mcap_cr_v, cap_tier, idx_key = self.v10_pit_mcap_provider.check_isin_for_year(
                            b.canonical_isin,
                            d.year,
                            sec_meta=self.bundle.securities.get(b.canonical_isin),
                        )
                        pit_rec = self.v10_pit_mcap_provider.get_record_for_year(b.canonical_isin, d.year)
                        if pit_rec is not None:
                            pit_rank_v = pit_rec.amfi_rank
                            pit_tier_lbl_v = pit_rec.sebi_tier_label or cap_tier.value
                        idx_snap = self.v9_tier_regime_table.get_snapshot(idx_key, d)
                    else:
                        uc_obj = self._universe_classifications.get(b.canonical_isin)
                        mcap_cr_v = uc_obj.market_cap_cr if uc_obj is not None else None
                        cap_tier, idx_key, idx_snap = self.v9_tier_regime_table.resolve_for_stock(mcap_cr_v, d)
                    tier_reg = idx_snap.regime if idx_snap is not None else TierIndexRegime.DOWNTREND

                    if tier_reg == TierIndexRegime.DOWNTREND and not v9_s.downtrend_allow_new_trades:
                        b.trade_execution_status = f"SKIPPED_V9_DOWNTREND:{idx_key}"
                        skipped_v9_downtrend_count += 1
                        continue

                    if tier_reg == TierIndexRegime.UPTREND:
                        if not b.v9_uptrend_passed:
                            if b.signal_status == "BUY_ELIGIBLE":
                                b.signal_status = "V9_UPTREND_REJECTED"
                            b.trade_execution_status = (
                                f"SKIPPED_V9_UPTREND_QUALITY:{b.v9_uptrend_failed_conditions[0]}"
                                if b.v9_uptrend_failed_conditions
                                else "SKIPPED_V9_UPTREND_QUALITY"
                            )
                            skipped_v9_uptrend_quality_count += 1
                            continue
                        ac_cand = b.adapted_candidate if b.adapted_candidate is not None else b.v9_relaxed_adapted_candidate
                        if ac_cand is None:
                            b.trade_execution_status = f"NOT_SUBMITTED_{b.signal_status}"
                            continue
                    else:
                        # SIDEWAYS (or fallback strict): full strict V8 + M5 quality checks
                        if not b.v8_passed:
                            if b.signal_status == "BUY_ELIGIBLE":
                                b.signal_status = "V8_REJECTED"
                            b.trade_execution_status = (
                                f"SKIPPED_V8_QUALITY:{b.v8_failed_conditions[0]}"
                                if b.v8_failed_conditions
                                else "SKIPPED_V8_QUALITY"
                            )
                            skipped_v8_quality_count += 1
                            continue
                        ac_cand = b.adapted_candidate
                        if ac_cand is None:
                            b.trade_execution_status = f"NOT_SUBMITTED_{b.signal_status}"
                            continue

                    key_base = (b.canonical_isin, b.base_id)
                    if b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT":
                        handled_early_bases.add(key_base)
                    elif key_base in handled_early_bases:
                        b.trade_execution_status = "DEDUP_HANDLED_BY_EARLIER_ENTRY"
                        continue

                    if b.signal_mode == "POST_EOD_CONFIRMED":
                        if tier_reg == TierIndexRegime.UPTREND and b.pivot_price > 0:
                            up_chase_cap = b.pivot_price * (1.0 + v9_q.uptrend_max_chase_pct / 100.0)
                            if b.sim_entry_price > up_chase_cap + 1e-6:
                                b.trade_execution_status = "SKIPPED_MOVED_BEYOND_MAX_CHASE"
                                skipped_max_chase_count += 1
                                continue
                        elif b.max_chase_limit is not None and b.sim_entry_price > b.max_chase_limit + 1e-6:
                            b.trade_execution_status = "SKIPPED_MOVED_BEYOND_MAX_CHASE"
                            skipped_max_chase_count += 1
                            continue

                    if b.canonical_isin in ledger.open_trades or b.canonical_isin in pending_isins:
                        b.trade_execution_status = "SKIPPED_ALREADY_OPEN_OR_PENDING"
                        continue
                    if b.canonical_isin in seen_v9_isins:
                        continue
                    seen_v9_isins.add(b.canonical_isin)

                    if tier_reg == TierIndexRegime.UPTREND:
                        pos_pct = compute_uptrend_position_pct(
                            sl_pct=ac_cand.risk_pct, net_score=ac_cand.net_score, cfg=v9_s
                        )
                    else:
                        pos_pct = (
                            v9_s.sideways_moderate_pos_size_pct
                            if sideways_is_moderate
                            else v9_s.sideways_probe_pos_size_pct
                        )
                    v9_candidates.append((b, ac_cand, pit_tier_lbl_v or cap_tier.value, idx_key, tier_reg, pos_pct, mcap_cr_v, pit_rank_v))

                v9_candidates.sort(key=lambda itm: itm[1].sort_key, reverse=True)
                gross_exp_r = sum(
                    t.remaining_shares * today_raw_closes.get(t.symbol, t.last_clean_mark_price or t.entry_price)
                    for t in ledger.open_trades.values()
                ) + sum(o.limit_price * o.ordered_quantity for o in ledger.pending_orders.values())
                open_and_pend_cnt = len(ledger.open_trades) + len(ledger.pending_orders)
                rem_free_cash = ledger.free_cash
                submitted_sideways_today = False

                for b, ac_cand, cap_tier_lbl, idx_key, tier_reg, pos_pct, mcap_cr_itm, pit_rank_itm in v9_candidates:
                    if tier_reg == TierIndexRegime.SIDEWAYS and not sideways_is_moderate:
                        if submitted_sideways_today or (
                            last_sideways_entry_idx is not None
                            and (day_idx - last_sideways_entry_idx) < v9_s.sideways_probe_cooldown_sessions
                        ):
                            b.trade_execution_status = f"SKIPPED_V9_SIDEWAYS_PROBE_COOLDOWN:{idx_key}"
                            skipped_v9_sideways_cooldown_count += 1
                            continue

                    if tier_reg == TierIndexRegime.UPTREND:
                        max_pos_lim = v9_s.uptrend_max_open_positions
                        max_exp_inr = sizing_cap * (v9_s.uptrend_max_gross_exposure_pct / 100.0)
                        tier_label = f"V9_UPTREND_{pos_pct:.1f}%"
                    elif sideways_is_moderate:
                        max_pos_lim = v9_s.sideways_moderate_max_positions
                        max_exp_inr = sizing_cap * (v9_s.sideways_moderate_max_exposure_pct / 100.0)
                        tier_label = f"V9_SIDEWAYS_MOD_{pos_pct:.1f}%"
                    else:
                        max_pos_lim = v9_s.sideways_probe_max_positions
                        max_exp_inr = sizing_cap * (v9_s.sideways_probe_max_exposure_pct / 100.0)
                        tier_label = f"V9_SIDEWAYS_PROBE_{pos_pct:.1f}%"

                    if open_and_pend_cnt >= max_pos_lim:
                        b.trade_execution_status = (
                            "SKIPPED_V9_MAX_POSITIONS_UPTREND"
                            if tier_reg == TierIndexRegime.UPTREND
                            else "SKIPPED_V9_SIDEWAYS_MAX_POSITIONS"
                        )
                        continue

                    rem_exp_cap = max(0.0, max_exp_inr - gross_exp_r)
                    # Reserve ~0.5% fee headroom so buy fees fit strictly inside free_cash
                    usable_cash = min(rem_exp_cap, rem_free_cash * 0.995)
                    target_notional = sizing_cap * (pos_pct / 100.0)
                    alloc_notional = min(target_notional, usable_cash)
                    min_viable_notional = max(ac_cand.sim_entry, sizing_cap * 0.04)
                    if alloc_notional < min_viable_notional:
                        b.trade_execution_status = (
                            "SKIPPED_V9_CAPITAL_FULLY_DEPLOYED"
                            if tier_reg == TierIndexRegime.UPTREND
                            else "SKIPPED_V9_SIDEWAYS_CAP_REACHED"
                        )
                        continue

                    shares_v9 = math.floor(alloc_notional / ac_cand.sim_entry)
                    # Respect causal ADTO20 entry participation cap (10% of ADTO20)
                    adv_notional_cap = max(0.0, (b.adto20_inr or 0.0) * 0.10)
                    if adv_notional_cap > 0.0:
                        shares_v9 = min(shares_v9, max(0, math.floor(adv_notional_cap / ac_cand.sim_entry)))
                    exec_dt = b.next_session_date if b.next_session_date else next_d
                    while shares_v9 > 0:
                        fees_try = fee_engine.calculate_charges(
                            b.canonical_isin, exec_dt, shares_v9, ac_cand.sim_entry, "BUY", mutate_accumulators=False
                        ).total_charges
                        if shares_v9 * ac_cand.sim_entry + fees_try <= rem_free_cash + 1e-6:
                            break
                        shares_v9 -= 1

                    if shares_v9 <= 0:
                        b.trade_execution_status = "SKIPPED_V9_INSUFFICIENT_FREE_CASH"
                        continue

                    fees_est = fee_engine.calculate_charges(
                        b.canonical_isin, exec_dt, shares_v9, ac_cand.sim_entry, "BUY", mutate_accumulators=False
                    ).total_charges
                    total_reserve = shares_v9 * ac_cand.sim_entry + fees_est
                    actual_pos_pct = round((shares_v9 * ac_cand.sim_entry / sizing_cap) * 100.0, 2)

                    order_seq += 1
                    oid = f"ORD_{strategy_name}_{b.canonical_isin}_{exec_dt.strftime('%Y%m%d')}_{order_seq:05d}"
                    exec_sched = self.calendar.get_session_schedule(exec_dt)
                    sub_dt = datetime.combine(exec_dt, exec_sched.t_pre_market if exec_sched else time(8, 45), tzinfo=IST)
                    custody = (
                        OrderCustody.BROKER_OMS
                        if ac_cand.order_class == OrderClass.CLASS_A_STOP_LIMIT
                        else OrderCustody.EXCHANGE_BOOK
                    )
                    sim_ord = SimulatedOrder(
                        order_id=oid,
                        symbol=b.canonical_isin,
                        setup_id=ac_cand.setup_id,
                        side=OrderSide.BUY,
                        order_class=ac_cand.order_class,
                        custody=custody,
                        ordered_quantity=shares_v9,
                        trigger_price=ac_cand.trigger_price,
                        limit_price=ac_cand.sim_entry,
                        stop_price=ac_cand.stop_loss,
                        target_2r_price=ac_cand.sim_entry + 2.0 * (ac_cand.sim_entry - ac_cand.stop_loss),
                        tick_size=ac_cand.tick_size,
                        created_date=d,
                        decision_timestamp=eod_dt,
                        submission_timestamp=sub_dt,
                        status=OrderLifecycleStatus.PENDING,
                        regime_at_entry=f"{idx_key}:{tier_reg.value}",
                        setup_archetype=strategy_name,
                        sector=ac_cand.sector,
                        industry=ac_cand.industry,
                    )
                    if not ledger.reserve_for_order(sim_ord, fees_est):
                        b.trade_execution_status = "SKIPPED_V9_CASH_RESERVE_FAILED"
                        continue
                    rem_free_cash = ledger.free_cash
                    gross_exp_r += shares_v9 * ac_cand.sim_entry
                    open_and_pend_cnt += 1
                    if tier_reg == TierIndexRegime.SIDEWAYS:
                        submitted_sideways_today = True
                        last_sideways_entry_idx = day_idx
                    order_to_signal[oid] = b
                    order_meta[oid] = {
                        "is_early_stop_limit": (b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT"),
                        "rolling_tier": tier_label,
                        "v9_tags": [
                            f"V9_CAP_TIER={cap_tier_lbl}",
                            f"V9_INDEX={idx_key}",
                            f"V9_REGIME={tier_reg.value}",
                            f"V9_POS_PCT={actual_pos_pct:.2f}%",
                            f"V9_M5_G6G7_RELAXED={b.adapted_candidate is None}",
                            *(
                                [f"V9_PIT_MCAP_CR={mcap_cr_itm:.2f}", f"V9_PIT_MCAP_YEAR={d.year}"]
                                if mcap_cr_itm is not None
                                else []
                            ),
                            *([f"V9_SEBI_RANK={pit_rank_itm}"] if pit_rank_itm is not None else []),
                        ],
                    }
                    b.trade_execution_status = f"ORDER_SUBMITTED_FOR_{exec_dt.isoformat()}"

            elif not use_adaptive_sizing:
                # Fixed-risk allocation via RiskEngine (Modes A, B, and controlled C/D)
                if l1_label in ("L1_DEFENSIVE_DISTRIBUTION", "L1_CORRECTION"):
                    alloc_engine = pilot_risk_engine
                    alloc_regime = MarketRegime.RALLY_ATTEMPT
                elif l1_label == "L1_RALLY_ATTEMPT":
                    alloc_engine = risk_engine
                    alloc_regime = MarketRegime.RALLY_ATTEMPT
                elif l1_label == "L1_UNDER_PRESSURE":
                    alloc_engine = risk_engine
                    alloc_regime = MarketRegime.UPTREND_UNDER_PRESSURE
                else:
                    alloc_engine = risk_engine
                    alloc_regime = MarketRegime.CONFIRMED_UPTREND

                adapted_for_alloc: List[AdaptedCandidate] = []
                sig_by_isin: Dict[str, BreakoutSignalRecord] = {}
                for b in todays_signals:
                    if not b.universe_passed:
                        b.trade_execution_status = f"SKIPPED_UNIVERSE:{b.universe_exclusion_reason or 'EXCLUDED'}"
                        skipped_universe_count += 1
                        continue
                    if self.enforce_chartink_quality_filters and not b.chartink_passed:
                        if b.signal_status == "BUY_ELIGIBLE":
                            b.signal_status = "CHARTINK_REJECTED"
                        b.trade_execution_status = (
                            f"SKIPPED_CHARTINK_QUALITY:{b.chartink_failed_conditions[0]}"
                            if b.chartink_failed_conditions
                            else "SKIPPED_CHARTINK_QUALITY"
                        )
                        skipped_chartink_quality_count += 1
                        continue
                    if self.enforce_v7_quality_filters and not b.v7_passed:
                        if b.signal_status == "BUY_ELIGIBLE":
                            b.signal_status = "V7_REJECTED"
                        b.trade_execution_status = (
                            f"SKIPPED_V7_QUALITY:{b.v7_failed_conditions[0]}"
                            if b.v7_failed_conditions
                            else "SKIPPED_V7_QUALITY"
                        )
                        skipped_v7_quality_count += 1
                        continue
                    if self.enforce_v8_quality_filters and not b.v8_passed:
                        if b.signal_status == "BUY_ELIGIBLE":
                            b.signal_status = "V8_REJECTED"
                        b.trade_execution_status = (
                            f"SKIPPED_V8_QUALITY:{b.v8_failed_conditions[0]}"
                            if b.v8_failed_conditions
                            else "SKIPPED_V8_QUALITY"
                        )
                        skipped_v8_quality_count += 1
                        continue
                    if b.adapted_candidate is None:
                        b.trade_execution_status = f"NOT_SUBMITTED_{b.signal_status}"
                        continue
                    key_base = (b.canonical_isin, b.base_id)
                    if use_early_entry:
                        if b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT":
                            handled_early_bases.add(key_base)
                        elif key_base in handled_early_bases:
                            b.trade_execution_status = "DEDUP_HANDLED_BY_EARLIER_ENTRY"
                            continue
                        # Enforce max chase cap on post-EOD confirmed entries too
                        if b.signal_mode == "POST_EOD_CONFIRMED" and b.max_chase_limit is not None:
                            if b.sim_entry_price > b.max_chase_limit + 1e-6:
                                b.trade_execution_status = "SKIPPED_MOVED_BEYOND_MAX_CHASE"
                                skipped_max_chase_count += 1
                                continue
                    if b.canonical_isin in ledger.open_trades or b.canonical_isin in pending_isins:
                        b.trade_execution_status = "SKIPPED_ALREADY_OPEN_OR_PENDING"
                        continue
                    if b.canonical_isin in sig_by_isin:
                        continue
                    adapted_for_alloc.append(b.adapted_candidate)
                    sig_by_isin[b.canonical_isin] = b

                if adapted_for_alloc:
                    adapted_for_alloc.sort(key=lambda a: a.sort_key, reverse=True)
                    ledger.sync_to_m6_ledger(alloc_engine.ledger, d, today_raw_closes, eff_closes)
                    if alloc_engine.ledger.active_trading_date is None or d > alloc_engine.ledger.active_trading_date:
                        alloc_engine.advance_trading_session(d)

                    alloc_results = alloc_engine.allocate_candidates(adapted_for_alloc, alloc_regime, d)
                    cand_by_isin = {a.symbol: a for a in adapted_for_alloc}
                    for res in alloc_results:
                        sig_b = sig_by_isin.get(res.symbol)
                        if not res.is_approved or res.order_slip is None:
                            if sig_b is not None:
                                rej = getattr(res, "rejection_reason", None) or "RISK_CAP_OR_REGIME_LIMIT"
                                sig_b.trade_execution_status = f"SKIPPED_M6_{rej}"
                            continue
                        ac = cand_by_isin[res.symbol]
                        slip = res.order_slip
                        exec_dt = sig_b.next_session_date if (sig_b and sig_b.next_session_date) else next_d
                        order_seq += 1
                        oid = f"ORD_{strategy_name}_{res.symbol}_{exec_dt.strftime('%Y%m%d')}_{order_seq:05d}"
                        exec_sched = self.calendar.get_session_schedule(exec_dt)
                        sub_dt = datetime.combine(exec_dt, exec_sched.t_pre_market if exec_sched else time(8, 45), tzinfo=IST)
                        custody = (
                            OrderCustody.BROKER_OMS
                            if ac.order_class == OrderClass.CLASS_A_STOP_LIMIT
                            else OrderCustody.EXCHANGE_BOOK
                        )
                        sim_ord = SimulatedOrder(
                            order_id=oid,
                            symbol=res.symbol,
                            setup_id=ac.setup_id,
                            side=OrderSide.BUY,
                            order_class=ac.order_class,
                            custody=custody,
                            ordered_quantity=slip.shares,
                            trigger_price=ac.trigger_price,
                            limit_price=ac.sim_entry,
                            stop_price=ac.stop_loss,
                            target_2r_price=ac.sim_entry + 2.0 * (ac.sim_entry - ac.stop_loss),
                            tick_size=ac.tick_size,
                            created_date=d,
                            decision_timestamp=eod_dt,
                            submission_timestamp=sub_dt,
                            status=OrderLifecycleStatus.PENDING,
                            regime_at_entry=l1_label,
                            setup_archetype=strategy_name,
                            sector=ac.sector,
                            industry=ac.industry,
                        )
                        fees_est = fee_engine.calculate_charges(
                            res.symbol, exec_dt, slip.shares, ac.sim_entry, "BUY", mutate_accumulators=False
                        ).total_charges
                        ledger.reserve_for_order(sim_ord, fees_est)
                        if sig_b is not None:
                            order_to_signal[oid] = sig_b
                            order_meta[oid] = {
                                "is_early_stop_limit": (sig_b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT"),
                                "rolling_tier": "FIXED_BASELINE",
                            }
                            sig_b.trade_execution_status = f"ORDER_SUBMITTED_FOR_{exec_dt.isoformat()}"
            else:
                # Modes C & D: Adaptive Rolling-Trade Position Sizing (with strict stop-distance sizing & heat tracking)
                assert tracker is not None
                snap_alloc = tracker.snapshot(d)
                elig_list: List[BreakoutSignalRecord] = []
                seen_today_isins: Set[str] = set()
                for b in todays_signals:
                    if not b.universe_passed:
                        b.trade_execution_status = f"SKIPPED_UNIVERSE:{b.universe_exclusion_reason or 'EXCLUDED'}"
                        skipped_universe_count += 1
                        continue
                    if self.enforce_chartink_quality_filters and not b.chartink_passed:
                        if b.signal_status == "BUY_ELIGIBLE":
                            b.signal_status = "CHARTINK_REJECTED"
                        b.trade_execution_status = (
                            f"SKIPPED_CHARTINK_QUALITY:{b.chartink_failed_conditions[0]}"
                            if b.chartink_failed_conditions
                            else "SKIPPED_CHARTINK_QUALITY"
                        )
                        skipped_chartink_quality_count += 1
                        continue
                    if self.enforce_v7_quality_filters and not b.v7_passed:
                        if b.signal_status == "BUY_ELIGIBLE":
                            b.signal_status = "V7_REJECTED"
                        b.trade_execution_status = (
                            f"SKIPPED_V7_QUALITY:{b.v7_failed_conditions[0]}"
                            if b.v7_failed_conditions
                            else "SKIPPED_V7_QUALITY"
                        )
                        skipped_v7_quality_count += 1
                        continue
                    if self.enforce_v8_quality_filters and not b.v8_passed:
                        if b.signal_status == "BUY_ELIGIBLE":
                            b.signal_status = "V8_REJECTED"
                        b.trade_execution_status = (
                            f"SKIPPED_V8_QUALITY:{b.v8_failed_conditions[0]}"
                            if b.v8_failed_conditions
                            else "SKIPPED_V8_QUALITY"
                        )
                        skipped_v8_quality_count += 1
                        continue
                    if b.adapted_candidate is None:
                        b.trade_execution_status = f"NOT_SUBMITTED_{b.signal_status}"
                        continue
                    key_base = (b.canonical_isin, b.base_id)
                    if b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT":
                        handled_early_bases.add(key_base)
                    elif key_base in handled_early_bases:
                        b.trade_execution_status = "DEDUP_HANDLED_BY_EARLIER_ENTRY"
                        continue
                    if b.signal_mode == "POST_EOD_CONFIRMED" and b.max_chase_limit is not None:
                        if b.sim_entry_price > b.max_chase_limit + 1e-6:
                            b.trade_execution_status = "SKIPPED_MOVED_BEYOND_MAX_CHASE"
                            skipped_max_chase_count += 1
                            continue
                    if b.canonical_isin in ledger.open_trades or b.canonical_isin in pending_isins:
                        b.trade_execution_status = "SKIPPED_ALREADY_OPEN_OR_PENDING"
                        continue
                    if b.canonical_isin in seen_today_isins:
                        continue
                    seen_today_isins.add(b.canonical_isin)
                    elig_list.append(b)

                elig_list.sort(key=lambda sig_item: sig_item.adapted_candidate.sort_key, reverse=True)  # type: ignore[union-attr]

                # Track open + pending risk/exposure/cluster/sector across this batch so overlapping orders never bypass caps
                open_heat_r = sum(
                    max(0.0, t.entry_price - t.active_stop) * t.remaining_shares for t in ledger.open_trades.values()
                ) + sum(
                    max(0.0, o.limit_price - o.stop_price) * o.ordered_quantity for o in ledger.pending_orders.values()
                )
                gross_exp_r = sum(
                    t.remaining_shares * today_raw_closes.get(t.symbol, t.last_clean_mark_price or t.entry_price)
                    for t in ledger.open_trades.values()
                ) + sum(o.limit_price * o.ordered_quantity for o in ledger.pending_orders.values())
                open_and_pend_cnt = len(ledger.open_trades) + len(ledger.pending_orders)
                rem_free_cash = ledger.free_cash

                sector_exp_map: Dict[str, float] = {}
                ind_cnt_map: Dict[str, int] = {}
                for t in ledger.open_trades.values():
                    sec_t = getattr(t, "sector", None) or "General"
                    ind_t = getattr(t, "industry", None) or "General"
                    mv_t = t.remaining_shares * today_raw_closes.get(t.symbol, t.last_clean_mark_price or t.entry_price)
                    sector_exp_map[sec_t] = sector_exp_map.get(sec_t, 0.0) + mv_t
                    ind_cnt_map[ind_t] = ind_cnt_map.get(ind_t, 0) + 1
                for o in ledger.pending_orders.values():
                    sec_o = getattr(o, "sector", None) or "General"
                    ind_o = getattr(o, "industry", None) or "General"
                    sector_exp_map[sec_o] = sector_exp_map.get(sec_o, 0.0) + o.limit_price * o.ordered_quantity
                    ind_cnt_map[ind_o] = ind_cnt_map.get(ind_o, 0) + 1

                daily_risk_rem_r: Optional[float] = (
                    (eq_now * env.daily_new_risk_budget_pct / 100.0) if env is not None else None
                )

                for b in elig_list:
                    ac = b.adapted_candidate
                    assert ac is not None
                    exec_dt = b.next_session_date or next_d
                    bt_prev = raw_bar_lookup.get(b.canonical_isin, {}).get(d)
                    adv20_sh = bt_prev[5] if bt_prev is not None else (ac.adto_20 / max(1.0, ac.sim_entry))

                    if env is not None:
                        is_exc = bool(getattr(ac, "is_exceptional", False))
                        sz_dec = AdaptivePositionSizer.size_position(
                            equity=eq_now,
                            free_cash=rem_free_cash,
                            open_positions_and_pending_count=open_and_pend_cnt,
                            open_heat_rupees=open_heat_r,
                            gross_exposure_rupees=gross_exp_r,
                            entry_price=ac.sim_entry,
                            stop_price=ac.stop_loss,
                            adv20_shares=adv20_sh,
                            snapshot=snap_alloc,
                            single_stock_max_pct=(
                                env.max_single_stock_exceptional_pct if is_exc else env.max_single_stock_capital_pct
                            ),
                            min_cash_reserve_pct=env.min_cash_reserve_pct,
                            daily_new_risk_remaining_rupees=daily_risk_rem_r,
                            committed_sector_exposure_rupees=sector_exp_map.get(ac.sector or "General", 0.0),
                            max_sector_capital_pct=env.max_sector_capital_pct,
                            committed_industry_count=ind_cnt_map.get(ac.industry or "General", 0),
                            max_industry_cluster_positions=env.max_industry_cluster_positions,
                            adto20_rupees=ac.adto_20,
                            max_adto_participation_pct=env.max_adto_participation_pct,
                        )
                    else:
                        sz_dec = AdaptivePositionSizer.size_position(
                            equity=eq_now,
                            free_cash=rem_free_cash,
                            open_positions_and_pending_count=open_and_pend_cnt,
                            open_heat_rupees=open_heat_r,
                            gross_exposure_rupees=gross_exp_r,
                            entry_price=ac.sim_entry,
                            stop_price=ac.stop_loss,
                            adv20_shares=adv20_sh,
                            snapshot=snap_alloc,
                        )
                    if not sz_dec.approved or sz_dec.shares <= 0:
                        b.trade_execution_status = f"SKIPPED_ADAPTIVE_{sz_dec.rejection_reason}"
                        if "DEFENSIVE" in (sz_dec.rejection_reason or "") or "REDUCED" in (sz_dec.rejection_reason or ""):
                            skipped_defensive_risk_count += 1
                        continue

                    fees_est = fee_engine.calculate_charges(
                        b.canonical_isin, exec_dt, sz_dec.shares, ac.sim_entry, "BUY", mutate_accumulators=False
                    ).total_charges
                    total_reserve = sz_dec.shares * ac.sim_entry + fees_est
                    if total_reserve > rem_free_cash:
                        b.trade_execution_status = "SKIPPED_ADAPTIVE_CASH_RESERVE"
                        continue

                    order_seq += 1
                    oid = f"ORD_{strategy_name}_{b.canonical_isin}_{exec_dt.strftime('%Y%m%d')}_{order_seq:05d}"
                    exec_sched = self.calendar.get_session_schedule(exec_dt)
                    sub_dt = datetime.combine(exec_dt, exec_sched.t_pre_market if exec_sched else time(8, 45), tzinfo=IST)
                    custody = (
                        OrderCustody.BROKER_OMS
                        if ac.order_class == OrderClass.CLASS_A_STOP_LIMIT
                        else OrderCustody.EXCHANGE_BOOK
                    )
                    sim_ord = SimulatedOrder(
                        order_id=oid,
                        symbol=b.canonical_isin,
                        setup_id=ac.setup_id,
                        side=OrderSide.BUY,
                        order_class=ac.order_class,
                        custody=custody,
                        ordered_quantity=sz_dec.shares,
                        trigger_price=ac.trigger_price,
                        limit_price=ac.sim_entry,
                        stop_price=ac.stop_loss,
                        target_2r_price=ac.sim_entry + 2.0 * (ac.sim_entry - ac.stop_loss),
                        tick_size=ac.tick_size,
                        created_date=d,
                        decision_timestamp=eod_dt,
                        submission_timestamp=sub_dt,
                        status=OrderLifecycleStatus.PENDING,
                        regime_at_entry=l1_label,
                        setup_archetype=strategy_name,
                        sector=ac.sector,
                        industry=ac.industry,
                    )
                    ledger.reserve_for_order(sim_ord, fees_est)
                    rem_free_cash -= total_reserve
                    open_heat_r += sz_dec.actual_rupee_risk
                    if daily_risk_rem_r is not None:
                        daily_risk_rem_r = max(0.0, daily_risk_rem_r - sz_dec.actual_rupee_risk)
                    gross_exp_r += sz_dec.shares * ac.sim_entry
                    open_and_pend_cnt += 1
                    sec_o = ac.sector or "General"
                    ind_o = ac.industry or "General"
                    sector_exp_map[sec_o] = sector_exp_map.get(sec_o, 0.0) + sz_dec.shares * ac.sim_entry
                    ind_cnt_map[ind_o] = ind_cnt_map.get(ind_o, 0) + 1
                    order_to_signal[oid] = b
                    order_meta[oid] = {
                        "is_early_stop_limit": (b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT"),
                        "rolling_tier": sz_dec.active_tier_name,
                    }
                    b.trade_execution_status = f"ORDER_SUBMITTED_FOR_{exec_dt.isoformat()}"

        # Finalize trade enrichment
        all_closed = list(ledger.closed_trades)
        open_list = list(ledger.open_trades.values())
        all_sim_trades = all_closed + open_list
        last_dt = eval_dates[-1]

        evaluated_trades: List[EvaluatedTradeRecord] = []
        for trd in all_sim_trades:
            isin = trd.symbol
            meta = self.bundle.securities[isin]
            sig = trade_to_signal.get(trd.trade_id)
            tmeta = trade_meta.get(trd.trade_id, {})
            ticker_sym = sig.symbol if sig else meta.current_symbol

            is_closed = len(trd.exit_tranches) > 0 and trd.remaining_shares == 0
            exit_dt = trd.exit_tranches[-1].exit_date if trd.exit_tranches else None
            total_exit_sh = sum(tc.shares for tc in trd.exit_tranches)
            exit_px_w = (
                round(sum(tc.shares * tc.exit_price for tc in trd.exit_tranches) / float(total_exit_sh), 4)
                if total_exit_sh > 0
                else None
            )
            exit_reason = trd.exit_tranches[-1].exit_reason if trd.exit_tranches else "OPEN_AT_PERIOD_END"

            exc = excursion_tracker.get(trd.trade_id)
            if exc and exc["risk_adj"] > 0 and exc["entry_adj"] > 0:
                mfe_r = round((exc["max_high"] - exc["entry_adj"]) / exc["risk_adj"], 4)
                mae_r = round((exc["min_low"] - exc["entry_adj"]) / exc["risk_adj"], 4)
                mfe_pct = round(((exc["max_high"] - exc["entry_adj"]) / exc["entry_adj"]) * 100.0, 2)
                mae_pct = round(((exc["min_low"] - exc["entry_adj"]) / exc["entry_adj"]) * 100.0, 2)
            else:
                mfe_r = mae_r = mfe_pct = mae_pct = 0.0

            end_for_hold = exit_dt if is_closed and exit_dt else last_dt
            hold_days = max(1, len(self.calendar.get_trading_days(trd.entry_date, end_for_hold)))
            fees_trd = round(
                trd.total_buy_fees + sum(tc.sell_turnover_fee + tc.dp_fee_debited for tc in trd.exit_tranches), 2
            )
            dp_trd = round(sum(tc.dp_fee_debited for tc in trd.exit_tranches), 2)

            last_mark = raw_close_lookup.get(isin, {}).get(last_dt, trd.last_clean_mark_price or trd.entry_price)
            mtm_pnl = trd.realized_net_pnl + (
                (trd.remaining_shares * last_mark - trd.remaining_cost_basis) if trd.remaining_shares > 0 else 0.0
            )
            risk_per_sh = max(0.01, trd.entry_price - trd.initial_stop)
            r_mult = trd.realized_r_multiple if is_closed else (
                round(mtm_pnl / trd.r_total, 4) if trd.r_total > 0 else 0.0
            )

            ts_obj = trailing_states.get(trd.trade_id)
            stop_adjs = list(ts_obj.stop_adjustments) if ts_obj is not None else []
            tgt_adjs = list(tmeta.get("target_adjustments", []))
            gtt_st = (
                gtt_reconciler.bindings[trd.trade_id].sync_state.value
                if (gtt_reconciler is not None and trd.trade_id in gtt_reconciler.bindings)
                else "NOT_APPLICABLE"
            )
            partial_tc = next(
                (tc for tc in trd.exit_tranches if ("PARTIAL" in tc.exit_reason or "TARGET_2R" in tc.exit_reason)),
                None,
            )
            p_hit_dt = (
                ts_obj.partial_target_hit_date
                if (ts_obj is not None and ts_obj.partial_booked)
                else (partial_tc.exit_date if partial_tc is not None else None)
            )
            p_exit_px = (
                ts_obj.partial_exit_price
                if (ts_obj is not None and ts_obj.partial_booked)
                else (partial_tc.exit_price if partial_tc is not None else None)
            )
            p_qty = (
                ts_obj.partial_qty_booked
                if (ts_obj is not None and ts_obj.partial_booked)
                else (partial_tc.shares if partial_tc is not None else 0)
            )
            p_pct = (
                ts_obj.partial_pct_booked
                if (ts_obj is not None and ts_obj.partial_booked)
                else (
                    round((partial_tc.shares / float(trd.initial_shares)) * 100.0, 2)
                    if (partial_tc is not None and trd.initial_shares > 0)
                    else 0.0
                )
            )
            p_reason = (
                ts_obj.partial_exit_reason
                if (ts_obj is not None and ts_obj.partial_booked)
                else (partial_tc.exit_reason if partial_tc is not None else "")
            )
            p_pnl = (
                ts_obj.partial_realized_pnl
                if (ts_obj is not None and ts_obj.partial_booked)
                else (partial_tc.net_pnl if partial_tc is not None else 0.0)
            )
            s_before_p = ts_obj.stop_before_partial if (ts_obj is not None and ts_obj.partial_booked) else None
            s_after_p = ts_obj.stop_after_partial if (ts_obj is not None and ts_obj.partial_booked) else None
            hwm_px = (
                round(ts_obj.highest_high_since_entry, 4)
                if ts_obj is not None
                else (round(exc["max_high"], 4) if exc else round(trd.entry_price, 4))
            )
            fin_dt = exit_dt if is_closed else None
            fin_px = trd.exit_tranches[-1].exit_price if (is_closed and trd.exit_tranches) else None
            fin_qty = trd.exit_tranches[-1].shares if (is_closed and trd.exit_tranches) else 0
            all_tags = list(trade_exec_tags.get(trd.trade_id, []))
            if ts_obj is not None:
                for etg in ts_obj.execution_tags:
                    if etg not in all_tags:
                        all_tags.append(etg)

            ev_trd = EvaluatedTradeRecord(
                trade_id=trd.trade_id,
                strategy=strategy_name,
                canonical_isin=isin,
                symbol=ticker_sym,
                company_name=meta.company_name,
                entry_date=trd.entry_date,
                exit_date=exit_dt,
                is_closed=is_closed,
                initial_shares=trd.initial_shares,
                remaining_shares=trd.remaining_shares,
                entry_price=round(trd.entry_price, 4),
                initial_stop=round(trd.initial_stop, 4),
                risk_per_share=round(risk_per_sh, 4),
                exit_price_weighted=exit_px_w,
                realized_net_pnl=round(trd.realized_net_pnl, 2),
                mtm_total_pnl=round(mtm_pnl, 2),
                r_multiple=round(r_mult, 4),
                mfe_r=mfe_r,
                mae_r=mae_r,
                mfe_pct=mfe_pct,
                mae_pct=mae_pct,
                hold_days=hold_days,
                total_fees=fees_trd,
                dp_charges=dp_trd,
                level1_regime_at_entry=exc["l1_regime"] if exc else trd.regime_at_entry,
                execution_classification=(
                    trd.exit_tranches[-1].execution_classification.value
                    if trd.exit_tranches
                    else ExecutionClassification.ASSUMED_SIMULATION_FILL.value
                ),
                exit_reason=exit_reason,
                signal_id=sig.signal_id if sig else "",
                variant=self.variant.value,
                signal_mode=str(tmeta.get("signal_mode", "POST_EOD_CONFIRMED")),
                breakout_date=tmeta.get("breakout_date"),
                signal_decision_date=tmeta.get("signal_decision_date"),
                pivot_price=tmeta.get("pivot_price"),
                trigger_price=tmeta.get("trigger_price"),
                max_chase_limit=tmeta.get("max_chase_limit"),
                entry_delay_sessions=int(tmeta.get("entry_delay_sessions", 1)),
                entry_slippage_from_trigger=float(tmeta.get("entry_slippage_from_trigger", 0.0)),
                chase_above_pivot_pct=float(tmeta.get("chase_above_pivot_pct", 0.0)),
                initial_target_price=tmeta.get("initial_target_price"),
                initial_target_pct=tmeta.get("initial_target_pct"),
                initial_target_r=tmeta.get("initial_target_r"),
                target_rationale=str(tmeta.get("target_rationale", "")),
                rupee_risk=float(tmeta.get("rupee_risk", 0.0)),
                rolling_tier_at_entry=str(tmeta.get("rolling_tier_at_entry", "FIXED_BASELINE")),
                stop_adjustments=stop_adjs,
                target_adjustments=tgt_adjs,
                gtt_sync_status=gtt_st,
                target_calculation=str(tmeta.get("target_calculation", "")),
                profit_lock_floor_price=tmeta.get("profit_lock_floor_price"),
                s_net_be_price=tmeta.get("s_net_be_price"),
                partial_target_hit_date=p_hit_dt,
                partial_exit_price=p_exit_px,
                partial_qty_booked=p_qty,
                partial_pct_booked=p_pct,
                partial_exit_reason=p_reason,
                partial_realized_pnl=round(p_pnl, 2),
                stop_before_partial=s_before_p,
                stop_after_partial=s_after_p,
                highest_price_since_entry=hwm_px,
                final_exit_date=fin_dt,
                final_exit_price=fin_px,
                final_exit_qty=fin_qty,
                final_exit_reason=exit_reason,
                execution_tags=all_tags,
                tranches=list(trd.exit_tranches),
            )
            evaluated_trades.append(ev_trd)

            if sig is not None:
                sig.exit_date = exit_dt
                sig.exit_price = exit_px_w
                sig.trade_pnl = ev_trd.realized_net_pnl if is_closed else ev_trd.mtm_total_pnl
                sig.r_multiple = ev_trd.r_multiple
                sig.mfe_r = ev_trd.mfe_r
                sig.mae_r = ev_trd.mae_r
                sig.hold_days = ev_trd.hold_days
                sig.trade_execution_status = "CLOSED_TRADE" if is_closed else "OPEN_AT_PERIOD_END"

        open_fees = sum(
            t.total_buy_fees + sum(tr.sell_turnover_fee + tr.dp_fee_debited for tr in t.exit_tranches)
            for t in open_list
        )
        open_dp = sum(sum(tr.dp_fee_debited for tr in t.exit_tranches) for t in open_list)

        overall = MetricsCalculator.compute_summary(
            period_name=f"{eval_dates[0].isoformat()}_to_{eval_dates[-1].isoformat()}",
            equity_curve=equity_curve,
            closed_trades=all_closed,
            initial_equity_override=self.initial_equity,
            risk_free_rate_annual=cfg.risk_free_rate_annual,
            annualization_days=cfg.annualization_days,
            open_trades_at_end=len(open_list),
            additional_fees=open_fees,
            additional_dp=open_dp,
            settled_ca_cash_pnl=ledger.settled_ca_cash_pnl,
        )

        yearly_summaries: Dict[str, PerformanceSummary] = {}
        for yr in sorted({r.session_date.year for r in equity_curve}):
            sub_eq = [r for r in equity_curve if r.session_date.year == yr]
            sub_tr = [t for t in all_closed if t.exit_tranches and t.exit_tranches[-1].exit_date.year == yr]
            prev_yr_eq = [r for r in equity_curve if r.session_date.year < yr]
            init_yr = prev_yr_eq[-1].e_net_liquidation if prev_yr_eq else self.initial_equity
            yr_open_cnt = sub_eq[-1].open_positions_count if sub_eq else 0
            yr_fees = 0.0
            yr_dp = 0.0
            yr_carry_in = 0
            for t in all_sim_trades:
                if t.entry_date.year == yr:
                    yr_fees += t.total_buy_fees
                for tr in t.exit_tranches:
                    if tr.exit_date.year == yr:
                        yr_fees += tr.sell_turnover_fee + tr.dp_fee_debited
                        yr_dp += tr.dp_fee_debited
                if t.entry_date.year < yr and (
                    not t.exit_tranches or t.remaining_shares > 0 or t.exit_tranches[-1].exit_date.year >= yr
                ):
                    yr_carry_in += 1
            yr_ca_pnl = round(
                sum(
                    rec.realized_pnl
                    for rec in ledger.receivables.values()
                    if rec.settled and ((rec.payout_date.year if rec.payout_date else rec.ex_date.year) == yr)
                ),
                2,
            )
            yearly_summaries[str(yr)] = MetricsCalculator.compute_summary(
                period_name=str(yr),
                equity_curve=sub_eq,
                closed_trades=sub_tr,
                initial_equity_override=init_yr,
                risk_free_rate_annual=cfg.risk_free_rate_annual,
                annualization_days=cfg.annualization_days,
                open_trades_at_end=yr_open_cnt,
                override_fees_paid=yr_fees,
                override_dp_charges=yr_dp,
                cross_year_carry_in_trades=yr_carry_in,
                settled_ca_cash_pnl=yr_ca_pnl,
            )

        verified_fills = sum(1 for e in audit.events if e.execution_classification == ExecutionClassification.VERIFIED_FILL)
        assumed_fills = sum(1 for e in audit.events if e.execution_classification == ExecutionClassification.ASSUMED_SIMULATION_FILL)

        avg_delay = (
            round(sum(t.entry_delay_sessions for t in evaluated_trades) / float(len(evaluated_trades)), 2)
            if evaluated_trades
            else None
        )
        avg_chase = (
            round(sum(t.chase_above_pivot_pct for t in evaluated_trades) / float(len(evaluated_trades)), 2)
            if evaluated_trades
            else None
        )
        avg_exp = (
            round(
                sum((r.active_holdings_value / max(1.0, r.e_net_liquidation)) * 100.0 for r in equity_curve)
                / float(len(equity_curve)),
                2,
            )
            if equity_curve
            else None
        )
        max_sim_pos = max((r.open_positions_count for r in equity_curve), default=0)
        avg_dep_inr = (
            round(sum(r.active_holdings_value for r in equity_curve) / float(len(equity_curve)), 2)
            if equity_curve
            else 0.0
        )
        skip_reason_counts: Dict[str, int] = {}
        for b in all_strat_signals:
            st = b.trade_execution_status
            if st.startswith("SKIPPED_") or st.startswith("UNFILLED_"):
                skip_reason_counts[st] = skip_reason_counts.get(st, 0) + 1

        trailing_lbl = (
            self.imp_cfg.trailing_stop.method.value
            if use_trailing
            else TrailingStopMethod.FIXED_2R_EMA20_BASELINE.value
        )

        disclosures = [
            f"Isolated Strategy Portfolio ({strategy_name}, Variant={self.variant.value}): Initial Equity = ₹{self.initial_equity:,.2f}.",
            "Regime Mode: REGIME_GATE_DISABLED_REDUCED_SIZING ablation (Level-1 NIFTY_50/NIFTY_500 posture; Level-2 PIT Nifty 500 breadth unavailable).",
            "Daily-Bar Earlier Entry Limitation: Pre-breakout stop-limit orders approximate intraday execution without intraday tick sequence or live volume surge confirmation.",
            "Execution Basis: Raw unadjusted exchange OHLCV with causal PIT corporate actions; all fills are ASSUMED_SIMULATION_FILL (verified fills = 0).",
        ]
        if self._universe_audit is not None:
            disclosures.extend(self._universe_audit.disclosures)

        return StrategySimulationResult(
            strategy=strategy_name,
            config=cfg,
            equity_curve=equity_curve,
            level1_regimes_by_date=l1_by_date,
            trades=evaluated_trades,
            raw_simulated_trades=all_sim_trades,
            linked_breakouts=all_strat_signals,
            overall_summary=overall,
            yearly_summaries=yearly_summaries,
            verified_fill_count=verified_fills,
            assumed_fill_count=assumed_fills,
            ca_events_executed=ca_events_executed,
            disclosures=disclosures,
            variant=self.variant.value,
            trailing_method=trailing_lbl,
            skipped_max_chase_count=skipped_max_chase_count,
            skipped_defensive_risk_count=skipped_defensive_risk_count,
            skipped_ambiguous_daily_bar_count=skipped_ambiguous_daily_bar_count,
            skipped_chartink_quality_count=skipped_chartink_quality_count,
            skipped_v7_quality_count=skipped_v7_quality_count,
            skipped_v7_sl_fill_count=skipped_v7_sl_fill_count,
            skipped_universe_count=skipped_universe_count,
            skipped_v8_quality_count=skipped_v8_quality_count,
            skipped_v9_downtrend_count=skipped_v9_downtrend_count,
            skipped_v9_uptrend_quality_count=skipped_v9_uptrend_quality_count,
            skipped_v9_sideways_cooldown_count=skipped_v9_sideways_cooldown_count,
            daily_bar_close_exceeded_chase_fills=daily_bar_close_exceeded_chase_fills,
            rolling_tier_transitions=list(tracker.tier_history) if (tracker is not None and use_adaptive_sizing) else [],
            gtt_audit_log=list(gtt_reconciler.audit_log) if gtt_reconciler is not None else [],
            avg_entry_delay_sessions=avg_delay,
            avg_chase_above_pivot_pct=avg_chase,
            avg_exposure_pct=avg_exp,
            max_simultaneous_positions=max_sim_pos,
            avg_deployed_capital_rupees=avg_dep_inr,
            skip_reason_counts=dict(sorted(skip_reason_counts.items())),
            controlled_risk_envelope=(asdict(env) if env is not None else None),
            ambiguous_events=ambiguous_events,
            universe_audit=self._universe_audit,
        )
