"""
Unit tests for SymbolMapper.
"""

from swing_automate.data.symbol_mapping import SymbolMapper, BENCHMARK_MAPPINGS


def test_clean_symbol_stripping():
    assert SymbolMapper.clean_symbol("NSE:RELIANCE") == "RELIANCE"
    assert SymbolMapper.clean_symbol("BSE:TCS") == "TCS"
    assert SymbolMapper.clean_symbol("INFY.NS") == "INFY"
    assert SymbolMapper.clean_symbol("SBIN.BO") == "SBIN"
    assert SymbolMapper.clean_symbol("TATAMOTORS-EQ") == "TATAMOTORS"
    assert SymbolMapper.clean_symbol("IDEA-BE") == "IDEA"
    assert SymbolMapper.clean_symbol("  HDFCBANK  ") == "HDFCBANK"


def test_to_yfinance():
    assert SymbolMapper.to_yfinance("RELIANCE") == "RELIANCE.NS"
    assert SymbolMapper.to_yfinance("JINDALSAW") == "JINDALSAW.NS"
    assert SymbolMapper.to_yfinance("NSE:ITC") == "ITC.NS"
    # Special character and numerical equity symbols
    assert SymbolMapper.to_yfinance("M&M") == "M&M.NS"
    assert SymbolMapper.to_yfinance("3MINDIA") == "3MINDIA.NS"
    # Benchmark indices
    assert SymbolMapper.to_yfinance("NIFTY50") == "^NSEI"
    assert SymbolMapper.to_yfinance("NIFTY500") == "^CRSLDX"
    assert SymbolMapper.to_yfinance("^NSEI") == "^NSEI"


def test_to_kite():
    assert SymbolMapper.to_kite("RELIANCE") == "RELIANCE"
    assert SymbolMapper.to_kite("RELIANCE.NS") == "RELIANCE"
    assert SymbolMapper.to_kite("NIFTY50") == "NIFTY 50"
    assert SymbolMapper.to_kite("NIFTY500") == "NIFTY 500"


def test_from_chartink():
    sym = SymbolMapper.from_chartink("JINDALSAW")
    assert sym.base_symbol == "JINDALSAW"
    assert sym.yfinance_ticker == "JINDALSAW.NS"
    assert sym.kite_symbol == "JINDALSAW"
    assert not sym.is_index


def test_symbol_validity():
    assert SymbolMapper.is_valid_equity_symbol("RELIANCE")
    assert SymbolMapper.is_valid_equity_symbol("M&M")
    assert SymbolMapper.is_valid_equity_symbol("3MINDIA")
    assert SymbolMapper.is_valid_equity_symbol("BAJAJ-AUTO")
    assert not SymbolMapper.is_valid_equity_symbol("")
    assert not SymbolMapper.is_valid_equity_symbol("INVALID*SYMBOL")

