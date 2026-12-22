"""Adaptive Rolling-Trade Position Sizing & Regime-Aware Profit Target Engine."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime
import math
from typing import Deque, Dict, List, Optional, Tuple

from swing_automate.research_backtest.config import (
    AdaptiveRiskConfig,
    AdaptiveRiskTierName,
    AdaptiveTargetConfig,
    RiskTierSpec,
)
from swing_automate.scoring_engine.pricing import round_to_tick_up


@dataclass(frozen=True)
class ClosedTradeOutcome:
    """Minimal closed-trade outcome fed causally to RollingPerformanceTracker on exit settlement."""

    trade_id: str
    symbol: str
    close_date: date
    realized_net_pnl: float
    r_multiple: float


@dataclass(frozen=True)
class RollingPerformanceSnapshot:
    """Point-in-time rolling performance state over last N closed trades."""

    as_of_date: date
    window_trades: int
    closed_in_window: int
    wins: int
    losses: int
    net_realized_r: float
    avg_r: float
    consecutive_losses: int
    rolling_drawdown_pct: float
    active_tier: RiskTierSpec
    cooldown_remaining_sessions: int
    recovery_wins_accumulated: int
    transition_reason: str


@dataclass(frozen=True)
class AdaptiveSizingDecision:
    """Exact adaptive share quantity derived strictly from permitted rupee risk / stop distance."""

    approved: bool
    shares: int
    entry_price: float
    stop_price: float
    stop_distance: float
    permitted_risk_pct: float
    permitted_rupee_risk: float
    actual_rupee_risk: float
    active_tier_name: str
    rejection_reason: Optional[str] = None


@dataclass(frozen=True)
class TargetAdjustmentRecord:
    """Audit trail entry for initial profit target selection and subsequent updates."""

    timestamp: str
    symbol: str
    previous_target: Optional[float]
    new_target: float
    target_pct: float
    target_r: float
    reason: str


@dataclass(frozen=True)
class AdaptiveTargetPlan:
    """Initial adaptive profit objective supporting partial profit booking + uncapped trailing runner."""

    initial_target_price: float
    initial_target_pct: float
    initial_target_r: float
    partial_book_fraction: float
    regime_posture: str
    supply_regime: str
    rationale: str


class RollingPerformanceTracker:
    """
    Monitors rolling closed-trade performance (default last 4 closed trades)
    and enforces gradual recovery and defensive throttling without lookahead.
    """

    def __init__(self, config: Optional[AdaptiveRiskConfig] = None) -> None:
        self.config = config or AdaptiveRiskConfig()
        self._window: Deque[ClosedTradeOutcome] = deque(maxlen=self.config.rolling_window_trades)
        self._consecutive_losses: int = 0
        self._current_tier: RiskTierSpec = self.config.tier_normal
        self._cooldown_remaining: int = 0
        self._recovery_wins: int = 0
        self._peak_equity: float = 0.0
        self._rolling_dd_pct: float = 0.0
        self._last_transition_reason: str = "INITIAL_NORMAL"
        self.tier_history: List[Dict[str, object]] = []

    def _spec_for_name(self, name: AdaptiveRiskTierName) -> RiskTierSpec:
        mapping = {
            AdaptiveRiskTierName.NORMAL: self.config.tier_normal,
            AdaptiveRiskTierName.REDUCED_3_LOSSES: self.config.tier_reduced,
            AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED: self.config.tier_defensive_suspended,
            AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1: self.config.tier_recovery_step1,
            AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP2: self.config.tier_recovery_step2,
        }
        return mapping[name]

    def on_session_start(self, session_date: date, current_equity: float) -> RollingPerformanceSnapshot:
        """Update equity peak/drawdown and decrement suspension cooldown once per trading session."""
        if current_equity > self._peak_equity:
            self._peak_equity = current_equity
        if self._peak_equity > 0:
            self._rolling_dd_pct = max(0.0, ((self._peak_equity - current_equity) / self._peak_equity) * 100.0)

        if self._cooldown_remaining > 0:
            self._cooldown_remaining -= 1
            if self._cooldown_remaining == 0 and self._current_tier.tier == AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED:
                self._transition(
                    AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1,
                    session_date,
                    "COOLDOWN_EXPIRED_ENTER_RECOVERY_STEP1",
                )

        # Drawdown override checks if not already suspended
        if (
            self._rolling_dd_pct >= self.config.rolling_dd_defensive_trigger_pct
            and self._current_tier.tier not in (
                AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED,
                AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1,
            )
        ):
            target_tier = (
                AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED
                if self.config.suspend_entries_on_4_of_4_losses
                else AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1
            )
            self._cooldown_remaining = self.config.defensive_suspend_sessions
            self._recovery_wins = 0
            self._transition(target_tier, session_date, f"ROLLING_DD_{self._rolling_dd_pct:.2f}PCT_DEFENSIVE")
        elif (
            self._rolling_dd_pct >= self.config.rolling_dd_reduced_trigger_pct
            and self._current_tier.tier == AdaptiveRiskTierName.NORMAL
        ):
            self._recovery_wins = 0
            self._transition(
                AdaptiveRiskTierName.REDUCED_3_LOSSES,
                session_date,
                f"ROLLING_DD_{self._rolling_dd_pct:.2f}PCT_REDUCED",
            )

        return self.snapshot(session_date)

    def _transition(self, target: AdaptiveRiskTierName, as_of_date: date, reason: str) -> None:
        prev = self._current_tier.tier
        if prev == target and self._last_transition_reason == reason:
            return
        self._current_tier = self._spec_for_name(target)
        self._last_transition_reason = reason
        self.tier_history.append(
            {
                "date": as_of_date.isoformat(),
                "from_tier": prev.value,
                "to_tier": target.value,
                "reason": reason,
            }
        )

    def record_closed_trade(self, outcome: ClosedTradeOutcome) -> RollingPerformanceSnapshot:
        """Ingest one completed trade closure and recompute rolling risk tier."""
        self._window.append(outcome)
        is_win = outcome.realized_net_pnl > 0.0
        if is_win:
            self._consecutive_losses = 0
        else:
            self._consecutive_losses += 1

        wins = sum(1 for t in self._window if t.realized_net_pnl > 0.0)
        losses = sum(1 for t in self._window if t.realized_net_pnl <= 0.0)
        net_r = sum(t.r_multiple for t in self._window)
        avg_r = (net_r / float(len(self._window))) if self._window else 0.0

        n_closed = len(self._window)

        # Escalation downward on rolling loss concentrations (immediate protection)
        if (
            n_closed >= self.config.rolling_window_trades
            and losses >= self.config.losses_for_defensive_tier
        ) or self._consecutive_losses >= self.config.losses_for_defensive_tier:
            self._recovery_wins = 0
            if self.config.suspend_entries_on_4_of_4_losses:
                self._cooldown_remaining = self.config.defensive_suspend_sessions
                self._transition(
                    AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED,
                    outcome.close_date,
                    f"DEFENSIVE_TRIGGERED_{losses}_OF_{n_closed}_LOSSES_CONSEC_{self._consecutive_losses}",
                )
            else:
                self._transition(
                    AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1,
                    outcome.close_date,
                    f"DEFENSIVE_REDUCED_{losses}_OF_{n_closed}_LOSSES",
                )
            return self.snapshot(outcome.close_date)

        if n_closed >= self.config.rolling_window_trades and losses >= self.config.losses_for_reduced_tier:
            if self._current_tier.tier in (
                AdaptiveRiskTierName.NORMAL,
                AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP2,
            ):
                self._recovery_wins = 0
                self._transition(
                    AdaptiveRiskTierName.REDUCED_3_LOSSES,
                    outcome.close_date,
                    f"REDUCED_TRIGGERED_{losses}_OF_{n_closed}_LOSSES",
                )
                return self.snapshot(outcome.close_date)
            if not is_win:
                self._recovery_wins = 0
                return self.snapshot(outcome.close_date)

        # Gradual recovery only on winning trades when not blocked by rolling drawdown
        if is_win and self._current_tier.tier != AdaptiveRiskTierName.NORMAL:
            self._recovery_wins += 1
            needed = self.config.wins_required_per_recovery_step

            if self._current_tier.tier == AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED:
                if self._recovery_wins >= needed:
                    self._cooldown_remaining = 0
                    self._recovery_wins = 0
                    self._transition(
                        AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1,
                        outcome.close_date,
                        f"RECOVERY_WIN_STEP1_AFTER_{needed}_WINS",
                    )
            elif self._current_tier.tier == AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1:
                if self._recovery_wins >= needed and avg_r >= self.config.min_recovery_avg_r:
                    self._recovery_wins = 0
                    self._transition(
                        AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP2,
                        outcome.close_date,
                        f"RECOVERY_STEP2_AFTER_{needed}_WINS_AVG_R_{avg_r:.2f}",
                    )
            elif self._current_tier.tier in (
                AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP2,
                AdaptiveRiskTierName.REDUCED_3_LOSSES,
            ):
                if (
                    self._recovery_wins >= needed
                    and avg_r >= self.config.min_recovery_avg_r
                    and self._rolling_dd_pct < self.config.rolling_dd_reduced_trigger_pct
                ):
                    self._recovery_wins = 0
                    self._transition(
                        AdaptiveRiskTierName.NORMAL,
                        outcome.close_date,
                        f"FULL_NORMAL_RESTORED_AFTER_{needed}_WINS_AVG_R_{avg_r:.2f}",
                    )
        elif not is_win and self._current_tier.tier != AdaptiveRiskTierName.NORMAL:
            # Reset gradual recovery streak if a loss intervenes
            self._recovery_wins = 0

        return self.snapshot(outcome.close_date)

    def snapshot(self, as_of_date: date) -> RollingPerformanceSnapshot:
        wins = sum(1 for t in self._window if t.realized_net_pnl > 0.0)
        losses = sum(1 for t in self._window if t.realized_net_pnl <= 0.0)
        net_r = round(sum(t.r_multiple for t in self._window), 4)
        avg_r = round((net_r / float(len(self._window))), 4) if self._window else 0.0
        return RollingPerformanceSnapshot(
            as_of_date=as_of_date,
            window_trades=self.config.rolling_window_trades,
            closed_in_window=len(self._window),
            wins=wins,
            losses=losses,
            net_realized_r=net_r,
            avg_r=avg_r,
            consecutive_losses=self._consecutive_losses,
            rolling_drawdown_pct=round(self._rolling_dd_pct, 4),
            active_tier=self._current_tier,
            cooldown_remaining_sessions=self._cooldown_remaining,
            recovery_wins_accumulated=self._recovery_wins,
            transition_reason=self._last_transition_reason,
        )


class AdaptivePositionSizer:
    """
    Calculates position share count strictly as `floor(permitted_rupee_risk / stop_distance)`
    capped consistently across rolling heat, overlapping position count, cash, and liquidity.
    """

    @staticmethod
    def size_position(
        *,
        equity: float,
        free_cash: float,
        open_positions_and_pending_count: int,
        open_heat_rupees: float,
        gross_exposure_rupees: float,
        entry_price: float,
        stop_price: float,
        adv20_shares: float,
        snapshot: RollingPerformanceSnapshot,
        single_stock_max_pct: float = 20.0,
        participation_cap_pct: float = 10.0,
        min_cash_reserve_pct: float = 0.0,
        daily_new_risk_remaining_rupees: Optional[float] = None,
        committed_sector_exposure_rupees: float = 0.0,
        max_sector_capital_pct: float = 100.0,
        committed_industry_count: int = 0,
        max_industry_cluster_positions: int = 999,
        adto20_rupees: Optional[float] = None,
        max_adto_participation_pct: Optional[float] = None,
    ) -> AdaptiveSizingDecision:
        tier = snapshot.active_tier
        stop_dist = round(entry_price - stop_price, 4)

        if not tier.allow_new_entries:
            return AdaptiveSizingDecision(
                approved=False,
                shares=0,
                entry_price=entry_price,
                stop_price=stop_price,
                stop_distance=max(0.0, stop_dist),
                permitted_risk_pct=tier.risk_per_trade_pct,
                permitted_rupee_risk=0.0,
                actual_rupee_risk=0.0,
                active_tier_name=tier.tier.value,
                rejection_reason="DEFENSIVE_SUSPENSION_ACTIVE",
            )

        if stop_dist <= 0.0 or entry_price <= 0.0 or equity <= 0.0:
            return AdaptiveSizingDecision(
                approved=False,
                shares=0,
                entry_price=entry_price,
                stop_price=stop_price,
                stop_distance=max(0.0, stop_dist),
                permitted_risk_pct=tier.risk_per_trade_pct,
                permitted_rupee_risk=0.0,
                actual_rupee_risk=0.0,
                active_tier_name=tier.tier.value,
                rejection_reason="INVALID_ENTRY_STOP_GEOMETRY",
            )

        # Prevent overlapping positions + pending orders from bypassing rolling defensive limits
        if open_positions_and_pending_count >= tier.max_open_positions:
            return AdaptiveSizingDecision(
                approved=False,
                shares=0,
                entry_price=entry_price,
                stop_price=stop_price,
                stop_distance=stop_dist,
                permitted_risk_pct=tier.risk_per_trade_pct,
                permitted_rupee_risk=0.0,
                actual_rupee_risk=0.0,
                active_tier_name=tier.tier.value,
                rejection_reason=f"ADAPTIVE_MAX_POSITIONS_REACHED_{tier.tier.value}",
            )

        if committed_industry_count >= max_industry_cluster_positions:
            return AdaptiveSizingDecision(
                approved=False,
                shares=0,
                entry_price=entry_price,
                stop_price=stop_price,
                stop_distance=stop_dist,
                permitted_risk_pct=tier.risk_per_trade_pct,
                permitted_rupee_risk=0.0,
                actual_rupee_risk=0.0,
                active_tier_name=tier.tier.value,
                rejection_reason="INDUSTRY_CLUSTER_LIMIT_REACHED",
            )

        max_heat_rupees = equity * (tier.max_portfolio_heat_pct / 100.0)
        rem_heat = max(0.0, max_heat_rupees - open_heat_rupees)
        trade_risk_budget = equity * (tier.risk_per_trade_pct / 100.0)
        if daily_new_risk_remaining_rupees is not None:
            permitted_risk = min(trade_risk_budget, rem_heat, max(0.0, daily_new_risk_remaining_rupees))
        else:
            permitted_risk = min(trade_risk_budget, rem_heat)
        if permitted_risk < stop_dist:
            return AdaptiveSizingDecision(
                approved=False,
                shares=0,
                entry_price=entry_price,
                stop_price=stop_price,
                stop_distance=stop_dist,
                permitted_risk_pct=tier.risk_per_trade_pct,
                permitted_rupee_risk=round(permitted_risk, 2),
                actual_rupee_risk=0.0,
                active_tier_name=tier.tier.value,
                rejection_reason=f"ADAPTIVE_HEAT_OR_RISK_BUDGET_EXHAUSTED_{tier.tier.value}",
            )

        # Core requirement: shares strictly from permitted rupee risk / initial stop distance
        qty_risk = math.floor(permitted_risk / stop_dist)

        # Consistent capital/exposure/cluster/reserve/liquidity caps
        max_gross_rupees = equity * (tier.max_gross_exposure_pct / 100.0)
        rem_gross = max(0.0, max_gross_rupees - gross_exposure_rupees)
        max_single_stock = equity * (single_stock_max_pct / 100.0)
        max_sector_rupees = equity * (max_sector_capital_pct / 100.0)
        rem_sector = max(0.0, max_sector_rupees - committed_sector_exposure_rupees)
        min_cash_res = equity * (min_cash_reserve_pct / 100.0)
        usable_cash = max(0.0, free_cash - min_cash_res)
        qty_exposure = math.floor(
            min(usable_cash, rem_gross, rem_sector, max_single_stock) / (entry_price * 1.015)
        )
        if adto20_rupees is not None and max_adto_participation_pct is not None:
            max_liq_inr = adto20_rupees * (max_adto_participation_pct / 100.0)
            qty_liq = math.floor(max_liq_inr / entry_price)
        else:
            qty_liq = math.floor((adv20_shares * (participation_cap_pct / 100.0))) if adv20_shares > 0 else qty_risk

        final_qty = max(0, min(qty_risk, qty_exposure, qty_liq))
        if final_qty <= 0:
            return AdaptiveSizingDecision(
                approved=False,
                shares=0,
                entry_price=entry_price,
                stop_price=stop_price,
                stop_distance=stop_dist,
                permitted_risk_pct=tier.risk_per_trade_pct,
                permitted_rupee_risk=round(permitted_risk, 2),
                actual_rupee_risk=0.0,
                active_tier_name=tier.tier.value,
                rejection_reason="INSUFFICIENT_CASH_OR_EXPOSURE_HEADROOM",
            )

        return AdaptiveSizingDecision(
            approved=True,
            shares=final_qty,
            entry_price=entry_price,
            stop_price=stop_price,
            stop_distance=stop_dist,
            permitted_risk_pct=tier.risk_per_trade_pct,
            permitted_rupee_risk=round(permitted_risk, 2),
            actual_rupee_risk=round(final_qty * stop_dist, 2),
            active_tier_name=tier.tier.value,
            rejection_reason=None,
        )


class AdaptiveTargetEngine:
    """
    Computes regime-, performance-, volatility-, and structure-aware initial targets
    for partial profit booking while preserving runners via trailing stops.
    """

    def __init__(self, config: Optional[AdaptiveTargetConfig] = None) -> None:
        self.config = config or AdaptiveTargetConfig()

    def compute_initial_target(
        self,
        *,
        entry_price: float,
        stop_price: float,
        l1_regime: str,
        rolling_snapshot: RollingPerformanceSnapshot,
        supply_regime: str,
        high_overhead: Optional[float],
        ath_lifetime: Optional[float],
        atr_pct: Optional[float],
        tick_size: float = 0.05,
    ) -> AdaptiveTargetPlan:
        risk_unit = max(tick_size, entry_price - stop_price)
        weak_regime = l1_regime in ("L1_CORRECTION", "L1_DEFENSIVE_DISTRIBUTION", "L1_UNDER_PRESSURE")
        weak_perf = rolling_snapshot.active_tier.tier != AdaptiveRiskTierName.NORMAL

        if weak_regime or weak_perf:
            # Weak/defensive posture -> conservative 8-10% initial objective (lower end when both are weak)
            if weak_regime and weak_perf:
                pct = self.config.weak_regime_target_pct_min
            elif l1_regime == "L1_CORRECTION" or rolling_snapshot.active_tier.tier in (
                AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED,
                AdaptiveRiskTierName.DEFENSIVE_RECOVERY_STEP1,
            ):
                pct = self.config.weak_regime_target_pct_min
            else:
                pct = 0.5 * (self.config.weak_regime_target_pct_min + self.config.weak_regime_target_pct_max)
            raw_target = entry_price * (1.0 + pct / 100.0)
            # Respect nearby overhead resistance if meaningfully below percentage target yet > min R:R
            if (
                supply_regime == "TRAPPED_OVERHEAD_SUPPLY"
                and high_overhead is not None
                and high_overhead < raw_target
                and high_overhead >= entry_price + self.config.min_reward_to_risk_ratio * risk_unit
            ):
                raw_target = high_overhead
                rationale = f"WEAK_POSTURE_CAPPED_AT_OVERHEAD ({l1_regime}, {rolling_snapshot.active_tier.tier.value})"
            else:
                rationale = f"WEAK_POSTURE_CONSERVATIVE_{pct:.1f}PCT ({l1_regime}, {rolling_snapshot.active_tier.tier.value})"
        elif l1_regime == "L1_CONSTRUCTIVE_UPTREND":
            target_r = self.config.strong_regime_target_r
            if supply_regime in ("BLUE_SKY_EXPANSION", "ALL_TIME_HIGH_DISCOVERY"):
                target_r += self.config.strong_blue_sky_bonus_r
            if atr_pct is not None and atr_pct >= self.config.atr_volatility_extension_threshold_pct:
                target_r += 0.25
            raw_target = entry_price + target_r * risk_unit
            if (
                supply_regime == "TRAPPED_OVERHEAD_SUPPLY"
                and high_overhead is not None
                and high_overhead > entry_price + self.config.min_reward_to_risk_ratio * risk_unit
                and high_overhead < raw_target
            ):
                raw_target = high_overhead
                rationale = f"CONSTRUCTIVE_UPTREND_RESPECTS_OVERHEAD ({high_overhead:.2f})"
            elif (
                supply_regime == "CLEAN_52W_HIGH_STRUCTURAL"
                and ath_lifetime is not None
                and ath_lifetime > entry_price + 1.5 * risk_unit
                and ath_lifetime < raw_target
            ):
                raw_target = ath_lifetime
                rationale = f"CONSTRUCTIVE_UPTREND_ATH_RETEST ({ath_lifetime:.2f})"
            else:
                rationale = f"CONSTRUCTIVE_UPTREND_{target_r:.2f}R_{supply_regime}"
        else:
            # Neutral / L1_RALLY_ATTEMPT
            target_r = self.config.neutral_regime_target_r
            raw_target = entry_price + target_r * risk_unit
            if (
                supply_regime == "TRAPPED_OVERHEAD_SUPPLY"
                and high_overhead is not None
                and high_overhead > entry_price + self.config.min_reward_to_risk_ratio * risk_unit
                and high_overhead < raw_target
            ):
                raw_target = high_overhead
                rationale = f"RALLY_ATTEMPT_OVERHEAD_{high_overhead:.2f}"
            else:
                rationale = f"RALLY_ATTEMPT_{target_r:.2f}R_{supply_regime}"

        # Enforce minimum reward/risk floor so partial take-profit covers friction cleanly
        min_floor = entry_price + self.config.min_reward_to_risk_ratio * risk_unit
        target_p = round_to_tick_up(max(raw_target, min_floor), tick_size)
        final_pct = round(((target_p - entry_price) / entry_price) * 100.0, 2)
        final_r = round((target_p - entry_price) / risk_unit, 2)

        return AdaptiveTargetPlan(
            initial_target_price=target_p,
            initial_target_pct=final_pct,
            initial_target_r=final_r,
            partial_book_fraction=self.config.partial_book_fraction,
            regime_posture=l1_regime,
            supply_regime=supply_regime,
            rationale=rationale,
        )

    def evaluate_target_adjustment(
        self,
        *,
        symbol: str,
        session_date: date,
        entry_price: float,
        risk_unit: float,
        current_target: float,
        partial_already_booked: bool,
        l1_regime: str,
        rolling_snapshot: RollingPerformanceSnapshot,
        tick_size: float = 0.05,
    ) -> Tuple[float, Optional[TargetAdjustmentRecord]]:
        """
        If initial partial profit is not yet booked and environment drops to Correction/Defensive,
        tighten remaining initial target to conservative defensive % without prematurely closing runners.
        """
        if partial_already_booked or not self.config.enable_dynamic_target_tightening_on_regime_drop:
            return current_target, None

        severe_shift = (
            l1_regime == "L1_CORRECTION"
            or rolling_snapshot.active_tier.tier == AdaptiveRiskTierName.DEFENSIVE_4_LOSSES_SUSPENDED
        )
        if not severe_shift:
            return current_target, None

        defensive_cap = round_to_tick_up(
            entry_price * (1.0 + self.config.weak_regime_target_pct_min / 100.0), tick_size
        )
        min_floor = round_to_tick_up(
            entry_price + self.config.min_reward_to_risk_ratio * risk_unit, tick_size
        )
        tightened = max(min_floor, defensive_cap)
        if tightened < current_target - tick_size:
            adj = TargetAdjustmentRecord(
                timestamp=session_date.isoformat(),
                symbol=symbol,
                previous_target=round(current_target, 2),
                new_target=round(tightened, 2),
                target_pct=round(((tightened - entry_price) / entry_price) * 100.0, 2),
                target_r=round((tightened - entry_price) / max(1e-6, risk_unit), 2),
                reason=f"DYNAMIC_TIGHTEN_ON_{l1_regime}_{rolling_snapshot.active_tier.tier.value}",
            )
            return tightened, adj
        return current_target, None

