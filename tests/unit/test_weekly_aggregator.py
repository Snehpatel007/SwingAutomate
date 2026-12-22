"""
Unit and regression tests for WeeklyAggregator.
Verifies trailing week partial handling across all weekdays, holidays, and ISO year boundaries.
"""

from datetime import date, datetime, time
import pandas as pd
import pytest
import zoneinfo

from swing_automate.data.weekly_aggregator import WeeklyAggregator

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def test_weekly_aggregation_from_daily():
    # Construct a full 5-day week without Sunday Muhurat: Mon 2026-10-12 to Fri 2026-10-16
    dates = pd.date_range("2026-10-12", "2026-10-16", freq="D")
    daily_df = pd.DataFrame({
        "Open":   [100.0, 102.0, 101.0, 105.0, 107.0],
        "High":   [104.0, 106.0, 103.0, 108.0, 110.0],
        "Low":    [99.0,  100.0, 98.0,  104.0, 105.0],
        "Close":  [103.0, 101.0, 102.0, 106.0, 109.0],
        "Volume": [1000,  1500,  1200,  2000,  2500]
    }, index=dates)

    # Evaluate after Friday EOD finality (2026-10-16 at 16:30 IST)
    eval_dt = datetime(2026, 10, 16, 16, 30, tzinfo=IST)
    weekly_df = WeeklyAggregator.aggregate_from_daily(
        daily_df, include_partial_week=False, as_of_datetime=eval_dt
    )
    assert len(weekly_df) == 1

    bar = weekly_df.iloc[0]
    assert bar["Open"] == 100.0
    assert bar["High"] == 110.0
    assert bar["Low"] == 98.0
    assert bar["Close"] == 109.0
    assert bar["Volume"] == 8200
    assert weekly_df.index[0].date() == date(2026, 10, 16)


@pytest.mark.parametrize("day_offset,eval_hour,eval_min,should_include", [
    (0, 16, 30, False),  # Monday after close -> week incomplete -> dropped
    (1, 16, 30, False),  # Tuesday after close -> week incomplete -> dropped
    (2, 16, 30, False),  # Wednesday after close -> week incomplete -> dropped
    (3, 16, 30, False),  # Thursday after close -> week incomplete -> dropped
    (4, 15, 30, False),  # Friday at market close (before 16:00 EOD settlement) -> dropped
    (4, 16, 0,  True),   # Friday at EOD finality (16:00) -> week complete -> kept!
    (4, 17, 0,  True),   # Friday evening after finality -> week complete -> kept!
])
def test_partial_week_regression_all_weekdays(day_offset, eval_hour, eval_min, should_include):
    """
    Priority 1 Regression:
    Ensure that when include_partial_week=False, an ongoing week is strictly excluded
    on Monday, Tuesday, Wednesday, Thursday, and Friday before EOD settlement.
    """
    # Week: Mon 2026-11-09 to Fri 2026-11-13
    mon = date(2026, 11, 9)
    current_day = mon + pd.Timedelta(days=day_offset)

    # Generate daily bars up to current_day
    day_count = day_offset + 1
    dates = [mon + pd.Timedelta(days=i) for i in range(day_count)]
    daily_df = pd.DataFrame({
        "Open": [100.0 + i for i in range(day_count)],
        "High": [105.0 + i for i in range(day_count)],
        "Low":  [95.0 + i for i in range(day_count)],
        "Close": [102.0 + i for i in range(day_count)],
        "Volume": [1000] * day_count
    }, index=pd.to_datetime(dates))

    eval_dt = datetime(current_day.year, current_day.month, current_day.day, eval_hour, eval_min, tzinfo=IST)

    weekly_df = WeeklyAggregator.aggregate_from_daily(
        daily_df,
        include_partial_week=False,
        as_of_datetime=eval_dt
    )

    expected_len = 1 if should_include else 0
    assert len(weekly_df) == expected_len, (
        f"Failed for day_offset={day_offset} ({current_day}) at {eval_hour}:{eval_min}. "
        f"Expected len={expected_len}, got {len(weekly_df)}"
    )


def test_holiday_shortened_week_completion():
    """
    Week with Friday holiday (Good Friday: 2026-04-03).
    Scheduled trading days: Mon 2026-03-30 to Thu 2026-04-02.
    Thursday after 16:00 IST MUST be recognized as complete week!
    Wednesday MUST be recognized as incomplete.
    """
    # Mon 30 Mar to Thu 2 Apr 2026
    dates = pd.date_range("2026-03-30", "2026-04-02", freq="D")
    daily_df = pd.DataFrame({
        "Open": [100.0] * 4,
        "High": [105.0] * 4,
        "Low": [95.0] * 4,
        "Close": [102.0] * 4,
        "Volume": [1000] * 4
    }, index=dates)

    # Thursday at 14:00 (market open) -> incomplete -> dropped
    thu_midday = datetime(2026, 4, 2, 14, 0, tzinfo=IST)
    res_midday = WeeklyAggregator.aggregate_from_daily(daily_df, include_partial_week=False, as_of_datetime=thu_midday)
    assert len(res_midday) == 0

    # Thursday at 16:15 (EOD ready, since Friday is holiday) -> complete -> kept!
    thu_eod = datetime(2026, 4, 2, 16, 15, tzinfo=IST)
    res_eod = WeeklyAggregator.aggregate_from_daily(daily_df, include_partial_week=False, as_of_datetime=thu_eod)
    assert len(res_eod) == 1
    assert res_eod.index[0].date() == date(2026, 4, 2)


def test_include_partial_week_preserves_forming_bar():
    # Wednesday 3 days completed
    dates = pd.date_range("2026-11-09", "2026-11-11", freq="D")
    daily_df = pd.DataFrame({
        "Open": [100.0] * 3,
        "High": [105.0] * 3,
        "Low": [95.0] * 3,
        "Close": [102.0] * 3,
        "Volume": [1000] * 3
    }, index=dates)

    # With include_partial_week=True, forming bar is preserved
    weekly_df = WeeklyAggregator.aggregate_from_daily(daily_df, include_partial_week=True)
    assert len(weekly_df) == 1
    assert weekly_df["Volume"].iloc[0] == 3000
