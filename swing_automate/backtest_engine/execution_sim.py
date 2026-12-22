"""M5/M6-to-M7 candidate adapter, microstructure Class A/B/SPOS/PCAS/CAS execution, CA & +2R ratchet."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
import math
from typing import Any, Dict, List, Optional, Tuple
import zoneinfo

from swing_automate.backtest_engine.calendar_engine import (
    M7SessionCalendar,
    TickSizeEngine,
    round_to_tick_down,
    round_to_tick_up,
)
from swing_automate.backtest_engine.data_universe import (
    BarIntegrityValidator,
    M7EffectiveCloseSeries,
    PITUniverseManager,
)
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import M7PortfolioLedger
from swing_automate.backtest_engine.models import (
    BacktestConfig,
    BrokerOMSCAHandling,
    CASExitRouting,
    CASSchedule,
    ClassAPricingPolicy,
    CorporateActionEvent,
    CorporateActionType,
    EMA20ExitVariant,
    ExecutionClassification,
    FractionalReceivable,
    InvalidPostRoundingHierarchyError,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    RatchetState,
    SPOSCategory,
    SameSessionRatchetPolicy,
    SimulatedOrder,
    SimulatedTrade,
    SimulationMode,
)
from swing_automate.risk_engine.models import OrderType
from swing_automate.scoring_engine.models import EligibilityStatus, PricingGeometry, ScoredCandidate
from swing_automate.setup_engine.models import SetupLifecycleState

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


# =============================================================================
# M5/M6 -> M7 Candidate & Tick-Size Adapter (Resolves Blocker B2)
# =============================================================================


@dataclass(frozen=True)
class AdaptedCandidate:
    """Thin M7 adapter projecting frozen M5 ScoredCandidate onto dynamic tick & OrderType."""

    original_candidate: ScoredCandidate
    symbol: str
    setup_id: str
    order_class: OrderClass
    order_type: OrderType
    tick_size: float
    trigger_price: float
    sim_entry: float  # M6 reads candidate.sim_entry -> OrderSlip.limit_price
    stop_loss: float
    risk_pct: float
    net_score: float
    sort_key: Tuple[Any, ...]
    sector: str
    industry: str
    adto_20: float
    circuit_band_pct: float
    base_stage: int
    quality_tier: Any
    pattern_type: Any
    eligibility: Any
    is_exceptional: bool = False


class M5M6ToM7CandidateAdapter:
    """
    Reconciles frozen M5 PricingEngine (TICK_SIZE=0.05) with M7's 3-era dynamic tick engine
    prior to M6 RiskEngine.allocate_candidates() sizing so OrderSlip invariants match M7 ticks.
    """

    def __init__(self, tick_engine: TickSizeEngine) -> None:
        self.tick_engine = tick_engine

    def adapt_candidate(
        self,
        candidate: ScoredCandidate,
        next_session_date: date,
        unadjusted_closes: Optional[Dict[date, float]],
        sector: str = "General",
        industry: str = "General",
        adto_20: float = 50_000_000.0,
        ipo_listing_date: Optional[date] = None,
        ipo_issue_price: Optional[float] = None,
        marketable_slippage_pct: float = 1.50,
    ) -> Tuple[Optional[AdaptedCandidate], Optional[str]]:
        if candidate.eligibility.status != EligibilityStatus.BUY_ELIGIBLE:
            return None, f"INELIGIBLE_{candidate.eligibility.status.value}"

        ref_price = self.tick_engine.resolve_reference_price(
            session_date=next_session_date,
            unadjusted_closes=unadjusted_closes,
            ipo_listing_date=ipo_listing_date,
            ipo_issue_price=ipo_issue_price,
        )
        if ref_price is None:
            ref_price = candidate.pricing.entry_ref

        tick = self.tick_engine.get_tick_size(session_date=next_session_date, ref_price=ref_price)

        lc_val = (
            candidate.setup.lifecycle_state.value
            if hasattr(candidate.setup.lifecycle_state, "value")
            else str(candidate.setup.lifecycle_state)
        )
        # CONFIRMED breakouts enter next morning via pre-open BUY_LIMIT pullback (Class B);
        # NEAR_TRIGGER / TRIGGERED enter via intraday stop-limit breakout (Class A -> BUY_MARKETABLE_LIMIT).
        if lc_val in (SetupLifecycleState.CONFIRMED.value, "CONFIRMED_BREAKOUT"):
            order_class = OrderClass.CLASS_B_BUY_LIMIT
            order_type = OrderType.BUY_LIMIT
            raw_trigger = candidate.pricing.entry_ref
            raw_limit = candidate.pricing.sim_entry
        else:
            order_class = OrderClass.CLASS_A_STOP_LIMIT
            order_type = OrderType.BUY_MARKETABLE_LIMIT
            raw_trigger = candidate.pricing.entry_ref
            raw_limit = max(candidate.pricing.sim_entry, candidate.pricing.entry_ref * (1.0 + 0.0020))

        try:
            s_init, p_trig, p_lim = self.tick_engine.round_and_validate_order_prices(
                stop_raw=candidate.pricing.stop_loss,
                trigger_raw=raw_trigger,
                limit_raw=raw_limit,
                tick=tick,
            )
        except InvalidPostRoundingHierarchyError:
            return None, "INVALID_POST_ROUNDING_HIERARCHY"

        # M6 BUY_MARKETABLE_LIMIT reserves sim_entry * (1 + 0.015), so setting sim_entry = p_lim
        # ensures OrderSlip.reservation_price >= p_lim and never throws BrokerExecutionProtocolError.
        risk_pct = ((p_lim - s_init) / p_lim) * 100.0 if p_lim > 0 else 999.0
        base_stage = getattr(candidate.setup, "cycle_number", 1)
        cb_pct = 20.0
        gate10 = next((g for g in getattr(candidate.eligibility, "gates", []) if getattr(g, "gate_number", 0) == 10), None)
        if gate10 is not None and isinstance(getattr(gate10, "observed_value", None), (int, float)):
            cb_pct = float(gate10.observed_value)

        return (
            AdaptedCandidate(
                original_candidate=candidate,
                symbol=candidate.symbol,
                setup_id=candidate.setup.setup_id,
                order_class=order_class,
                order_type=order_type,
                tick_size=tick,
                trigger_price=p_trig,
                sim_entry=p_lim,
                stop_loss=s_init,
                risk_pct=risk_pct,
                net_score=candidate.score.net_score,
                sort_key=candidate.sort_key,
                sector=sector,
                industry=industry,
                adto_20=adto_20,
                circuit_band_pct=float(cb_pct),
                base_stage=base_stage,
                quality_tier=candidate.setup.quality_tier,
                pattern_type=candidate.setup.archetype,
                eligibility=candidate.eligibility,
            ),
            None,
        )


# =============================================================================
# L1 / L2 / Intraday Evidence Payloads
# =============================================================================


@dataclass(frozen=True)
class IntradayTick:
    timestamp: datetime
    price: float
    volume: int = 0
    best_ask: Optional[float] = None
    ask_qty_at_or_below_limit: Optional[int] = None
    best_bid: Optional[float] = None
    bid_qty: Optional[int] = None


@dataclass(frozen=True)
class SessionMarketSnapshot:
    symbol: str
    session_date: date
    open_price: float
    high_price: float
    low_price: float
    close_price: float
    volume: int
    adv20_prev: float
    upper_circuit: Optional[float] = None
    lower_circuit: Optional[float] = None
    has_exchange_halt_log: bool = False
    is_cas_eligible: bool = False
    cas_ref_price: Optional[float] = None
    cas_ref_tier: str = "FINAL_15M_VWAP"
    cas_equilibrium_price: Optional[float] = None
    cas_l2_matched_qty: Optional[int] = None
    preopen_equilibrium_price: Optional[float] = None
    preopen_l2_ask_qty: Optional[int] = None
    cont_open_price: Optional[float] = None
    continuous_high: Optional[float] = None
    continuous_low: Optional[float] = None
    continuous_close: Optional[float] = None
    pre_cutoff_volume: Optional[int] = None
    intraday_ticks: Optional[List[IntradayTick]] = None
    has_l2_orderbook: bool = False
    spos_category: Optional[SPOSCategory] = None
    spos_issue_base_price: Optional[float] = None
    spos_unique_pan_buyers: int = 0
    spos_unique_pan_sellers: int = 0
    is_pcas: bool = False


@dataclass(frozen=True)
class EntryExecutionOutcome:
    order: SimulatedOrder
    filled_shares: int
    fill_price: Optional[float]
    classification: ExecutionClassification
    execution_timestamp: Optional[datetime]
    terminal_timestamp: Optional[datetime]
    reason_code: str
    remainder_shares: int = 0
    auction_shares: int = 0
    continuous_rollover_shares: int = 0
    warnings: Tuple[str, ...] = ()


# =============================================================================
# Core Microstructure Execution Simulator
# =============================================================================


class MicrostructureExecutionSimulator:
    """Implements §4.2–§4.5, §5.1, CAS/SPOS/PCAS, CA handling, and EMA20 trailing exits."""

    def __init__(
        self,
        config: BacktestConfig,
        calendar: M7SessionCalendar,
        tick_engine: TickSizeEngine,
        fee_engine: FourEraFeeEngine,
    ) -> None:
        self.config = config
        self.calendar = calendar
        self.tick_engine = tick_engine
        self.fee_engine = fee_engine

    def compute_causal_entry_cap(self, adv20_prev: float) -> int:
        return math.floor(self.config.entry_adv20_cap_pct * max(0.0, adv20_prev))

    def compute_causal_exit_cap(self, adv20_prev: float) -> int:
        return math.floor(self.config.exit_adv20_cap_pct * max(0.0, adv20_prev))

    def compute_causal_cas_exit_cap(self, adv20_prev: float, pre_cutoff_vol: Optional[int] = None) -> int:
        if pre_cutoff_vol is not None and pre_cutoff_vol >= 0:
            return math.floor(self.config.cas_exit_adv20_cap_pct * float(pre_cutoff_vol))
        return math.floor(self.config.cas_exit_adv20_cap_pct * max(0.0, adv20_prev))

    # -------------------------------------------------------------------------
    # Class A Breakout Stop-Limit Execution (§4.2.2 - §4.2.3)
    # -------------------------------------------------------------------------

    def simulate_class_a_entry(self, order: SimulatedOrder, bar: SessionMarketSnapshot) -> EntryExecutionOutcome:
        sched = self.calendar.get_session_schedule(bar.session_date)
        assert sched is not None
        cas_sched = self.calendar.get_cas_schedule(bar.symbol, bar.session_date, bar.is_cas_eligible)
        t_cont_open = datetime.combine(bar.session_date, sched.t_cont_open, tzinfo=IST)
        t_expiry = datetime.combine(
            bar.session_date,
            cas_sched.t_cts_cutoff if cas_sched.is_cas_applicable else sched.t_cont_close,
            tzinfo=IST,
        )
        expiry_code = "CAS_CTS_CUTOFF_EXPIRED" if cas_sched.is_cas_applicable else "EOD_EXPIRY_UNFILLED"
        warnings: List[str] = []

        # Daily continuous range guard on CAS days
        c_high = bar.continuous_high if bar.continuous_high is not None else bar.high_price
        c_low = bar.continuous_low if bar.continuous_low is not None else bar.low_price
        if cas_sched.is_cas_applicable and bar.intraday_ticks is None and bar.continuous_high is None:
            warnings.append("CAS_DAILY_OHLC_BOUNDARY_WARNING")

        q_cap = self.compute_causal_entry_cap(bar.adv20_prev)
        q_exec_target = min(order.remaining_quantity, q_cap) if q_cap > 0 else 0

        # Upper circuit locked freeze
        if (
            bar.upper_circuit is not None
            and bar.open_price >= bar.upper_circuit
            and bar.high_price <= bar.upper_circuit
            and (bar.preopen_l2_ask_qty == 0 or not bar.has_l2_orderbook)
        ):
            order.status = OrderLifecycleStatus.EXPIRED
            return EntryExecutionOutcome(
                order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, expiry_code, warnings=tuple(warnings)
            )

        # Path 1: Intraday / L2 Replay
        if bar.intraday_ticks:
            triggered = False
            auction_open = bar.preopen_equilibrium_price if bar.preopen_equilibrium_price is not None else bar.open_price
            if auction_open >= order.trigger_price:
                triggered = True
                order.status = OrderLifecycleStatus.TRIGGERED

            for tick in bar.intraday_ticks:
                if tick.timestamp < t_cont_open:
                    continue
                if tick.timestamp >= t_expiry:
                    break
                if not triggered and tick.price >= order.trigger_price:
                    triggered = True
                    order.status = OrderLifecycleStatus.TRIGGERED
                    if tick.price <= order.stop_price:
                        order.status = OrderLifecycleStatus.CANCELLED
                        return EntryExecutionOutcome(
                            order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, tick.timestamp, "INTRADAY_TRIGGER_STOP_VIOLATION"
                        )
                if triggered:
                    if tick.price <= order.stop_price and tick.timestamp > t_cont_open:
                        # Ambiguity resolved cleanly: stop hit before ask available
                        pass
                    if bar.has_l2_orderbook:
                        if (
                            tick.best_ask is not None
                            and tick.best_ask <= order.limit_price
                            and (tick.ask_qty_at_or_below_limit or 0) >= q_exec_target
                            and q_exec_target > 0
                        ):
                            order.status = OrderLifecycleStatus.FILLED
                            return EntryExecutionOutcome(
                                order,
                                q_exec_target,
                                round(tick.best_ask, 2),
                                ExecutionClassification.VERIFIED_FILL,
                                tick.timestamp,
                                tick.timestamp,
                                "L2_ASK_DEPTH_VERIFIED_FILL",
                                remainder_shares=order.remaining_quantity - q_exec_target,
                            )
                    else:
                        # Trade-tick-only NEVER verifies ask depth -> strictly ASSUMED_SIMULATION_FILL
                        if tick.price <= order.limit_price and q_exec_target > 0:
                            fill_p = order.limit_price if self.config.class_a_pricing == ClassAPricingPolicy.LIMIT_CEILING else tick.price
                            order.status = OrderLifecycleStatus.FILLED
                            return EntryExecutionOutcome(
                                order,
                                q_exec_target,
                                round(fill_p, 2),
                                ExecutionClassification.ASSUMED_SIMULATION_FILL,
                                tick.timestamp,
                                tick.timestamp,
                                "TRADE_TICK_ASSUMED_FILL_NO_L2_DEPTH",
                                remainder_shares=order.remaining_quantity - q_exec_target,
                            )

            order.status = OrderLifecycleStatus.EXPIRED
            return EntryExecutionOutcome(
                order,
                0,
                None,
                ExecutionClassification.UNPROVEN_UNFILLED,
                None,
                t_expiry,
                expiry_code if triggered else "TRIGGER_NOT_REACHED",
            )

        # Path 2: Daily OHLC Replay
        # A1: Trigger Not Reached
        if c_high < order.trigger_price:
            order.status = OrderLifecycleStatus.EXPIRED
            return EntryExecutionOutcome(
                order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "TRIGGER_NOT_REACHED", warnings=tuple(warnings)
            )

        # A2: Auction Open at/below Limit (P_trigger <= Open <= P_limit)
        if order.trigger_price <= bar.open_price <= order.limit_price:
            order.status = OrderLifecycleStatus.TRIGGERED
            if q_exec_target <= 0:
                order.status = OrderLifecycleStatus.EXPIRED
                return EntryExecutionOutcome(order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "ADV20_CAP_ZERO")

            if self.config.class_a_pricing == ClassAPricingPolicy.AUCTION_PROXY:
                fill_p = bar.open_price
                warnings.append("OPTIMISTIC_CONTINUOUS_SLIPPAGE_WARNING")
            else:
                fill_p = order.limit_price
            order.status = OrderLifecycleStatus.FILLED
            return EntryExecutionOutcome(
                order,
                q_exec_target,
                round(fill_p, 2),
                ExecutionClassification.ASSUMED_SIMULATION_FILL,
                t_cont_open,
                t_cont_open,
                "A2_DAILY_OHLC_ASSUMED_FILL",
                remainder_shares=order.remaining_quantity - q_exec_target,
                warnings=tuple(warnings),
            )

        # A3 / A4: Open > P_limit
        if bar.open_price > order.limit_price:
            order.status = OrderLifecycleStatus.TRIGGERED
            if c_low > order.limit_price:
                order.status = OrderLifecycleStatus.EXPIRED
                return EntryExecutionOutcome(order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, expiry_code)
            if c_low <= order.stop_price:
                # Pullback hit stop without verified order
                order.status = OrderLifecycleStatus.CANCELLED
                return EntryExecutionOutcome(order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "A4_PULLBACK_STOP_VIOLATED")
            order.status = OrderLifecycleStatus.FILLED
            return EntryExecutionOutcome(
                order,
                q_exec_target,
                order.limit_price,
                ExecutionClassification.ASSUMED_SIMULATION_FILL,
                t_cont_open + timedelta(minutes=30),
                t_cont_open + timedelta(minutes=30),
                "A3_PULLBACK_AT_LIMIT",
                remainder_shares=order.remaining_quantity - q_exec_target,
                warnings=tuple(warnings),
            )

        # Open < P_trigger <= High (A5 vs A6)
        order.status = OrderLifecycleStatus.TRIGGERED
        if c_low <= order.stop_price:
            # A6 Spanning Structural Stop
            if self.config.simulation_mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
                order.status = OrderLifecycleStatus.CANCELLED
                return EntryExecutionOutcome(
                    order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "A6_AMBIGUOUS_INTRADAY_CANCELLED"
                )
            # Mode A assumes filled & stopped (-1R conservative sensitivity flagged)
            order.status = OrderLifecycleStatus.FILLED
            return EntryExecutionOutcome(
                order,
                q_exec_target,
                order.limit_price,
                ExecutionClassification.ASSUMED_SIMULATION_FILL,
                t_cont_open + timedelta(minutes=15),
                t_expiry,
                "A6_AMBIGUOUS_INTRADAY_ENTRY_STOP",
                remainder_shares=order.remaining_quantity - q_exec_target,
                warnings=("AMBIGUOUS_INTRADAY_ENTRY_STOP",),
            )

        # A5 Intraday Breakout
        order.status = OrderLifecycleStatus.FILLED
        return EntryExecutionOutcome(
            order,
            q_exec_target,
            order.limit_price,
            ExecutionClassification.ASSUMED_SIMULATION_FILL,
            t_cont_open + timedelta(minutes=15),
            t_cont_open + timedelta(minutes=15),
            "A5_INTRADAY_BREAKOUT_LIMIT",
            remainder_shares=order.remaining_quantity - q_exec_target,
            warnings=tuple(warnings),
        )

    # -------------------------------------------------------------------------
    # Class B Pullback Buy-Limit Auction & Rollover Execution (§4.3)
    # -------------------------------------------------------------------------

    def simulate_class_b_entry(self, order: SimulatedOrder, bar: SessionMarketSnapshot) -> EntryExecutionOutcome:
        sched = self.calendar.get_session_schedule(bar.session_date)
        assert sched is not None
        cas_sched = self.calendar.get_cas_schedule(bar.symbol, bar.session_date, bar.is_cas_eligible)
        t_match = datetime.combine(bar.session_date, sched.t_match_end, tzinfo=IST)
        t_cont_open = datetime.combine(bar.session_date, sched.t_cont_open, tzinfo=IST)
        t_expiry = datetime.combine(
            bar.session_date,
            cas_sched.t_cts_cutoff if cas_sched.is_cas_applicable else sched.t_cont_close,
            tzinfo=IST,
        )
        expiry_code = "CAS_CTS_CUTOFF_EXPIRED" if cas_sched.is_cas_applicable else "EOD_EXPIRY_UNFILLED"
        c_low = bar.continuous_low if bar.continuous_low is not None else bar.low_price

        # B6: Gap down at or below stop -> cancelled prior to continuous open
        if bar.open_price <= order.stop_price:
            order.status = OrderLifecycleStatus.CANCELLED
            return EntryExecutionOutcome(
                order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_match, "GAP_BELOW_STOP_CANCEL"
            )

        q_req = min(order.remaining_quantity, self.compute_causal_entry_cap(bar.adv20_prev))
        if q_req <= 0:
            order.status = OrderLifecycleStatus.EXPIRED
            return EntryExecutionOutcome(order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "ADV20_CAP_ZERO")

        # B1: Open < P_limit
        if bar.open_price < order.limit_price:
            if bar.has_l2_orderbook and bar.preopen_l2_ask_qty is not None:
                auct_q = min(q_req, bar.preopen_l2_ask_qty)
                cls_tag = ExecutionClassification.VERIFIED_FILL
            else:
                auct_cap = math.floor(self.config.class_b_below_limit_auction_pct * max(0.0, bar.adv20_prev))
                auct_q = min(q_req, auct_cap)
                cls_tag = ExecutionClassification.ASSUMED_SIMULATION_FILL

            rem_after_auct = q_req - auct_q
            cont_q = 0
            if rem_after_auct > 0 and c_low < order.limit_price and c_low > order.stop_price:
                cont_q = rem_after_auct

            total_q = auct_q + cont_q
            if total_q == 0:
                order.status = OrderLifecycleStatus.EXPIRED
                return EntryExecutionOutcome(order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, expiry_code)

            avg_p = (
                ((auct_q * bar.open_price) + (cont_q * order.limit_price)) / float(total_q)
                if cont_q > 0
                else bar.open_price
            )
            order.status = (
                OrderLifecycleStatus.FILLED if total_q == order.remaining_quantity else OrderLifecycleStatus.PARTIALLY_FILLED
            )
            return EntryExecutionOutcome(
                order,
                total_q,
                round(avg_p, 2),
                cls_tag,
                t_match if auct_q > 0 else t_cont_open,
                t_match if (total_q == order.remaining_quantity and cont_q == 0) else t_expiry,
                "B1_AUCTION_BELOW_LIMIT",
                remainder_shares=order.remaining_quantity - total_q,
                auction_shares=auct_q,
                continuous_rollover_shares=cont_q,
            )

        # B2: Open == P_limit
        if abs(bar.open_price - order.limit_price) < 1e-6:
            if bar.has_l2_orderbook and bar.preopen_l2_ask_qty is not None:
                auct_q = min(q_req, bar.preopen_l2_ask_qty)
                cls_tag = ExecutionClassification.VERIFIED_FILL
            else:
                auct_cap = math.floor(self.config.class_b_at_limit_auction_pct * max(0.0, bar.adv20_prev))
                auct_q = min(q_req, auct_cap)
                cls_tag = ExecutionClassification.ASSUMED_SIMULATION_FILL

            rem = q_req - auct_q
            cont_q = rem if (rem > 0 and c_low < order.limit_price and c_low > order.stop_price) else 0
            total_q = auct_q + cont_q
            if total_q == 0:
                order.status = OrderLifecycleStatus.EXPIRED
                return EntryExecutionOutcome(order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, expiry_code)

            order.status = (
                OrderLifecycleStatus.FILLED if total_q == order.remaining_quantity else OrderLifecycleStatus.PARTIALLY_FILLED
            )
            return EntryExecutionOutcome(
                order,
                total_q,
                order.limit_price,
                cls_tag,
                t_match if auct_q > 0 else t_cont_open,
                t_expiry,
                "B2_AUCTION_AT_LIMIT",
                remainder_shares=order.remaining_quantity - total_q,
                auction_shares=auct_q,
                continuous_rollover_shares=cont_q,
            )

        # Open > P_limit -> rolled over at T_cont_open(D)
        if c_low < order.limit_price:
            if c_low <= order.stop_price:
                if self.config.simulation_mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
                    order.status = OrderLifecycleStatus.CANCELLED
                    return EntryExecutionOutcome(
                        order, 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, t_expiry, "B3_AMBIGUOUS_STOP_CANCELLED"
                    )
            order.status = OrderLifecycleStatus.FILLED
            return EntryExecutionOutcome(
                order,
                q_req,
                order.limit_price,
                ExecutionClassification.ASSUMED_SIMULATION_FILL,
                t_cont_open + timedelta(minutes=20),
                t_cont_open + timedelta(minutes=20),
                "B3_CONTINUOUS_PENETRATION_FILL",
                remainder_shares=order.remaining_quantity - q_req,
                continuous_rollover_shares=q_req,
            )

        # B4 / B5: Exact touch (Low == P_limit) or never touched (Low > P_limit)
        order.status = OrderLifecycleStatus.EXPIRED
        return EntryExecutionOutcome(
            order,
            0,
            None,
            ExecutionClassification.UNPROVEN_UNFILLED,
            None,
            t_expiry,
            "B4_EXACT_TOUCH_UNPROVEN" if abs(c_low - order.limit_price) < 1e-6 else expiry_code,
        )

    # -------------------------------------------------------------------------
    # SPOS, PCAS, CAS Auction Exit Handling (§4.2.1.6 & §4.2.1.7)
    # -------------------------------------------------------------------------

    def simulate_spos_session(
        self,
        category: SPOSCategory,
        equilibrium_price: Optional[float],
        issue_base_price: Optional[float] = None,
        unique_pan_buyers: int = 0,
        unique_pan_sellers: int = 0,
    ) -> Tuple[bool, Optional[float], str, bool]:
        """
        Return (transition_to_continuous, open_price, reason_code, allow_oms_stop_routing).
        """
        if category == SPOSCategory.SPOS_IPO:
            if equilibrium_price is not None and equilibrium_price > 0:
                return True, equilibrium_price, "SPOS_IPO_EQUILIBRIUM", True
            return True, issue_base_price, "SPOS_IPO_NO_EQ_ISSUE_BASE_OPEN", True

        if category == SPOSCategory.SPOS_RELISTED:
            if equilibrium_price is not None and equilibrium_price > 0:
                return True, equilibrium_price, "SPOS_RELISTED_EQUILIBRIUM", True
            return False, None, "CA_SPOS_NO_EQUILIBRIUM_CANCELLED", False

        if category == SPOSCategory.SPOS_RESTRUCTURING:
            if equilibrium_price is not None and equilibrium_price > 0:
                return True, equilibrium_price, "SPOS_RESTRUCTURING_EQUILIBRIUM", True
            return False, None, "CA_SPOS_NO_EQUILIBRIUM_CANCELLED", False

        # SPOS_IC_IHC (SEBI/HO/MRD/MRD-PoD-3/P/CIR/2024/86): requires >=5 unique PAN buyers & sellers
        if (
            equilibrium_price is not None
            and equilibrium_price > 0
            and unique_pan_buyers >= 5
            and unique_pan_sellers >= 5
        ):
            return True, equilibrium_price, "SPOS_IHC_EQUILIBRIUM_QUORUM_MET", True
        return False, None, "SPOS_IHC_AWAITING_DISCOVERY", False

    def simulate_cas_sell_exit(
        self,
        symbol: str,
        sell_shares: int,
        limit_price: Optional[float],
        is_market_order: bool,
        bar: SessionMarketSnapshot,
        cas_sched: CASSchedule,
        is_iceberg: bool = False,
        carried_from_cts: bool = False,
    ) -> Tuple[int, Optional[float], ExecutionClassification, Optional[datetime], str]:
        """
        Evaluate CAS exit fill cleanly respecting:
        - Pre-08-Feb-2027 Iceberg rejection vs >=08-Feb-2027 conversion
        - ±3% reference price band
        - Zero-equilibrium non-fabrication (filled=0, execution_timestamp=NULL)
        - Causal capacity via ADV20(D-1) / V_pre_cutoff (never V_CAS(D))
        """
        t_cutoff = datetime.combine(bar.session_date, cas_sched.t_cts_cutoff, tzinfo=IST)
        t_match_end = datetime.combine(bar.session_date, cas_sched.t_match_end or time(15, 35), tzinfo=IST)

        if carried_from_cts and is_iceberg and not cas_sched.carry_forward_icebergs:
            return 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, "CAS_CTS_ICEBERG_DROPPED_AT_CUTOFF"

        ref_p = bar.cas_ref_price if bar.cas_ref_price is not None else (bar.continuous_close or bar.close_price)
        band_low = round(ref_p * (1.0 - cas_sched.band_pct / 100.0), 2)
        band_high = round(ref_p * (1.0 + cas_sched.band_pct / 100.0), 2)

        if not is_market_order and limit_price is not None:
            if limit_price < band_low or limit_price > band_high:
                return 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, "CAS_OUT_OF_BAND_CANCELLED"

        eq_p = bar.cas_equilibrium_price
        if eq_p is None or not math.isfinite(eq_p) or eq_p <= 0.0:
            # STRICT ZERO-FABRICATION: official close = P_cas_ref, ZERO CAS fill!
            return 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, "CAS_NO_EQUILIBRIUM_REF_CLOSE"

        if not is_market_order and limit_price is not None and eq_p < limit_price:
            return 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, "CAS_REMAINDER_UNFILLED"

        if bar.has_l2_orderbook and bar.cas_l2_matched_qty is not None:
            filled = min(sell_shares, bar.cas_l2_matched_qty)
            cls_tag = ExecutionClassification.VERIFIED_FILL
        else:
            cap = self.compute_causal_cas_exit_cap(bar.adv20_prev, pre_cutoff_vol=bar.pre_cutoff_volume)
            filled = min(sell_shares, cap)
            cls_tag = ExecutionClassification.ASSUMED_SIMULATION_FILL

        if filled <= 0:
            return 0, None, ExecutionClassification.UNPROVEN_UNFILLED, None, "CAS_REMAINDER_UNFILLED"
        return filled, round(eq_p, 2), cls_tag, t_match_end, "CAS_AUCTION_FILL"

    # -------------------------------------------------------------------------
    # Corporate Actions: Position Rebasing, OMS vs Exchange Custody (§4.4)
    # -------------------------------------------------------------------------

    def apply_corporate_action_to_holding(
        self,
        ledger: M7PortfolioLedger,
        ca: CorporateActionEvent,
        t_cum_effective_close: float,
        new_tick: float,
    ) -> Optional[FractionalReceivable]:
        sym = ca.symbol.upper()
        trd = ledger.open_trades.get(sym)
        if trd is None:
            return None

        if ca.action_type == CorporateActionType.CASH_DIVIDEND:
            amt = round(trd.remaining_shares * ca.dividend_per_share, 2)
            rec = FractionalReceivable(
                receivable_id=f"DIV_{sym}_{ca.ex_date.isoformat()}",
                symbol=sym,
                ex_date=ca.ex_date,
                payout_date=ca.payout_date,
                fractional_shares=0.0,
                allocated_cost_basis=0.0,
                current_mark_value=amt,
                source_type="CASH_DIVIDEND",
            )
            ledger.receivables[rec.receivable_id] = rec
            return rec

        if ca.action_type in (CorporateActionType.BONUS, CorporateActionType.SPLIT, CorporateActionType.REVERSE_SPLIT):
            k = ca.multiplier
            old_q = trd.remaining_shares
            q_entitled = old_q * k
            q_new = math.floor(q_entitled)
            frac = round(q_entitled - q_new, 8)
            p_cost_new = trd.entry_price / k
            b_total_old = trd.remaining_cost_basis
            b_shares = round((q_new / q_entitled) * b_total_old, 2) if q_entitled > 0 else 0.0
            b_frac = round(b_total_old - b_shares, 2)

            p_ref_ex = t_cum_effective_close / k
            rec_obj: Optional[FractionalReceivable] = None
            if frac > 1e-8:
                rec_val = round(frac * p_ref_ex, 2)
                rec_obj = FractionalReceivable(
                    receivable_id=f"FRAC_{sym}_{ca.ex_date.isoformat()}",
                    symbol=sym,
                    ex_date=ca.ex_date,
                    payout_date=ca.payout_date,
                    fractional_shares=frac,
                    allocated_cost_basis=b_frac,
                    current_mark_value=rec_val,
                    source_type="FRACTIONAL_SHARE",
                )
                ledger.receivables[rec_obj.receivable_id] = rec_obj

            trd.entry_price = p_cost_new
            trd.initial_stop = round_to_tick_down(trd.initial_stop / k, new_tick)
            trd.active_stop = round_to_tick_down(trd.active_stop / k, new_tick)
            trd.target_2r_price = round_to_tick_up(trd.target_2r_price / k, new_tick)
            trd.remaining_shares = q_new
            trd.initial_shares = max(1, math.floor(trd.initial_shares * k)) if q_new > 0 else trd.initial_shares
            trd.remaining_cost_basis = b_shares
            trd.last_clean_mark_price = p_ref_ex

            # Reverse-split guard: if whole shares drop to 0, cleanly close out ActiveHolding into Receivable-only
            if q_new == 0:
                ledger.closed_trades.append(ledger.open_trades.pop(sym))
            return rec_obj

        return None

    def settle_due_receivables(
        self,
        ledger: M7PortfolioLedger,
        session_date: date,
        raw_closes: Dict[str, float],
        effective_series: M7EffectiveCloseSeries,
        settlement_prices: Optional[Dict[str, float]] = None,
    ) -> float:
        settled_cash = 0.0
        for rec in list(ledger.receivables.values()):
            if rec.settled:
                continue
            # Update EOD mark on unresolved fractional shares
            if rec.source_type == "FRACTIONAL_SHARE" and rec.ex_date <= session_date:
                if rec.symbol in raw_closes:
                    c_eff = effective_series.get_effective_close(rec.symbol, session_date, raw_closes[rec.symbol])
                    rec.current_mark_value = round(rec.fractional_shares * c_eff, 2)

            if rec.payout_date is not None and session_date >= rec.payout_date:
                if rec.source_type == "CASH_DIVIDEND":
                    payout = rec.current_mark_value
                else:
                    settle_p = (
                        settlement_prices.get(rec.symbol)
                        if settlement_prices
                        else effective_series.get_effective_close(
                            rec.symbol, session_date, raw_closes.get(rec.symbol, rec.current_mark_value / max(1e-8, rec.fractional_shares))
                        )
                    )
                    payout = round(rec.fractional_shares * float(settle_p), 2)
                rec.payout_amount = payout
                rec.realized_pnl = round(payout - rec.allocated_cost_basis, 2)
                rec.current_mark_value = 0.0
                rec.settled = True
                ledger.free_cash = round(ledger.free_cash + payout, 2)
                ledger.settled_ca_cash_pnl = round(ledger.settled_ca_cash_pnl + rec.realized_pnl, 2)
                settled_cash += payout
        return settled_cash

    def handle_pending_orders_on_ex_date(
        self,
        ledger: M7PortfolioLedger,
        ca: CorporateActionEvent,
        new_tick: float,
        pre_market_dt: datetime,
    ) -> Tuple[List[SimulatedOrder], List[SimulatedOrder]]:
        cancelled: List[SimulatedOrder] = []
        resubmitted: List[SimulatedOrder] = []
        sym = ca.symbol.upper()
        k = ca.multiplier

        # Ordinary cash dividends do not rebase share counts or purge pending exchange-book orders.
        # Broker OMS orders remain active unless explicitly configured via cancel_oms_on_cash_dividend.
        if ca.action_type == CorporateActionType.CASH_DIVIDEND:
            if not self.config.cancel_oms_on_cash_dividend:
                return cancelled, resubmitted
            for oid, ord_obj in list(ledger.pending_orders.items()):
                if ord_obj.symbol.upper() != sym or ord_obj.status not in (
                    OrderLifecycleStatus.SUBMITTED,
                    OrderLifecycleStatus.PENDING,
                    OrderLifecycleStatus.PARTIALLY_FILLED,
                ):
                    continue
                if ord_obj.custody == OrderCustody.BROKER_OMS:
                    ord_obj.status = OrderLifecycleStatus.CANCELLED
                    ledger.release_order_reservation(oid, "CA_BROKER_OMS_DIVIDEND_CANCELLED")
                    ledger.audit.log_event(
                        ca.ex_date, oid, ord_obj.linked_position_id, sym, OrderLifecycleStatus.CANCELLED,
                        ExecutionClassification.UNPROVEN_UNFILLED, ord_obj.ordered_quantity, 0, None,
                        ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, pre_market_dt, "CA_BROKER_OMS_DIVIDEND_CANCELLED",
                    )
                    cancelled.append(ord_obj)
                    ledger.pending_orders.pop(oid, None)
            return cancelled, resubmitted

        for oid, ord_obj in list(ledger.pending_orders.items()):
            if ord_obj.symbol.upper() != sym or ord_obj.status not in (
                OrderLifecycleStatus.SUBMITTED,
                OrderLifecycleStatus.PENDING,
                OrderLifecycleStatus.PARTIALLY_FILLED,
            ):
                continue

            if ord_obj.custody == OrderCustody.EXCHANGE_BOOK:
                ord_obj.status = OrderLifecycleStatus.CANCELLED
                ledger.release_order_reservation(oid, "CA_EXCHANGE_ORDER_PURGED")
                ledger.audit.log_event(
                    ca.ex_date, oid, ord_obj.linked_position_id, sym, OrderLifecycleStatus.CANCELLED,
                    ExecutionClassification.UNPROVEN_UNFILLED, ord_obj.ordered_quantity, 0, None,
                    ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, pre_market_dt, "CA_EXCHANGE_ORDER_PURGED",
                )
                cancelled.append(ord_obj)
                ledger.pending_orders.pop(oid, None)
                continue

            # Broker-Held OMS Order
            if self.config.broker_oms_ca_policy == BrokerOMSCAHandling.AUTO_CANCEL_EX_DATE:
                ord_obj.status = OrderLifecycleStatus.CANCELLED
                ledger.release_order_reservation(oid, "CA_BROKER_OMS_CANCELLED")
                ledger.audit.log_event(
                    ca.ex_date, oid, ord_obj.linked_position_id, sym, OrderLifecycleStatus.CANCELLED,
                    ExecutionClassification.UNPROVEN_UNFILLED, ord_obj.ordered_quantity, 0, None,
                    ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, pre_market_dt, "CA_BROKER_OMS_CANCELLED",
                )
                cancelled.append(ord_obj)
                ledger.pending_orders.pop(oid, None)
            else:
                # CANCEL_AND_RESUBMIT_REBASED
                old_budget = ord_obj.ordered_quantity * max(0.01, ord_obj.limit_price - ord_obj.stop_price)
                ord_obj.status = OrderLifecycleStatus.CANCELLED
                ledger.release_order_reservation(oid, "CA_CANCEL_FOR_RESUBMIT")
                ledger.audit.log_event(
                    ca.ex_date, oid, ord_obj.linked_position_id, sym, OrderLifecycleStatus.CANCELLED,
                    ExecutionClassification.UNPROVEN_UNFILLED, ord_obj.ordered_quantity, 0, None,
                    ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, pre_market_dt, "CA_CANCEL_FOR_RESUBMIT",
                )
                cancelled.append(ord_obj)
                ledger.pending_orders.pop(oid, None)

                try:
                    s_new, trig_new, lim_new = self.tick_engine.round_and_validate_order_prices(
                        ord_obj.stop_price / k, ord_obj.trigger_price / k, ord_obj.limit_price / k, new_tick
                    )
                except InvalidPostRoundingHierarchyError:
                    continue

                q_new = math.floor(ord_obj.remaining_quantity * k)
                while q_new > 0 and q_new * (lim_new - s_new) > old_budget + 1e-6:
                    q_new -= 1
                if q_new < 1:
                    continue

                new_oid = f"{oid}_CA"
                sub_ts = pre_market_dt + timedelta(seconds=1)
                new_ord = SimulatedOrder(
                    order_id=new_oid,
                    symbol=sym,
                    setup_id=ord_obj.setup_id,
                    side=ord_obj.side,
                    order_class=ord_obj.order_class,
                    custody=OrderCustody.BROKER_OMS,
                    ordered_quantity=q_new,
                    trigger_price=trig_new,
                    limit_price=lim_new,
                    stop_price=s_new,
                    target_2r_price=round_to_tick_up(ord_obj.target_2r_price / k, new_tick),
                    tick_size=new_tick,
                    created_date=ca.ex_date,
                    decision_timestamp=pre_market_dt,
                    submission_timestamp=sub_ts,
                    status=OrderLifecycleStatus.PENDING,
                    regime_at_entry=ord_obj.regime_at_entry,
                    setup_archetype=ord_obj.setup_archetype,
                    sector=ord_obj.sector,
                    industry=ord_obj.industry,
                    parent_order_id=oid,
                )
                fees_est = self.fee_engine.calculate_charges(
                    sym, ca.ex_date, q_new, lim_new, "BUY", mutate_accumulators=False
                ).total_charges
                if ledger.reserve_for_order(new_ord, fees_est):
                    resubmitted.append(new_ord)

        return cancelled, resubmitted

    # -------------------------------------------------------------------------
    # Intraday / Daily +2R 5-State Ratchet & Exit Evaluation (§5.1, §9.1)
    # -------------------------------------------------------------------------

    def evaluate_position_session_exits(
        self,
        trade: SimulatedTrade,
        bar: SessionMarketSnapshot,
        ledger: M7PortfolioLedger,
        tick_size: float,
        entered_today_as_proven_open: bool = False,
        entered_today_intraday: bool = False,
    ) -> Tuple[List[TrancheRecord], List[str]]:
        """Evaluate stops, +2R partial exits, gap-through-stops, and lower-circuit locks."""
        tranches: List[TrancheRecord] = []
        tags: List[str] = []
        sched = self.calendar.get_session_schedule(bar.session_date)
        assert sched is not None
        settle_dt = self.calendar.get_next_trading_day(bar.session_date)
        cap_shares = self.compute_causal_exit_cap(bar.adv20_prev)

        # Lower circuit freeze -> zero fill guaranteed
        if (
            bar.lower_circuit is not None
            and bar.open_price <= bar.lower_circuit
            and bar.low_price <= bar.lower_circuit
            and bar.close_price <= bar.lower_circuit
            and not bar.has_l2_orderbook
        ):
            if bar.low_price <= trade.active_stop:
                trade.consecutive_zero_fill_sessions += 1
                if trade.consecutive_zero_fill_sessions > self.config.max_illiquidity_quarantine_days:
                    trade.illiquid_exit_lock = True
                    tags.append("ILLIQUID_EXIT_LOCK")
                tags.append("LOWER_CIRCUIT_ZERO_FILL")
                return tranches, tags

        # Use continuous intraday bounds on CAS days if daily OHLC only
        c_high = bar.continuous_high if bar.continuous_high is not None else bar.high_price
        c_low = bar.continuous_low if bar.continuous_low is not None else bar.low_price
        c_close = bar.continuous_close if bar.continuous_close is not None else bar.close_price

        # Intraday chronological ticks available
        if bar.intraday_ticks:
            for tk in bar.intraday_ticks:
                if trade.remaining_shares <= 0:
                    break
                if trade.ratchet_state == RatchetState.INITIAL_STOP_ACTIVE:
                    if tk.price <= trade.active_stop:
                        has_l2_bid = bar.has_l2_orderbook and (tk.bid_qty is not None and tk.bid_qty > 0)
                        qty_fill = min(trade.remaining_shares, cap_shares, tk.bid_qty) if has_l2_bid else min(trade.remaining_shares, cap_shares)
                        if qty_fill > 0:
                            cls_t = ExecutionClassification.VERIFIED_FILL if has_l2_bid else ExecutionClassification.ASSUMED_SIMULATION_FILL
                            rec = ledger.apply_exit_fill(trade.symbol, qty_fill, trade.active_stop, bar.session_date, settle_dt, "STOP_LOSS", cls_t)
                            if rec:
                                tranches.append(rec)
                        tags.append("VERIFIED_INTRADAY_SEQUENCE")
                        return tranches, tags

                    if tk.price >= trade.target_2r_price:
                        trade.ratchet_state = RatchetState.TARGET_REACHED
                        q_t1 = max(1, trade.remaining_shares // 2)
                        has_l2_bid = bar.has_l2_orderbook and (tk.bid_qty is not None and tk.bid_qty > 0)
                        qty_fill = min(q_t1, cap_shares, tk.bid_qty) if has_l2_bid else min(q_t1, cap_shares)
                        if qty_fill > 0:
                            cls_t = ExecutionClassification.VERIFIED_FILL if has_l2_bid else ExecutionClassification.ASSUMED_SIMULATION_FILL
                            rec = ledger.apply_exit_fill(trade.symbol, qty_fill, trade.target_2r_price, bar.session_date, settle_dt, "TARGET_2R_PARTIAL", cls_t)
                            if rec:
                                tranches.append(rec)
                        _, _, s_be, _ = self.fee_engine.compute_ex_ante_risk_and_targets(
                            trade.entry_date, trade.initial_shares, trade.entry_price, trade.initial_stop, tick_size
                        )
                        trade.active_stop = max(trade.active_stop, s_be)
                        trade.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED
                        tags.append("VERIFIED_INTRADAY_SEQUENCE")
                elif trade.ratchet_state == RatchetState.REMAINING_STOP_RATCHETED:
                    if tk.price <= trade.active_stop:
                        has_l2_bid = bar.has_l2_orderbook and (tk.bid_qty is not None and tk.bid_qty > 0)
                        qty_fill = min(trade.remaining_shares, cap_shares, tk.bid_qty) if has_l2_bid else min(trade.remaining_shares, cap_shares)
                        if qty_fill > 0:
                            cls_t = ExecutionClassification.VERIFIED_FILL if has_l2_bid else ExecutionClassification.ASSUMED_SIMULATION_FILL
                            rec = ledger.apply_exit_fill(trade.symbol, qty_fill, trade.active_stop, bar.session_date, settle_dt, "RATCHETED_BE_STOP", cls_t)
                            if rec:
                                tranches.append(rec)
                        trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED
                        return tranches, tags
            return tranches, tags

        # Daily-OHLC Replay
        # Gap through active stop at open
        if bar.open_price <= trade.active_stop:
            qty_fill = min(trade.remaining_shares, cap_shares)
            if qty_fill > 0:
                rec = ledger.apply_exit_fill(
                    trade.symbol, qty_fill, bar.open_price, bar.session_date, settle_dt, "GAP_THROUGH_STOP", ExecutionClassification.ASSUMED_SIMULATION_FILL
                )
                if rec:
                    tranches.append(rec)
                    tags.append("OVERNIGHT_GAP_SLIPPAGE")
            return tranches, tags

        # Gap above +2R target at open (Case B1)
        if trade.ratchet_state == RatchetState.INITIAL_STOP_ACTIVE and bar.open_price >= trade.target_2r_price:
            q_t1 = max(1, trade.remaining_shares // 2)
            qty_fill = min(q_t1, cap_shares)
            if qty_fill > 0:
                rec = ledger.apply_exit_fill(
                    trade.symbol, qty_fill, bar.open_price, bar.session_date, settle_dt, "TARGET_2R_GAP_OPEN", ExecutionClassification.ASSUMED_SIMULATION_FILL
                )
                if rec:
                    tranches.append(rec)
            _, _, s_be, _ = self.fee_engine.compute_ex_ante_risk_and_targets(
                trade.entry_date, trade.initial_shares, trade.entry_price, trade.initial_stop, tick_size
            )
            trade.active_stop = max(trade.active_stop, s_be)
            trade.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED
            if c_low <= trade.active_stop and trade.remaining_shares > 0:
                qty_2 = min(trade.remaining_shares, max(0, cap_shares - qty_fill))
                if qty_2 > 0:
                    rec2 = ledger.apply_exit_fill(
                        trade.symbol, qty_2, trade.active_stop, bar.session_date, settle_dt, "RATCHETED_BE_STOP", ExecutionClassification.ASSUMED_SIMULATION_FILL
                    )
                    if rec2:
                        tranches.append(rec2)
                trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED
            return tranches, tags

        # Active initial stop check
        if trade.ratchet_state == RatchetState.INITIAL_STOP_ACTIVE:
            if c_low <= trade.active_stop:
                if c_high >= trade.target_2r_price:
                    tags.append("AMBIGUOUS_STOP_BEFORE_TARGET")
                qty_fill = min(trade.remaining_shares, cap_shares)
                if qty_fill > 0:
                    rec = ledger.apply_exit_fill(
                        trade.symbol, qty_fill, trade.active_stop, bar.session_date, settle_dt, "INITIAL_STOP_HIT", ExecutionClassification.ASSUMED_SIMULATION_FILL
                    )
                    if rec:
                        tranches.append(rec)
                return tranches, tags

            if c_high >= trade.target_2r_price:
                q_t1 = max(1, trade.remaining_shares // 2)
                qty_fill = min(q_t1, cap_shares)
                if qty_fill > 0:
                    rec = ledger.apply_exit_fill(
                        trade.symbol, qty_fill, trade.target_2r_price, bar.session_date, settle_dt, "TARGET_2R_PARTIAL", ExecutionClassification.ASSUMED_SIMULATION_FILL
                    )
                    if rec:
                        tranches.append(rec)
                _, _, s_be, _ = self.fee_engine.compute_ex_ante_risk_and_targets(
                    trade.entry_date, trade.initial_shares, trade.entry_price, trade.initial_stop, tick_size
                )
                trade.active_stop = max(trade.active_stop, s_be)
                trade.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED

                # Check same-session S_net_be hit cleanly respecting CAS OMS stop suspension (B5)
                if c_low <= trade.active_stop and trade.remaining_shares > 0:
                    if not bar.is_cas_eligible and c_close <= trade.active_stop:
                        # Non-CAS Case B2: continuous Close <= S_net_be guarantees breach on or before close
                        qty_2 = min(trade.remaining_shares, max(0, cap_shares - qty_fill))
                        if qty_2 > 0:
                            rec2 = ledger.apply_exit_fill(
                                trade.symbol, qty_2, trade.active_stop, bar.session_date, settle_dt, "RATCHETED_BE_CLOSE_BREACH", ExecutionClassification.ASSUMED_SIMULATION_FILL
                            )
                            if rec2:
                                tranches.append(rec2)
                        trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED
                    else:
                        # Case B3 Ambiguous spanning bar (or CAS day where continuous close is unavailable)
                        tags.append("AMBIGUOUS_SAME_SESSION_RATCHET")
                        if self.config.same_session_ratchet_policy == SameSessionRatchetPolicy.CONSERVATIVE_EXIT:
                            qty_2 = min(trade.remaining_shares, max(0, cap_shares - qty_fill))
                            if qty_2 > 0:
                                rec2 = ledger.apply_exit_fill(
                                    trade.symbol, qty_2, trade.active_stop, bar.session_date, settle_dt, "AMBIGUOUS_CONSERVATIVE_BE_EXIT", ExecutionClassification.ASSUMED_SIMULATION_FILL
                                )
                                if rec2:
                                    tranches.append(rec2)
                            trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED
            return tranches, tags

        # Already ratcheted prior to today: check continuous stop hit
        if trade.ratchet_state == RatchetState.REMAINING_STOP_RATCHETED and c_low <= trade.active_stop:
            qty_fill = min(trade.remaining_shares, cap_shares)
            if qty_fill > 0:
                rec = ledger.apply_exit_fill(
                    trade.symbol, qty_fill, trade.active_stop, bar.session_date, settle_dt, "RATCHETED_BE_STOP", ExecutionClassification.ASSUMED_SIMULATION_FILL
                )
                if rec:
                    tranches.append(rec)
            trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED

        return tranches, tags

    def evaluate_ema20_eod_signal(
        self,
        trade: SimulatedTrade,
        close_eff: float,
        ema20_eff: Optional[float],
    ) -> bool:
        """
        Phase 4 EMA20 trailing exit (post-CAS finality, scheduling next-open execution).
        Strictly INACTIVE before +2R partial exit executes.
        """
        if trade.ratchet_state not in (RatchetState.REMAINING_STOP_RATCHETED, RatchetState.PARTIAL_EXIT_EXECUTED):
            return False
        if ema20_eff is None or not math.isfinite(ema20_eff) or ema20_eff <= 0.0:
            return False

        is_below = close_eff < ema20_eff
        if is_below:
            trade.consecutive_below_ema20 += 1
        else:
            trade.consecutive_below_ema20 = 0

        if self.config.ema20_exit_variant == EMA20ExitVariant.BASELINE_SINGLE_CLOSE:
            return is_below

        # EMA20_FILTERED_VARIANT: 2 consecutive closes < EMA20 OR single close <= 0.99 * EMA20
        return trade.consecutive_below_ema20 >= 2 or close_eff <= 0.99 * ema20_eff
