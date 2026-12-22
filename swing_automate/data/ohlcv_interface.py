"""
Abstract Interface and Data Structures for OHLCV Time-Series.
Defines standard contracts, validation rules, and data representations.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date
from typing import List, Optional, Tuple
import pandas as pd


@dataclass(frozen=True)
class OHLCVBar:
    """Represents a single price-volume candle."""
    timestamp: date
    open: float
    high: float
    low: float
    close: float
    volume: int


class DataValidationError(Exception):
    """Raised when OHLCV time-series fails structural integrity checks."""
    pass


class OHLCVValidator:
    """Validates structural and mathematical integrity of OHLCV DataFrames."""

    REQUIRED_COLUMNS = {"Open", "High", "Low", "Close", "Volume"}

    @classmethod
    def validate(cls, df: pd.DataFrame, symbol: str = "UNKNOWN") -> Tuple[pd.DataFrame, List[str]]:
        """
        Validate and sanitize an OHLCV DataFrame.
        
        Rules:
        - Required columns must be present.
        - DatetimeIndex is enforced and sorted.
        - Duplicate dates retain the last record.
        - NaN and infinite values are dropped with warnings.
        - Non-positive prices are dropped with warnings.
        - Negative volumes represent data corruption and are DROPPED (never converted to 0).
        - Valid zero volumes (Volume == 0) are strictly preserved (circuit locks, suspensions).
        - Geometric boundaries (High >= max(Open, Close), Low <= min(Open, Close)) are enforced.
        
        Returns (sanitized_df, warnings).
        Raises DataValidationError if critical corruption leaves no usable bars.
        """
        warnings: List[str] = []

        if df is None or df.empty:
            raise DataValidationError(f"Empty or None DataFrame supplied for {symbol}")

        # 1. Check required columns
        missing_cols = cls.REQUIRED_COLUMNS - set(df.columns)
        if missing_cols:
            raise DataValidationError(f"Missing required columns {missing_cols} for {symbol}")

        clean_df = df.copy()
        if not isinstance(clean_df.index, pd.DatetimeIndex):
            try:
                clean_df.index = pd.to_datetime(clean_df.index)
            except Exception as e:
                raise DataValidationError(f"Cannot parse DatetimeIndex for {symbol}: {e}")

        # 2. De-duplicate dates
        if clean_df.index.has_duplicates:
            dup_count = clean_df.index.duplicated().sum()
            warnings.append(f"Removed {dup_count} duplicate timestamp rows for {symbol}")
            clean_df = clean_df[~clean_df.index.duplicated(keep="last")]

        clean_df = clean_df.sort_index()

        # 3. Drop rows with NaN or Inf in core fields
        initial_len = len(clean_df)
        clean_df = clean_df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
        clean_df = clean_df[
            ~clean_df[["Open", "High", "Low", "Close", "Volume"]].isin([float("inf"), float("-inf")]).any(axis=1)
        ]
        dropped_na = initial_len - len(clean_df)
        if dropped_na > 0:
            warnings.append(f"Dropped {dropped_na} rows with NaN/Inf values for {symbol}")

        if clean_df.empty:
            raise DataValidationError(f"No valid rows remaining after NaN filtering for {symbol}")

        # 4. Enforce positive prices (Open, High, Low, Close must be strictly > 0)
        non_positive_prices = (clean_df[["Open", "High", "Low", "Close"]] <= 0).any(axis=1)
        if non_positive_prices.any():
            bad_count = non_positive_prices.sum()
            warnings.append(f"Dropped {bad_count} rows with non-positive prices for {symbol}")
            clean_df = clean_df[~non_positive_prices]

        # 5. Handle volume integrity
        # Negative volume is data feed corruption: DROP the corrupted bars, do NOT convert to zero!
        negative_vol_mask = clean_df["Volume"] < 0
        if negative_vol_mask.any():
            bad_vol_count = negative_vol_mask.sum()
            warnings.append(f"Dropped {bad_vol_count} corrupted bars with negative volume for {symbol}")
            clean_df = clean_df[~negative_vol_mask]

        # Note: Valid zero volume (Volume == 0) is PRESERVED. Circuit-limit locked or illiquid bars
        # have zero traded volume but valid price levels.

        if clean_df.empty:
            raise DataValidationError(f"No valid rows remaining after data sanitization for {symbol}")

        # 6. Enforce geometric bar consistency
        inconsistent_high = (clean_df["High"] < clean_df["Low"]) | \
                            (clean_df["High"] < clean_df["Open"]) | \
                            (clean_df["High"] < clean_df["Close"])
        if inconsistent_high.any():
            bad_bars = inconsistent_high.sum()
            warnings.append(f"Fixed {bad_bars} bars with High < max(Open, Close) for {symbol}")
            clean_df.loc[inconsistent_high, "High"] = clean_df.loc[
                inconsistent_high, ["Open", "Close", "High"]
            ].max(axis=1)

        inconsistent_low = (clean_df["Low"] > clean_df["Open"]) | (clean_df["Low"] > clean_df["Close"])
        if inconsistent_low.any():
            bad_bars = inconsistent_low.sum()
            warnings.append(f"Fixed {bad_bars} bars with Low > min(Open, Close) for {symbol}")
            clean_df.loc[inconsistent_low, "Low"] = clean_df.loc[
                inconsistent_low, ["Open", "Close", "Low"]
            ].min(axis=1)

        return clean_df, warnings


class OHLCVProvider(ABC):
    """Abstract interface for historical and daily OHLCV providers."""

    @abstractmethod
    def get_daily_bars(
        self,
        symbol: str,
        lookback_days: int = 400,
        end_date: Optional[date] = None,
        force_refresh: bool = False
    ) -> pd.DataFrame:
        """Fetch daily OHLCV bars for symbol up to end_date."""
        pass

    @abstractmethod
    def get_weekly_bars(
        self,
        symbol: str,
        lookback_weeks: int = 100,
        end_date: Optional[date] = None,
        include_partial_week: bool = False
    ) -> pd.DataFrame:
        """Fetch weekly aggregated OHLCV bars for symbol up to end_date."""
        pass
