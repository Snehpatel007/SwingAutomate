"""
NSE Market Calendar Configuration.
Defines regular and exceptional trading sessions (multi-window Saturday DR sessions,
Muhurat trading), exchange holidays, and confirmed vs unconfirmed session schedules.
"""

from dataclasses import dataclass, field
from datetime import date, time
from typing import Dict, List, Optional, Set


@dataclass(frozen=True)
class SessionWindow:
    """Represents an active trading window within a trading session."""
    open_time: time
    close_time: time
    description: str = "Trading Window"


@dataclass(frozen=True)
class TradingSession:
    """
    Model of an individual market session supporting single or multiple trading windows.
    Examples:
    - Regular trading: single window [09:15 - 15:30].
    - Disaster recovery Saturday: two windows [09:15 - 10:00] and [11:30 - 12:30].
    """
    session_date: date
    windows: List[SessionWindow] = field(default_factory=list)
    eod_finality_time: Optional[time] = None
    is_special: bool = False
    is_confirmed: bool = True
    description: str = "Regular Session"

    @property
    def open_time(self) -> Optional[time]:
        """Earliest open time across windows, or None if unconfirmed."""
        return self.windows[0].open_time if self.windows else None

    @property
    def close_time(self) -> Optional[time]:
        """Latest close time across windows, or None if unconfirmed."""
        return self.windows[-1].close_time if self.windows else None


# Regular NSE Session Timings (IST - Asia/Kolkata)
REGULAR_OPEN_TIME = time(9, 15)
REGULAR_CLOSE_TIME = time(15, 30)
REGULAR_EOD_FINALITY_TIME = time(16, 0)


# Exceptional Trading Sessions (Verified Circulars & Provisional Entries)
EXCEPTIONAL_SESSIONS: Dict[date, TradingSession] = {
    # 2024 Special Saturday Disaster Recovery Live Trading Session (VERIFIED: NSE Circular 15/2024)
    # Session 1 (Primary Site): 09:15 - 10:00 | Session 2 (DR Site): 11:30 - 12:30
    date(2024, 3, 2): TradingSession(
        session_date=date(2024, 3, 2),
        windows=[
            SessionWindow(open_time=time(9, 15), close_time=time(10, 0), description="Primary Site Session"),
            SessionWindow(open_time=time(11, 30), close_time=time(12, 30), description="Disaster Recovery Site Session"),
        ],
        eod_finality_time=time(13, 0),
        is_special=True,
        is_confirmed=True,
        description="Disaster Recovery Live Trading Session (NSE Circular 15/2024)"
    ),

    # 2024 Special Saturday Disaster Recovery Live Trading Session (VERIFIED: NSE Circular 46/2024)
    # Session 1 (Primary Site): 09:15 - 10:00 | Session 2 (DR Site): 11:30 - 12:30
    date(2024, 5, 18): TradingSession(
        session_date=date(2024, 5, 18),
        windows=[
            SessionWindow(open_time=time(9, 15), close_time=time(10, 0), description="Primary Site Session"),
            SessionWindow(open_time=time(11, 30), close_time=time(12, 30), description="Disaster Recovery Site Session"),
        ],
        eod_finality_time=time(13, 0),
        is_special=True,
        is_confirmed=True,
        description="Disaster Recovery Live Trading Session (NSE Circular 46/2024)"
    ),

    # 2024 Diwali Muhurat Trading (VERIFIED: NSE Circular 73/2024)
    date(2024, 11, 1): TradingSession(
        session_date=date(2024, 11, 1),
        windows=[
            SessionWindow(open_time=time(18, 0), close_time=time(19, 0), description="Muhurat Trading Window")
        ],
        eod_finality_time=time(19, 30),
        is_special=True,
        is_confirmed=True,
        description="Diwali Laxmi Pujan Muhurat Trading (NSE Circular 73/2024)"
    ),

    # 2025 Diwali Muhurat Trading (CONFIRMED: 13:45–14:45 IST)
    date(2025, 10, 21): TradingSession(
        session_date=date(2025, 10, 21),
        windows=[
            SessionWindow(open_time=time(13, 45), close_time=time(14, 45), description="Muhurat Trading Window")
        ],
        eod_finality_time=time(15, 15),
        is_special=True,
        is_confirmed=True,
        description="Diwali Laxmi Pujan Muhurat Trading (13:45–14:45 IST)"
    ),

    # 2026 Diwali Muhurat Trading (UNCONFIRMED: Festival calendar date only, timings pending NSE circular)
    # Marked with is_confirmed=False and empty windows to prevent assuming unverified hours.
    date(2026, 11, 8): TradingSession(
        session_date=date(2026, 11, 8),
        windows=[],
        eod_finality_time=None,
        is_special=True,
        is_confirmed=False,
        description="Diwali Laxmi Pujan (Unconfirmed Timings - Pending Official NSE Circular)"
    ),
}


# Standard Full-Day NSE Trading Holidays (excluding dates in EXCEPTIONAL_SESSIONS)
NSE_HOLIDAYS: Set[date] = {
    # 2024
    date(2024, 1, 22),   # Special Holiday
    date(2024, 1, 26),   # Republic Day
    date(2024, 3, 8),    # Mahashivratri
    date(2024, 3, 25),   # Holi
    date(2024, 3, 29),   # Good Friday
    date(2024, 4, 11),   # Id-Ul-Fitr
    date(2024, 4, 17),   # Shri Ram Navami
    date(2024, 5, 1),    # Maharashtra Day
    date(2024, 5, 20),   # General Elections
    date(2024, 6, 17),   # Bakri Id
    date(2024, 7, 17),   # Muharram
    date(2024, 8, 15),   # Independence Day
    date(2024, 10, 2),   # Mahatma Gandhi Jayanti
    date(2024, 11, 15),  # Gurunanak Jayanti
    date(2024, 12, 25),  # Christmas

    # 2025
    date(2025, 2, 26),   # Mahashivratri
    date(2025, 3, 14),   # Holi
    date(2025, 3, 31),   # Id-Ul-Fitr
    date(2025, 4, 10),   # Shri Mahavir Jayanti
    date(2025, 4, 14),   # Dr. Ambedkar Jayanti
    date(2025, 4, 18),   # Good Friday
    date(2025, 5, 1),    # Maharashtra Day
    date(2025, 6, 7),    # Bakri Id
    date(2025, 8, 15),   # Independence Day
    date(2025, 8, 27),   # Ganesh Chaturthi
    date(2025, 10, 2),   # Mahatma Gandhi Jayanti / Dussehra
    date(2025, 10, 22),  # Diwali Balipratipada
    date(2025, 11, 5),   # Gurunanak Jayanti
    date(2025, 12, 25),  # Christmas

    # 2026
    date(2026, 1, 26),   # Republic Day
    date(2026, 2, 16),   # Mahashivratri
    date(2026, 3, 3),    # Holi
    date(2026, 3, 20),   # Id-Ul-Fitr
    date(2026, 4, 3),    # Good Friday
    date(2026, 4, 14),   # Dr Ambedkar Jayanti
    date(2026, 5, 1),    # Maharashtra Day
    date(2026, 5, 27),   # Bakri Id
    date(2026, 8, 15),   # Independence Day
    date(2026, 9, 14),   # Ganesh Chaturthi
    date(2026, 10, 2),   # Mahatma Gandhi Jayanti
    date(2026, 10, 20),  # Dussehra
    date(2026, 11, 24),  # Gurunanak Jayanti
    date(2026, 12, 25),  # Christmas
}
