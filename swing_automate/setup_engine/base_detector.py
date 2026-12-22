"""Base consolidation detection and lifecycle state machine for Milestone 3.

Evaluates daily OHLCV price action to identify institutional base archetypes,
enforces anti-creep anchor freezing, computes look-ahead free pivot prices,
evaluates supply dry-up and EOD breakout criteria, and executes state transitions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import logging
from typing import Optional, Tuple
import zoneinfo

import numpy as np
import pandas as pd

from swing_automate.data.calendar import MarketCalendar, market_calendar
from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseFailureReason,
    BaseGeometry,
    BaseLifecycleState,
    BaseState,
)

logger = logging.getLogger(__name__)
IST = zoneinfo.ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class BaseDetectorConfig:
    """Configurable numerical hypotheses for base detection."""

    pre_base_runup_pct: float = 20.0
    flag_runup_pct: float = 50.0
    flag_runup_max_weeks: int = 8
    flag_min_duration: int = 10
    flat_base_min_duration: int = 15
    conventional_min_duration: int = 20
    max_base_duration: int = 120
    flat_base_depth_max: float = 15.0
    conventional_depth_max: float = 35.0
    deep_base_allowance_max: float = 45.0
    benchmark_drawdown_trigger: float = 8.0
    handle_depth_max: float = 12.0
    anchor_creep_ceiling_pct: float = 3.0
    volume_dryup_threshold: float = 0.85
    deep_allowance_vdry: float = 0.75
    breakout_volume_mult: float = 1.50
    breakout_close_range_pos: float = 0.50
    support_breakdown_pct: float = 2.0
    post_breakout_stop_pct: float = 7.0
    post_breakout_eval_window: int = 10
    coiling_near_pivot_pct: float = 3.5
    pullback_from_pivot_pct: float = 5.0


class BaseDetector:
    """Detects consolidations and manages the base lifecycle state machine."""

    def __init__(
        self,
        config: Optional[BaseDetectorConfig] = None,
        calendar: Optional[MarketCalendar] = None,
        repository: Optional[Any] = None,
    ) -> None:
        self.config = config or BaseDetectorConfig()
        self.calendar = calendar or market_calendar
        self.repository = repository

    def evaluate_base(
        self,
        symbol: str,
        daily_df: pd.DataFrame,
        eval_dt: datetime,
        prev_state: Optional[BaseState] = None,
        benchmark_df: Optional[pd.DataFrame] = None,
        active_cycle_number: int = 1,
        base_stage: int = 1,
        prior_pivot_price: Optional[float] = None,
    ) -> Optional[BaseState]:
        """Evaluate base formation, progression, breakout, or invalidation as of eval_dt.

        Args:
            symbol: Stock symbol.
            daily_df: Daily OHLCV DataFrame up to eval_dt (indexed by Date/Datetime or with 'Date' col).
            eval_dt: Evaluation datetime (used for EOD finality check and as-of date).
            prev_state: Previous active BaseState if one was in progress.
            benchmark_df: Optional benchmark index daily DataFrame for deep base allowance check.
            active_cycle_number: Active macro cycle number from Milestone 2.
            base_stage: Current base stage (e.g. 1, 2, 3).
            prior_pivot_price: Prior confirmed pivot for advance calculation.

        Returns:
            Updated BaseState, or None if no base is forming or detected.
        """
        df = self._standardize_df(daily_df, eval_dt.date())
        if len(df) < 5:
            return None

        as_of_date = eval_dt.date()

        if prev_state is None and self.repository is not None:
            prev_state = self.repository.get_active_base_as_of(symbol, as_of_date)

        # Handle post-breakout monitoring if previous state was CONFIRMED_BREAKOUT
        if prev_state is not None and prev_state.lifecycle_state == BaseLifecycleState.CONFIRMED_BREAKOUT:
            return self._evaluate_post_breakout(prev_state, df, as_of_date)

        # If previous base was terminated (FAILED or INVALIDATED), it cannot transition further
        if prev_state is not None and prev_state.lifecycle_state in (
            BaseLifecycleState.FAILED,
            BaseLifecycleState.INVALIDATED,
        ):
            return prev_state

        # If an active base container already exists (FORMING or BREAKOUT_PENDING)
        if prev_state is not None and prev_state.lifecycle_state in (
            BaseLifecycleState.FORMING,
            BaseLifecycleState.BREAKOUT_PENDING,
        ):
            return self._progress_active_base(
                symbol=symbol,
                df=df,
                eval_dt=eval_dt,
                prev_state=prev_state,
                benchmark_df=benchmark_df,
                active_cycle_number=active_cycle_number,
                base_stage=base_stage,
            )

        # Otherwise, attempt to detect a new base starting from recent local highs
        return self._detect_new_base(
            symbol=symbol,
            df=df,
            eval_dt=eval_dt,
            benchmark_df=benchmark_df,
            active_cycle_number=active_cycle_number,
            base_stage=base_stage,
            prior_pivot_price=prior_pivot_price,
        )

    def _progress_active_base(
        self,
        symbol: str,
        df: pd.DataFrame,
        eval_dt: datetime,
        prev_state: BaseState,
        benchmark_df: Optional[pd.DataFrame],
        active_cycle_number: int,
        base_stage: int,
    ) -> BaseState:
        """Progress an existing active macro base container across time."""
        as_of_date = eval_dt.date()
        orig_geom = prev_state.geometry
        start_date = orig_geom.start_date
        orig_anchor_high = orig_geom.original_anchor_high

        # Slice bars from start_date to as_of_date
        base_df = df.loc[start_date:as_of_date]
        if base_df.empty:
            return prev_state

        length_days = len(base_df)
        curr_bar = base_df.iloc[-1]
        curr_high = float(curr_bar["High"])
        curr_low = float(curr_bar["Low"])
        curr_close = float(curr_bar["Close"])
        curr_vol = float(curr_bar["Volume"])

        # Check Support Breakdown (< Low_base * 0.98)
        prior_base_low = orig_geom.base_low
        support_level = prior_base_low * (1.0 - self.config.support_breakdown_pct / 100.0)
        base_low = float(base_df["Low"].min())
        if curr_close < support_level:
            geom = BaseGeometry(
                base_id=prev_state.base_id,
                symbol=symbol,
                start_date=start_date,
                original_anchor_high=orig_anchor_high,
                base_high=float(base_df["High"].max()),
                base_low=base_low,
                depth_pct=((float(base_df["High"].max()) - base_low) / float(base_df["High"].max())) * 100.0,
                length_days=length_days,
                pivot_price=orig_geom.pivot_price,
                pivot_date=orig_geom.pivot_date,
                archetype=orig_geom.archetype,
                volume_dryup_ratio=self._calculate_volume_dryup(df, as_of_date),
                prior_advance_pct=orig_geom.prior_advance_pct,
                is_deep_allowed=orig_geom.is_deep_allowed,
                deep_allowance_reason=orig_geom.deep_allowance_reason,
            )
            return BaseState(
                symbol=symbol,
                as_of_date=as_of_date,
                base_id=prev_state.base_id,
                geometry=geom,
                lifecycle_state=BaseLifecycleState.FAILED,
                base_stage=base_stage,
                is_base_on_base=prev_state.is_base_on_base,
                near_escalation=prev_state.near_escalation,
                cycle_number=active_cycle_number,
                failure_reason=BaseFailureReason.SUPPORT_BREAKDOWN,
                notes=f"Support broken: Close {curr_close:.2f} < {support_level:.2f}",
            )

        # Check Timeout Invalidation (> 120 sessions)
        if length_days > self.config.max_base_duration:
            return BaseState(
                symbol=symbol,
                as_of_date=as_of_date,
                base_id=prev_state.base_id,
                geometry=orig_geom,
                lifecycle_state=BaseLifecycleState.INVALIDATED,
                base_stage=base_stage,
                cycle_number=active_cycle_number,
                failure_reason=BaseFailureReason.TIMEOUT_EXPIRED,
                notes=f"Base exceeded max duration: {length_days} > {self.config.max_base_duration}d",
            )

        # Check Anti-Creep Boundary against original frozen anchor high
        creep_pct = ((curr_high - orig_anchor_high) / orig_anchor_high) * 100.0
        has_eod_finality = self.calendar.is_eod_ready(eval_dt)
        vol_ma20 = self._get_vol_ma20(df, as_of_date)
        is_breakout_vol = vol_ma20 is not None and curr_vol >= self.config.breakout_volume_mult * vol_ma20
        is_upper_half = self._is_upper_half_close(curr_bar)

        # Anti-Creep Ceiling Breach (> 3.0% above original anchor high)
        if creep_pct > self.config.anchor_creep_ceiling_pct:
            # Check if this qualifies as a confirmed breakout
            pivot_price = orig_geom.pivot_price
            if curr_close > pivot_price and is_breakout_vol and is_upper_half:
                if has_eod_finality:
                    return self._build_confirmed_breakout(
                        prev_state=prev_state,
                        base_df=base_df,
                        orig_anchor_high=orig_anchor_high,
                        as_of_date=as_of_date,
                        curr_close=curr_close,
                        curr_vol=curr_vol,
                        vol_ma20=vol_ma20,
                        active_cycle_number=active_cycle_number,
                        base_stage=base_stage,
                    )
                else:
                    # Intraday breakout cross in progress; held in BREAKOUT_PENDING until EOD finality
                    return BaseState(
                        symbol=symbol,
                        as_of_date=as_of_date,
                        base_id=prev_state.base_id,
                        geometry=orig_geom,
                        lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING,
                        base_stage=base_stage,
                        cycle_number=active_cycle_number,
                        notes="Intraday breakout attempt in progress; awaiting EOD settlement finality",
                    )
            else:
                # Creep breach without breakout criteria -> Boundary Expansion Invalidation
                return BaseState(
                    symbol=symbol,
                    as_of_date=as_of_date,
                    base_id=prev_state.base_id,
                    geometry=orig_geom,
                    lifecycle_state=BaseLifecycleState.INVALIDATED,
                    base_stage=base_stage,
                    cycle_number=active_cycle_number,
                    failure_reason=BaseFailureReason.BOUNDARY_EXPANSION,
                    notes=f"Anchor creep breach: High {curr_high:.2f} > 1.03 * Anchor {orig_anchor_high:.2f} without breakout criteria",
                )

        # Update base high and base low within acceptable creep ceiling
        peak_high = float(base_df["High"].max())
        depth_pct = round(((peak_high - base_low) / peak_high) * 100.0, 4)

        # Excessive Depth (> 45%) Invalidation
        if depth_pct > self.config.deep_base_allowance_max:
            is_deep_allowed, deep_reason = self._check_deep_allowance(
                symbol=symbol,
                base_df=base_df,
                benchmark_df=benchmark_df,
                start_date=start_date,
                df=df,
                as_of_date=as_of_date,
            )
            archetype = self._classify_archetype(
                orig_geom.prior_advance_pct, length_days, depth_pct, is_deep_allowed
            )
            geom = BaseGeometry(
                base_id=prev_state.base_id,
                symbol=symbol,
                start_date=start_date,
                original_anchor_high=orig_anchor_high,
                base_high=peak_high,
                base_low=base_low,
                depth_pct=depth_pct,
                length_days=length_days,
                pivot_price=orig_geom.pivot_price,
                archetype=archetype,
                volume_dryup_ratio=self._calculate_volume_dryup(df, as_of_date),
                prior_advance_pct=orig_geom.prior_advance_pct,
                is_deep_allowed=is_deep_allowed,
                deep_allowance_reason=deep_reason,
            )
            return BaseState(
                symbol=symbol,
                as_of_date=as_of_date,
                base_id=prev_state.base_id,
                geometry=geom,
                lifecycle_state=BaseLifecycleState.INVALIDATED,
                base_stage=base_stage,
                cycle_number=active_cycle_number,
                failure_reason=BaseFailureReason.EXCESSIVE_DEPTH,
                notes=f"Depth {depth_pct:.1f}% exceeded maximum allowed {self.config.deep_base_allowance_max}%",
            )

        # Check Deep Base Allowance (35% < depth <= 45%)
        is_deep_allowed = False
        deep_reason = None
        if depth_pct > self.config.conventional_depth_max:
            is_deep_allowed, deep_reason = self._check_deep_allowance(
                symbol=symbol,
                base_df=base_df,
                benchmark_df=benchmark_df,
                start_date=start_date,
                df=df,
                as_of_date=as_of_date,
            )
            if not is_deep_allowed:
                # Classify as Loose & Wide
                geom = BaseGeometry(
                    base_id=prev_state.base_id,
                    symbol=symbol,
                    start_date=start_date,
                    original_anchor_high=orig_anchor_high,
                    base_high=peak_high,
                    base_low=base_low,
                    depth_pct=depth_pct,
                    length_days=length_days,
                    pivot_price=orig_geom.pivot_price,
                    archetype=BaseArchetype.LOOSE_AND_WIDE,
                    volume_dryup_ratio=self._calculate_volume_dryup(df, as_of_date),
                    prior_advance_pct=orig_geom.prior_advance_pct,
                )
                return BaseState(
                    symbol=symbol,
                    as_of_date=as_of_date,
                    base_id=prev_state.base_id,
                    geometry=geom,
                    lifecycle_state=BaseLifecycleState.FORMING,
                    base_stage=base_stage,
                    cycle_number=active_cycle_number,
                    failure_reason=BaseFailureReason.LOOSE_AND_WIDE_REJECTION,
                    notes=f"Depth {depth_pct:.1f}% > 35% without qualifying benchmark or handle allowance",
                )

        # Compute look-ahead free pivot price
        pivot_price, pivot_date = self._calculate_pivot_price(base_df, peak_high, as_of_date)
        v_dry = self._calculate_volume_dryup(df, as_of_date)

        # Detect internal handle / contraction wave
        handle_pivot, contractions_count = self._detect_internal_handle(
            base_df=base_df, peak_high=peak_high, as_of_date=as_of_date
        )

        archetype = self._classify_archetype(
            orig_geom.prior_advance_pct, length_days, depth_pct, is_deep_allowed
        )

        geom = BaseGeometry(
            base_id=prev_state.base_id,
            symbol=symbol,
            start_date=start_date,
            original_anchor_high=orig_anchor_high,
            base_high=peak_high,
            base_low=base_low,
            depth_pct=depth_pct,
            length_days=length_days,
            pivot_price=pivot_price,
            pivot_date=pivot_date,
            archetype=archetype,
            volume_dryup_ratio=v_dry,
            prior_advance_pct=orig_geom.prior_advance_pct,
            is_deep_allowed=is_deep_allowed,
            deep_allowance_reason=deep_reason,
            handle_pivot=handle_pivot,
            contractions_count=contractions_count,
        )

        # Check Breakout Confirmation criteria
        min_len = self._get_min_length(archetype)
        dist_to_pivot = ((pivot_price - curr_close) / pivot_price) * 100.0

        # Breakout Attempt: Close crosses pivot
        if curr_close > pivot_price:
            if is_breakout_vol and is_upper_half and has_eod_finality:
                return self._build_confirmed_breakout(
                    prev_state=prev_state,
                    base_df=base_df,
                    orig_anchor_high=orig_anchor_high,
                    as_of_date=as_of_date,
                    curr_close=curr_close,
                    curr_vol=curr_vol,
                    vol_ma20=vol_ma20,
                    active_cycle_number=active_cycle_number,
                    base_stage=base_stage,
                )
            else:
                # Breakout attempt failed or unconfirmed at EOD -> maintain BREAKOUT_PENDING or FORMING
                logger.info(
                    f"[{symbol}] Breakout attempt on {as_of_date}: close={curr_close:.2f} > pivot={pivot_price:.2f}, "
                    f"vol_ratio={curr_vol / vol_ma20 if vol_ma20 else 0:.2f}, upper_half={is_upper_half}, eod_ready={has_eod_finality}"
                )
                return BaseState(
                    symbol=symbol,
                    as_of_date=as_of_date,
                    base_id=prev_state.base_id,
                    geometry=geom,
                    lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING,
                    base_stage=base_stage,
                    cycle_number=active_cycle_number,
                    notes="Intraday breakout cross without confirmed EOD volume/finality",
                )

        # Check BREAKOUT_PENDING transition criteria:
        # 1. Length >= L_min
        # 2. Depth <= 35% (or deep allowed)
        # 3. Near pivot (<= 3.5%)
        # 4. Supply dry-up
        vdry_threshold = self.config.deep_allowance_vdry if is_deep_allowed else self.config.volume_dryup_threshold
        is_supply_dry = v_dry is not None and v_dry <= vdry_threshold
        is_near_pivot = 0.0 <= dist_to_pivot <= self.config.coiling_near_pivot_pct

        if length_days >= min_len and is_near_pivot and is_supply_dry:
            return BaseState(
                symbol=symbol,
                as_of_date=as_of_date,
                base_id=prev_state.base_id,
                geometry=geom,
                lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING,
                base_stage=base_stage,
                cycle_number=active_cycle_number,
                notes=f"Coiling near pivot {pivot_price:.2f} (dist {dist_to_pivot:.2f}%, V_dry {v_dry:.2f})",
            )

        # Check pullback from BREAKOUT_PENDING back to FORMING (> 5.0% dip from pivot)
        if prev_state.lifecycle_state == BaseLifecycleState.BREAKOUT_PENDING:
            if dist_to_pivot > self.config.pullback_from_pivot_pct:
                return BaseState(
                    symbol=symbol,
                    as_of_date=as_of_date,
                    base_id=prev_state.base_id,
                    geometry=geom,
                    lifecycle_state=BaseLifecycleState.FORMING,
                    base_stage=base_stage,
                    cycle_number=active_cycle_number,
                    notes=f"Pulled back {dist_to_pivot:.1f}% from pivot; returned to FORMING",
                )
            else:
                # Remains in BREAKOUT_PENDING
                return BaseState(
                    symbol=symbol,
                    as_of_date=as_of_date,
                    base_id=prev_state.base_id,
                    geometry=geom,
                    lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING,
                    base_stage=base_stage,
                    cycle_number=active_cycle_number,
                )

        # Default: remains in FORMING
        return BaseState(
            symbol=symbol,
            as_of_date=as_of_date,
            base_id=prev_state.base_id,
            geometry=geom,
            lifecycle_state=BaseLifecycleState.FORMING,
            base_stage=base_stage,
            cycle_number=active_cycle_number,
        )

    def _detect_new_base(
        self,
        symbol: str,
        df: pd.DataFrame,
        eval_dt: datetime,
        benchmark_df: Optional[pd.DataFrame],
        active_cycle_number: int,
        base_stage: int,
        prior_pivot_price: Optional[float],
    ) -> Optional[BaseState]:
        """Detect if price action up to eval_dt initiates a new consolidation base."""
        as_of_date = eval_dt.date()
        if len(df) < 5:
            return None

        # Search for anchor high within the last 120 trading sessions
        lookback = min(len(df), self.config.max_base_duration)
        sub_df = df.iloc[-lookback:]

        if len(sub_df) < 4:
            return None

        # Candidate anchor peak must be at least 2 bars prior to evaluation date
        candidate_peaks = sub_df.iloc[:-2]
        peak_idx = candidate_peaks["High"].idxmax()
        peak_row = df.loc[peak_idx]
        anchor_date = peak_idx if isinstance(peak_idx, date) else peak_idx.date()
        orig_anchor_high = float(peak_row["High"])

        base_df = df.loc[anchor_date:as_of_date]
        length_days = len(base_df)

        # Must have at least 3 trading sessions to form a pattern
        if length_days < 3:
            return None

        base_low = float(base_df["Low"].min())
        depth_pct = round(((orig_anchor_high - base_low) / orig_anchor_high) * 100.0, 4)

        # Reject very shallow consolidations (< 3.0% depth)
        if depth_pct < 3.0:
            return None

        # Calculate prior advance percentage
        prior_advance_pct = 0.0
        if prior_pivot_price is not None and prior_pivot_price > 0:
            prior_advance_pct = ((orig_anchor_high - prior_pivot_price) / prior_pivot_price) * 100.0
        else:
            # Measure from 52-week low prior to anchor
            pre_anchor_df = df.loc[:anchor_date]
            if len(pre_anchor_df) > 0:
                low_52w = float(pre_anchor_df["Low"].tail(250).min())
                if low_52w > 0:
                    prior_advance_pct = ((orig_anchor_high - low_52w) / low_52w) * 100.0

        # Check deep allowance
        is_deep_allowed = False
        deep_reason = None
        if depth_pct > self.config.conventional_depth_max:
            is_deep_allowed, deep_reason = self._check_deep_allowance(
                symbol=symbol,
                base_df=base_df,
                benchmark_df=benchmark_df,
                start_date=anchor_date,
                df=df,
                as_of_date=as_of_date,
            )

        archetype = self._classify_archetype(
            prior_advance_pct, length_days, depth_pct, is_deep_allowed
        )

        pivot_price, pivot_date = self._calculate_pivot_price(base_df, orig_anchor_high, as_of_date)
        v_dry = self._calculate_volume_dryup(df, as_of_date)
        base_id = f"{symbol}_{anchor_date.isoformat()}"

        geom = BaseGeometry(
            base_id=base_id,
            symbol=symbol,
            start_date=anchor_date,
            original_anchor_high=orig_anchor_high,
            base_high=orig_anchor_high,
            base_low=base_low,
            depth_pct=depth_pct,
            length_days=length_days,
            pivot_price=pivot_price,
            pivot_date=pivot_date,
            archetype=archetype,
            volume_dryup_ratio=v_dry,
            prior_advance_pct=prior_advance_pct,
            is_deep_allowed=is_deep_allowed,
            deep_allowance_reason=deep_reason,
        )

        curr_close = float(base_df.iloc[-1]["Close"])
        dist_to_pivot = ((pivot_price - curr_close) / pivot_price) * 100.0
        min_len = self._get_min_length(archetype)
        vdry_threshold = self.config.deep_allowance_vdry if is_deep_allowed else self.config.volume_dryup_threshold
        is_supply_dry = v_dry is not None and v_dry <= vdry_threshold
        is_near_pivot = 0.0 <= dist_to_pivot <= self.config.coiling_near_pivot_pct

        lifecycle_state = BaseLifecycleState.FORMING
        failure_reason = BaseFailureReason.NONE
        notes = None

        if depth_pct > self.config.deep_base_allowance_max:
            lifecycle_state = BaseLifecycleState.INVALIDATED
            failure_reason = BaseFailureReason.EXCESSIVE_DEPTH
            notes = f"Depth {depth_pct:.1f}% exceeded max allowed {self.config.deep_base_allowance_max}%"
        elif depth_pct > self.config.conventional_depth_max and not is_deep_allowed:
            failure_reason = BaseFailureReason.LOOSE_AND_WIDE_REJECTION
            notes = f"Depth {depth_pct:.1f}% > 35% without qualifying benchmark or handle allowance"
        elif length_days >= min_len and is_near_pivot and is_supply_dry:
            lifecycle_state = BaseLifecycleState.BREAKOUT_PENDING

        return BaseState(
            symbol=symbol,
            as_of_date=as_of_date,
            base_id=base_id,
            geometry=geom,
            lifecycle_state=lifecycle_state,
            base_stage=base_stage,
            cycle_number=active_cycle_number,
            failure_reason=failure_reason,
            notes=notes,
        )

    def _evaluate_post_breakout(
        self, prev_state: BaseState, df: pd.DataFrame, as_of_date: date
    ) -> BaseState:
        """Monitor confirmed breakout for post-breakout pattern failure within 10 sessions."""
        breakout_date = prev_state.breakout_date or prev_state.as_of_date
        post_df = df.loc[breakout_date:as_of_date]
        sessions_since_breakout = len(post_df) - 1

        pivot_price = prev_state.geometry.pivot_price
        collapse_level = pivot_price * (1.0 - self.config.post_breakout_stop_pct / 100.0)
        curr_close = float(df.loc[as_of_date]["Close"])

        if sessions_since_breakout <= self.config.post_breakout_eval_window:
            if curr_close < collapse_level:
                return BaseState(
                    symbol=prev_state.symbol,
                    as_of_date=as_of_date,
                    base_id=prev_state.base_id,
                    geometry=prev_state.geometry,
                    lifecycle_state=BaseLifecycleState.FAILED,
                    base_stage=prev_state.base_stage,
                    is_base_on_base=prev_state.is_base_on_base,
                    near_escalation=prev_state.near_escalation,
                    cycle_number=prev_state.cycle_number,
                    failure_reason=BaseFailureReason.POST_BREAKOUT_COLLAPSE,
                    breakout_date=prev_state.breakout_date,
                    breakout_price=prev_state.breakout_price,
                    breakout_volume_ratio=prev_state.breakout_volume_ratio,
                    reset_event_id=prev_state.reset_event_id,
                    notes=f"Post-breakout collapse: Close {curr_close:.2f} < 0.93 * Pivot {pivot_price:.2f} within {sessions_since_breakout} sessions",
                )

        # Otherwise remains confirmed
        return BaseState(
            symbol=prev_state.symbol,
            as_of_date=as_of_date,
            base_id=prev_state.base_id,
            geometry=prev_state.geometry,
            lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
            base_stage=prev_state.base_stage,
            is_base_on_base=prev_state.is_base_on_base,
            near_escalation=prev_state.near_escalation,
            cycle_number=prev_state.cycle_number,
            breakout_date=prev_state.breakout_date,
            breakout_price=prev_state.breakout_price,
            breakout_volume_ratio=prev_state.breakout_volume_ratio,
            reset_event_id=prev_state.reset_event_id,
            notes=prev_state.notes,
        )

    def _build_confirmed_breakout(
        self,
        prev_state: BaseState,
        base_df: pd.DataFrame,
        orig_anchor_high: float,
        as_of_date: date,
        curr_close: float,
        curr_vol: float,
        vol_ma20: Optional[float],
        active_cycle_number: int,
        base_stage: int,
    ) -> BaseState:
        """Construct a validated CONFIRMED_BREAKOUT BaseState."""
        vol_ratio = curr_vol / vol_ma20 if vol_ma20 and vol_ma20 > 0 else 1.5
        geom = BaseGeometry(
            base_id=prev_state.base_id,
            symbol=prev_state.symbol,
            start_date=prev_state.geometry.start_date,
            original_anchor_high=orig_anchor_high,
            base_high=float(base_df["High"].max()),
            base_low=float(base_df["Low"].min()),
            depth_pct=((float(base_df["High"].max()) - float(base_df["Low"].min())) / float(base_df["High"].max())) * 100.0,
            length_days=len(base_df),
            pivot_price=prev_state.geometry.pivot_price,
            pivot_date=prev_state.geometry.pivot_date,
            archetype=prev_state.geometry.archetype,
            volume_dryup_ratio=prev_state.geometry.volume_dryup_ratio,
            prior_advance_pct=prev_state.geometry.prior_advance_pct,
            is_deep_allowed=prev_state.geometry.is_deep_allowed,
            deep_allowance_reason=prev_state.geometry.deep_allowance_reason,
        )

        return BaseState(
            symbol=prev_state.symbol,
            as_of_date=as_of_date,
            base_id=prev_state.base_id,
            geometry=geom,
            lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
            base_stage=base_stage,
            is_base_on_base=prev_state.is_base_on_base,
            near_escalation=prev_state.near_escalation,
            cycle_number=active_cycle_number,
            breakout_date=as_of_date,
            breakout_price=curr_close,
            breakout_volume_ratio=vol_ratio,
            notes=f"Confirmed EOD breakout: Close {curr_close:.2f} > Pivot {geom.pivot_price:.2f} with {vol_ratio:.2f}x volume",
        )

    def _calculate_pivot_price(
        self, base_df: pd.DataFrame, base_high: float, as_of_date: date
    ) -> Tuple[float, Optional[date]]:
        """Calculate look-ahead free pivot price using right-side 3-bar swing highs."""
        if len(base_df) < 3:
            return base_high, None

        low_date = base_df["Low"].idxmin()
        if not isinstance(low_date, date):
            low_date = low_date.date()

        # Inspect bars strictly after low_date up to as_of_date
        right_side = base_df.loc[low_date:as_of_date]
        if len(right_side) < 3:
            return base_high, None

        # Look for 3-bar swing highs: High_i > High_{i-1} and High_i > High_{i+1}
        # Bar i+1 must be <= as_of_date (already guaranteed since right_side ends at as_of_date)
        highs = right_side["High"].values
        dates = right_side.index.values

        valid_pivots = []
        for i in range(1, len(highs) - 1):
            if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]:
                # Must be within 10% of base high
                if highs[i] >= base_high * 0.90:
                    d = dates[i]
                    p_date = d if isinstance(d, date) else pd.to_datetime(d).date()
                    valid_pivots.append((highs[i], p_date))

        if valid_pivots:
            # Highest confirmed right-side swing high
            valid_pivots.sort(key=lambda x: x[0], reverse=True)
            return float(valid_pivots[0][0]), valid_pivots[0][1]

        return base_high, None

    def _detect_internal_handle(
        self, base_df: pd.DataFrame, peak_high: float, as_of_date: date
    ) -> Tuple[Optional[float], int]:
        """Detect internal handle or VCP contraction wave within upper 15% range."""
        if len(base_df) < 5:
            return None, 1

        # Check last 5-10 bars for tightening in upper 15% (Low >= peak_high * 0.85)
        recent = base_df.tail(8)
        if (recent["Low"] >= peak_high * 0.85).all() and (recent["Close"] <= peak_high * 1.03).all():
            handle_pivot = float(recent["High"].max())
            return handle_pivot, 2

        return None, 1

    def _check_deep_allowance(
        self,
        symbol: str,
        base_df: pd.DataFrame,
        benchmark_df: Optional[pd.DataFrame],
        start_date: date,
        df: pd.DataFrame,
        as_of_date: date,
    ) -> Tuple[bool, Optional[str]]:
        """Evaluate Trigger 1 (Benchmark Drawdown >= 8%) or Trigger 2 (Right-side handle <= 12% & V_dry <= 0.75)."""
        # Trigger 1: Benchmark market correction
        if benchmark_df is not None and not benchmark_df.empty:
            b_df = self._standardize_df(benchmark_df, as_of_date)
            bench_slice = b_df.loc[start_date:as_of_date]
            if len(bench_slice) > 0:
                b_high = bench_slice["High"].max()
                b_low = bench_slice["Low"].min()
                if b_high > 0:
                    b_drawdown = ((b_high - b_low) / b_high) * 100.0
                    if b_drawdown >= self.config.benchmark_drawdown_trigger:
                        return True, f"Benchmark correction allowance: Nifty drawdown {b_drawdown:.1f}% >= 8.0%"

        # Trigger 2: Right-side structural tightening
        if len(base_df) >= 10:
            right_handle = base_df.tail(10)
            h_high = right_handle["High"].max()
            h_low = right_handle["Low"].min()
            h_depth = ((h_high - h_low) / h_high) * 100.0 if h_high > 0 else 99.0
            v_dry = self._calculate_volume_dryup(df, as_of_date)

            if h_depth <= self.config.handle_depth_max and v_dry is not None and v_dry <= self.config.deep_allowance_vdry:
                return True, f"Right-side tightening allowance: Handle depth {h_depth:.1f}% <= 12.0%, V_dry {v_dry:.2f} <= 0.75"

        return False, None

    def _classify_archetype(
        self,
        prior_advance_pct: float,
        length_days: int,
        depth_pct: float,
        is_deep_allowed: bool,
    ) -> BaseArchetype:
        """Classify consolidation archetype based on duration, depth, and runup."""
        if depth_pct < 3.0:
            return BaseArchetype.INSUFFICIENT_DEPTH

        # High & Tight Flag
        if (
            prior_advance_pct >= self.config.flag_runup_pct
            and 5.0 <= depth_pct <= 18.0
            and 10 <= length_days <= 25
        ):
            return BaseArchetype.HIGH_TIGHT_FLAG

        # Flat Base
        if 3.0 <= depth_pct <= self.config.flat_base_depth_max and length_days >= self.config.flat_base_min_duration:
            return BaseArchetype.FLAT_BASE

        # Deep Constructive
        if depth_pct > self.config.conventional_depth_max:
            if is_deep_allowed:
                return BaseArchetype.DEEP_CONSTRUCTIVE
            return BaseArchetype.LOOSE_AND_WIDE

        # Conventional Correction Base
        return BaseArchetype.CONVENTIONAL_CORRECTION

    def _get_min_length(self, archetype: BaseArchetype) -> int:
        if archetype == BaseArchetype.HIGH_TIGHT_FLAG:
            return self.config.flag_min_duration
        if archetype == BaseArchetype.FLAT_BASE:
            return self.config.flat_base_min_duration
        return self.config.conventional_min_duration

    def _calculate_volume_dryup(self, df: pd.DataFrame, as_of_date: date) -> Optional[float]:
        """Calculate SMA5(Volume) / SMA20(Volume)."""
        sub_df = df.loc[:as_of_date]
        if len(sub_df) < 20:
            return None
        v5 = sub_df["Volume"].tail(5).mean()
        v20 = sub_df["Volume"].tail(20).mean()
        if v20 > 0:
            return float(v5 / v20)
        return None

    def _get_vol_ma20(self, df: pd.DataFrame, as_of_date: date) -> Optional[float]:
        sub_df = df.loc[:as_of_date]
        if len(sub_df) < 20:
            return None
        return float(sub_df["Volume"].tail(20).mean())

    def _is_upper_half_close(self, bar: pd.Series) -> bool:
        high = float(bar["High"])
        low = float(bar["Low"])
        close = float(bar["Close"])
        if high == low:
            return True
        return (close - low) / (high - low) >= self.config.breakout_close_range_pos

    def _standardize_df(self, df: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
        """Ensure date index and sorted chronological order."""
        res = df.copy()
        if "Date" in res.columns:
            res["Date"] = pd.to_datetime(res["Date"]).dt.date
            res = res.set_index("Date")
        elif not isinstance(res.index[0], date):
            res.index = pd.to_datetime(res.index).date

        res = res.sort_index()
        return res.loc[:as_of_date]
