"""
Unit and regression tests for MarketCalendar, multi-window trading sessions, and confirmation gating.
"""

from datetime import date, datetime, time
import pytest
import zoneinfo

from swing_automate.data.calendar import MarketCalendar

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


@pytest.fixture
def calendar():
    return MarketCalendar()


def test_weekends_are_not_trading_days(calendar):
    assert not calendar.is_trading_day(date(2026, 11, 7))
    assert not calendar.is_trading_day(date(2026, 11, 14))


def test_regular_weekday_is_trading_day(calendar):
    assert calendar.is_trading_day(date(2026, 11, 9))
    assert calendar.is_trading_day(date(2026, 11, 10))


def test_exchange_holidays_are_not_trading_days(calendar):
    assert not calendar.is_trading_day(date(2026, 1, 26))
    assert not calendar.is_trading_day(date(2026, 8, 15))
    assert not calendar.is_trading_day(date(2026, 10, 2))


def test_saturday_multi_window_dr_sessions_march_2024(calendar):
    """
    March 2, 2024: Two distinct sessions (NSE Circular 15/2024):
    Window 1: 09:15 - 10:00 (Primary Site)
    Window 2: 11:30 - 12:30 (DR Site)
    Gap between 10:00 and 11:30 must be CLOSED!
    """
    dr_date = date(2024, 3, 2)
    assert calendar.is_trading_day(dr_date)

    session = calendar.get_session(dr_date)
    assert session is not None
    assert len(session.windows) == 2

    # 1. During Window 1 (09:30 IST) -> OPEN
    w1_active = datetime(2024, 3, 2, 9, 30, tzinfo=IST)
    assert calendar.is_market_open(w1_active)

    # 2. In the gap between Window 1 and Window 2 (10:30 IST) -> CLOSED
    gap_time = datetime(2024, 3, 2, 10, 30, tzinfo=IST)
    assert not calendar.is_market_open(gap_time)

    # 3. During Window 2 (12:00 IST) -> OPEN
    w2_active = datetime(2024, 3, 2, 12, 0, tzinfo=IST)
    assert calendar.is_market_open(w2_active)

    # 4. After session close (12:45 IST) -> CLOSED, EOD not ready until 13:00
    after_close = datetime(2024, 3, 2, 12, 45, tzinfo=IST)
    assert not calendar.is_market_open(after_close)
    assert not calendar.is_eod_ready(after_close)

    # 5. After EOD settlement (13:15 IST) -> EOD ready
    eod_final = datetime(2024, 3, 2, 13, 15, tzinfo=IST)
    assert calendar.is_eod_ready(eod_final)


def test_saturday_multi_window_dr_sessions_may_2024(calendar):
    """
    May 18, 2024: Two distinct sessions (NSE Circular 46/2024):
    Window 1: 09:15 - 10:00 | Window 2: 11:30 - 12:30
    """
    dr_date = date(2024, 5, 18)
    assert calendar.is_trading_day(dr_date)

    # Window 1 open at 09:45
    assert calendar.is_market_open(datetime(2024, 5, 18, 9, 45, tzinfo=IST))
    # Gap closed at 10:15
    assert not calendar.is_market_open(datetime(2024, 5, 18, 10, 15, tzinfo=IST))
    # Window 2 open at 11:45
    assert calendar.is_market_open(datetime(2024, 5, 18, 11, 45, tzinfo=IST))


def test_muhurat_trading_october_2025(calendar):
    """
    Diwali Muhurat Trading on October 21, 2025: 13:45–14:45 IST.
    """
    muhurat_date = date(2025, 10, 21)
    assert calendar.is_trading_day(muhurat_date)

    session = calendar.get_session(muhurat_date)
    assert session is not None
    assert session.is_confirmed

    # Open during 14:00 IST
    during_session = datetime(2025, 10, 21, 14, 0, tzinfo=IST)
    assert calendar.is_market_open(during_session)

    # Closed at 18:00 IST (standard evening hours do not apply here)
    evening = datetime(2025, 10, 21, 18, 0, tzinfo=IST)
    assert not calendar.is_market_open(evening)


def test_unconfirmed_muhurat_session_november_2026(calendar):
    """
    Diwali Muhurat on November 8, 2026: Pending official NSE circular.
    Calendar must recognize it as a scheduled trading date, but MUST NOT treat
    unconfirmed estimated hours as verified open or EOD ready.
    """
    muhurat_2026 = date(2026, 11, 8)
    assert calendar.is_trading_day(muhurat_2026)

    session = calendar.get_session(muhurat_2026)
    assert session is not None
    assert not session.is_confirmed
    assert len(session.windows) == 0

    # is_market_open MUST return False (cannot assume unverified hours)
    test_dt = datetime(2026, 11, 8, 18, 30, tzinfo=IST)
    assert not calendar.is_market_open(test_dt)

    # is_eod_ready MUST return False (settlement finality cannot be assumed without circular)
    assert not calendar.is_eod_ready(test_dt)


def test_regular_session_eod_finality_separation(calendar):
    # 15:30:00 -> Market closed, EOD not final
    at_close = datetime(2026, 11, 10, 15, 30, tzinfo=IST)
    assert not calendar.is_market_open(at_close)
    assert not calendar.is_eod_ready(at_close)

    # 15:45:00 -> Post-market auction in progress -> EOD not final
    auction_time = datetime(2026, 11, 10, 15, 45, tzinfo=IST)
    assert not calendar.is_market_open(auction_time)
    assert not calendar.is_eod_ready(auction_time)

    # 16:00:00 -> EOD finality reached
    final_time = datetime(2026, 11, 10, 16, 0, tzinfo=IST)
    assert not calendar.is_market_open(final_time)
    assert calendar.is_eod_ready(final_time)
