"""Domain models, enums, configurations, and exceptions for Milestone 7 Backtesting Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


# =============================================================================
# Authoritative Multi-Dimensional Order & Execution State Enums (§4.1.1)
# =============================================================================


class OrderLifecycleStatus(str, Enum):
    SUBMITTED = "SUBMITTED"
    PENDING = "PENDING"
    TRIGGERED = "TRIGGERED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


class ExecutionClassification(str, Enum):
    VERIFIED_FILL = "VERIFIED_FILL"
    ASSUMED_SIMULATION_FILL = "ASSUMED_SIMULATION_FILL"
    UNPROVEN_UNFILLED = "UNPROVEN_UNFILLED"
    DATA_ANOMALY_HALT = "DATA_ANOMALY_HALT"
    VERIFIED_INTRADAY_SEQUENCE = "VERIFIED_INTRADAY_SEQUENCE"


class TradePnlState(str, Enum):
    OPEN = "OPEN"
    CLOSED_PROFIT = "CLOSED_PROFIT"
    CLOSED_LOSS = "CLOSED_LOSS"
    CLOSED_BREAKEVEN = "CLOSED_BREAKEVEN"


class OrderClass(str, Enum):
    CLASS_A_STOP_LIMIT = "CLASS_A_STOP_LIMIT"
    CLASS_B_BUY_LIMIT = "CLASS_B_BUY_LIMIT"


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderCustody(str, Enum):
    EXCHANGE_BOOK = "EXCHANGE_BOOK"
    BROKER_OMS = "BROKER_OMS"


class SimulationMode(str, Enum):
    MODE_A_EXPLORATORY = "MODE_A_EXPLORATORY"
    MODE_B_FORWARD_CAUSAL = "MODE_B_FORWARD_CAUSAL"


class ClassAPricingPolicy(str, Enum):
    LIMIT_CEILING = "LIMIT_CEILING"
    AUCTION_PROXY = "AUCTION_PROXY"


class SameSessionRatchetPolicy(str, Enum):
    CONSERVATIVE_EXIT = "CONSERVATIVE_EXIT"
    HOLD_OPTIMISTIC = "HOLD_OPTIMISTIC"


class BrokerOMSCAHandling(str, Enum):
    AUTO_CANCEL_EX_DATE = "AUTO_CANCEL_EX_DATE"
    CANCEL_AND_RESUBMIT_REBASED = "CANCEL_AND_RESUBMIT_REBASED"


class CASExitRouting(str, Enum):
    ROLLOVER_NEXT_OPEN = "ROLLOVER_NEXT_OPEN"
    ROUTE_CAS_AUCTION = "ROUTE_CAS_AUCTION"


class FeeSlabMode(str, Enum):
    SLAB_TIER1_RETAIL_PROXY = "SLAB_TIER1_RETAIL_PROXY"
    BROKER_SLAB_EXACT = "BROKER_SLAB_EXACT"
    SLAB_SENSITIVITY_ENVELOPE = "SLAB_SENSITIVITY_ENVELOPE"
    SLAB_6_FLOOR = "SLAB_6_FLOOR"


class EMA20ExitVariant(str, Enum):
    BASELINE_SINGLE_CLOSE = "BASELINE_SINGLE_CLOSE"
    EMA20_FILTERED_VARIANT = "EMA20_FILTERED_VARIANT"


class UniverseScope(str, Enum):
    ALL_NSE_EQ_PIT = "ALL_NSE_EQ_PIT"
    NIFTY_500_PIT_ONLY = "NIFTY_500_PIT_ONLY"
    CONSTRUCTED_RESEARCH_UNIVERSE = "CONSTRUCTED_RESEARCH_UNIVERSE"


class PriceBasisMode(str, Enum):
    RAW_UNADJUSTED_WITH_PIT_CA = "RAW_UNADJUSTED_WITH_PIT_CA"
    RETROSPECTIVELY_ADJUSTED_OHLCV_EXPLORATORY = "RETROSPECTIVELY_ADJUSTED_OHLCV_EXPLORATORY"


class AblationMode(str, Enum):
    NONE = "NONE"
    CAPITAL_THROTTLE_DISABLED = "CAPITAL_THROTTLE_DISABLED"
    REGIME_GATE_DISABLED_ZERO_SIZING = "REGIME_GATE_DISABLED_ZERO_SIZING"
    REGIME_GATE_DISABLED_REDUCED_SIZING = "REGIME_GATE_DISABLED_REDUCED_SIZING"
    UPTREND_LOCKED_BENCHMARK = "UPTREND_LOCKED_BENCHMARK"


class SPOSCategory(str, Enum):
    SPOS_IPO = "SPOS_IPO"
    SPOS_RELISTED = "SPOS_RELISTED"
    SPOS_RESTRUCTURING = "SPOS_RESTRUCTURING"
    SPOS_IC_IHC = "SPOS_IC_IHC"


class RatchetState(str, Enum):
    INITIAL_STOP_ACTIVE = "INITIAL_STOP_ACTIVE"
    TARGET_REACHED = "TARGET_REACHED"
    PARTIAL_EXIT_EXECUTED = "PARTIAL_EXIT_EXECUTED"
    REMAINING_STOP_RATCHETED = "REMAINING_STOP_RATCHETED"
    RATCHETED_STOP_TRIGGERED = "RATCHETED_STOP_TRIGGERED"


class CorporateActionType(str, Enum):
    BONUS = "BONUS"
    SPLIT = "SPLIT"
    REVERSE_SPLIT = "REVERSE_SPLIT"
    CASH_DIVIDEND = "CASH_DIVIDEND"
    UNSUPPORTED_RESTRUCTURING = "UNSUPPORTED_RESTRUCTURING"


class PreOpenOrderKind(str, Enum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


# =============================================================================
# Exceptions
# =============================================================================


class DataIntegrityAbortError(Exception):
    """Raised in Mode B when fatal OHLCV / metadata integrity defects occur."""


class CausalAuditViolationError(Exception):
    """Raised when Mode 2 causal temporal invariants are violated."""


class InvalidEquityConfigurationError(Exception):
    """Raised when initial equity E_0 <= 0 or invalid configuration is passed."""


class InvalidPostRoundingHierarchyError(Exception):
    """Raised when post-tick-rounding hierarchy S_initial < P_trigger <= P_limit fails."""


# =============================================================================
# Calendar & Session Schedules
# =============================================================================


@dataclass(frozen=True)
class SessionSchedule:
    session_date: date
    schedule_name: str
    is_trading_day: bool
    is_confirmed: bool
    is_special: bool
    t_pre_market: time
    t_pre_open_start: time
    t_mkt_limit_end: time
    t_limit_only_end: Optional[time]
    random_close_start: time
    random_close_end: time
    t_match_start: time
    t_match_end: time
    t_cont_open: time
    t_cont_close: time
    t_close_end: time
    t_eod: time
    windows: Tuple[Tuple[time, time], ...] = ()
    pcas_suspended: bool = False


@dataclass(frozen=True)
class CASSchedule:
    session_date: date
    is_cas_applicable: bool
    regime_name: str
    t_cts_cutoff: time
    t_ref_end: Optional[time]
    t_entry_mkt_lim_start: Optional[time]
    t_entry_mkt_lim_end: Optional[time]
    t_entry_lim_only_end: Optional[time]
    random_close_start: Optional[time]
    random_close_end: Optional[time]
    t_match_start: Optional[time]
    t_match_end: Optional[time]
    t_post_close_start: Optional[time]
    t_post_close_end: Optional[time]
    carry_forward_limits: bool
    carry_forward_icebergs: bool
    drop_stop_loss: bool = True
    band_pct: float = 3.0


@dataclass(frozen=True)
class PCASWindow:
    batch_index: int
    entry_start: time
    entry_end: time
    random_close_start: time
    random_close_end: time
    match_start: time
    match_end: time


@dataclass(frozen=True)
class PCASSchedule:
    session_date: date
    symbol: str
    windows: Tuple[PCASWindow, ...]
    is_fallback_assumption: bool
    is_suspended: bool = False
    warning_code: Optional[str] = None


@dataclass(frozen=True)
class SPOSSchedule:
    session_date: date
    category: SPOSCategory
    t_entry_start: time = time(9, 0)
    t_entry_end: time = time(9, 45)
    random_close_start: time = time(9, 35)
    random_close_end: time = time(9, 45)
    t_match_start: time = time(9, 45)
    t_match_end: time = time(9, 55)
    t_buffer_start: time = time(9, 55)
    t_buffer_end: time = time(10, 0)
    t_cont_open: time = time(10, 0)
    allows_market_orders: bool = False
    has_price_bands: bool = True


# =============================================================================
# Configuration
# =============================================================================


@dataclass(frozen=True)
class BacktestConfig:
    initial_equity: float = 500000.0
    simulation_mode: SimulationMode = SimulationMode.MODE_A_EXPLORATORY
    class_a_pricing: ClassAPricingPolicy = ClassAPricingPolicy.LIMIT_CEILING
    class_b_below_limit_auction_pct: float = 0.02  # 2.00% ADV20 baseline
    class_b_at_limit_auction_pct: float = 0.005  # 0.50% ADV20 heuristic
    same_session_ratchet_policy: SameSessionRatchetPolicy = SameSessionRatchetPolicy.CONSERVATIVE_EXIT
    broker_oms_ca_policy: BrokerOMSCAHandling = BrokerOMSCAHandling.AUTO_CANCEL_EX_DATE
    cancel_oms_on_cash_dividend: bool = False
    cas_exit_routing: CASExitRouting = CASExitRouting.ROLLOVER_NEXT_OPEN
    fee_slab_mode: FeeSlabMode = FeeSlabMode.SLAB_TIER1_RETAIL_PROXY
    ema20_exit_variant: EMA20ExitVariant = EMA20ExitVariant.BASELINE_SINGLE_CLOSE
    universe_scope: UniverseScope = UniverseScope.ALL_NSE_EQ_PIT
    ablation_mode: AblationMode = AblationMode.NONE
    risk_free_rate_annual: float = 0.0650
    max_illiquidity_quarantine_days: int = 10
    entry_adv20_cap_pct: float = 0.02
    exit_adv20_cap_pct: float = 0.10
    cas_exit_adv20_cap_pct: float = 0.10
    dp_charge_total: float = 15.34
    historical_pre_oct2024_dp_charge: Optional[float] = None  # If set (e.g. 15.93), applies pre-2024-10-01
    round_fees_per_side: bool = True
    brokerage_pct: float = 0.0
    annualization_days: int = 252
    enforce_circuit_replay: bool = False
    require_verified_pcas_in_mode_b: bool = True
    price_basis_mode: Optional[PriceBasisMode] = None
    require_pit_universe_for_pit_scope: bool = True

    def __post_init__(self) -> None:
        if self.initial_equity <= 0.0:
            raise InvalidEquityConfigurationError(
                f"Initial equity E_0 must be strictly positive, got {self.initial_equity}"
            )


# =============================================================================
# Domain Records (Corporate Actions, Audit, Orders, Positions, Equity, Metrics)
# =============================================================================


@dataclass(frozen=True)
class CorporateActionEvent:
    symbol: str
    action_type: CorporateActionType
    ex_date: date
    cum_date: date
    announcement_ts: Optional[datetime] = None
    payout_date: Optional[date] = None
    bonus_x: float = 0.0  # X in X:Y
    bonus_y: float = 1.0  # Y in X:Y
    split_new: float = 1.0  # N_new
    split_old: float = 1.0  # N_old
    dividend_per_share: float = 0.0
    fractional_settlement_price: Optional[float] = None
    notes: str = ""

    @property
    def multiplier(self) -> float:
        if self.action_type == CorporateActionType.BONUS:
            return (self.bonus_y + self.bonus_x) / self.bonus_y
        if self.action_type in (CorporateActionType.SPLIT, CorporateActionType.REVERSE_SPLIT):
            return self.split_new / self.split_old
        return 1.0


@dataclass
class FractionalReceivable:
    receivable_id: str
    symbol: str
    ex_date: date
    payout_date: Optional[date]
    fractional_shares: float
    allocated_cost_basis: float
    current_mark_value: float
    source_type: str = "FRACTIONAL_SHARE"  # or "CASH_DIVIDEND"
    settled: bool = False
    payout_amount: float = 0.0
    realized_pnl: float = 0.0


@dataclass
class QuarantinedHolding:
    symbol: str
    shares: int
    entry_price: float
    clean_mark_price: float
    cost_basis_total: float
    entry_fees: float
    quarantine_date: date
    reason_code: str
    consecutive_halted_days: int = 0
    resolved: bool = False

    @property
    def clean_market_value(self) -> float:
        return self.shares * self.clean_mark_price


@dataclass
class Mode2AuditEvent:
    event_sequence_id: int
    session_date: date
    order_id: str
    position_id: Optional[str]
    symbol: str
    order_status: OrderLifecycleStatus
    execution_classification: ExecutionClassification
    ordered_quantity: int
    filled_quantity: int
    execution_price: Optional[float]
    decision_timestamp: datetime
    submission_timestamp: Optional[datetime]
    execution_timestamp: Optional[datetime]
    terminal_state_timestamp: Optional[datetime]
    terminal_reason_code: Optional[str]
    notes: str = ""


@dataclass
class SimulatedOrder:
    order_id: str
    symbol: str
    setup_id: str
    side: OrderSide
    order_class: OrderClass
    custody: OrderCustody
    ordered_quantity: int
    trigger_price: float
    limit_price: float
    stop_price: float
    target_2r_price: float
    tick_size: float
    created_date: date
    decision_timestamp: datetime
    submission_timestamp: Optional[datetime] = None
    status: OrderLifecycleStatus = OrderLifecycleStatus.SUBMITTED
    filled_quantity: int = 0
    avg_fill_price: float = 0.0
    reserved_cash: float = 0.0
    estimated_buy_fees: float = 0.0
    actual_fees: float = 0.0
    regime_at_entry: str = "CONFIRMED_UPTREND"
    setup_archetype: str = "CONVENTIONAL_CONSOLIDATION"
    sector: str = "General"
    industry: str = "General"
    parent_order_id: Optional[str] = None
    is_emergency_exit: bool = False
    is_ema20_exit: bool = False
    is_unsupported_ca_exit: bool = False
    classification_tags: List[str] = field(default_factory=list)
    linked_position_id: Optional[str] = None

    @property
    def remaining_quantity(self) -> int:
        return max(0, self.ordered_quantity - self.filled_quantity)


@dataclass
class TrancheRecord:
    tranche_id: int
    trade_id: str
    symbol: str
    exit_date: date
    settlement_date: date
    shares: int
    exit_price: float
    gross_proceeds: float
    sell_turnover_fee: float
    dp_fee_debited: float
    allocated_cost_basis: float
    net_pnl: float
    tranche_r_multiple: float
    exit_reason: str
    execution_classification: ExecutionClassification


@dataclass
class SimulatedTrade:
    trade_id: str
    symbol: str
    setup_id: str
    setup_archetype: str
    regime_at_entry: str
    entry_date: date
    initial_shares: int
    remaining_shares: int
    entry_price: float
    initial_stop: float
    active_stop: float
    target_2r_price: float
    r_unit_fee: float
    r_total: float
    total_buy_fees: float
    total_entry_cost_basis: float
    remaining_cost_basis: float
    ratchet_state: RatchetState = RatchetState.INITIAL_STOP_ACTIVE
    pnl_state: TradePnlState = TradePnlState.OPEN
    consecutive_zero_fill_sessions: int = 0
    illiquid_exit_lock: bool = False
    consecutive_below_ema20: int = 0
    sector: str = "General"
    industry: str = "General"
    exit_tranches: List[TrancheRecord] = field(default_factory=list)
    last_clean_mark_price: float = 0.0
    quarantined: bool = False
    is_cas_eligible: bool = False
    is_spos_paused: bool = False
    is_pcas_migrated: bool = False
    tags: List[str] = field(default_factory=list)

    @property
    def realized_net_pnl(self) -> float:
        return sum(t.net_pnl for t in self.exit_tranches)

    @property
    def realized_r_multiple(self) -> float:
        if self.r_total <= 0.0:
            return 0.0
        return self.realized_net_pnl / self.r_total


@dataclass(frozen=True)
class DailyEquityRecord:
    session_date: date
    free_cash: float
    reserved_cash: float
    receivables: float
    active_holdings_value: float
    quarantined_value: float
    accrued_liabilities: float
    e_accounting: float
    e_net_liquidation: float
    e_cleaned: float
    regime: str
    open_positions_count: int
    daily_return: float
    drawdown_pct: float


@dataclass
class PerformanceSummary:
    period_name: str
    start_date: date
    end_date: date
    initial_equity: float
    terminal_equity: float
    total_return_pct: float
    cagr_pct: Optional[float]
    max_drawdown_pct: float
    sharpe_ratio: Optional[float]
    sortino_ratio: Optional[str]  # float formatted or "N/A"/"INF"
    total_closed_trades: int
    wins: int
    losses: int
    breakeven_trades: int
    win_rate_pct: Optional[float]
    profit_factor: Optional[str]
    expectancy_rupees: Optional[float]
    expectancy_r: Optional[float]
    avg_r_multiple: Optional[float]
    total_fees_paid: float  # All charges incl. brokerage + statutory turnover charges + DP charges
    total_dp_charges: float
    total_transaction_charges_excl_dp: float = 0.0
    fees_include_dp_charges: bool = True
    avg_capital_utilization_pct: float = 0.0  # Mean (holdings + reserved + receivables + quarantined) / equity
    max_capital_utilization_pct: float = 0.0
    avg_active_holdings_exposure_pct: float = 0.0  # Mean active_holdings_value / equity
    pct_days_invested: float = 0.0
    avg_open_positions: float = 0.0
    open_trades_at_period_end: int = 0
    cross_year_carry_in_trades: int = 0
    settled_ca_cash_pnl: float = 0.0


@dataclass
class BacktestResult:
    config: BacktestConfig
    equity_curve: List[DailyEquityRecord]
    trades: List[SimulatedTrade]
    audit_log: List[Mode2AuditEvent]
    overall_summary: PerformanceSummary
    period_summaries: Dict[str, PerformanceSummary]
    setup_attribution: Dict[str, Dict[str, Any]]
    regime_attribution: Dict[str, Dict[str, Any]]
    disclosures: List[str]
    warnings: List[str]
    cas_official_finalized_dates: List[date]
    ablation_label: str = "BASELINE"
    universe_quality: Dict[str, Any] = field(default_factory=dict)
    price_integrity: Dict[str, Any] = field(default_factory=dict)
    execution_quality: Dict[str, Any] = field(default_factory=dict)
    event_path_coverage: Dict[str, Any] = field(default_factory=dict)

