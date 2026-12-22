"""M7 ledger synchronization with frozen M6 PortfolioLedger, Mode 2 audit trail, Quarantine, and Metrics."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import math
from typing import Any, Dict, List, Optional, Tuple
import zoneinfo

from swing_automate.backtest_engine.data_universe import M7EffectiveCloseSeries
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine, allocate_proportional_tranche_basis
from swing_automate.backtest_engine.models import (
    BacktestConfig,
    CausalAuditViolationError,
    CorporateActionEvent,
    DailyEquityRecord,
    ExecutionClassification,
    FractionalReceivable,
    InvalidEquityConfigurationError,
    Mode2AuditEvent,
    OrderLifecycleStatus,
    OrderSide,
    PerformanceSummary,
    QuarantinedHolding,
    RatchetState,
    SimulatedOrder,
    SimulatedTrade,
    TradePnlState,
    TrancheRecord,
)
from swing_automate.risk_engine.config import RiskConfig
from swing_automate.risk_engine.ledger import PortfolioLedger
from swing_automate.risk_engine.models import Position

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


# =============================================================================
# Mode 2 Immutable Causal Audit Logger (§10.1)
# =============================================================================


class Mode2AuditLogger:
    """Enforces monotonic sequence IDs and strict causal timestamp invariants."""

    def __init__(self) -> None:
        self._seq: int = 0
        self.events: List[Mode2AuditEvent] = []

    def log_event(
        self,
        session_date: date,
        order_id: str,
        position_id: Optional[str],
        symbol: str,
        order_status: OrderLifecycleStatus,
        execution_classification: ExecutionClassification,
        ordered_quantity: int,
        filled_quantity: int,
        execution_price: Optional[float],
        decision_timestamp: datetime,
        submission_timestamp: Optional[datetime],
        execution_timestamp: Optional[datetime],
        terminal_state_timestamp: Optional[datetime],
        terminal_reason_code: Optional[str] = None,
        notes: str = "",
    ) -> Mode2AuditEvent:
        # Validate temporal invariants
        if filled_quantity > 0:
            if submission_timestamp is None or execution_timestamp is None:
                raise CausalAuditViolationError("Filled/partially-filled event missing submission or execution timestamp")
            if not (decision_timestamp < submission_timestamp <= execution_timestamp):
                raise CausalAuditViolationError(
                    f"Causal order violation on fill: dec={decision_timestamp}, sub={submission_timestamp}, exec={execution_timestamp}"
                )
            if terminal_state_timestamp is not None and execution_timestamp > terminal_state_timestamp:
                raise CausalAuditViolationError("execution_timestamp cannot exceed terminal_state_timestamp")
        else:
            if execution_timestamp is not None:
                raise CausalAuditViolationError(
                    f"Non-filled event ({order_status.value}) must have execution_timestamp=NULL, got {execution_timestamp}"
                )
            if submission_timestamp is None:
                # Pre-submission rejection
                if terminal_state_timestamp is not None and decision_timestamp > terminal_state_timestamp:
                    raise CausalAuditViolationError("Pre-submission rejection has decision_timestamp > terminal_state_timestamp")
            else:
                if not (decision_timestamp < submission_timestamp):
                    raise CausalAuditViolationError(
                        f"Submitted unfilled order violates t_dec < t_sub ({decision_timestamp} vs {submission_timestamp})"
                    )
                if terminal_state_timestamp is not None and submission_timestamp > terminal_state_timestamp:
                    raise CausalAuditViolationError("submission_timestamp > terminal_state_timestamp")

        self._seq += 1
        ev = Mode2AuditEvent(
            event_sequence_id=self._seq,
            session_date=session_date,
            order_id=order_id,
            position_id=position_id,
            symbol=symbol,
            order_status=order_status,
            execution_classification=execution_classification,
            ordered_quantity=ordered_quantity,
            filled_quantity=filled_quantity,
            execution_price=execution_price if filled_quantity > 0 else None,
            decision_timestamp=decision_timestamp,
            submission_timestamp=submission_timestamp,
            execution_timestamp=execution_timestamp,
            terminal_state_timestamp=terminal_state_timestamp,
            terminal_reason_code=terminal_reason_code,
            notes=notes,
        )
        self.events.append(ev)
        return ev


# =============================================================================
# Three-Series Quarantine Tracker (§4.1.4)
# =============================================================================


@dataclass
class ThreeSeriesEquityState:
    actual_free_cash: float
    actual_reserved_cash: float
    actual_receivables: float
    actual_active_value: float
    actual_quarantined_value: float
    accrued_liabilities: float
    e_accounting: float
    e_net_liquidation: float
    e_cleaned: float


class IndependentCleanedCounterfactualLedger:
    """Isolated shadow cash + holdings ledger excluding defective symbols from inception."""

    def __init__(self, initial_equity: float) -> None:
        self.free_cash: float = float(initial_equity)
        self.positions: Dict[str, Tuple[int, float]] = {}  # symbol -> (shares, mark_price)

    def buy(self, symbol: str, shares: int, price: float, fees: float = 0.0) -> None:
        sym = symbol.upper()
        self.free_cash -= (shares * price) + fees
        prev_q, _ = self.positions.get(sym, (0, price))
        self.positions[sym] = (prev_q + shares, price)

    def sell(self, symbol: str, shares: int, price: float, fees: float = 0.0) -> None:
        sym = symbol.upper()
        if sym not in self.positions:
            return
        prev_q, prev_p = self.positions[sym]
        sold = min(prev_q, shares)
        self.free_cash += (sold * price) - fees
        rem = prev_q - sold
        if rem <= 0:
            del self.positions[sym]
        else:
            self.positions[sym] = (rem, prev_p)

    def update_mark(self, symbol: str, price: float) -> None:
        sym = symbol.upper()
        if sym in self.positions:
            q, _ = self.positions[sym]
            self.positions[sym] = (q, price)

    @property
    def total_equity(self) -> float:
        return round(self.free_cash + sum(q * p for q, p in self.positions.values()), 2)


# =============================================================================
# M7 Portfolio Ledger & Synchronizer with Frozen M6 PortfolioLedger (B2)
# =============================================================================


class M7PortfolioLedger:
    """
    Authoritative M7 ledger supporting:
    - C_free, C_reserved, C_receivable (dividends & fractional shares), AccruedLiabilities
    - Active trades + partial exits (+2R Tranche 1) + CA rebasing + Quarantined holdings
    - Sync bridge into frozen M6 RiskEngine.ledger without altering M6 source files.
    """

    def __init__(
        self,
        config: BacktestConfig,
        fee_engine: FourEraFeeEngine,
        audit_logger: Optional[Mode2AuditLogger] = None,
    ) -> None:
        self.config = config
        self.fee_engine = fee_engine
        self.audit = audit_logger or Mode2AuditLogger()

        self.free_cash: float = float(config.initial_equity)
        self.reserved_cash: float = 0.0
        self.receivables: Dict[str, FractionalReceivable] = {}
        self.accrued_liabilities: float = 0.0

        self.open_trades: Dict[str, SimulatedTrade] = {}  # active by symbol
        self.closed_trades: List[SimulatedTrade] = []
        self.quarantined_holdings: Dict[str, QuarantinedHolding] = {}
        self.pending_orders: Dict[str, SimulatedOrder] = {}
        self.total_fees_paid: float = 0.0
        self.total_dp_charges: float = 0.0
        self.settled_ca_cash_pnl: float = 0.0
        self._trade_counter: int = 0
        self._tranche_counter: int = 0

    def next_trade_id(self, symbol: str, d: date) -> str:
        self._trade_counter += 1
        return f"TRD_{symbol}_{d.strftime('%Y%m%d')}_{self._trade_counter:05d}"

    def next_tranche_id(self) -> int:
        self._tranche_counter += 1
        return self._tranche_counter

    @property
    def receivables_total(self) -> float:
        return sum(r.current_mark_value for r in self.receivables.values() if not r.settled)

    def active_holdings_value(
        self,
        session_date: date,
        raw_closes: Dict[str, float],
        effective_series: M7EffectiveCloseSeries,
    ) -> float:
        total = 0.0
        for sym, trd in self.open_trades.items():
            if trd.quarantined or trd.remaining_shares <= 0:
                continue
            raw_c = raw_closes.get(sym, trd.last_clean_mark_price or trd.entry_price)
            eff_c = effective_series.get_effective_close(sym, session_date, raw_c)
            if not trd.illiquid_exit_lock:
                trd.last_clean_mark_price = eff_c
            total += trd.remaining_shares * (trd.last_clean_mark_price or eff_c)
        return total

    @property
    def quarantined_value(self) -> float:
        return sum(q.clean_market_value for q in self.quarantined_holdings.values() if not q.resolved)

    def compute_net_liquidation_equity(
        self,
        session_date: date,
        raw_closes: Dict[str, float],
        effective_series: M7EffectiveCloseSeries,
    ) -> float:
        return round(
            self.free_cash
            + self.reserved_cash
            + self.receivables_total
            + self.active_holdings_value(session_date, raw_closes, effective_series)
            + self.quarantined_value
            - self.accrued_liabilities,
            2,
        )

    def reserve_for_order(self, order: SimulatedOrder, buy_fees_est: float) -> bool:
        total_req = round((order.ordered_quantity * order.limit_price) + buy_fees_est, 2)
        if total_req > self.free_cash + 1e-6:
            return False
        debit = min(self.free_cash, total_req)
        self.free_cash = round(self.free_cash - debit, 2)
        self.reserved_cash = round(self.reserved_cash + debit, 2)
        order.reserved_cash = debit
        order.estimated_buy_fees = buy_fees_est
        self.pending_orders[order.order_id] = order
        return True

    def release_order_reservation(self, order_id: str, reason: str = "CANCELLED") -> float:
        ord_obj = self.pending_orders.get(order_id)
        if ord_obj is None:
            return 0.0
        rem_ratio = ord_obj.remaining_quantity / float(ord_obj.ordered_quantity) if ord_obj.ordered_quantity > 0 else 1.0
        release_amt = round(ord_obj.reserved_cash * rem_ratio, 2)
        release_amt = min(self.reserved_cash, release_amt)
        self.reserved_cash = round(self.reserved_cash - release_amt, 2)
        self.free_cash = round(self.free_cash + release_amt, 2)
        if abs(self.reserved_cash) < 1e-5:
            self.reserved_cash = 0.0
        return release_amt

    def apply_entry_fill(
        self,
        order: SimulatedOrder,
        fill_shares: int,
        fill_price: float,
        fill_date: date,
        tick_size: float,
    ) -> SimulatedTrade:
        fee_bd = self.fee_engine.calculate_charges(
            symbol=order.symbol,
            session_date=fill_date,
            shares=fill_shares,
            price=fill_price,
            side="BUY",
        )
        actual_fees = fee_bd.total_charges
        self.total_fees_paid = round(self.total_fees_paid + actual_fees, 2)

        pro_rata_frac = fill_shares / float(order.ordered_quantity)
        reserved_consumed = round(order.reserved_cash * pro_rata_frac, 2)
        reserved_consumed = min(self.reserved_cash, reserved_consumed)
        actual_debit = round((fill_shares * fill_price) + actual_fees, 2)
        surplus = round(reserved_consumed - actual_debit, 2)

        self.reserved_cash = round(self.reserved_cash - reserved_consumed, 2)
        if abs(self.reserved_cash) < 1e-5:
            self.reserved_cash = 0.0
        self.free_cash = round(self.free_cash + surplus, 2)

        order.filled_quantity += fill_shares
        order.actual_fees = round(order.actual_fees + actual_fees, 2)
        order.avg_fill_price = fill_price
        order.status = (
            OrderLifecycleStatus.FILLED
            if order.remaining_quantity == 0
            else OrderLifecycleStatus.PARTIALLY_FILLED
        )

        sym = order.symbol.upper()
        if sym in self.open_trades:
            trd = self.open_trades[sym]
            tot_sh = trd.remaining_shares + fill_shares
            new_entry = ((trd.remaining_shares * trd.entry_price) + (fill_shares * fill_price)) / float(tot_sh)
            trd.initial_shares += fill_shares
            trd.remaining_shares = tot_sh
            trd.entry_price = new_entry
            trd.total_buy_fees = round(trd.total_buy_fees + actual_fees, 2)
            trd.total_entry_cost_basis = round(trd.total_entry_cost_basis + actual_debit, 2)
            trd.remaining_cost_basis = round(trd.remaining_cost_basis + actual_debit, 2)
            r_u, r_tot, s_be, p_2r = self.fee_engine.compute_ex_ante_risk_and_targets(
                fill_date, trd.initial_shares, trd.entry_price, trd.initial_stop, tick_size
            )
            trd.r_unit_fee = r_u
            trd.r_total = r_tot
            if trd.ratchet_state == RatchetState.INITIAL_STOP_ACTIVE:
                trd.target_2r_price = p_2r
            else:
                trd.active_stop = max(trd.active_stop, s_be)
                trd.target_2r_price = p_2r
            trd.last_clean_mark_price = fill_price
            return trd

        r_u, r_tot, _, p_2r = self.fee_engine.compute_ex_ante_risk_and_targets(
            fill_date, fill_shares, fill_price, order.stop_price, tick_size
        )
        trd = SimulatedTrade(
            trade_id=self.next_trade_id(sym, fill_date),
            symbol=sym,
            setup_id=order.setup_id,
            setup_archetype=order.setup_archetype,
            regime_at_entry=order.regime_at_entry,
            entry_date=fill_date,
            initial_shares=fill_shares,
            remaining_shares=fill_shares,
            entry_price=fill_price,
            initial_stop=order.stop_price,
            active_stop=order.stop_price,
            target_2r_price=p_2r,
            r_unit_fee=r_u,
            r_total=r_tot,
            total_buy_fees=actual_fees,
            total_entry_cost_basis=actual_debit,
            remaining_cost_basis=actual_debit,
            last_clean_mark_price=fill_price,
            sector=order.sector,
            industry=order.industry,
            tags=list(order.classification_tags),
        )
        self.open_trades[sym] = trd
        return trd

    def apply_exit_fill(
        self,
        symbol: str,
        sell_shares: int,
        exit_price: float,
        exit_date: date,
        settlement_date: date,
        exit_reason: str,
        classification: ExecutionClassification,
    ) -> Optional[TrancheRecord]:
        sym = symbol.upper()
        trd = self.open_trades.get(sym)
        if trd is None or trd.remaining_shares <= 0 or sell_shares <= 0:
            return None

        qty = min(sell_shares, trd.remaining_shares)
        fee_bd = self.fee_engine.calculate_charges(
            symbol=sym,
            session_date=exit_date,
            shares=qty,
            price=exit_price,
            side="SELL",
            settlement_date=settlement_date,
        )
        gross = round(qty * exit_price, 2)
        net_proceeds = round(gross - fee_bd.total_charges, 2)
        self.free_cash = round(self.free_cash + net_proceeds, 2)
        self.total_fees_paid = round(self.total_fees_paid + fee_bd.total_charges, 2)
        self.total_dp_charges = round(self.total_dp_charges + fee_bd.dp_charge, 2)

        # Proportional basis conservation against initial_shares / remaining_cost_basis
        if qty == trd.remaining_shares:
            alloc_cost = round(trd.remaining_cost_basis, 2)
        else:
            alloc_cost = round(trd.remaining_cost_basis * (qty / float(trd.remaining_shares)), 2)

        trd.remaining_cost_basis = round(trd.remaining_cost_basis - alloc_cost, 2)
        trd.remaining_shares -= qty

        net_pnl = round(net_proceeds - alloc_cost, 2)
        denom_r = (qty / float(trd.initial_shares)) * trd.r_total if trd.initial_shares > 0 else trd.r_total
        tranche_r = (net_pnl / denom_r) if denom_r > 0 else 0.0

        rec = TrancheRecord(
            tranche_id=self.next_tranche_id(),
            trade_id=trd.trade_id,
            symbol=sym,
            exit_date=exit_date,
            settlement_date=settlement_date,
            shares=qty,
            exit_price=exit_price,
            gross_proceeds=gross,
            sell_turnover_fee=fee_bd.total_turnover_fees,
            dp_fee_debited=fee_bd.dp_charge,
            allocated_cost_basis=alloc_cost,
            net_pnl=net_pnl,
            tranche_r_multiple=tranche_r,
            exit_reason=exit_reason,
            execution_classification=classification,
        )
        trd.exit_tranches.append(rec)

        if trd.remaining_shares == 0:
            tot_pnl = trd.realized_net_pnl
            if tot_pnl > 0.0:
                trd.pnl_state = TradePnlState.CLOSED_PROFIT
            elif tot_pnl < 0.0:
                trd.pnl_state = TradePnlState.CLOSED_LOSS
            else:
                trd.pnl_state = TradePnlState.CLOSED_BREAKEVEN
            self.closed_trades.append(self.open_trades.pop(sym))

        return rec

    def quarantine_position(self, symbol: str, d: date, reason_code: str) -> None:
        sym = symbol.upper()
        trd = self.open_trades.get(sym)
        if trd is None or trd.quarantined:
            return
        trd.quarantined = True
        mark = trd.last_clean_mark_price or trd.entry_price
        self.quarantined_holdings[sym] = QuarantinedHolding(
            symbol=sym,
            shares=trd.remaining_shares,
            entry_price=trd.entry_price,
            clean_mark_price=mark,
            cost_basis_total=trd.remaining_cost_basis,
            entry_fees=trd.total_buy_fees,
            quarantine_date=d,
            reason_code=reason_code,
        )

    def unquarantine_position(self, symbol: str, d: date, clean_price: float) -> bool:
        """Reinstate a quarantined holding once valid non-zero-volume trading resumes cleanly."""
        sym = symbol.upper()
        trd = self.open_trades.get(sym)
        if trd is None or not trd.quarantined:
            return False
        trd.quarantined = False
        trd.last_clean_mark_price = float(clean_price)
        self.quarantined_holdings.pop(sym, None)
        tag = f"UNQUARANTINED:{d.isoformat()}"
        if tag not in trd.tags:
            trd.tags.append(tag)
        return True

    def sync_to_m6_ledger(
        self,
        m6_ledger: PortfolioLedger,
        session_date: date,
        raw_closes: Dict[str, float],
        effective_series: M7EffectiveCloseSeries,
    ) -> None:
        """
        Keep frozen M6 PortfolioLedger synchronized with M7 state (including partial exits,
        corporate action rebasing, receivables/M7EffectiveCloseSeries MTM) without altering M6 source.
        """
        m6_ledger.free_cash = float(self.free_cash)
        m6_ledger.reserved_cash = float(self.reserved_cash)

        # Synchronize active pending orders: purge filled/cancelled/expired M6 orders no longer in M7 ledger
        active_m7_syms = {o.symbol for o in self.pending_orders.values() if o.remaining_quantity > 0}
        for m6_oid in list(m6_ledger.pending_orders.keys()):
            po = m6_ledger.pending_orders[m6_oid]
            if po.order_slip.symbol not in active_m7_syms or not po.is_active:
                m6_ledger.pending_orders.pop(m6_oid, None)

        m6_ledger.same_day_risk_pending = sum(
            po.remaining_shares * (po.order_slip.reservation_price - po.order_slip.structural_stop)
            for po in m6_ledger.pending_orders.values()
        )
        m6_ledger.same_day_risk_filled = 0.0

        m6_ledger.positions.clear()
        for sym, trd in self.open_trades.items():
            if trd.remaining_shares <= 0:
                continue
            raw_c = raw_closes.get(sym, trd.last_clean_mark_price or trd.entry_price)
            eff_c = effective_series.get_effective_close(sym, session_date, raw_c)
            m6_ledger.positions[sym] = Position(
                symbol=sym,
                shares=trd.remaining_shares,
                entry_price=trd.entry_price,
                structural_stop=trd.initial_stop,
                active_stop=trd.active_stop,
                entry_fees=trd.total_buy_fees,
                sector=trd.sector,
                industry=trd.industry,
                current_price=trd.last_clean_mark_price if trd.quarantined else eff_c,
                opened_date=trd.entry_date,
            )


# =============================================================================
# Performance Metrics & Attribution Calculator (§13.1 - §13.3)
# =============================================================================


class MetricsCalculator:
    """Computes CAGR, MDD, Sharpe, Sortino, Profit Factor, Expectancy, R-metrics, and attribution."""

    @classmethod
    def compute_summary(
        cls,
        period_name: str,
        equity_curve: List[DailyEquityRecord],
        closed_trades: List[SimulatedTrade],
        initial_equity_override: Optional[float] = None,
        risk_free_rate_annual: float = 0.0650,
        annualization_days: int = 252,
        open_trades_at_end: int = 0,
        additional_fees: float = 0.0,
        additional_dp: float = 0.0,
        override_fees_paid: Optional[float] = None,
        override_dp_charges: Optional[float] = None,
        cross_year_carry_in_trades: int = 0,
        settled_ca_cash_pnl: float = 0.0,
    ) -> PerformanceSummary:
        if not equity_curve:
            return PerformanceSummary(
                period_name=period_name,
                start_date=date.today(),
                end_date=date.today(),
                initial_equity=initial_equity_override or 0.0,
                terminal_equity=initial_equity_override or 0.0,
                total_return_pct=0.0,
                cagr_pct=0.0,
                max_drawdown_pct=0.0,
                sharpe_ratio=None,
                sortino_ratio="N/A",
                total_closed_trades=0,
                wins=0,
                losses=0,
                breakeven_trades=0,
                win_rate_pct=None,
                profit_factor="N/A",
                expectancy_rupees=None,
                expectancy_r=None,
                avg_r_multiple=None,
                total_fees_paid=0.0,
                total_dp_charges=0.0,
            )

        e_0 = float(initial_equity_override if initial_equity_override is not None else equity_curve[0].e_net_liquidation)
        if e_0 <= 0.0:
            raise InvalidEquityConfigurationError(f"Initial equity E_0 must be > 0, got {e_0}")

        e_t = float(equity_curve[-1].e_net_liquidation)
        total_ret_pct = ((e_t - e_0) / e_0) * 100.0

        # Peak-to-trough MDD across period
        peak = e_0
        mdd = 0.0
        returns: List[float] = []
        prev_eq = e_0
        for rec in equity_curve:
            eq = float(rec.e_net_liquidation)
            if eq > peak:
                peak = eq
            if peak > 0.0:
                dd = (peak - eq) / peak
                if dd > mdd:
                    mdd = dd
            if prev_eq > 0.0:
                returns.append((eq - prev_eq) / prev_eq)
            prev_eq = eq

        n_sessions = len(returns)
        if e_t <= 0.0:
            cagr_pct = -100.0
            mdd = 1.0
        elif n_sessions > 0:
            cagr_pct = (((e_t / e_0) ** (annualization_days / float(n_sessions))) - 1.0) * 100.0
        else:
            cagr_pct = 0.0

        # Sharpe & Sortino
        r_f_daily = (1.0 + risk_free_rate_annual) ** (1.0 / float(annualization_days)) - 1.0
        sharpe: Optional[float] = None
        sortino: str = "N/A"
        if n_sessions >= 2:
            mean_r = sum(returns) / float(n_sessions)
            mean_excess = sum(r - r_f_daily for r in returns) / float(n_sessions)
            var_sample = sum((r - mean_r) ** 2 for r in returns) / float(n_sessions - 1)
            std_sample = math.sqrt(var_sample)
            all_zero_returns = all(abs(r) <= 1e-12 for r in returns)
            is_no_trade_flat = (len(closed_trades) == 0 and open_trades_at_end == 0 and all_zero_returns)

            if all_zero_returns or is_no_trade_flat:
                sharpe = None
                sortino = "N/A"
            else:
                if std_sample > 1e-12:
                    sharpe = round((math.sqrt(annualization_days) * mean_excess) / std_sample, 4)

                downside_sq = sum((min(0.0, r - r_f_daily)) ** 2 for r in returns) / float(n_sessions)
                sigma_d = math.sqrt(downside_sq)
                if sigma_d > 1e-12:
                    if std_sample <= 1e-12 and mean_excess < 0.0:
                        # Purely artificial risk-free drag across a constant-return series
                        sortino = "N/A"
                    else:
                        # Annualized Sortino consistent with annualized Sharpe convention using annualization_days
                        sortino = f"{((math.sqrt(annualization_days) * mean_excess) / sigma_d):.4f}"
                elif mean_excess > 1e-12:
                    sortino = "INF"
                else:
                    sortino = "N/A"

        # Trade metrics (§13.2)
        k = len(closed_trades)
        wins_list = [t for t in closed_trades if t.realized_net_pnl > 0.0]
        loss_list = [t for t in closed_trades if t.realized_net_pnl < 0.0]
        be_list = [t for t in closed_trades if t.realized_net_pnl == 0.0]

        n_w = len(wins_list)
        n_l = len(loss_list)
        n_be = len(be_list)

        win_rate: Optional[float] = None
        profit_factor: str = "N/A"
        exp_rs: Optional[float] = None
        exp_r: Optional[float] = None
        avg_r: Optional[float] = None

        if k > 0:
            win_rate = round((n_w / float(k)) * 100.0, 2)
            w_prob = n_w / float(k)
            l_prob = n_l / float(k)

            g_bar = sum(t.realized_net_pnl for t in wins_list) / float(n_w) if n_w > 0 else 0.0
            l_bar = abs(sum(t.realized_net_pnl for t in loss_list)) / float(n_l) if n_l > 0 else 0.0
            exp_rs = round((w_prob * g_bar) - (l_prob * l_bar), 2)

            r_win_bar = sum(t.realized_r_multiple for t in wins_list) / float(n_w) if n_w > 0 else 0.0
            r_loss_bar = abs(sum(t.realized_r_multiple for t in loss_list)) / float(n_l) if n_l > 0 else 0.0
            exp_r = round((w_prob * r_win_bar) - (l_prob * r_loss_bar), 4)
            avg_r = round(sum(t.realized_r_multiple for t in closed_trades) / float(k), 4)

            sum_wins = sum(t.realized_net_pnl for t in wins_list)
            sum_losses = abs(sum(t.realized_net_pnl for t in loss_list))
            if n_l > 0 and sum_losses > 0.0:
                profit_factor = f"{(sum_wins / sum_losses):.4f}"
            elif n_w > 0 and n_l == 0:
                profit_factor = "INF"
            else:
                profit_factor = "N/A"

        if override_fees_paid is not None and override_dp_charges is not None:
            total_fees = float(override_fees_paid)
            total_dp = float(override_dp_charges)
        else:
            total_fees = additional_fees
            total_dp = additional_dp
            for trd in closed_trades:
                total_fees += trd.total_buy_fees + sum(tr.sell_turnover_fee + tr.dp_fee_debited for tr in trd.exit_tranches)
                total_dp += sum(tr.dp_fee_debited for tr in trd.exit_tranches)
        total_txn_excl_dp = max(0.0, total_fees - total_dp)

        utils: List[float] = []
        active_exps: List[float] = []
        days_invested = 0
        pos_sum = 0
        for rec in equity_curve:
            if rec.e_net_liquidation > 0.0:
                deployed = max(0.0, rec.e_net_liquidation - rec.free_cash)
                utils.append((deployed / rec.e_net_liquidation) * 100.0)
                active_exps.append((max(0.0, rec.active_holdings_value) / rec.e_net_liquidation) * 100.0)
            else:
                utils.append(0.0)
                active_exps.append(0.0)
            if rec.open_positions_count > 0:
                days_invested += 1
            pos_sum += rec.open_positions_count
        n_eq = float(len(equity_curve))
        avg_util = round(sum(utils) / n_eq, 2) if utils else 0.0
        max_util = round(max(utils), 2) if utils else 0.0
        avg_active_exp = round(sum(active_exps) / n_eq, 2) if active_exps else 0.0
        pct_inv = round((days_invested / n_eq) * 100.0, 2) if utils else 0.0
        avg_pos = round(pos_sum / n_eq, 2) if utils else 0.0

        return PerformanceSummary(
            period_name=period_name,
            start_date=equity_curve[0].session_date,
            end_date=equity_curve[-1].session_date,
            initial_equity=round(e_0, 2),
            terminal_equity=round(e_t, 2),
            total_return_pct=round(total_ret_pct, 2),
            cagr_pct=round(cagr_pct, 2),
            max_drawdown_pct=round(mdd * 100.0, 2),
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            total_closed_trades=k,
            wins=n_w,
            losses=n_l,
            breakeven_trades=n_be,
            win_rate_pct=win_rate,
            profit_factor=profit_factor,
            expectancy_rupees=exp_rs,
            expectancy_r=exp_r,
            avg_r_multiple=avg_r,
            total_fees_paid=round(total_fees, 2),
            total_dp_charges=round(total_dp, 2),
            total_transaction_charges_excl_dp=round(total_txn_excl_dp, 2),
            fees_include_dp_charges=True,
            avg_capital_utilization_pct=avg_util,
            max_capital_utilization_pct=max_util,
            avg_active_holdings_exposure_pct=avg_active_exp,
            pct_days_invested=pct_inv,
            avg_open_positions=avg_pos,
            open_trades_at_period_end=open_trades_at_end,
            cross_year_carry_in_trades=cross_year_carry_in_trades,
            settled_ca_cash_pnl=round(settled_ca_cash_pnl, 2),
        )

    @staticmethod
    def compute_group_attribution(
        closed_trades: List[SimulatedTrade],
        key_fn,
    ) -> Dict[str, Dict[str, Any]]:
        buckets: Dict[str, List[SimulatedTrade]] = defaultdict(list)
        for trd in closed_trades:
            buckets[str(key_fn(trd))].append(trd)

        out: Dict[str, Dict[str, Any]] = {}
        for k_name in sorted(buckets):
            trds = buckets[k_name]
            n = len(trds)
            wins = [t for t in trds if t.realized_net_pnl > 0]
            losses = [t for t in trds if t.realized_net_pnl < 0]
            net_pnl = sum(t.realized_net_pnl for t in trds)
            avg_r = sum(t.realized_r_multiple for t in trds) / float(n)
            sum_w = sum(t.realized_net_pnl for t in wins)
            sum_l = abs(sum(t.realized_net_pnl for t in losses))
            pf = f"{sum_w / sum_l:.4f}" if sum_l > 0 else ("INF" if sum_w > 0 else "N/A")
            out[k_name] = {
                "trades": n,
                "wins": len(wins),
                "losses": len(losses),
                "win_rate_pct": round((len(wins) / float(n)) * 100.0, 2),
                "net_pnl_rupees": round(net_pnl, 2),
                "avg_r_multiple": round(avg_r, 4),
                "profit_factor": pf,
            }
        return out

