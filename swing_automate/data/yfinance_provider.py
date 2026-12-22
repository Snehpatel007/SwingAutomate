"""
Yahoo Finance OHLCV Provider with Corporate Actions, Incomplete Bar Filtering, and Caching.
"""

from datetime import date, datetime, timedelta
import logging
import time
from typing import Optional
import pandas as pd
import yfinance as yf

from swing_automate.data.calendar import market_calendar
from swing_automate.data.cache import OHLCVCache
from swing_automate.data.ohlcv_interface import OHLCVProvider, OHLCVValidator
from swing_automate.data.symbol_mapping import SymbolMapper
from swing_automate.data.weekly_aggregator import WeeklyAggregator

logger = logging.getLogger(__name__)


class YFinanceProvider(OHLCVProvider):
    """
    Robust daily and weekly OHLCV provider powered by Yahoo Finance.
    
    Data Adjustment Policy:
    - Uses auto_adjust=True from yfinance.
    - Important Technical Analysis Consideration:
      auto_adjust=True applies Total Return back-adjustments (both stock splits/bonuses
      AND cash dividends). While splits and bonuses reflect genuine share dilution,
      cash dividend deductions alter historical nominal price levels, slightly lowering
      past horizontal resistance pivots and base depths on dividend-paying stocks.
      Both historical indicators and live prices are evaluated on this identical
      adjusted-price basis, ensuring mathematical consistency.
    - Future broker integrations (e.g. Kite Historical API) will allow configurable
      split-only nominal price adjustments.
    """

    def __init__(
        self,
        cache: Optional[OHLCVCache] = None,
        use_cache: bool = True,
        rate_limit_delay: float = 0.2
    ):
        self.cache = cache if cache is not None else OHLCVCache()
        self.use_cache = use_cache
        self.rate_limit_delay = rate_limit_delay

    def get_daily_bars(
        self,
        symbol: str,
        lookback_days: int = 400,
        end_date: Optional[date] = None,
        force_refresh: bool = False
    ) -> pd.DataFrame:
        """
        Fetch validated daily OHLCV bars.
        
        Steps:
        1. Query cache if enabled and not force_refresh.
        2. If cache hit is sufficient and covers target_end_date, return cached slice.
        3. Otherwise, fetch from Yahoo Finance with auto_adjust=True.
        4. Strip any ongoing/incomplete intraday bar (checking EOD finality).
        5. Validate data integrity.
        6. Update cache (detecting splits/adjustments) and return slice.
        """
        target_end_date = end_date or market_calendar.get_latest_completed_trading_day()
        start_date = target_end_date - timedelta(days=lookback_days + 60)  # buffer for non-trading days

        clean_symbol = SymbolMapper.clean_symbol(symbol)
        yf_ticker = SymbolMapper.to_yfinance(symbol)

        # Check local cache first
        if self.use_cache and not force_refresh:
            cached_df = self.cache.get_bars(clean_symbol, start_date=start_date, end_date=target_end_date)
            latest_cached = self.cache.get_latest_date(clean_symbol)
            if latest_cached and latest_cached >= target_end_date and len(cached_df) >= min(lookback_days // 2, 50):
                return cached_df.tail(lookback_days)

        # Fetch from Yahoo Finance with retry and backoff
        df = self._fetch_yfinance(yf_ticker, lookback_days=lookback_days + 60)
        if df.empty:
            logger.warning(f"No yfinance data returned for {yf_ticker}")
            if self.use_cache:
                fallback_df = self.cache.get_bars(clean_symbol, start_date=start_date, end_date=target_end_date)
                if not fallback_df.empty:
                    return fallback_df.tail(lookback_days)
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

        # Strip any incomplete bar (forming today during market hours or ahead of target_end_date)
        df = self._strip_incomplete_bars(df, target_end_date)

        # Validate through OHLCVValidator
        clean_df, warnings = OHLCVValidator.validate(df, symbol=clean_symbol)
        for w in warnings:
            logger.debug(f"[{clean_symbol}] {w}")

        # Store in local SQLite cache (with corporate action revision check)
        if self.use_cache and not clean_df.empty:
            self.cache.store_bars(clean_symbol, clean_df, force_refresh=force_refresh)

        # Return requested lookback window up to end_date
        return clean_df.loc[:pd.Timestamp(target_end_date)].tail(lookback_days)

    def get_weekly_bars(
        self,
        symbol: str,
        lookback_weeks: int = 100,
        end_date: Optional[date] = None,
        include_partial_week: bool = False
    ) -> pd.DataFrame:
        """
        Generate weekly OHLCV bars by aggregating validated daily bars.
        Ensures consistent, uncorrupted weekly structures and volume sums.
        """
        required_daily_days = lookback_weeks * 7 + 100
        daily_df = self.get_daily_bars(symbol, lookback_days=required_daily_days, end_date=end_date)
        if daily_df.empty:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

        weekly_df = WeeklyAggregator.aggregate_from_daily(
            daily_df,
            include_partial_week=include_partial_week,
            as_of_datetime=datetime.combine(end_date, datetime.min.time()) if end_date else None,
            symbol=symbol
        )
        return weekly_df.tail(lookback_weeks)

    def _fetch_yfinance(self, yf_ticker: str, lookback_days: int) -> pd.DataFrame:
        """Helper to call yfinance with rate-limiting and error recovery."""
        period_str = f"{max(lookback_days, 100)}d"
        max_retries = 3
        backoff = 1.0

        for attempt in range(1, max_retries + 1):
            try:
                if self.rate_limit_delay > 0:
                    time.sleep(self.rate_limit_delay)

                ticker = yf.Ticker(yf_ticker)
                hist = ticker.history(period=period_str, auto_adjust=True)
                if not hist.empty:
                    cols_to_keep = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in hist.columns]
                    return hist[cols_to_keep]
                return pd.DataFrame()
            except Exception as e:
                logger.warning(f"yfinance fetch attempt {attempt}/{max_retries} failed for {yf_ticker}: {e}")
                if attempt == max_retries:
                    return pd.DataFrame()
                time.sleep(backoff)
                backoff *= 2

        return pd.DataFrame()

    def _strip_incomplete_bars(self, df: pd.DataFrame, target_end_date: date) -> pd.DataFrame:
        """
        Ensure no forming or future intraday bar leaks into EOD data.
        Removes any bar with a timestamp after target_end_date.
        Additionally, if a bar is on target_end_date and target_end_date is today:
        verifies that EOD settlement is complete and candle is valid.
        """
        if df.empty:
            return df

        clean_index = df.index.tz_localize(None) if df.index.tz is not None else df.index
        df = df.copy()
        df.index = clean_index

        # Keep only bars on or before target_end_date
        filtered = df[df.index.date <= target_end_date]
        if filtered.empty:
            return filtered

        # Check if the trailing bar is today and whether it is finalized
        last_date = filtered.index[-1].date()
        today = date.today()

        if last_date == today:
            # Check EOD settlement finality
            if not market_calendar.is_eod_ready():
                # Market is still open or before settlement finality -> drop today's unfinalized bar!
                logger.info(f"Stripping unfinalized intraday bar for {last_date} (EOD finality not reached)")
                filtered = filtered.iloc[:-1]

        return filtered
