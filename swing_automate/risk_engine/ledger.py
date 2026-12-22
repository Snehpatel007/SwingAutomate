"""Authoritative Transactional Ledger, Snapshot Synchronization, and Batch Allocation Engine."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from swing_automate.risk_engine.config import RiskConfig
from swing_automate.risk_engine.fee_model import estimate_buy_fees, estimate_sell_fees
from swing_automate.risk_engine.models import (
    AllocationResult,
    BreachAction,
    BreachType,
    BrokerExecutionProtocolError,
    MarketRegime,
    OptimisticConcurrencyConflictError,
    OrderLifecycleEvent,
    OrderSlip,
    OrderStatus,
    OrderType,
    PendingOrder,
    Position,
    PositionSizingResult,
)
from swing_automate.risk_engine.position_sizer import (
    calculate_position_size,
    determine_candidate_order_type,
    get_candidate_attr,
    get_regime_gross_cap,
    get_regime_heat_cap,
    get_regime_max_positions,
    is_exceptional,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TransactionalAllocationState:
    """Immutable authoritative snapshot for atomic state transitions."""

    free_cash: float
    reserved_cash: float
    total_equity: float
    committed_stock_exp: Dict[str, float]
    committed_sector_exp: Dict[str, float]
    committed_gross_exp: float
    committed_industry_counts: Dict[str, int]
    open_and_pending_slots: int
    open_heat_rupees: float
    pending_heat_rupees: float
    same_day_risk_filled: float
    same_day_risk_pending: float
    ledger_version: int

    @classmethod
    def from_ledger(cls, ledger: "PortfolioLedger") -> "TransactionalAllocationState":
        return cls(
            free_cash=ledger.free_cash,
            reserved_cash=ledger.reserved_cash,
            total_equity=ledger.total_equity,
            committed_stock_exp=dict(ledger.get_all_committed_stock_exposures()),
            committed_sector_exp=dict(ledger.get_all_committed_sector_exposures()),
            committed_gross_exp=ledger.get_committed_gross_exposure(),
            committed_industry_counts=dict(ledger.get_all_committed_industry_counts()),
            open_and_pending_slots=ledger.total_committed_slots,
            open_heat_rupees=ledger.open_heat_rupees,
            pending_heat_rupees=ledger.pending_heat_rupees,
            same_day_risk_filled=ledger.same_day_risk_filled,
            same_day_risk_pending=ledger.same_day_risk_pending,
            ledger_version=ledger.version,
        )

    def propose_candidate_approval(
        self,
        candidate: Any,
        shares: int,
        reserve_price: float,
        config: RiskConfig,
    ) -> "TransactionalAllocationState":
        """Pure function: returns a new complete snapshot including exact buy fees."""
        principal_cost = shares * reserve_price
        est_buy_fees = estimate_buy_fees(shares, reserve_price, config)
        total_cash_quarantined = principal_cost + est_buy_fees
        stop_loss = float(get_candidate_attr(candidate, "stop_loss", 0.0))
        order_risk = shares * (reserve_price - stop_loss)

        symbol = str(get_candidate_attr(candidate, "symbol", ""))
        sector = str(get_candidate_attr(candidate, "sector", "General"))
        industry = str(get_candidate_attr(candidate, "industry", "General"))

        new_stock_exp = dict(self.committed_stock_exp)
        new_stock_exp[symbol] = new_stock_exp.get(symbol, 0.0) + principal_cost

        new_sector_exp = dict(self.committed_sector_exp)
        new_sector_exp[sector] = new_sector_exp.get(sector, 0.0) + principal_cost

        new_industry_counts = dict(self.committed_industry_counts)
        new_industry_counts[industry] = new_industry_counts.get(industry, 0) + 1

        return TransactionalAllocationState(
            free_cash=self.free_cash - total_cash_quarantined,
            reserved_cash=self.reserved_cash + total_cash_quarantined,
            total_equity=self.total_equity,
            committed_stock_exp=new_stock_exp,
            committed_sector_exp=new_sector_exp,
            committed_gross_exp=self.committed_gross_exp + principal_cost,
            committed_industry_counts=new_industry_counts,
            open_and_pending_slots=self.open_and_pending_slots + 1,
            open_heat_rupees=self.open_heat_rupees,
            pending_heat_rupees=self.pending_heat_rupees + order_risk,
            same_day_risk_filled=self.same_day_risk_filled,
            same_day_risk_pending=self.same_day_risk_pending + order_risk,
            ledger_version=self.ledger_version,
        )


class PortfolioLedger:
    """
    Authoritative Transactional Ledger maintaining cash, positions, pending orders, and accounting invariants.
    Supports atomic snapshot rollbacks, nested savepoints, advisory mutex locking, and commit recovery.
    """

    def __init__(
        self,
        portfolio_id: str = "AUTOMATED_PORTFOLIO",
        initial_cash: float = 500000.0,
        config: Optional[RiskConfig] = None,
        active_trading_date: Optional[date] = None,
    ) -> None:
        if active_trading_date is not None:
            if isinstance(active_trading_date, datetime) or not isinstance(active_trading_date, date):
                raise ValueError(
                    f"Invalid active_trading_date: {active_trading_date!r}. Must be a datetime.date instance (datetime.datetime is rejected)."
                )

        self.portfolio_id = portfolio_id
        self.config = config or RiskConfig(total_equity_capital=initial_cash)
        self.free_cash = initial_cash
        self.reserved_cash = 0.0
        self.version = 1
        self.positions: Dict[str, Position] = {}
        self.pending_orders: Dict[str, PendingOrder] = {}
        self.closed_trades: List[Dict[str, Any]] = []
        self.processed_event_ids: Set[str] = set()
        self.same_day_risk_filled = 0.0
        self.same_day_risk_pending = 0.0
        self.active_trading_date: Optional[date] = active_trading_date
        self.is_allocation_locked = False
        self._persisted_batches: Dict[str, Any] = {}
        self._savepoints: Dict[str, Any] = {}
        self._lock_held = False
        self._db_version = 1
        self._fail_next_commit = False
        self._ambiguous_commit_mode: Optional[str] = None  # None, "COMMIT_SUCCEEDED", "COMMIT_ABORTED"

    def advance_trading_session(self, new_date: date) -> None:
        """
        Deterministic, date-aware session boundary transition (Issue 2).
        - If active_trading_date is None: initializes active_trading_date to new_date.
        - If new_date == active_trading_date: no-op (avoids resetting twice on same date).
        - If new_date < active_trading_date: raises ValueError (strictly non-regressive).
        - If new_date > active_trading_date:
            - Resets filled daily risk (same_day_risk_filled = 0.0) exactly once.
            - Preserves open positions and open-position heat.
            - Preserves pending-order risk reservations from unfulfilled pending orders.
            - Updates active_trading_date = new_date.
            - Increments version.
        """
        if isinstance(new_date, datetime) or not isinstance(new_date, date):
            raise ValueError(
                f"Invalid trading date: {new_date!r}. Must be a datetime.date instance (datetime.datetime is rejected)."
            )

        if self.active_trading_date is None:
            self.active_trading_date = new_date
            return

        if new_date == self.active_trading_date:
            return  # Repeated call on same date: do not reset

        if new_date < self.active_trading_date:
            raise ValueError(
                f"Cannot regress trading session date from {self.active_trading_date} to {new_date}"
            )

        # Advance session: new_date > self.active_trading_date
        self.active_trading_date = new_date
        self.same_day_risk_filled = 0.0

        # Preserve pending order risk from active, unfulfilled pending orders
        self.same_day_risk_pending = sum(
            po.remaining_shares * (po.order_slip.reservation_price - po.order_slip.structural_stop)
            for po in self.pending_orders.values()
            if po.status in (OrderStatus.APPROVED, OrderStatus.SUBMITTED_PENDING, OrderStatus.PARTIALLY_FILLED)
        )
        self.version += 1
        self._db_version = self.version

    @property
    def total_equity(self) -> float:
        """Universal Accounting Identity: FreeCash + ReservedCash + OpenPositionMarketValue."""
        positions_market_value = sum(p.market_value for p in self.positions.values())
        return self.free_cash + self.reserved_cash + positions_market_value

    @property
    def open_heat_rupees(self) -> float:
        """Total current risk in open positions: sum(Q_i * (P_entry - S_active))."""
        return sum(p.open_heat_rupees for p in self.positions.values())

    @property
    def pending_heat_rupees(self) -> float:
        """Total committed risk in pending orders: sum(Q_pending * (P_reserve - S_struct))."""
        total = 0.0
        for o in self.pending_orders.values():
            if o.is_active:
                unit_risk = o.order_slip.reservation_price - o.order_slip.structural_stop
                total += o.remaining_shares * unit_risk
        return total

    @property
    def total_active_positions(self) -> int:
        return len(self.positions)

    @property
    def total_pending_orders(self) -> int:
        return len([o for o in self.pending_orders.values() if o.is_active])

    @property
    def total_committed_slots(self) -> int:
        """Distinct symbols across open positions and active pending orders."""
        active_pending_symbols = {o.order_slip.symbol for o in self.pending_orders.values() if o.is_active}
        return len(set(self.positions.keys()) | active_pending_symbols)

    def get_committed_stock_exposure(self, symbol: str) -> float:
        open_exp = self.positions[symbol].cost_basis if symbol in self.positions else 0.0
        pending_exp = sum(
            o.remaining_shares * o.order_slip.reservation_price
            for o in self.pending_orders.values()
            if o.is_active and o.order_slip.symbol == symbol
        )
        return open_exp + pending_exp

    def get_all_committed_stock_exposures(self) -> Dict[str, float]:
        exps: Dict[str, float] = {}
        for sym, pos in self.positions.items():
            exps[sym] = exps.get(sym, 0.0) + pos.cost_basis
        for o in self.pending_orders.values():
            if o.is_active:
                sym = o.order_slip.symbol
                exps[sym] = exps.get(sym, 0.0) + (o.remaining_shares * o.order_slip.reservation_price)
        return exps

    def get_committed_sector_exposure(self, sector: str) -> float:
        open_exp = sum(p.cost_basis for p in self.positions.values() if p.sector == sector)
        pending_exp = sum(
            o.remaining_shares * o.order_slip.reservation_price
            for o in self.pending_orders.values()
            if o.is_active and getattr(o.order_slip, "sector", "") == sector
        )
        return open_exp + pending_exp

    def get_all_committed_sector_exposures(self) -> Dict[str, float]:
        exps: Dict[str, float] = {}
        for pos in self.positions.values():
            sec = pos.sector or "General"
            exps[sec] = exps.get(sec, 0.0) + pos.cost_basis
        for o in self.pending_orders.values():
            if o.is_active:
                sec = getattr(o.order_slip, "sector", "General") or "General"
                exps[sec] = exps.get(sec, 0.0) + (o.remaining_shares * o.order_slip.reservation_price)
        return exps

    def get_committed_gross_exposure(self) -> float:
        open_exp = sum(p.cost_basis for p in self.positions.values())
        pending_exp = sum(
            o.remaining_shares * o.order_slip.reservation_price
            for o in self.pending_orders.values()
            if o.is_active
        )
        return open_exp + pending_exp

    def get_all_committed_industry_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for pos in self.positions.values():
            ind = pos.industry or "General"
            counts[ind] = counts.get(ind, 0) + 1
        for o in self.pending_orders.values():
            if o.is_active:
                ind = getattr(o.order_slip, "industry", "General") or "General"
                counts[ind] = counts.get(ind, 0) + 1
        return counts

    # =========================================================================
    # 12 Order Lifecycle Events Implementation (§8.3)
    # =========================================================================

    def on_order_approved(self, slip: OrderSlip) -> None:
        """Event 1: Order Approval."""
        quarantined_cash = (slip.shares * slip.reservation_price) + slip.estimated_buy_fees
        if self.free_cash < quarantined_cash:
            raise ValueError("Insufficient free cash to quarantine for approved order")

        self.free_cash -= quarantined_cash
        self.reserved_cash += quarantined_cash
        self.pending_orders[slip.order_id] = PendingOrder(order_slip=slip, status=OrderStatus.APPROVED)
        self.same_day_risk_pending += slip.planned_risk_rupees
        self.version += 1
        self._db_version = self.version

    def on_broker_submitted(self, order_id: str) -> None:
        """Event 2: Broker Submission."""
        if order_id in self.pending_orders:
            self.pending_orders[order_id].status = OrderStatus.SUBMITTED_PENDING
            self.version += 1
            self._db_version = self.version

    def on_fill(
        self,
        order_id: str,
        fill_shares: int,
        fill_price: float,
        actual_fees: float,
        event_id: str,
    ) -> None:
        """
        Events 3, 4, 5, 6: Partial or Full Fill Reconciliation.
        Enforces exchange limit invariant: fill_price <= reservation_price.
        Idempotent: Only records event_id after successful atomic application (Issue 3).
        """
        # 1. Event ID Validation & Idempotency Check
        if not event_id or not isinstance(event_id, str):
            raise ValueError(f"Invalid event_id: {event_id}. Must be a non-empty string.")

        if event_id in self.processed_event_ids:
            return  # Idempotent discard of duplicate event; ledger state unchanged

        # 2. Order Existence & Fillability Validation
        if not order_id or not isinstance(order_id, str):
            raise ValueError(f"Invalid order_id: {order_id}. Must be a non-empty string.")

        if order_id not in self.pending_orders:
            raise ValueError(f"Unknown pending order ID: {order_id}")

        pending = self.pending_orders[order_id]
        if pending.status not in (OrderStatus.APPROVED, OrderStatus.SUBMITTED_PENDING, OrderStatus.PARTIALLY_FILLED):
            raise ValueError(f"Order {order_id} is in non-fillable status: {pending.status.value}")

        if pending.remaining_shares <= 0:
            raise ValueError(f"Order {order_id} has zero remaining shares to fill.")

        # 3. Fill Shares Validation (Positive integer, within remaining shares)
        if (
            fill_shares is None
            or isinstance(fill_shares, bool)
            or not isinstance(fill_shares, int)
            or fill_shares <= 0
        ):
            raise ValueError(f"Invalid fill_shares: {fill_shares}. Must be a positive integer.")

        if fill_shares > pending.remaining_shares:
            raise ValueError(f"Fill quantity {fill_shares} exceeds remaining pending shares {pending.remaining_shares}")

        # 4. Fill Price Validation (Positive, finite, within limit/reservation price)
        if (
            fill_price is None
            or isinstance(fill_price, bool)
            or not isinstance(fill_price, (int, float))
            or not math.isfinite(fill_price)
            or fill_price <= 0.0
        ):
            raise ValueError(f"Invalid fill_price: {fill_price}. Must be positive and finite.")

        slip = pending.order_slip
        if fill_price > slip.reservation_price:
            raise BrokerExecutionProtocolError(
                f"INVALID_BROKER_EXECUTION_PRICE_EXCEEDS_LIMIT: Fill price ₹{fill_price:.2f} > Reserve price ₹{slip.reservation_price:.2f}"
            )

        # 5. Actual Fees Validation (Non-negative, finite)
        if (
            actual_fees is None
            or isinstance(actual_fees, bool)
            or not isinstance(actual_fees, (int, float))
            or not math.isfinite(actual_fees)
            or actual_fees < 0.0
        ):
            raise ValueError(f"Invalid actual_fees: {actual_fees}. Must be non-negative and finite.")

        # 6. Atomic Accounting Application
        pro_rata_frac = fill_shares / slip.shares
        pro_rata_reserved_cash = (slip.shares * slip.reservation_price + slip.estimated_buy_fees) * pro_rata_frac
        actual_debit = (fill_shares * fill_price) + actual_fees
        cash_surplus = pro_rata_reserved_cash - actual_debit

        # Debit reserved cash, credit surplus (or debit deficit) to free cash
        self.reserved_cash -= pro_rata_reserved_cash
        self.free_cash += cash_surplus

        # Clean up floating point dust on reserved_cash
        if abs(self.reserved_cash) < 1e-7:
            self.reserved_cash = 0.0

        # Track or instantiate open position
        sym = slip.symbol
        if sym in self.positions:
            pos = self.positions[sym]
            total_shares = pos.shares + fill_shares
            weighted_price = ((pos.shares * pos.entry_price) + (fill_shares * fill_price)) / total_shares
            pos.shares = total_shares
            pos.entry_price = weighted_price
            pos.entry_fees += actual_fees
        else:
            self.positions[sym] = Position(
                symbol=sym,
                shares=fill_shares,
                entry_price=fill_price,
                structural_stop=slip.structural_stop,
                active_stop=slip.active_stop,
                entry_fees=actual_fees,
                sector=getattr(slip, "sector", ""),
                industry=getattr(slip, "industry", ""),
            )

        # Update pending order status
        new_filled_shares = pending.filled_shares + fill_shares
        if new_filled_shares > 0:
            pending.filled_weighted_price = (
                (pending.filled_shares * pending.filled_weighted_price) + (fill_shares * fill_price)
            ) / new_filled_shares
        pending.filled_shares = new_filled_shares
        pending.actual_entry_fees += actual_fees
        fill_risk = fill_shares * (fill_price - slip.structural_stop)
        planned_risk_pro_rata = fill_shares * (slip.reservation_price - slip.structural_stop)
        self.same_day_risk_pending = max(0.0, self.same_day_risk_pending - planned_risk_pro_rata)
        self.same_day_risk_filled += fill_risk

        if pending.remaining_shares == 0:
            pending.status = OrderStatus.FILLED
        else:
            pending.status = OrderStatus.PARTIALLY_FILLED

        self.version += 1
        self._db_version = self.version

        # 7. Atomicity Invariant: Mark event_id as processed ONLY AFTER successful state mutation
        self.processed_event_ids.add(event_id)

    def on_cancellation(self, order_id: str, reason: str = "CANCELLED") -> None:
        """Events 7, 8, 9: Full Cancellation, Remainder Cancellation, or Broker Rejection."""
        if order_id not in self.pending_orders:
            return

        pending = self.pending_orders[order_id]
        if not pending.is_active:
            return

        rem_shares = pending.remaining_shares
        slip = pending.order_slip
        pro_rata_frac = rem_shares / slip.shares
        quarantined_for_rem = (slip.shares * slip.reservation_price + slip.estimated_buy_fees) * pro_rata_frac

        # 100% of unused reservation restored to free cash
        self.reserved_cash = max(0.0, self.reserved_cash - quarantined_for_rem)
        self.free_cash += quarantined_for_rem

        # Release remaining planned risk from daily risk
        rem_planned_risk = rem_shares * (slip.reservation_price - slip.structural_stop)
        self.same_day_risk_pending = max(0.0, self.same_day_risk_pending - rem_planned_risk)

        if pending.filled_shares > 0:
            pending.status = OrderStatus.FILLED  # Remainder cancelled; executed portion preserved
        else:
            pending.status = OrderStatus.REJECTED if reason == "BROKER_REJECTED" else OrderStatus.CANCELLED

        self.version += 1
        self._db_version = self.version

    def on_stop_loss_ratcheted(self, symbol: str, new_stop: float) -> None:
        """Event 11: Monotonic Stop Loss Ratchet."""
        if symbol not in self.positions:
            return
        pos = self.positions[symbol]
        if new_stop > pos.active_stop:
            pos.active_stop = new_stop
            self.version += 1
            self._db_version = self.version

    def on_position_closed(self, symbol: str, exit_price: float, exit_fees: float) -> None:
        """Event 12: Position Closure (Exit)."""
        if symbol not in self.positions:
            return
        pos = self.positions.pop(symbol)
        gross_proceeds = pos.shares * exit_price
        net_proceeds = gross_proceeds - exit_fees
        self.free_cash += net_proceeds

        pnl = (gross_proceeds - pos.cost_basis) - (pos.entry_fees + exit_fees)
        self.closed_trades.append({
            "symbol": symbol,
            "shares": pos.shares,
            "entry_price": pos.entry_price,
            "exit_price": exit_price,
            "pnl": pnl,
            "closed_at": datetime.utcnow(),
        })
        self.version += 1
        self._db_version = self.version

    # =========================================================================
    # Post-Fill Breach Handling & Remediation Policy (§10)
    # =========================================================================

    def evaluate_breaches(self, regime: MarketRegime, config: RiskConfig) -> List[BreachAction]:
        """Evaluates heat, gross exposure, single-stock, and cash deficit breaches."""
        actions: List[BreachAction] = []

        # 1. Cash Deficit Breach (Checked before equity threshold)
        if self.free_cash < 0.0:
            self.is_allocation_locked = True
            actions.append(
                BreachAction(
                    breach_type=BreachType.CASH_DEFICIT_BREACH,
                    message=f"Free cash deficit: ₹{self.free_cash:.2f} < 0.00. Allocation locked.",
                    requires_allocation_lock=True,
                )
            )

        eq = self.total_equity
        if eq <= 0.0:
            return actions

        # 2. Heat Breach
        heat_cap = get_regime_heat_cap(regime, config)
        max_heat_rupees = eq * (heat_cap / 100.0)
        current_heat = self.open_heat_rupees
        if current_heat > max_heat_rupees:
            self.is_allocation_locked = True
            excess_heat = current_heat - max_heat_rupees
            # Generate trim recommendation on largest heat contributor
            if self.positions:
                largest_pos = max(self.positions.values(), key=lambda p: p.open_heat_rupees)
                unit_risk = max(0.01, largest_pos.entry_price - largest_pos.active_stop)
                trim_shares = math.ceil(excess_heat / unit_risk)
                actions.append(
                    BreachAction(
                        breach_type=BreachType.HEAT_BREACH,
                        message=f"Total open heat ₹{current_heat:.2f} exceeds regime cap ₹{max_heat_rupees:.2f}",
                        symbol=largest_pos.symbol,
                        trim_shares=min(largest_pos.shares, trim_shares),
                        requires_allocation_lock=True,
                    )
                )

        # 2. Gross Exposure Breach
        gross_cap = get_regime_gross_cap(regime, config)
        max_gross = eq * (gross_cap / 100.0)
        curr_gross = self.get_committed_gross_exposure()
        if curr_gross > max_gross:
            self.is_allocation_locked = True
            actions.append(
                BreachAction(
                    breach_type=BreachType.GROSS_EXPOSURE_BREACH,
                    message=f"Committed gross exposure ₹{curr_gross:.2f} exceeds regime cap ₹{max_gross:.2f}",
                    requires_allocation_lock=True,
                )
            )

        # 3. Single-Stock Passive Appreciation Breach (Runner > 20%)
        for sym, pos in self.positions.items():
            stock_pct = (pos.market_value / eq) * 100.0
            if stock_pct > config.max_single_stock_exceptional_pct:
                actions.append(
                    BreachAction(
                        breach_type=BreachType.STOCK_EXPOSURE_BREACH,
                        message=f"{sym} appreciated to {stock_pct:.2f}% (exceeds 20% cap). Further buys locked.",
                        symbol=sym,
                        requires_allocation_lock=False,  # Runner appreciation does not lock other stocks
                    )
                )

        return actions

    # =========================================================================
    # Snapshot & Transaction Management
    # =========================================================================

    def create_snapshot(self) -> Dict[str, Any]:
        """Creates an in-memory deep copy of ledger state for transaction rollback."""
        return {
            "free_cash": self.free_cash,
            "reserved_cash": self.reserved_cash,
            "version": self.version,
            "positions": copy.deepcopy(self.positions),
            "pending_orders": copy.deepcopy(self.pending_orders),
            "closed_trades": copy.deepcopy(self.closed_trades),
            "processed_event_ids": set(self.processed_event_ids),
            "same_day_risk_filled": self.same_day_risk_filled,
            "same_day_risk_pending": self.same_day_risk_pending,
            "is_allocation_locked": self.is_allocation_locked,
            "active_trading_date": self.active_trading_date,
        }

    def restore_snapshot(self, snap: Dict[str, Any]) -> None:
        """Restores ledger state from snapshot."""
        self.free_cash = snap["free_cash"]
        self.reserved_cash = snap["reserved_cash"]
        self.version = snap["version"]
        self._db_version = self.version
        self.positions = snap["positions"]
        self.pending_orders = snap["pending_orders"]
        self.closed_trades = snap["closed_trades"]
        self.processed_event_ids = snap["processed_event_ids"]
        self.same_day_risk_filled = snap["same_day_risk_filled"]
        self.same_day_risk_pending = snap["same_day_risk_pending"]
        self.is_allocation_locked = snap["is_allocation_locked"]
        self.active_trading_date = snap.get("active_trading_date")

    def to_dict(self) -> Dict[str, Any]:
        """Serializes ledger state for persistence and recovery."""
        return {
            "portfolio_id": self.portfolio_id,
            "free_cash": self.free_cash,
            "reserved_cash": self.reserved_cash,
            "total_equity": self.total_equity,
            "version": self.version,
            "positions": {k: v.to_dict() for k, v in self.positions.items()},
            "pending_orders": {k: v.to_dict() for k, v in self.pending_orders.items()},
            "closed_trades": copy.deepcopy(self.closed_trades),
            "processed_event_ids": sorted(list(self.processed_event_ids)),
            "same_day_risk_filled": self.same_day_risk_filled,
            "same_day_risk_pending": self.same_day_risk_pending,
            "active_trading_date": self.active_trading_date.isoformat() if self.active_trading_date else None,
            "is_allocation_locked": self.is_allocation_locked,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], config: Optional[RiskConfig] = None) -> "PortfolioLedger":
        """Reconstructs ledger state from serialized dictionary."""
        cfg = config or DEFAULT_RISK_CONFIG
        raw_date = data.get("active_trading_date")
        act_date = date.fromisoformat(raw_date) if raw_date else None
        ledger = cls(
            portfolio_id=data.get("portfolio_id", "AUTOMATED_PORTFOLIO"),
            initial_cash=data.get("free_cash", 0.0),
            config=cfg,
            active_trading_date=act_date,
        )
        ledger.reserved_cash = data.get("reserved_cash", 0.0)
        ledger.version = data.get("version", 1)
        ledger._db_version = ledger.version
        ledger.same_day_risk_filled = data.get("same_day_risk_filled", 0.0)
        ledger.same_day_risk_pending = data.get("same_day_risk_pending", 0.0)
        ledger.is_allocation_locked = data.get("is_allocation_locked", False)
        ledger.processed_event_ids = set(data.get("processed_event_ids", []))
        if "positions" in data:
            for k, p in data["positions"].items():
                if isinstance(p, Position):
                    ledger.positions[k] = p
                elif isinstance(p, dict):
                    ledger.positions[k] = Position.from_dict(p)

        if "pending_orders" in data:
            for k, po in data["pending_orders"].items():
                if isinstance(po, PendingOrder):
                    ledger.pending_orders[k] = po
                elif isinstance(po, dict):
                    ledger.pending_orders[k] = PendingOrder.from_dict(po)

        if "closed_trades" in data:
            ledger.closed_trades = copy.deepcopy(data["closed_trades"])
        return ledger

    def reload_from_db(self) -> None:
        """Restores authoritative state from simulated DB disk."""
        self.version = self._db_version

    def get_db_connection(self) -> "PortfolioLedger":
        return self

    def acquire_fresh_connection(self) -> "PortfolioLedger":
        conn = copy.copy(self)
        conn._lock_held = False
        return conn

    @contextmanager
    def acquire_distributed_advisory_lock(self, portfolio_id: str, timeout_seconds: float = 10.0) -> Iterator[None]:
        if self._lock_held:
            raise OptimisticConcurrencyConflictError(f"Advisory lock collision for portfolio {portfolio_id}")
        self._lock_held = True
        try:
            yield
        finally:
            self._lock_held = False

    @contextmanager
    def db_transaction(self) -> Iterator["PortfolioLedger"]:
        snap = self.create_snapshot()
        try:
            yield self
        except Exception:
            self.restore_snapshot(snap)
            raise

    def find_persisted_batch(self, idempotency_key: str) -> Optional[Any]:
        return self._persisted_batches.get(idempotency_key)

    def create_savepoint(self, name: str) -> None:
        self._savepoints[name] = self.create_snapshot()

    def release_savepoint(self, name: str) -> None:
        self._savepoints.pop(name, None)

    def rollback_to_savepoint(self, name: str) -> None:
        if name in self._savepoints:
            self.restore_snapshot(self._savepoints.pop(name))

    def get_ledger_version(self, portfolio_id: str) -> int:
        return self._db_version

    def persist_pending_order_slip(
        self,
        candidate: Any,
        shares: int,
        reserve_price: float,
        order_type: OrderType,
    ) -> OrderSlip:
        slip = OrderSlip(
            order_id=f"ord_{get_candidate_attr(candidate, 'symbol')}_{int(datetime.utcnow().timestamp()*1000)}",
            symbol=str(get_candidate_attr(candidate, "symbol")),
            setup_id=str(get_candidate_attr(candidate, "setup_id", "")),
            order_type=order_type,
            shares=shares,
            limit_price=float(get_candidate_attr(candidate, "sim_entry")),
            reservation_price=reserve_price,
            structural_stop=float(get_candidate_attr(candidate, "stop_loss")),
            active_stop=float(get_candidate_attr(candidate, "stop_loss")),
            estimated_buy_fees=estimate_buy_fees(shares, reserve_price, self.config),
            reserved_cash_total=(shares * reserve_price) + estimate_buy_fees(shares, reserve_price, self.config),
            planned_risk_rupees=shares * (reserve_price - float(get_candidate_attr(candidate, "stop_loss"))),
            planned_heat_pct=(shares * (reserve_price - float(get_candidate_attr(candidate, "stop_loss"))) / self.total_equity) * 100.0,
            limiting_ceiling="CALCULATED",
            regime=MarketRegime.CONFIRMED_UPTREND,
            sector=str(get_candidate_attr(candidate, "sector", "")),
            industry=str(get_candidate_attr(candidate, "industry", "")),
        )
        self.pending_orders[slip.order_id] = PendingOrder(order_slip=slip, status=OrderStatus.APPROVED)
        return slip

    def commit_ledger_snapshot(
        self,
        state: TransactionalAllocationState,
        idempotency_key: str,
        results: List[AllocationResult],
    ) -> None:
        if self._fail_next_commit:
            self._fail_next_commit = False
            if self._ambiguous_commit_mode == "COMMIT_SUCCEEDED":
                # Simulated: DB commit succeeded, but connection dropped before response
                self._db_version += 1
                self.version = self._db_version
                self._persisted_batches[idempotency_key] = PersistedBatchRecord(is_committed=True, results=results)
                raise ConnectionError("Simulated network timeout after DB commit succeeded")
            else:
                # Simulated: DB commit aborted
                raise ConnectionError("Simulated network disconnect before commit reached disk")

        self.free_cash = state.free_cash
        self.reserved_cash = state.reserved_cash
        self.same_day_risk_pending = state.same_day_risk_pending
        self.same_day_risk_filled = state.same_day_risk_filled
        self._db_version += 1
        self.version = self._db_version
        self._persisted_batches[idempotency_key] = PersistedBatchRecord(is_committed=True, results=results)


@dataclass
class PersistedBatchRecord:
    is_committed: bool
    results: List[AllocationResult]


# =============================================================================
# Lossless Candidate Batch Hash & Deterministic Allocation Engine (§14)
# =============================================================================

def compute_allocation_batch_hash(candidates: List[Any]) -> str:
    """
    Computes a deterministic, collision-proof full SHA-256 hash of all 15 allocation-relevant candidate fields.
    Sorts candidates descending by M5 sort_key to ensure permutation invariance.
    Uses exact, lossless floating-point representations with ZERO precision rounding (Blocker 4).
    """
    sorted_cands = sorted(
        candidates,
        key=lambda c: get_candidate_attr(c, "sort_key", (0,)),
        reverse=True,
    )
    canonical_repr = []
    for c in sorted_cands:
        pattern_val = getattr(get_candidate_attr(c, "pattern_type"), "value", str(get_candidate_attr(c, "pattern_type", "")))
        tier_val = getattr(get_candidate_attr(c, "quality_tier"), "value", str(get_candidate_attr(c, "quality_tier", "")))
        sort_key_val = [str(x) for x in get_candidate_attr(c, "sort_key", ())]
        canonical_repr.append({
            "symbol": str(get_candidate_attr(c, "symbol")),
            "setup_id": str(get_candidate_attr(c, "setup_id", "")),
            "pattern_type": pattern_val,
            "quality_tier": tier_val,
            "base_stage": int(get_candidate_attr(c, "base_stage", 1)),
            "sim_entry": float(get_candidate_attr(c, "sim_entry", 0.0)),
            "stop_loss": float(get_candidate_attr(c, "stop_loss", 0.0)),
            "risk_pct": float(get_candidate_attr(c, "risk_pct", 0.0)),
            "net_score": float(get_candidate_attr(c, "net_score", 0.0)),
            "sort_key": sort_key_val,
            "sector": str(get_candidate_attr(c, "sector", "General")),
            "industry": str(get_candidate_attr(c, "industry", "General")),
            "adto_20": float(get_candidate_attr(c, "adto_20", 0.0)),
            "circuit_band_pct": float(get_candidate_attr(c, "circuit_band_pct", 20.0)),
            "is_exceptional": bool(is_exceptional(c)),
        })

    payload = json.dumps(canonical_repr, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def allocate_candidates_batch(
    candidates: List[Any],
    regime: MarketRegime,
    ledger: PortfolioLedger,
    config: RiskConfig,
    evaluation_date: date,
) -> List[AllocationResult]:
    """
    Deterministic Batch Candidate Allocation Engine with Stable Idempotency Key.
    Ledger version is excluded from request identity; candidate floats are lossless (Blockers 1 & 4).
    """
    if ledger.is_allocation_locked:
        return [AllocationResult.rejected(c, "PORTFOLIO_ALLOCATION_LOCKED") for c in candidates]

    sorted_candidates = sorted(
        candidates,
        key=lambda c: get_candidate_attr(c, "sort_key", (0,)),
        reverse=True,
    )
    batch_content_hash = compute_allocation_batch_hash(sorted_candidates)

    # Stable Request Identity
    idempotency_key = f"batch_{ledger.portfolio_id}_{evaluation_date.isoformat()}_{regime.value}_{config.compute_content_hash()}_{batch_content_hash}"

    orig_conn = None
    try:
        orig_conn = ledger.get_db_connection()
        with orig_conn.acquire_distributed_advisory_lock(ledger.portfolio_id):
            with orig_conn.db_transaction() as tx:
                # 1. Check if this exact batch has already been finalized
                persisted_batch = tx.find_persisted_batch(idempotency_key)
                if persisted_batch is not None and persisted_batch.is_committed:
                    return persisted_batch.results

                # Deterministically advance or synchronize session date on ledger (Issue 2)
                ledger.advance_trading_session(evaluation_date)

                # Capture authoritative initial snapshot
                current_state = TransactionalAllocationState.from_ledger(ledger)
                initial_ledger_version = current_state.ledger_version
                results: List[AllocationResult] = []

                # 2. Sequential Evaluation & Atomic Savepoint Synchronization
                for cand in sorted_candidates:
                    # Check M5 eligibility status if present
                    if hasattr(cand, "eligibility") and hasattr(cand.eligibility, "status"):
                        stat = getattr(cand.eligibility, "status")
                        stat_str = str(stat.value if hasattr(stat, "value") else stat).upper()
                        if "BUY_ELIGIBLE" not in stat_str:
                            results.append(AllocationResult.rejected(cand, f"INELIGIBLE_{stat_str}"))
                            continue

                    max_pos = get_regime_max_positions(regime, config)
                    if current_state.open_and_pending_slots >= max_pos:
                        results.append(AllocationResult.rejected(cand, "MAX_POSITIONS_REACHED"))
                        continue

                    industry = str(get_candidate_attr(cand, "industry", "General"))
                    if current_state.committed_industry_counts.get(industry, 0) >= config.max_industry_cluster_positions:
                        results.append(AllocationResult.rejected(cand, "INDUSTRY_CLUSTER_LIMIT_REACHED"))
                        continue

                    order_type = determine_candidate_order_type(cand)
                    sizing = calculate_position_size(cand, regime, current_state, order_type, config)

                    if not sizing.is_approved or sizing.shares < 1:
                        results.append(AllocationResult.rejected(cand, sizing.rejection_reason or "SUB_UNIT_ALLOCATION", sizing=sizing))
                        continue

                    # Pure Snapshot Transition
                    proposed_state = current_state.propose_candidate_approval(cand, sizing.shares, sizing.reserve_price, config)
                    savepoint_name = f"cand_{get_candidate_attr(cand, 'symbol')}_{get_candidate_attr(cand, 'setup_id', '')}"
                    tx.create_savepoint(savepoint_name)
                    try:
                        slip = tx.persist_pending_order_slip(cand, sizing.shares, sizing.reserve_price, order_type)
                        tx.release_savepoint(savepoint_name)
                        current_state = proposed_state
                        results.append(AllocationResult.approved(cand, sizing, slip))
                    except Exception as e:
                        tx.rollback_to_savepoint(savepoint_name)
                        results.append(AllocationResult.rejected(cand, "ORDER_PERSISTENCE_FAILED", sizing=sizing))

                # 3. Optimistic Concurrency Check
                current_db_version = tx.get_ledger_version(ledger.portfolio_id)
                if current_db_version != initial_ledger_version:
                    tx.rollback_to_savepoint("batch_init") if "batch_init" in tx._savepoints else None
                    raise OptimisticConcurrencyConflictError("Ledger version mutated during batch allocation")

                # 4. Commit Snapshot & Persist Idempotency
                tx.commit_ledger_snapshot(current_state, idempotency_key=idempotency_key, results=results)
                return results

    except (ConnectionError, TimeoutError) as commit_err:
        # Ambiguous Commit Recovery: Release/terminate original connection first
        if orig_conn is not None:
            try:
                orig_conn._lock_held = False
            except Exception:
                pass
        return recover_ambiguous_commit(
            portfolio_id=ledger.portfolio_id,
            idempotency_key=idempotency_key,
            ledger=ledger,
            original_error=commit_err,
        )


def recover_ambiguous_commit(
    portfolio_id: str,
    idempotency_key: str,
    ledger: PortfolioLedger,
    original_error: Exception,
) -> List[AllocationResult]:
    """
    Authoritative Recovery for Ambiguous Database Commit Outcomes (§14.1).
    Guarantees original session is terminated before fresh recovery connection probes the database.
    """
    logger.warning("Ambiguous commit encountered for batch %s: %s. Initiating clean recovery session.", idempotency_key, original_error)

    # 1. Establish fresh recovery database connection
    probe_conn = ledger.acquire_fresh_connection()
    with probe_conn.acquire_distributed_advisory_lock(portfolio_id, timeout_seconds=10.0):
        # 2. Probe idempotency record in the database
        persisted_record = probe_conn.find_persisted_batch(idempotency_key)

        if persisted_record is not None and persisted_record.is_committed:
            logger.info("Ambiguous commit resolved: COMMIT SUCCEEDED on disk. Re-synchronizing in-memory ledger.")
            ledger.reload_from_db()
            return persisted_record.results
        else:
            logger.warning("Ambiguous commit resolved: COMMIT ABORTED on disk. Reloading clean pre-batch ledger.")
            ledger.reload_from_db()
            raise BatchCommitFailureError(
                f"Batch allocation transaction aborted on commit failure: {original_error}"
            ) from original_error
