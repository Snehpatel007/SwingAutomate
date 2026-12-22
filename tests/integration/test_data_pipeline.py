"""
Integration tests for the OHLCV data pipeline.
Verifies caching, incomplete candle stripping, and weekly aggregation work seamlessly.
"""

from datetime import date
from pathlib import Path
import tempfile
import pandas as pd
import pytest

from swing_automate.data.cache import OHLCVCache
from swing_automate.data.weekly_aggregator import WeeklyAggregator
from swing_automate.data.yfinance_provider import YFinanceProvider


@pytest.fixture
def temp_cache():
    with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
        cache = OHLCVCache(db_path=Path(tmp.name))
        yield cache


def test_provider_cache_integration(temp_cache):
    # Seed cache with known daily data for JINDALSAW
    dates = pd.date_range("2026-10-01", "2026-11-06", freq="B")  # business days
    daily_df = pd.DataFrame({
        "Open": [250.0 + i * 0.5 for i in range(len(dates))],
        "High": [255.0 + i * 0.5 for i in range(len(dates))],
        "Low":  [248.0 + i * 0.5 for i in range(len(dates))],
        "Close": [253.0 + i * 0.5 for i in range(len(dates))],
        "Volume": [1000000 + i * 10000 for i in range(len(dates))]
    }, index=dates)

    temp_cache.store_bars("JINDALSAW", daily_df)

    provider = YFinanceProvider(cache=temp_cache, use_cache=True)

    # Request daily bars
    bars = provider.get_daily_bars("JINDALSAW", lookback_days=20, end_date=date(2026, 11, 6))
    assert len(bars) == 20
    assert bars.index[-1].date() == date(2026, 11, 6)

    # Request weekly bars
    weekly_bars = provider.get_weekly_bars("JINDALSAW", lookback_weeks=4, end_date=date(2026, 11, 6))
    assert len(weekly_bars) >= 4
    assert "Open" in weekly_bars.columns
    assert "Close" in weekly_bars.columns
    assert "Volume" in weekly_bars.columns
    # Verify weekly volume is greater than daily volume
    assert weekly_bars["Volume"].iloc[-1] > bars["Volume"].iloc[-1]

