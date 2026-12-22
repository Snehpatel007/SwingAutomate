"""
NSE Market Calendar & EOD Completeness Validator.
Handles regular trading sessions, multi-window exceptional sessions (Saturday DR sessions),
exchange holidays, and strict EOD data finality with confirmation validation.
"""

from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional
import zoneinfo

from swing_automate.config.calendar_config import (
    EXCEPTIONAL_SESSIONS,
    NSE_HOLIDAYS,
    REGULAR_CLOSE_TIME,
    REGULAR_EOD_FINALITY_TIME,
    REGULAR_OPEN_TIME,
    SessionWindow,
    TradingSession,
)

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


class MarketCalendar:
    """Provides market schedule, session lookup, holiday checking, and EOD validation."""

    def __init__(
        self,
        holidays: Optional[set] = None,
        exceptional_sessions: Optional[Dict[date, TradingSession]] = None,
        eod_settlement_buffer: Optional[time] = None
    ):
        self.holidays = holidays if holidays is not None else NSE_HOLIDAYS
        self.exceptional_sessions = (
            exceptional_sessions if exceptional_sessions is not None else EXCEPTIONAL_SESSIONS
        )
        self.default_eod_finality = eod_settlement_buffer or REGULAR_EOD_FINALITY_TIME

    def get_session(self, target_date: date) -> Optional[TradingSession]:
        """
        Look up the trading session for a given date.
        Returns a TradingSession if market is scheduled on target_date, or None if closed.
        """
        # 1. Check exceptional sessions first (e.g. Saturday DR session, Muhurat)
        if target_date in self.exceptional_sessions:
            return self.exceptional_sessions[target_date]

        # 2. Check standard weekend
        if target_date.weekday() >= 5:
            return None

        # 3. Check official holiday
        if target_date in self.holidays:
            return None

        # 4. Standard regular session
        return TradingSession(
            session_date=target_date,
            windows=[
                SessionWindow(
                    open_time=REGULAR_OPEN_TIME,
                    close_time=REGULAR_CLOSE_TIME,
                    description="Regular Trading Window"
                )
            ],
            eod_finality_time=self.default_eod_finality,
            is_special=False,
            is_confirmed=True,
            description="Regular Trading Session"
        )

    def is_trading_day(self, target_date: date) -> bool:
        """Check if a date is scheduled as a trading day (whether regular or exceptional)."""
        return self.get_session(target_date) is not None

    def get_trading_days(self, start_date: date, end_date: date) -> List[date]:
        """Return a sorted list of trading days between start_date and end_date (inclusive)."""
        days = []
        curr = start_date
        while curr <= end_date:
            if self.is_trading_day(curr):
                days.append(curr)
            curr += timedelta(days=1)
        return days

    def is_market_open(self, dt: Optional[datetime] = None) -> bool:
        """
        Check if the market is currently in active trading hours.
        Supports multi-window sessions (e.g. Saturday DR sessions) and enforces confirmation.
        """
        now = dt if dt is not None else datetime.now(IST)
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)
        else:
            now = now.astimezone(IST)

        session = self.get_session(now.date())
        if not session or not session.is_confirmed or not session.windows:
            # Unconfirmed sessions cannot be assumed to be open
            return False

        curr_time = now.time()
        # Market is open if current time falls within ANY active trading window
        return any(w.open_time <= curr_time < w.close_time for w in session.windows)

    def is_eod_ready(self, dt: Optional[datetime] = None) -> bool:
        """
        Check if EOD settlement is complete and data is final.
        - On non-trading days: returns True (prior EOD is already final).
        - On trading days with unconfirmed schedule: returns False (cannot assume settlement).
        - On confirmed trading days: returns True only if current time >= session.eod_finality_time.
        """
        now = dt if dt is not None else datetime.now(IST)
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)
        else:
            now = now.astimezone(IST)

        session = self.get_session(now.date())
        if not session:
            return True

        if not session.is_confirmed or session.eod_finality_time is None:
            return False

        return now.time() >= session.eod_finality_time

    def get_latest_completed_trading_day(self, dt: Optional[datetime] = None) -> date:
        """
        Determine the date of the most recent fully completed trading day.
        Requires that EOD data finality time has passed for today.
        If today is a trading day but it's before EOD finality, returns the prior trading day.
        """
        now = dt if dt is not None else datetime.now(IST)
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)
        else:
            now = now.astimezone(IST)

        curr_date = now.date()
        session = self.get_session(curr_date)

        if (
            session
            and session.is_confirmed
            and session.eod_finality_time
            and now.time() >= session.eod_finality_time
        ):
            return curr_date

        # Look backwards for the previous trading day
        candidate = curr_date - timedelta(days=1)
        while not self.is_trading_day(candidate):
            candidate -= timedelta(days=1)
        return candidate

    def get_previous_trading_day(self, ref_date: date) -> date:
        """Return the trading day immediately preceding ref_date."""
        candidate = ref_date - timedelta(days=1)
        while not self.is_trading_day(candidate):
            candidate -= timedelta(days=1)
        return candidate

    def get_next_trading_day(self, ref_date: date) -> date:
        """Return the trading day immediately following ref_date."""
        candidate = ref_date + timedelta(days=1)
        while not self.is_trading_day(candidate):
            candidate += timedelta(days=1)
        return candidate


# Default module-level instance
market_calendar = MarketCalendar()
