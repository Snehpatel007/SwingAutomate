"""Intraday Monitor and Provisional Breakout Alert Engine for Milestone 4.

Monitors active NEAR_TRIGGER setup candidates during live trading hours, ingests live quotes
(LiveQuoteContract), dynamically computes session tradable minutes via MarketCalendar,
projects end-of-day volume from elapsed session minutes, and generates ephemeral
ProvisionalBreakoutAlerts without look-ahead bias or persistent database leakage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
import logging
from typing import Optional
import zoneinfo

from swing_automate.data.calendar import MarketCalendar, market_calendar
from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.models import (
    LiveQuoteContract,
    SetupLifecycleState,
    SetupPatternResult,
)

logger = logging.getLogger(__name__)
IST = zoneinfo.ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class ProvisionalBreakoutAlert:
    """Ephemeral intraday alert for live watchlist monitoring. Not persisted to SQLite."""

    symbol: str
    setup_id: str
    quote_timestamp: datetime
    ltp: float
    target_pivot: float
    observed_volume: int
    projected_volume: int
    projected_volume_mult: float
    baseline_volume: float
    elapsed_tradable_minutes: int
    total_tradable_minutes: int
    is_cheat_pivot: bool
    status: str = "TRIGGERED"
    disclaimer: str = (
        "PROVISIONAL: Projected volume is an intraday estimate. "
        "Breakout confirmation strictly requires completed EOD volume."
    )


class IntradayMonitor:
    """Real-time monitoring engine for NEAR_TRIGGER setup candidates."""

    def __init__(self, config: Optional[SetupEngineConfig] = None, calendar: Optional[MarketCalendar] = None):
        self.config = config or SetupEngineConfig()
        self.calendar = calendar or market_calendar

    def process_quote(
        self,
        candidate: SetupPatternResult,
        quote: LiveQuoteContract,
        baseline_volume: float,
        now_dt: Optional[datetime] = None,
    ) -> Optional[ProvisionalBreakoutAlert]:
        """Evaluate live quote against a watchlisted NEAR_TRIGGER setup.

        Args:
            candidate: Active SetupPatternResult (typically NEAR_TRIGGER or watchlisted).
            quote: Live tick/snapshot quote.
            baseline_volume: Baseline historical volume (SMA10 for young IPOs, SMA20 mature).
            now_dt: Optional current time override for testing.

        Returns:
            ProvisionalBreakoutAlert if price crosses pivot with projected volume surge, else None.
        """
        if not candidate.is_valid:
            return None

        # Expired or already failed setups are ignored
        if candidate.lifecycle_state in (SetupLifecycleState.FAILED, SetupLifecycleState.EXPIRED):
            return None

        now = now_dt if now_dt is not None else datetime.now(IST)
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)
        else:
            now = now.astimezone(IST)

        quote_time = quote.timestamp
        if quote_time.tzinfo is None:
            quote_time = quote_time.replace(tzinfo=IST)
        else:
            quote_time = quote_time.astimezone(IST)

        # 1. Stale Quote Check
        tick_age_seconds = (now - quote_time).total_seconds()
        if tick_age_seconds > self.config.intraday_stale_quote_seconds:
            logger.debug(
                f"[{quote.symbol}] Stale quote rejected: age {tick_age_seconds:.1f}s > {self.config.intraday_stale_quote_seconds}s"
            )
            return None

        # 2. Dynamic MarketCalendar Session Windows
        session = self.calendar.get_session(quote_time.date())
        if not session or not session.is_confirmed or not session.windows:
            logger.debug(f"[{quote.symbol}] Market closed or unconfirmed on {quote_time.date()}")
            return None

        total_tradable_minutes, elapsed_tradable_minutes = self._calculate_session_minutes(
            session=session,
            quote_time=quote_time.time(),
        )

        # 3. Minimum Elapsed Tradable Minutes Gate (e.g. 15 minutes)
        if elapsed_tradable_minutes < self.config.intraday_min_elapsed_minutes:
            logger.debug(
                f"[{quote.symbol}] Intraday volume projection suppressed: elapsed {elapsed_tradable_minutes}m < {self.config.intraday_min_elapsed_minutes}m"
            )
            return None

        # 4. Projected Volume Calculation
        observed_volume = max(0, quote.day_volume)
        projected_volume = int(observed_volume * (total_tradable_minutes / elapsed_tradable_minutes))
        projected_mult = round(projected_volume / baseline_volume, 2) if baseline_volume > 0 else 0.0

        # 5. Evaluate Price Crossing
        target_pivot = (
            candidate.cheat_pivot_price
            if (candidate.is_early_cheat and candidate.cheat_pivot_price)
            else candidate.pivot_price
        )
        is_cheat = candidate.is_early_cheat and (target_pivot == candidate.cheat_pivot_price)

        if quote.ltp > target_pivot and projected_mult >= self.config.breakout_volume_mult:
            # Candidate crossed trigger with projected volume confirmation
            return ProvisionalBreakoutAlert(
                symbol=quote.symbol,
                setup_id=candidate.setup_id,
                quote_timestamp=quote_time,
                ltp=quote.ltp,
                target_pivot=target_pivot,
                observed_volume=observed_volume,
                projected_volume=projected_volume,
                projected_volume_mult=projected_mult,
                baseline_volume=baseline_volume,
                elapsed_tradable_minutes=elapsed_tradable_minutes,
                total_tradable_minutes=total_tradable_minutes,
                is_cheat_pivot=is_cheat,
                status="TRIGGERED",
            )

        return None

    def _calculate_session_minutes(self, session: Any, quote_time: time) -> tuple[int, int]:
        """Dynamically compute total and elapsed tradable minutes across all session windows."""
        total_tradable_minutes = 0
        elapsed_tradable_minutes = 0
        quote_mins = quote_time.hour * 60 + quote_time.minute

        for w in session.windows:
            w_open_mins = w.open_time.hour * 60 + w.open_time.minute
            w_close_mins = w.close_time.hour * 60 + w.close_time.minute
            window_duration = max(0, w_close_mins - w_open_mins)
            total_tradable_minutes += window_duration

            if quote_mins <= w_open_mins:
                continue
            elif quote_mins >= w_close_mins:
                elapsed_tradable_minutes += window_duration
            else:
                elapsed_tradable_minutes += max(0, quote_mins - w_open_mins)

        return total_tradable_minutes, elapsed_tradable_minutes

