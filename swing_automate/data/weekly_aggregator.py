"""
Weekly Candle Aggregator.
Constructs consistent, mathematically rigorous weekly OHLCV bars from daily data.
Guarantees look-ahead safety and strict partial-week filtering.
"""

from datetime import date, datetime, timedelta
from typing import Optional
import pandas as pd
import zoneinfo

from swing_automate.data.calendar import market_calendar

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


class WeeklyAggregator:
    """Aggregates daily OHLCV bars into weekly candles."""

    @classmethod
    def aggregate_from_daily(
        cls,
        daily_df: pd.DataFrame,
        include_partial_week: bool = False,
        as_of_datetime: Optional[datetime] = None,
        symbol: str = "UNKNOWN"
    ) -> pd.DataFrame:
        """
        Convert daily OHLCV bars into weekly OHLCV bars.
        
        Aggregation rules:
        - Open: First trading day's Open in the calendar week.
        - High: Highest High across all trading days in the calendar week.
        - Low: Lowest Low across all trading days in the calendar week.
        - Close: Last trading day's Close in the calendar week.
        - Volume: Sum of Volumes across all trading days in the calendar week.
        - Index: Date of the last trading session in that week.
        
        Partial-week handling:
        When include_partial_week is False, the trailing week is strictly excluded
        unless the entire week's trading schedule has completed and EOD data finality is reached.
        """
        if daily_df is None or daily_df.empty:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

        df = daily_df.copy()
        if not isinstance(df.index, pd.DatetimeIndex):
            df.index = pd.to_datetime(df.index)

        # Assign ISO calendar year and week to respect calendar boundaries
        iso = df.index.isocalendar()
        df["_year"] = iso.year
        df["_week"] = iso.week

        weekly_records = []
        for (yr, wk), group in df.groupby(["_year", "_week"], sort=False):
            group = group.sort_index()
            last_date = group.index[-1]

            w_open = float(group["Open"].iloc[0])
            w_high = float(group["High"].max())
            w_low = float(group["Low"].min())
            w_close = float(group["Close"].iloc[-1])
            w_volume = int(group["Volume"].sum())

            weekly_records.append({
                "Date": last_date,
                "Open": w_open,
                "High": w_high,
                "Low": w_low,
                "Close": w_close,
                "Volume": w_volume,
                "_year": yr,
                "_week": wk,
                "_last_trading_day_in_bar": last_date.date()
            })

        if not weekly_records:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

        weekly_df = pd.DataFrame(weekly_records).set_index("Date")

        if not include_partial_week and len(weekly_df) > 0:
            last_rec = weekly_df.iloc[-1]
            last_bar_date = last_rec["_last_trading_day_in_bar"]

            # Determine reference evaluation datetime in IST
            if as_of_datetime is not None:
                eval_dt = as_of_datetime if as_of_datetime.tzinfo is not None else as_of_datetime.replace(tzinfo=IST)
            else:
                eval_dt = datetime.now(IST)

            # Determine all scheduled trading days for the week of the trailing bar
            # Calendar week starts Monday (day 0) and ends Sunday (day 6)
            week_start = last_bar_date - timedelta(days=last_bar_date.weekday())
            calendar_week_days = [week_start + timedelta(days=i) for i in range(7)]
            scheduled_trading_days = [d for d in calendar_week_days if market_calendar.is_trading_day(d)]

            if scheduled_trading_days:
                last_scheduled_trading_day = scheduled_trading_days[-1]

                # The week is complete ONLY IF:
                # 1. Evaluation date is after the last scheduled trading day of the week, OR
                # 2. Evaluation date IS the last scheduled trading day AND EOD data finality is reached.
                is_week_finished = False
                if eval_dt.date() > last_scheduled_trading_day:
                    is_week_finished = True
                elif eval_dt.date() == last_scheduled_trading_day:
                    is_week_finished = market_calendar.is_eod_ready(eval_dt)

                if not is_week_finished:
                    weekly_df = weekly_df.iloc[:-1]

        weekly_df = weekly_df.drop(
            columns=["_year", "_week", "_last_trading_day_in_bar"], errors="ignore"
        )
        return weekly_df
