"""Dynamic Trailing Stop-Loss & Partial Profit Booking Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import math
from typing import List, Optional, Tuple

from swing_automate.backtest_engine.execution_sim import SessionMarketSnapshot
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import M7PortfolioLedger
from swing_automate.backtest_engine.models import (
    ExecutionClassification,
    RatchetState,
    SimulatedTrade,
    TrancheRecord,
)
from swing_automate.research_backtest.config import TrailingStopConfig, TrailingStopMethod
from swing_automate.scoring_engine.pricing import round_to_tick_down, round_to_tick_up


@dataclass(frozen=True)
class StopAdjustmentRecord:
    """Audit trail record for every stop-loss ratchet or trailing movement."""

    timestamp: str
    trade_id: str
    symbol: str
    method: str
    previous_stop: float
    new_stop: float
    reason: str
    high_watermark: float
    profit_pct: float
    r_multiple: float
    effective_date: str = ""


@dataclass
class TrailingPositionState:
    """Per-position causal trailing state tracked strictly from EOD <= D-1 before Session D."""

    trade_id: str
    symbol: str
    entry_price: float
    initial_stop: float
    risk_unit: float
    active_stop: float
    target_price: float
    partial_book_fraction: float
    partial_booked: bool = False
    breakeven_locked: bool = False
    profit_lock_active: bool = False
    highest_close_since_entry: float = 0.0
    highest_high_since_entry: float = 0.0
    target_calculation: str = ""
    profit_lock_floor_price: float = 0.0
    s_net_be_price: float = 0.0
    partial_target_hit_date: Optional[date] = None
    partial_exit_price: Optional[float] = None
    partial_qty_booked: int = 0
    partial_pct_booked: float = 0.0
    partial_exit_reason: str = ""
    partial_realized_pnl: float = 0.0
    stop_before_partial: Optional[float] = None
    stop_after_partial: Optional[float] = None
    execution_tags: List[str] = field(default_factory=list)
    stop_adjustments: List[StopAdjustmentRecord] = field(default_factory=list)


class DynamicTrailingStopEngine:
    """
    Systematic profit-protection & trailing-stop evaluator.

    Guarantees:
    - Forward-causal: Session D exits use ONLY the active stop known at D-1 EOD; EOD D
      trailing updates tighten the stop exclusively for Session D+1 onward.
    - Monotonic long stop invariant: active_stop NEVER moves downward (except exact CA scaling).
    - Conservative daily-bar ambiguity: if a bar touches both stop and target without a gap-above-target
      opening, stop triggers BEFORE target (`AMBIGUOUS_STOP_BEFORE_TARGET`).
    """

    def __init__(self, config: Optional[TrailingStopConfig] = None) -> None:
        self.config = config or TrailingStopConfig()

    def init_state(
        self,
        *,
        trade_id: str,
        symbol: str,
        entry_price: float,
        initial_stop: float,
        target_price: float,
        partial_book_fraction: float = 0.50,
        target_calculation: str = "",
        s_net_be_price: float = 0.0,
        tick_size: Optional[float] = None,
    ) -> TrailingPositionState:
        t_sz = tick_size or self.config.tick_size_fallback
        risk_u = max(t_sz, entry_price - initial_stop)
        lock_floor = round_to_tick_down(
            entry_price * (1.0 + self.config.profit_lock_floor_pct / 100.0), t_sz
        )
        return TrailingPositionState(
            trade_id=trade_id,
            symbol=symbol,
            entry_price=entry_price,
            initial_stop=initial_stop,
            risk_unit=risk_u,
            active_stop=initial_stop,
            target_price=target_price,
            partial_book_fraction=partial_book_fraction,
            highest_close_since_entry=entry_price,
            highest_high_since_entry=entry_price,
            target_calculation=target_calculation,
            profit_lock_floor_price=lock_floor,
            s_net_be_price=s_net_be_price,
        )

    @staticmethod
    def rebase_for_split(state: TrailingPositionState, multiplier_k: float, new_tick: float) -> None:
        """Exact corporate-action rebasing preserving economic stop distance without recording downward trail."""
        if multiplier_k <= 0.0:
            return
        state.entry_price = state.entry_price / multiplier_k
        state.initial_stop = round_to_tick_down(state.initial_stop / multiplier_k, new_tick)
        state.active_stop = round_to_tick_down(state.active_stop / multiplier_k, new_tick)
        state.risk_unit = max(new_tick, state.entry_price - state.initial_stop)
        state.target_price = round_to_tick_up(state.target_price / multiplier_k, new_tick)
        state.highest_close_since_entry = state.highest_close_since_entry / multiplier_k
        state.highest_high_since_entry = state.highest_high_since_entry / multiplier_k
        if state.profit_lock_floor_price > 0.0:
            state.profit_lock_floor_price = round_to_tick_down(state.profit_lock_floor_price / multiplier_k, new_tick)
        if state.s_net_be_price > 0.0:
            state.s_net_be_price = round_to_tick_up(state.s_net_be_price / multiplier_k, new_tick)
        if state.partial_exit_price is not None:
            state.partial_exit_price = round(state.partial_exit_price / multiplier_k, 4)
        if state.stop_before_partial is not None:
            state.stop_before_partial = round_to_tick_down(state.stop_before_partial / multiplier_k, new_tick)
        if state.stop_after_partial is not None:
            state.stop_after_partial = round_to_tick_down(state.stop_after_partial / multiplier_k, new_tick)

    def _record_partial_booking_and_lock(
        self,
        *,
        trade: SimulatedTrade,
        tstate: TrailingPositionState,
        rec: TrancheRecord,
        bar_date: date,
        fee_engine: FourEraFeeEngine,
        tick_size: float,
        stop_before: float,
        lock_reason: str,
    ) -> None:
        tstate.partial_booked = True
        tstate.partial_target_hit_date = bar_date
        tstate.partial_exit_price = rec.exit_price
        tstate.partial_qty_booked = rec.shares
        tstate.partial_pct_booked = (
            round((rec.shares / float(trade.initial_shares)) * 100.0, 2)
            if trade.initial_shares > 0
            else 0.0
        )
        tstate.partial_exit_reason = rec.exit_reason
        tstate.partial_realized_pnl = rec.net_pnl
        tstate.stop_before_partial = round(stop_before, 4)
        trade.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED
        _, _, s_be, _ = fee_engine.compute_ex_ante_risk_and_targets(
            trade.entry_date, trade.initial_shares, trade.entry_price, trade.initial_stop, tick_size
        )
        tstate.s_net_be_price = round(s_be, 4)
        if self.config.method == TrailingStopMethod.COST_STOP_S_NET_BE_AND_EMA20_RUNNER:
            raw_cost_stop = round_to_tick_down(tstate.entry_price + 1e-9, tick_size)
            fee_cost_stop = round_to_tick_up(s_be, tick_size) if s_be > 0.0 else raw_cost_stop
            cost_stop = max(raw_cost_stop, fee_cost_stop)
            tstate.profit_lock_floor_price = round(cost_stop, 4)
            # Nudge 1e-9 prevents round_to_tick_down inside _raise_stop from losing 1 tick on float representation
            desired_stop = max(stop_before, cost_stop + 1e-9)
        elif self.config.method == TrailingStopMethod.COST_STOP_AND_EMA20_RUNNER:
            cost_stop = round_to_tick_down(tstate.entry_price, tick_size)
            tstate.profit_lock_floor_price = round(cost_stop, 4)
            desired_stop = max(stop_before, cost_stop)
        else:
            lock_floor = round_to_tick_down(
                tstate.entry_price * (1.0 + self.config.profit_lock_floor_pct / 100.0), tick_size
            )
            tstate.profit_lock_floor_price = round(lock_floor, 4)
            desired_stop = max(stop_before, s_be, lock_floor)
        self._raise_stop(
            tstate=tstate,
            trade=trade,
            candidate_stop=desired_stop,
            as_of_date=bar_date,
            reason=lock_reason,
            tick_size=tick_size,
            effective_date=bar_date.isoformat(),
        )
        tstate.stop_after_partial = round(max(stop_before, tstate.active_stop), 4)

    def evaluate_session_exits(
        self,
        *,
        trade: SimulatedTrade,
        tstate: TrailingPositionState,
        bar: SessionMarketSnapshot,
        ledger: M7PortfolioLedger,
        fee_engine: FourEraFeeEngine,
        settle_date: date,
        cap_shares: int,
        tick_size: float,
        entered_today_as_proven_open: bool = False,
        entered_today_intraday: bool = False,
    ) -> Tuple[List[TrancheRecord], List[str]]:
        """
        Evaluate Session D gap-through-stop, stop hit, and partial target hit using ONLY
        the causal stop/target active from EOD <= D-1.
        """
        tranches: List[TrancheRecord] = []
        tags: List[str] = []

        if trade.remaining_shares <= 0:
            return tranches, tags

        # Sync trade.active_stop safely to never diverge below tstate.active_stop
        effective_stop = max(trade.active_stop, tstate.active_stop)
        trade.active_stop = effective_stop

        # Lower circuit freeze check -> zero fill guaranteed
        if (
            bar.lower_circuit is not None
            and bar.open_price <= bar.lower_circuit
            and bar.low_price <= bar.lower_circuit
            and bar.close_price <= bar.lower_circuit
            and not bar.has_l2_orderbook
        ):
            if bar.low_price <= effective_stop:
                trade.consecutive_zero_fill_sessions += 1
                tags.append("LOWER_CIRCUIT_ZERO_FILL")
                return tranches, tags

        c_high = bar.continuous_high if bar.continuous_high is not None else bar.high_price
        c_low = bar.continuous_low if bar.continuous_low is not None else bar.low_price
        c_close = bar.continuous_close if bar.continuous_close is not None else bar.close_price

        # 1. Overnight gap through active stop
        is_pct_trail_only = self.config.method == TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1
        is_v7_cost_ema20 = self.config.method in (
            TrailingStopMethod.COST_STOP_AND_EMA20_RUNNER,
            TrailingStopMethod.COST_STOP_S_NET_BE_AND_EMA20_RUNNER,
        )
        r_lbl = self.config.partial_target_r_label
        is_pct_trail_algo = self.config.method in (
            TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1,
            TrailingStopMethod.TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1,
        )
        is_fixed_2r_target = self.config.method in (
            TrailingStopMethod.TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1,
            TrailingStopMethod.FIXED_2R_EMA20_BASELINE,
        )
        has_trailed = (effective_stop > tstate.initial_stop + 1e-9) or tstate.breakeven_locked or tstate.partial_booked
        if not entered_today_intraday and bar.open_price <= effective_stop:
            qty_fill = min(trade.remaining_shares, cap_shares)
            if qty_fill > 0:
                if is_v7_cost_ema20:
                    reason = "GAP_THROUGH_COST_STOP" if tstate.partial_booked else "GAP_THROUGH_STOP"
                else:
                    reason = "GAP_THROUGH_TRAILING_STOP" if has_trailed else "GAP_THROUGH_STOP"
                rec = ledger.apply_exit_fill(
                    trade.symbol,
                    qty_fill,
                    bar.open_price,
                    bar.session_date,
                    settle_date,
                    reason,
                    ExecutionClassification.ASSUMED_SIMULATION_FILL,
                )
                if rec:
                    tranches.append(rec)
                    tags.append("OVERNIGHT_GAP_SLIPPAGE")
                    tstate.execution_tags.append(f"{bar.session_date.isoformat()}:OVERNIGHT_GAP_SLIPPAGE")
            return tranches, tags

        # 2. Gap open >= target (disabled ONLY for pure 1:1 percentage-trailing-only v4)
        if not is_pct_trail_only and not tstate.partial_booked and not entered_today_intraday and bar.open_price >= tstate.target_price:
            q_part = (
                max(1, int(math.floor(trade.remaining_shares * tstate.partial_book_fraction)))
                if trade.remaining_shares >= 2
                else trade.remaining_shares
            )
            qty_fill = min(q_part, cap_shares)
            if is_v7_cost_ema20:
                gap_exit_reason = f"TARGET_{r_lbl}_GAP_OPEN_PARTIAL"
            elif is_fixed_2r_target:
                gap_exit_reason = "TARGET_2R_GAP_OPEN_PARTIAL"
            else:
                gap_exit_reason = "ADAPTIVE_TARGET_GAP_OPEN_PARTIAL"
            if qty_fill > 0:
                rec = ledger.apply_exit_fill(
                    trade.symbol,
                    qty_fill,
                    bar.open_price,
                    bar.session_date,
                    settle_date,
                    gap_exit_reason,
                    ExecutionClassification.ASSUMED_SIMULATION_FILL,
                )
                if rec:
                    tranches.append(rec)
                    self._record_partial_booking_and_lock(
                        trade=trade,
                        tstate=tstate,
                        rec=rec,
                        bar_date=bar.session_date,
                        fee_engine=fee_engine,
                        tick_size=tick_size,
                        stop_before=effective_stop,
                        lock_reason="TARGET_GAP_OPEN_COST_PRICE_LOCK" if is_v7_cost_ema20 else "TARGET_GAP_OPEN_PROFIT_LOCK",
                    )
            if trade.remaining_shares > 0 and c_low <= tstate.active_stop:
                qty_2 = min(trade.remaining_shares, max(0, cap_shares - qty_fill))
                if qty_2 > 0:
                    rec2 = ledger.apply_exit_fill(
                        trade.symbol,
                        qty_2,
                        tstate.active_stop,
                        bar.session_date,
                        settle_date,
                        "COST_PRICE_STOP_HIT" if is_v7_cost_ema20 else "TRAILING_STOP_HIT",
                        ExecutionClassification.ASSUMED_SIMULATION_FILL,
                    )
                    if rec2:
                        tranches.append(rec2)
                        trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED
            return tranches, tags

        # 3. Same-session stop hit checked FIRST under conservative daily-bar ambiguity rule
        if c_low <= effective_stop:
            if not is_pct_trail_only and not tstate.partial_booked and c_high >= tstate.target_price and self.config.same_bar_stop_before_target:
                tags.append("AMBIGUOUS_STOP_BEFORE_TARGET")
                tstate.execution_tags.append(
                    f"{bar.session_date.isoformat()}:AMBIGUOUS_STOP_BEFORE_TARGET(L={c_low:.2f}<=S={effective_stop:.2f},H={c_high:.2f}>=T={tstate.target_price:.2f})"
                )
            qty_fill = min(trade.remaining_shares, cap_shares)
            if qty_fill > 0:
                if is_v7_cost_ema20:
                    reason = "COST_PRICE_STOP_HIT" if tstate.partial_booked else "INITIAL_STOP_HIT"
                elif is_pct_trail_algo:
                    reason = "PERCENTAGE_TRAIL_STOP_HIT" if has_trailed else "INITIAL_STOP_HIT"
                elif tstate.profit_lock_active:
                    reason = "TRAILING_PROFIT_LOCK_STOP_HIT"
                elif tstate.breakeven_locked:
                    reason = "TRAILING_BREAKEVEN_STOP_HIT"
                else:
                    reason = "INITIAL_STOP_HIT"
                rec = ledger.apply_exit_fill(
                    trade.symbol,
                    qty_fill,
                    effective_stop,
                    bar.session_date,
                    settle_date,
                    reason,
                    ExecutionClassification.ASSUMED_SIMULATION_FILL,
                )
                if rec:
                    tranches.append(rec)
                    if has_trailed:
                        trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED
            return tranches, tags

        # 4. Target reached during session without breaching active stop (disabled ONLY for pure 1:1 trailing-only v4)
        if not is_pct_trail_only and not tstate.partial_booked and c_high >= tstate.target_price:
            q_part = (
                max(1, int(math.floor(trade.remaining_shares * tstate.partial_book_fraction)))
                if trade.remaining_shares >= 2
                else trade.remaining_shares
            )
            qty_fill = min(q_part, cap_shares)
            if is_v7_cost_ema20:
                intraday_exit_reason = f"TARGET_{r_lbl}_PARTIAL"
            elif is_fixed_2r_target:
                intraday_exit_reason = "TARGET_2R_PARTIAL"
            else:
                intraday_exit_reason = "ADAPTIVE_TARGET_PARTIAL_BOOKED"
            if qty_fill > 0:
                rec = ledger.apply_exit_fill(
                    trade.symbol,
                    qty_fill,
                    tstate.target_price,
                    bar.session_date,
                    settle_date,
                    intraday_exit_reason,
                    ExecutionClassification.ASSUMED_SIMULATION_FILL,
                )
                if rec:
                    tranches.append(rec)
                    self._record_partial_booking_and_lock(
                        trade=trade,
                        tstate=tstate,
                        rec=rec,
                        bar_date=bar.session_date,
                        fee_engine=fee_engine,
                        tick_size=tick_size,
                        stop_before=effective_stop,
                        lock_reason=f"PARTIAL_{r_lbl}_COST_PRICE_LOCK" if is_v7_cost_ema20 else "PARTIAL_TARGET_PROFIT_LOCK",
                    )
                    # Check conservative same-session close breach of tightened stop
                    if trade.remaining_shares > 0 and not bar.is_cas_eligible and c_close <= tstate.active_stop:
                        qty_2 = min(trade.remaining_shares, max(0, cap_shares - qty_fill))
                        if qty_2 > 0:
                            rec2 = ledger.apply_exit_fill(
                                trade.symbol,
                                qty_2,
                                tstate.active_stop,
                                bar.session_date,
                                settle_date,
                                "COST_PRICE_STOP_CLOSE_BREACH" if is_v7_cost_ema20 else "TRAILING_CLOSE_BREACH_AFTER_PARTIAL",
                                ExecutionClassification.ASSUMED_SIMULATION_FILL,
                            )
                            if rec2:
                                tranches.append(rec2)
                                trade.ratchet_state = RatchetState.RATCHETED_STOP_TRIGGERED
                    elif trade.remaining_shares > 0 and c_low <= tstate.active_stop:
                        tags.append("AMBIGUOUS_SAME_SESSION_RATCHET")
                        tstate.execution_tags.append(
                            f"{bar.session_date.isoformat()}:AMBIGUOUS_SAME_SESSION_RATCHET(H={c_high:.2f}>=T={tstate.target_price:.2f},L={c_low:.2f}<=NewS={tstate.active_stop:.2f})"
                        )

        return tranches, tags

    def update_eod_trailing_stop(
        self,
        *,
        trade: SimulatedTrade,
        tstate: TrailingPositionState,
        session_date: date,
        high_today: float,
        close_today: float,
        atr14: Optional[float],
        swing_low: Optional[float],
        ema20: Optional[float],
        fee_engine: FourEraFeeEngine,
        tick_size: float,
        next_session_date: Optional[date] = None,
    ) -> Optional[StopAdjustmentRecord]:
        """
        Causal EOD update (using data finalized through `session_date`) tightening the stop
        for `session_date + 1` onward. Never lowers an existing long stop.
        """
        if trade.remaining_shares <= 0 or trade.quarantined:
            return None

        tstate.highest_high_since_entry = max(tstate.highest_high_since_entry, high_today)
        tstate.highest_close_since_entry = max(tstate.highest_close_since_entry, close_today)

        hwm = tstate.highest_high_since_entry
        profit_pct = ((hwm - tstate.entry_price) / tstate.entry_price) * 100.0 if tstate.entry_price > 0 else 0.0
        profit_r = (hwm - tstate.entry_price) / max(1e-6, tstate.risk_unit)
        eff_dt_str = next_session_date.isoformat() if next_session_date is not None else ""

        if self.config.method in (
            TrailingStopMethod.COST_STOP_AND_EMA20_RUNNER,
            TrailingStopMethod.COST_STOP_S_NET_BE_AND_EMA20_RUNNER,
        ):
            return None

        if self.config.method in (
            TrailingStopMethod.PERCENTAGE_TRAIL_1_TO_1,
            TrailingStopMethod.TARGET_2R_PLUS_PERCENTAGE_TRAIL_1_TO_1,
        ):
            if tstate.entry_price <= 0.0:
                return None
            prev_stop = max(tstate.active_stop, trade.active_stop)
            raw_prop_stop = tstate.initial_stop * (hwm / tstate.entry_price)
            if raw_prop_stop <= prev_stop:
                return None
            cand_rounded = round_to_tick_down(raw_prop_stop, tick_size)
            if cand_rounded <= prev_stop + 1e-9:
                return None
            stop_move_pct = ((cand_rounded - tstate.initial_stop) / max(1e-6, tstate.initial_stop)) * 100.0
            reason_str = (
                f"{self.config.method.value} (date={session_date.isoformat()}, HWM={hwm:.2f}, "
                f"stock={profit_pct:+.2f}%, stop={stop_move_pct:+.2f}%: {prev_stop:.2f}->{cand_rounded:.2f})"
            )
            return self._raise_stop(
                tstate=tstate,
                trade=trade,
                candidate_stop=cand_rounded,
                as_of_date=session_date,
                reason=reason_str,
                tick_size=tick_size,
                effective_date=eff_dt_str,
            )

        _, _, s_be, _ = fee_engine.compute_ex_ante_risk_and_targets(
            trade.entry_date, trade.initial_shares, trade.entry_price, trade.initial_stop, tick_size
        )

        best_candidate: Optional[float] = None
        best_reason: str = ""

        # Step 1: Breakeven milestone (+5% OR +1.0R)
        if profit_pct >= self.config.breakeven_trigger_pct or profit_r >= self.config.breakeven_trigger_r:
            tstate.breakeven_locked = True
            if s_be > tstate.active_stop:
                best_candidate = s_be
                best_reason = f"MILESTONE_BREAKEVEN_LOCK (HWM {hwm:.2f}, +{profit_pct:.1f}% / +{profit_r:.2f}R)"

        # Step 2: Profit-lock floor (+8% OR +1.5R -> lock >= max(+2.5%, +0.5R))
        if profit_pct >= self.config.profit_lock_trigger_pct or profit_r >= self.config.profit_lock_trigger_r:
            tstate.profit_lock_active = True
            floor_pct_p = tstate.entry_price * (1.0 + self.config.profit_lock_floor_pct / 100.0)
            floor_r_p = tstate.entry_price + self.config.profit_lock_floor_r * tstate.risk_unit
            lock_cand = round_to_tick_down(max(s_be, floor_pct_p, floor_r_p), tick_size)
            if lock_cand > (best_candidate or tstate.active_stop):
                best_candidate = lock_cand
                best_reason = f"MILESTONE_PROFIT_LOCK (HWM {hwm:.2f}, +{profit_pct:.1f}% / +{profit_r:.2f}R)"

        # Step 3: Method-specific trailing once breakeven milestone is reached
        if tstate.breakeven_locked and self.config.method != TrailingStopMethod.FIXED_2R_EMA20_BASELINE:
            method_cand: Optional[float] = None
            method_reason = ""
            if self.config.method == TrailingStopMethod.ATR_TRAIL:
                if atr14 is not None and atr14 > 0:
                    raw_atr = tstate.highest_high_since_entry - self.config.atr_multiplier * atr14
                    method_cand = round_to_tick_down(raw_atr, tick_size)
                    method_reason = f"ATR14_TRAIL ({self.config.atr_multiplier:.1f}x ATR={atr14:.2f} below HWM={hwm:.2f})"
            elif self.config.method == TrailingStopMethod.SWING_LOW_TRAIL:
                if swing_low is not None and swing_low > 0:
                    method_cand = round_to_tick_down(swing_low, tick_size)
                    method_reason = f"SWING_LOW_{self.config.swing_low_lookback_bars}D_TRAIL ({swing_low:.2f})"
            elif self.config.method == TrailingStopMethod.EMA20_TRAIL:
                if ema20 is not None and ema20 > 0 and close_today >= ema20:
                    method_cand = round_to_tick_down(ema20 * 0.995, tick_size)
                    method_reason = f"EMA20_PROTECT_TRAIL (EMA20={ema20:.2f})"
            elif self.config.method == TrailingStopMethod.HYBRID_STRUCTURAL:
                cands: List[Tuple[float, str]] = []
                if atr14 is not None and atr14 > 0:
                    cands.append(
                        (
                            round_to_tick_down(hwm - self.config.atr_multiplier * atr14, tick_size),
                            f"HYBRID_ATR ({hwm:.2f}-{self.config.atr_multiplier:.1f}x{atr14:.2f})",
                        )
                    )
                if swing_low is not None and swing_low > 0:
                    cands.append((round_to_tick_down(swing_low, tick_size), f"HYBRID_SWING_LOW ({swing_low:.2f})"))
                if ema20 is not None and ema20 > 0 and close_today >= ema20:
                    cands.append((round_to_tick_down(ema20 * 0.995, tick_size), f"HYBRID_EMA20 ({ema20:.2f})"))
                if cands:
                    method_cand, method_reason = max(cands, key=lambda x: x[0])

            # Never set EOD trailing stop above current close (would spuriously force instant next-open exit on noise)
            if method_cand is not None and method_cand < close_today:
                if method_cand > (best_candidate or tstate.active_stop):
                    best_candidate = method_cand
                    best_reason = method_reason

        if best_candidate is None:
            return None

        return self._raise_stop(
            tstate=tstate,
            trade=trade,
            candidate_stop=best_candidate,
            as_of_date=session_date,
            reason=best_reason,
            tick_size=tick_size,
            effective_date=eff_dt_str,
        )

    def _raise_stop(
        self,
        *,
        tstate: TrailingPositionState,
        trade: SimulatedTrade,
        candidate_stop: float,
        as_of_date: date,
        reason: str,
        tick_size: float,
        effective_date: str = "",
    ) -> Optional[StopAdjustmentRecord]:
        new_stop = round_to_tick_down(candidate_stop, tick_size)
        prev_stop = max(tstate.active_stop, trade.active_stop)
        if new_stop <= prev_stop + 1e-9:
            return None

        tstate.active_stop = new_stop
        trade.active_stop = new_stop
        if new_stop >= tstate.entry_price:
            tstate.breakeven_locked = True
        if (tstate.breakeven_locked or new_stop > tstate.initial_stop + 1e-9) and trade.ratchet_state == RatchetState.INITIAL_STOP_ACTIVE:
            trade.ratchet_state = RatchetState.REMAINING_STOP_RATCHETED

        hwm = tstate.highest_high_since_entry
        profit_pct = round(((hwm - tstate.entry_price) / max(1e-6, tstate.entry_price)) * 100.0, 2)
        profit_r = round((hwm - tstate.entry_price) / max(1e-6, tstate.risk_unit), 2)
        rec = StopAdjustmentRecord(
            timestamp=as_of_date.isoformat(),
            trade_id=tstate.trade_id,
            symbol=tstate.symbol,
            method=self.config.method.value,
            previous_stop=round(prev_stop, 2),
            new_stop=round(new_stop, 2),
            reason=reason,
            high_watermark=round(hwm, 2),
            profit_pct=profit_pct,
            r_multiple=profit_r,
            effective_date=effective_date,
        )
        tstate.stop_adjustments.append(rec)
        return rec

