"""Domain models for Milestone 6: Portfolio Risk Budgeting, Market Perception, and Position Sizing Engine.

Establishes authoritative dataclasses, enums, and data structures for:
1. Follow-Through Day (FTD) lifecycle and status tracking (FTDPhase, FTDStatus, BenchmarkRallyState).
2. Individual benchmark posture and portfolio-level market regime classification.
3. Order types, lifecycle events, and executable order slips.
4. Position sizing outcomes, risk ceilings, and breach remediation policies.
5. Inviolable limit order constraints and Zerodha statutory fee structures.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class MarketRegime(str, Enum):
    """Authoritative 5-tier portfolio-level market regime state."""

    CONFIRMED_UPTREND = "CONFIRMED_UPTREND"
    UPTREND_UNDER_PRESSURE = "UPTREND_UNDER_PRESSURE"
    RALLY_ATTEMPT = "RALLY_ATTEMPT"
    MARKET_IN_CORRECTION = "MARKET_IN_CORRECTION"
    DEFENSIVE_PRESERVATION = "DEFENSIVE_PRESERVATION"


class BenchmarkPosture(str, Enum):
    """Individual benchmark posture evaluated independently for Nifty 50 and Nifty 500."""

    DATA_INVALID = "DATA_INVALID"
    DEFENSIVE_DISTRIBUTION = "DEFENSIVE_DISTRIBUTION"
    CORRECTION = "CORRECTION"
    RALLY_ATTEMPT = "RALLY_ATTEMPT"
    RALLY_ATTEMPT_STALE = "RALLY_ATTEMPT_STALE"
    PRESSURE = "PRESSURE"
    CONSTRUCTIVE_UPTREND = "CONSTRUCTIVE_UPTREND"


class FTDPhase(str, Enum):
    """Follow-Through Day (FTD) lifecycle phase."""

    NONE = "NONE"
    ACTIVE = "ACTIVE"
    MATURED = "MATURED"
    EXPIRED = "EXPIRED"
    INVALIDATED = "INVALIDATED"


@dataclass(frozen=True)
class FTDStatus:
    """Explicit FTD lifecycle tracking with strict type validation and state transitions."""

    phase: FTDPhase = FTDPhase.NONE
    ftd_session_index: Optional[int] = None
    ftd_low: Optional[float] = None
    consecutive_mature_sessions: int = 0

    @property
    def is_active(self) -> bool:
        """
        Evaluates active status. Strictly requires valid, non-None, positive, integer session and finite low.
        Fails closed to False if fields are malformed (Blocker 2).
        """
        if self.phase != FTDPhase.ACTIVE:
            return False
        if (
            self.ftd_session_index is None
            or not isinstance(self.ftd_session_index, int)
            or isinstance(self.ftd_session_index, bool)  # Python bool is subclass of int
            or self.ftd_session_index < 1
        ):
            return False
        if (
            self.ftd_low is None
            or not isinstance(self.ftd_low, (int, float))
            or isinstance(self.ftd_low, bool)
            or not math.isfinite(self.ftd_low)
            or self.ftd_low <= 0.0
        ):
            return False
        return True

    def update_lifecycle(
        self,
        current_session: int,
        current_low: float,
        close: float,
        ma20: float,
        ma50: float,
        ma200: float,
        distribution_days_25: int,
        config: Any,
    ) -> "FTDStatus":
        """
        Updates FTD lifecycle against current session price action and moving average stack.
        Evaluates Precedence 1 (Invalidation) > Precedence 2 (Maturity) > Precedence 3 (Expiry) > Retain Active.
        """
        # 0. Strict Input Validation on Price/MA Feeds & current_session
        numeric_inputs = [current_low, close, ma20, ma50, ma200]
        if any(x is None or not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x) or x <= 0.0 for x in numeric_inputs):
            return FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=self.ftd_session_index, ftd_low=self.ftd_low)

        if (
            current_session is None
            or not isinstance(current_session, int)
            or isinstance(current_session, bool)
            or current_session < 1
        ):
            return FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=self.ftd_session_index, ftd_low=self.ftd_low)

        # Blocker 2: Malformed ACTIVE record MUST transition to INVALIDATED (never remain ACTIVE)
        if self.phase == FTDPhase.ACTIVE:
            is_session_valid = (
                self.ftd_session_index is not None
                and isinstance(self.ftd_session_index, int)
                and not isinstance(self.ftd_session_index, bool)
                and self.ftd_session_index >= 1
            )
            is_low_valid = (
                self.ftd_low is not None
                and isinstance(self.ftd_low, (int, float))
                and not isinstance(self.ftd_low, bool)
                and math.isfinite(self.ftd_low)
                and self.ftd_low > 0.0
            )
            if not is_session_valid or not is_low_valid:
                return FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=None, ftd_low=None)

        if not self.is_active:
            return self

        # PRECEDENCE 1: Invalidation (Price Breakdown below locked low OR DD Saturation)
        if current_low < self.ftd_low or distribution_days_25 >= config.dd_defensive_threshold:
            return FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=self.ftd_session_index, ftd_low=self.ftd_low)

        # PRECEDENCE 2: Maturity (Bullish Moving Average Stack >= config.ftd_maturity_consecutive_sessions)
        is_mature_stack = (close > ma20 > ma50 > ma200)
        new_mature_count = self.consecutive_mature_sessions + 1 if is_mature_stack else 0
        if new_mature_count >= config.ftd_maturity_consecutive_sessions:
            return FTDStatus(
                phase=FTDPhase.MATURED,
                ftd_session_index=self.ftd_session_index,
                ftd_low=self.ftd_low,
                consecutive_mature_sessions=new_mature_count,
            )

        # PRECEDENCE 3: Expiry (Exceeded config.ftd_expiry_sessions sessions)
        if current_session > self.ftd_session_index + config.ftd_expiry_sessions:
            return FTDStatus(
                phase=FTDPhase.EXPIRED,
                ftd_session_index=self.ftd_session_index,
                ftd_low=self.ftd_low,
                consecutive_mature_sessions=new_mature_count,
            )

        # PRECEDENCE 4: Retain Active
        return FTDStatus(
            phase=FTDPhase.ACTIVE,
            ftd_session_index=self.ftd_session_index,
            ftd_low=self.ftd_low,
            consecutive_mature_sessions=new_mature_count,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "phase": self.phase.value,
            "ftd_session_index": self.ftd_session_index,
            "ftd_low": self.ftd_low,
            "consecutive_mature_sessions": self.consecutive_mature_sessions,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FTDStatus":
        return cls(
            phase=FTDPhase(data["phase"]),
            ftd_session_index=data.get("ftd_session_index"),
            ftd_low=data.get("ftd_low"),
            consecutive_mature_sessions=data.get("consecutive_mature_sessions", 0),
        )

    def evaluate_ftd_trigger(
        self,
        current_session: int,
        rally_attempt_active: bool,
        rally_day: int,
        rally_low: float,
        current_low: float,
        close: float,
        prev_close: float,
        volume: float,
        prev_volume: float,
        five_day_high: float,
        config: Any,
    ) -> "FTDStatus":
        """
        Evaluates Follow-Through Day (FTD) confirmation conditions during an active rally attempt.
        Transitions lifecycle from NONE/INVALIDATED to FTDPhase.ACTIVE upon confirmation (Blocker 1).
        """
        if self.is_active:
            return self  # Already active

        if not rally_attempt_active:
            return self

        # Institutional thrust window: Days 4 through 7 of the rally attempt
        if not (config.ftd_min_session <= rally_day <= config.ftd_max_session):
            return self

        # Strict numeric validation on trigger inputs
        numeric_inputs = [close, prev_close, volume, prev_volume, five_day_high, rally_low, current_low]
        if any(x is None or not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x) or x <= 0.0 for x in numeric_inputs):
            return self

        if (
            current_session is None
            or not isinstance(current_session, int)
            or isinstance(current_session, bool)
            or current_session < 1
        ):
            return self

        # Low breach invalidates rally attempt
        if current_low < rally_low:
            return FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=None, ftd_low=None)

        # FTD Confirmation Criteria:
        # 1. Gain >= config.ftd_min_gain_pct (1.20%)
        # 2. Volume strictly higher than previous trading session
        # 3. Close strictly above rolling 5-day high
        gain_pct = ((close - prev_close) / prev_close) * 100.0
        if (
            gain_pct >= config.ftd_min_gain_pct
            and volume > prev_volume
            and close > five_day_high
        ):
            return FTDStatus(
                phase=FTDPhase.ACTIVE,
                ftd_session_index=current_session,
                ftd_low=rally_low,
                consecutive_mature_sessions=0,
            )

        return self


@dataclass
class BenchmarkRallyState:
    """
    Persistent rally attempt and correction lifecycle state maintained across trading sessions.
    Guarantees state machine continuity and prevents invalidated rallies from resurrecting across sessions (Revision 2.6).
    """

    in_correction: bool = False
    correction_low: Optional[float] = None
    rally_attempt_active: bool = False
    rally_day: int = 0
    rally_low: Optional[float] = None
    ftd_status: FTDStatus = field(default_factory=lambda: FTDStatus(phase=FTDPhase.NONE, ftd_session_index=None, ftd_low=None))

    def invalidate_rally(self, breached_low: float) -> None:
        """
        Executes explicit 4-point persistent state invalidation upon a rally-low breach (Low_t < L_rally):
        1. Sets rally_attempt_active = False.
        2. Updates the stored correction low to the breached session's low (correction_low = breached_low).
        3. Clears/resets the invalidated rally's session state (rally_day = 0, rally_low = None, in_correction = True).
        4. Keeps FTD state INVALIDATED consistently (ftd_status = FTDPhase.INVALIDATED).
        """
        self.rally_attempt_active = False
        self.correction_low = breached_low
        self.rally_day = 0
        self.rally_low = None
        self.in_correction = True
        self.ftd_status = FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=None, ftd_low=None)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "in_correction": self.in_correction,
            "correction_low": self.correction_low,
            "rally_attempt_active": self.rally_attempt_active,
            "rally_day": self.rally_day,
            "rally_low": self.rally_low,
            "ftd_status": self.ftd_status.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkRallyState":
        ftd_raw = data.get("ftd_status", {})
        ftd_stat = FTDStatus.from_dict(ftd_raw) if isinstance(ftd_raw, dict) else ftd_raw
        return cls(
            in_correction=data.get("in_correction", False),
            correction_low=data.get("correction_low"),
            rally_attempt_active=data.get("rally_attempt_active", False),
            rally_day=data.get("rally_day", 0),
            rally_low=data.get("rally_low"),
            ftd_status=ftd_stat,
        )


@dataclass
class BenchmarkData:
    """Authoritative input data payload for an individual benchmark index evaluation."""

    symbol: str
    close: float
    low: float
    high: float
    open: float
    volume: float
    prev_close: float
    prev_volume: float
    five_day_high: float
    ma20: float
    ma50: float
    ma200: float
    distribution_days_25: int
    history_len: int = 250
    is_stale: bool = False
    is_missing: bool = False

    # Persistent rally lifecycle attributes
    ftd_status: FTDStatus = field(default_factory=lambda: FTDStatus(phase=FTDPhase.NONE, ftd_session_index=None, ftd_low=None))
    rally_attempt_active: bool = False
    rally_day: int = 0
    rally_low: Optional[float] = None
    in_correction: bool = False
    correction_low: Optional[float] = None

    def get_rally_state(self) -> BenchmarkRallyState:
        """Extracts the persistent rally and FTD lifecycle state machine."""
        return BenchmarkRallyState(
            in_correction=self.in_correction,
            correction_low=self.correction_low,
            rally_attempt_active=self.rally_attempt_active,
            rally_day=self.rally_day,
            rally_low=self.rally_low,
            ftd_status=copy.deepcopy(self.ftd_status),
        )

    def apply_rally_state(self, state: BenchmarkRallyState) -> None:
        """Applies persistent rally and FTD lifecycle state machine onto this session payload."""
        self.in_correction = state.in_correction
        self.correction_low = state.correction_low
        self.rally_attempt_active = state.rally_attempt_active
        self.rally_day = state.rally_day
        self.rally_low = state.rally_low
        self.ftd_status = copy.deepcopy(state.ftd_status)

    def copy_lifecycle_state_from(self, source: "BenchmarkData") -> None:
        """Copies persistent rally and FTD lifecycle state from previous session."""
        self.ftd_status = copy.deepcopy(source.ftd_status)
        self.rally_attempt_active = source.rally_attempt_active
        self.rally_day = source.rally_day
        self.rally_low = source.rally_low
        self.in_correction = source.in_correction
        self.correction_low = source.correction_low


@dataclass
class BreadthData:
    """Nifty 500 breadth aggregation and quorum tracking."""

    total_constituents: int
    active_constituents: int
    valid_sma20_count: int
    valid_sma50_count: int
    valid_sma200_count: int
    pct_above_sma20: float
    pct_above_sma50: float
    pct_above_sma200: float
    is_valid: bool = True
    rejection_reason: Optional[str] = None


class OrderType(str, Enum):
    """Supported exchange execution order types."""

    BUY_LIMIT = "BUY_LIMIT"
    BUY_MARKETABLE_LIMIT = "BUY_MARKETABLE_LIMIT"


class OrderStatus(str, Enum):
    """Order lifecycle status."""

    APPROVED = "APPROVED"
    SUBMITTED_PENDING = "SUBMITTED_PENDING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class OrderLifecycleEvent(str, Enum):
    """Authoritative 12 order lifecycle events for transactional accounting."""

    ORDER_APPROVAL = "ORDER_APPROVAL"
    BROKER_SUBMISSION = "BROKER_SUBMISSION"
    FAVORABLE_PARTIAL_FILL = "FAVORABLE_PARTIAL_FILL"
    MARKETABLE_PARTIAL_FILL_SLIPPAGE = "MARKETABLE_PARTIAL_FILL_SLIPPAGE"
    MULTI_PRICE_PARTIAL_FILLS = "MULTI_PRICE_PARTIAL_FILLS"
    FULL_FILL = "FULL_FILL"
    PARTIAL_FILL_REMAINDER_CANCELLATION = "PARTIAL_FILL_REMAINDER_CANCELLATION"
    FULL_CANCELLATION = "FULL_CANCELLATION"
    BROKER_REJECTION = "BROKER_REJECTION"
    DUPLICATE_EXECUTION_EVENT = "DUPLICATE_EXECUTION_EVENT"
    STOP_LOSS_UPDATE = "STOP_LOSS_UPDATE"
    POSITION_CLOSURE = "POSITION_CLOSURE"


@dataclass(frozen=True)
class OrderSlip:
    """Deterministic order slip generated for approved candidate allocation."""

    order_id: str
    symbol: str
    setup_id: str
    order_type: OrderType
    shares: int
    limit_price: float
    reservation_price: float
    structural_stop: float
    active_stop: float
    estimated_buy_fees: float
    reserved_cash_total: float
    planned_risk_rupees: float
    planned_heat_pct: float
    limiting_ceiling: str
    regime: MarketRegime
    sector: str = ""
    industry: str = ""
    created_at: datetime = field(default_factory=datetime.utcnow)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order_id": self.order_id,
            "symbol": self.symbol,
            "setup_id": self.setup_id,
            "order_type": self.order_type.value,
            "shares": self.shares,
            "limit_price": self.limit_price,
            "reservation_price": self.reservation_price,
            "structural_stop": self.structural_stop,
            "active_stop": self.active_stop,
            "estimated_buy_fees": self.estimated_buy_fees,
            "reserved_cash_total": self.reserved_cash_total,
            "planned_risk_rupees": self.planned_risk_rupees,
            "planned_heat_pct": self.planned_heat_pct,
            "limiting_ceiling": self.limiting_ceiling,
            "regime": self.regime.value,
            "sector": self.sector,
            "industry": self.industry,
            "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OrderSlip":
        created_at_val = data.get("created_at")
        if isinstance(created_at_val, str):
            created_at = datetime.fromisoformat(created_at_val)
        elif isinstance(created_at_val, datetime):
            created_at = created_at_val
        else:
            created_at = datetime.utcnow()

        ot_val = data["order_type"]
        order_type = OrderType(ot_val) if isinstance(ot_val, str) else ot_val
        regime_val = data["regime"]
        regime = MarketRegime(regime_val) if isinstance(regime_val, str) else regime_val

        return cls(
            order_id=data["order_id"],
            symbol=data["symbol"],
            setup_id=data.get("setup_id", ""),
            order_type=order_type,
            shares=int(data["shares"]),
            limit_price=float(data["limit_price"]),
            reservation_price=float(data["reservation_price"]),
            structural_stop=float(data["structural_stop"]),
            active_stop=float(data["active_stop"]),
            estimated_buy_fees=float(data["estimated_buy_fees"]),
            reserved_cash_total=float(data["reserved_cash_total"]),
            planned_risk_rupees=float(data["planned_risk_rupees"]),
            planned_heat_pct=float(data["planned_heat_pct"]),
            limiting_ceiling=data.get("limiting_ceiling", "CALCULATED"),
            regime=regime,
            sector=data.get("sector", ""),
            industry=data.get("industry", ""),
            created_at=created_at,
        )


@dataclass(frozen=True)
class PositionSizingResult:
    """Detailed position sizing outcome across all 6 ceilings."""

    shares: int
    reserve_price: float
    principal_cost: float
    estimated_buy_fees: float
    total_cash_required: float
    risk_rupees: float
    planned_heat_pct: float
    limiting_ceiling: str
    is_approved: bool
    rejection_reason: Optional[str] = None
    q_risk: int = 0
    q_stock: int = 0
    q_sector: int = 0
    q_gross: int = 0
    q_cash: int = 0
    q_liq: int = 0

    @classmethod
    def approved(
        cls,
        shares: int,
        reserve_price: float,
        principal_cost: float,
        estimated_buy_fees: float,
        total_cash_required: float,
        risk_rupees: float,
        planned_heat_pct: float,
        limiting_ceiling: str,
        q_risk: int = 0,
        q_stock: int = 0,
        q_sector: int = 0,
        q_gross: int = 0,
        q_cash: int = 0,
        q_liq: int = 0,
    ) -> "PositionSizingResult":
        return cls(
            shares=shares,
            reserve_price=reserve_price,
            principal_cost=principal_cost,
            estimated_buy_fees=estimated_buy_fees,
            total_cash_required=total_cash_required,
            risk_rupees=risk_rupees,
            planned_heat_pct=planned_heat_pct,
            limiting_ceiling=limiting_ceiling,
            is_approved=True,
            rejection_reason=None,
            q_risk=q_risk,
            q_stock=q_stock,
            q_sector=q_sector,
            q_gross=q_gross,
            q_cash=q_cash,
            q_liq=q_liq,
        )

    @classmethod
    def rejected(cls, reason: str, limiting_ceiling: str = "NONE") -> "PositionSizingResult":
        return cls(
            shares=0,
            reserve_price=0.0,
            principal_cost=0.0,
            estimated_buy_fees=0.0,
            total_cash_required=0.0,
            risk_rupees=0.0,
            planned_heat_pct=0.0,
            limiting_ceiling=limiting_ceiling,
            is_approved=False,
            rejection_reason=reason,
        )


@dataclass(frozen=True)
class AllocationResult:
    """Candidate-level outcome within a batch allocation execution."""

    symbol: str
    setup_id: str
    is_approved: bool
    order_slip: Optional[OrderSlip] = None
    rejection_reason: Optional[str] = None
    sizing: Optional[PositionSizingResult] = None

    @classmethod
    def approved(cls, candidate: Any, sizing: PositionSizingResult, order_slip: OrderSlip) -> "AllocationResult":
        symbol = getattr(candidate, "symbol", "")
        setup_id = getattr(candidate, "setup_id", None) or getattr(getattr(candidate, "setup", None), "setup_id", "")
        return cls(
            symbol=symbol,
            setup_id=setup_id,
            is_approved=True,
            order_slip=order_slip,
            sizing=sizing,
        )

    @classmethod
    def rejected(cls, candidate: Any, reason: str, sizing: Optional[PositionSizingResult] = None) -> "AllocationResult":
        symbol = getattr(candidate, "symbol", "")
        setup_id = getattr(candidate, "setup_id", None) or getattr(getattr(candidate, "setup", None), "setup_id", "")
        return cls(
            symbol=symbol,
            setup_id=setup_id,
            is_approved=False,
            rejection_reason=reason,
            sizing=sizing,
        )


@dataclass
class Position:
    """Active open position tracked in the portfolio ledger."""

    symbol: str
    shares: int
    entry_price: float
    structural_stop: float
    active_stop: float
    entry_fees: float
    sector: str = ""
    industry: str = ""
    current_price: float = 0.0
    opened_date: Optional[date] = None

    @property
    def market_value(self) -> float:
        price = self.current_price if self.current_price > 0.0 else self.entry_price
        return self.shares * price

    @property
    def cost_basis(self) -> float:
        return self.shares * self.entry_price

    @property
    def open_heat_rupees(self) -> float:
        unit_risk = max(0.0, self.entry_price - self.active_stop)
        return self.shares * unit_risk

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "shares": self.shares,
            "entry_price": self.entry_price,
            "structural_stop": self.structural_stop,
            "active_stop": self.active_stop,
            "entry_fees": self.entry_fees,
            "sector": self.sector,
            "industry": self.industry,
            "current_price": self.current_price,
            "opened_date": self.opened_date.isoformat() if self.opened_date else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Position":
        raw_opened = data.get("opened_date")
        opened_date = date.fromisoformat(raw_opened) if raw_opened else None
        return cls(
            symbol=data["symbol"],
            shares=int(data["shares"]),
            entry_price=float(data["entry_price"]),
            structural_stop=float(data["structural_stop"]),
            active_stop=float(data["active_stop"]),
            entry_fees=float(data["entry_fees"]),
            sector=data.get("sector", ""),
            industry=data.get("industry", ""),
            current_price=float(data.get("current_price", 0.0)),
            opened_date=opened_date,
        )


@dataclass
class PendingOrder:
    """Active pending order slip reserved in the ledger awaiting execution."""

    order_slip: OrderSlip
    status: OrderStatus = OrderStatus.APPROVED
    filled_shares: int = 0
    filled_weighted_price: float = 0.0
    actual_entry_fees: float = 0.0

    @property
    def remaining_shares(self) -> int:
        return self.order_slip.shares - self.filled_shares

    @property
    def is_active(self) -> bool:
        return self.status in (OrderStatus.APPROVED, OrderStatus.SUBMITTED_PENDING, OrderStatus.PARTIALLY_FILLED)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order_slip": self.order_slip.to_dict(),
            "status": self.status.value,
            "filled_shares": self.filled_shares,
            "filled_weighted_price": self.filled_weighted_price,
            "actual_entry_fees": self.actual_entry_fees,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PendingOrder":
        slip_raw = data["order_slip"]
        order_slip = OrderSlip.from_dict(slip_raw) if isinstance(slip_raw, dict) else slip_raw
        status_raw = data.get("status", OrderStatus.APPROVED)
        status = OrderStatus(status_raw) if isinstance(status_raw, str) else status_raw
        return cls(
            order_slip=order_slip,
            status=status,
            filled_shares=int(data.get("filled_shares", 0)),
            filled_weighted_price=float(data.get("filled_weighted_price", 0.0)),
            actual_entry_fees=float(data.get("actual_entry_fees", 0.0)),
        )


class BreachType(str, Enum):
    """Post-fill risk breach types."""

    HEAT_BREACH = "HEAT_BREACH"
    GROSS_EXPOSURE_BREACH = "GROSS_EXPOSURE_BREACH"
    STOCK_EXPOSURE_BREACH = "STOCK_EXPOSURE_BREACH"
    CASH_DEFICIT_BREACH = "CASH_DEFICIT_BREACH"


@dataclass(frozen=True)
class BreachAction:
    """Remediation guidance generated when a post-fill risk breach occurs."""

    breach_type: BreachType
    message: str
    symbol: Optional[str] = None
    trim_shares: int = 0
    requires_allocation_lock: bool = True


# Custom Architectural Exceptions
class OptimisticConcurrencyConflictError(Exception):
    """Raised when ledger version mutates during batch allocation commit."""


class BatchCommitFailureError(Exception):
    """Raised when database commit fails and clean recovery session aborts."""


class BrokerExecutionProtocolError(Exception):
    """Raised when broker reports fill violating exchange limit constraints."""

