"""Breakout Detector and EOD Confirmation Engine for Milestone 4.

Evaluates look-ahead free EOD breakout confirmation, enforces dynamic MarketCalendar EOD finality,
verifies institutional volume expansion (>= 1.5x baseline volume) and upper-half close (CRP >= 0.50),
monitors pre-breakout support breakdown and rapid post-breakout collapse failure modes,
and generates standardized BreakoutEventContract events for Milestone 3 macro base integration.
"""

from __future__ import annotations

from datetime import date, datetime
import logging
from typing import Optional, Tuple

import pandas as pd

from swing_automate.data.calendar import MarketCalendar, market_calendar
from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.models import (
    BaseGeometry,
    BreakoutEventContract,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
)

logger = logging.getLogger(__name__)


class BreakoutDetector:
    """Specialized detector for setup and macro base breakout confirmation."""

    def __init__(self, config: Optional[SetupEngineConfig] = None, calendar: Optional[MarketCalendar] = None):
        self.config = config or SetupEngineConfig()
        self.calendar = calendar or market_calendar

    def evaluate_eod(
        self,
        setup: SetupPatternResult,
        df: pd.DataFrame,
        base_geometry: BaseGeometry,
        eval_dt: datetime,
    ) -> Tuple[SetupPatternResult, Optional[BreakoutEventContract]]:
        """Evaluate EOD breakout confirmation and failure transitions on completed candle.

        Args:
            setup: Current SetupPatternResult state.
            df: Historical daily OHLCV series including evaluation date.
            base_geometry: Active macro base geometry from Milestone 3.
            eval_dt: Evaluation timestamp.

        Returns:
            Tuple of (updated SetupPatternResult, Optional[BreakoutEventContract]).
        """
        as_of_date = eval_dt.date()
        clean_df = self._standardize_df(df, as_of_date)
        if len(clean_df) < 5:
            return setup, None

        # Expired or already permanently failed setups are immutable
        if setup.lifecycle_state in (SetupLifecycleState.FAILED, SetupLifecycleState.EXPIRED):
            return setup, None

        current_bar = clean_df.iloc[-1]
        close = float(current_bar["Close"])
        high = float(current_bar["High"])
        low = float(current_bar["Low"])
        volume = float(current_bar["Volume"])

        # 1. Failure Condition 1: Pre-breakout Support Breakdown (< Low_base * 0.98)
        support_breakdown_level = base_geometry.base_low * (1.0 - self.config.support_breakdown_buffer_pct / 100.0)
        if close < support_breakdown_level and setup.lifecycle_state != SetupLifecycleState.CONFIRMED:
            setup.lifecycle_state = SetupLifecycleState.FAILED
            setup.is_valid = False
            setup.disqualifying_factors.append(
                f"SUPPORT_BREAKDOWN: Close {close:.2f} undercut support {support_breakdown_level:.2f}"
            )
            return setup, None

        # 2. Failure Condition 2: Rapid Post-Breakout Collapse (< Pivot * 0.93 within window)
        if setup.lifecycle_state == SetupLifecycleState.CONFIRMED:
            is_within_collapse_window = True
            if setup.breakout_date is not None:
                trading_days_since = self.calendar.get_trading_days(setup.breakout_date, as_of_date)
                elapsed_sessions = max(0, len(trading_days_since) - 1)
                is_within_collapse_window = elapsed_sessions <= self.config.post_breakout_window

            if is_within_collapse_window:
                collapse_stop_level = setup.pivot_price * (1.0 - self.config.post_breakout_stop_pct / 100.0)
                if close < collapse_stop_level:
                    setup.lifecycle_state = SetupLifecycleState.FAILED
                    setup.is_valid = False
                    setup.disqualifying_factors.append(
                        f"POST_BREAKOUT_COLLAPSE: Close {close:.2f} fell below stop {collapse_stop_level:.2f}"
                    )
                    return setup, None
            # If already confirmed and intact (or beyond collapse window), return as-is
            return setup, None

        # 3. Dynamic EOD Finality Gate
        # Strictly require official EOD readiness from MarketCalendar
        if not self.calendar.is_eod_ready(eval_dt):
            logger.debug(f"[{setup.symbol}] EOD breakout evaluation suppressed: session not ready at {eval_dt}")
            return setup, None

        # 4. Determine Baseline Volume Window
        listing_sessions = setup.secondary_metrics_json.get("listing_sessions", len(clean_df))
        is_young_ipo = (setup.archetype == SetupPatternType.IPO_BASE) and (listing_sessions < 20)
        vol_window = 10 if is_young_ipo else 20

        # Compute Baseline Volume (excluding current bar)
        prior_vol_series = clean_df["Volume"].iloc[:-1]
        if len(prior_vol_series) < vol_window:
            baseline_vol = float(prior_vol_series.mean()) if len(prior_vol_series) > 0 else 1.0
        else:
            baseline_vol = float(prior_vol_series.tail(vol_window).mean())

        vol_mult = round(volume / baseline_vol, 4) if baseline_vol > 0 else 0.0

        # Closing range position (CRP)
        bar_range = high - low
        crp = round((close - low) / bar_range, 4) if bar_range > 0 else 0.50

        # 5. Breakout Evaluation against Cheat Pivot or Macro Pivot
        target_pivot = setup.cheat_pivot_price if (setup.is_early_cheat and setup.cheat_pivot_price) else setup.pivot_price
        macro_pivot = base_geometry.pivot_price

        is_price_breakout = close > target_pivot
        is_volume_confirmed = vol_mult >= self.config.breakout_volume_mult
        is_crp_confirmed = crp >= self.config.breakout_close_range_pos

        if is_price_breakout and is_volume_confirmed and is_crp_confirmed and setup.is_valid:
            # Setup Breakout Validated
            setup.lifecycle_state = SetupLifecycleState.CONFIRMED
            setup.breakout_date = as_of_date
            setup.breakout_volume_mult = vol_mult
            setup.supporting_factors.append(
                f"EOD_BREAKOUT_CONFIRMED: Close {close:.2f} > Pivot {target_pivot:.2f}, Vol {vol_mult:.2f}x, CRP {crp:.2f}"
            )

            # Check if this also clears the macro-base pivot
            breakout_event: Optional[BreakoutEventContract] = None
            if close > macro_pivot:
                breakout_event = BreakoutEventContract(
                    symbol=setup.symbol,
                    breakout_date=as_of_date,
                    breakout_price=round(close, 4),
                    breakout_volume_ratio=vol_mult,
                    base_id=base_geometry.base_id,
                    setup_id=setup.setup_id,
                    macro_pivot_price=round(macro_pivot, 4),
                    baseline_volume_window=vol_window,
                    eod_finality_verified=True,
                    event_id=f"BREAKOUT_{setup.symbol}_{base_geometry.base_id}_{as_of_date.isoformat()}",
                )
                setup.supporting_factors.append(
                    f"MACRO_BASE_BREAKOUT_TRIGGERED: Event {breakout_event.event_id} prepared for Milestone 3"
                )

            return setup, breakout_event

        # 6. Lifecycle Management: Proximity to Trigger (NEAR_TRIGGER)
        proximity_pct = ((target_pivot - close) / target_pivot) * 100.0 if target_pivot > 0 else 99.0
        
        if setup.is_valid:
            if 0.0 <= proximity_pct <= self.config.near_trigger_proximity_pct:
                if setup.volume_dryup_ratio is not None and setup.volume_dryup_ratio <= self.config.vcp_terminal_vdry_max:
                    setup.lifecycle_state = SetupLifecycleState.NEAR_TRIGGER
            elif proximity_pct > self.config.near_trigger_pullback_pct and setup.lifecycle_state == SetupLifecycleState.NEAR_TRIGGER:
                setup.lifecycle_state = SetupLifecycleState.FORMING

        return setup, None

    def _standardize_df(self, df: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
        """Filter and standardize dataframe up to as_of_date."""
        clean_df = df.copy()
        if not isinstance(clean_df.index, pd.DatetimeIndex):
            if "Date" in clean_df.columns:
                clean_df["Date"] = pd.to_datetime(clean_df["Date"])
                clean_df.set_index("Date", inplace=True)
            else:
                clean_df.index = pd.to_datetime(clean_df.index)

        clean_df = clean_df.sort_index()
        clean_df = clean_df.loc[: pd.Timestamp(as_of_date)]
        return clean_df

