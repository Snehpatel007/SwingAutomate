"""
Symbol Mapping & Normalization Engine.
Translates symbols between Chartink, Yahoo Finance, Kite, and Benchmark indices.
"""

from dataclasses import dataclass
import re
from typing import Optional


@dataclass(frozen=True)
class StockSymbol:
    """Standardized representation of a stock or index symbol across providers."""

    base_symbol: str          # e.g. "JINDALSAW", "M&M"
    yfinance_ticker: str      # e.g. "JINDALSAW.NS", "M&M.NS"
    kite_symbol: str          # e.g. "JINDALSAW"
    exchange: str = "NSE"
    is_index: bool = False


# Well-known Indian benchmark index mappings
BENCHMARK_MAPPINGS = {
    "NIFTY50": StockSymbol(
        base_symbol="NIFTY50",
        yfinance_ticker="^NSEI",
        kite_symbol="NIFTY 50",
        exchange="NSE",
        is_index=True
    ),
    "NIFTY500": StockSymbol(
        base_symbol="NIFTY500",
        yfinance_ticker="^CRSLDX",  # Yahoo Finance ticker for Nifty 500 index
        kite_symbol="NIFTY 500",
        exchange="NSE",
        is_index=True
    ),
    "NIFTYMIDCAP100": StockSymbol(
        base_symbol="NIFTYMIDCAP100",
        yfinance_ticker="^NSEMDCP50",
        kite_symbol="NIFTY MIDCAP 100",
        exchange="NSE",
        is_index=True
    ),
}

# Known special character transformations for Yahoo Finance
SPECIAL_CHAR_MAPPING = {
    "&": "%26",  # e.g. M&M -> M%26M.NS if needed by certain HTTP clients
}


class SymbolMapper:
    """Handles symbol parsing, normalization, and provider translation."""

    @staticmethod
    def clean_symbol(raw_symbol: str) -> str:
        """Strip exchange prefixes, suffixes, and whitespace."""
        s = raw_symbol.strip().upper()
        # Remove NSE: or BSE: prefix if present
        if s.startswith("NSE:"):
            s = s[4:]
        elif s.startswith("BSE:"):
            s = s[4:]
        # Remove .NS or .BO suffix if present
        if s.endswith(".NS"):
            s = s[:-3]
        elif s.endswith(".BO"):
            s = s[:-3]
        # Remove series suffixes like -EQ, -BE
        s = re.sub(r"-(EQ|BE|BZ|SM)$", "", s)
        return s.strip()

    @classmethod
    def to_yfinance(cls, raw_symbol: str) -> str:
        """Convert a symbol or index to Yahoo Finance ticker format."""
        cleaned = cls.clean_symbol(raw_symbol)
        # Check if it's a known benchmark
        if cleaned in BENCHMARK_MAPPINGS:
            return BENCHMARK_MAPPINGS[cleaned].yfinance_ticker
        # Check if raw_symbol is already an index ticker
        if raw_symbol.startswith("^"):
            return raw_symbol
        return f"{cleaned}.NS"

    @classmethod
    def to_kite(cls, raw_symbol: str) -> str:
        """Convert a symbol to Kite trading symbol."""
        cleaned = cls.clean_symbol(raw_symbol)
        if cleaned in BENCHMARK_MAPPINGS:
            return BENCHMARK_MAPPINGS[cleaned].kite_symbol
        return cleaned

    @classmethod
    def from_chartink(cls, chartink_code: str) -> StockSymbol:
        """Construct standard StockSymbol from a Chartink nsecode."""
        cleaned = cls.clean_symbol(chartink_code)
        if cleaned in BENCHMARK_MAPPINGS:
            return BENCHMARK_MAPPINGS[cleaned]
        return StockSymbol(
            base_symbol=cleaned,
            yfinance_ticker=f"{cleaned}.NS",
            kite_symbol=cleaned,
            exchange="NSE",
            is_index=False
        )

    @classmethod
    def is_valid_equity_symbol(cls, raw_symbol: str) -> bool:
        """Validate whether a symbol format is legitimate for NSE cash equities."""
        cleaned = cls.clean_symbol(raw_symbol)
        if not cleaned:
            return False
        # Valid symbols are alphanumeric, may contain & or - (e.g. M&M, 3MINDIA)
        return bool(re.match(r"^[A-Z0-9&\-]+$", cleaned))

