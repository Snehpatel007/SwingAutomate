"""
Unit tests for OHLCVValidator.
Verifies negative volume rejection, zero-volume preservation, and geometric integrity.
"""

import numpy as np
import pandas as pd
import pytest

from swing_automate.data.ohlcv_interface import OHLCVValidator, DataValidationError


def test_validation_empty_or_none():
    with pytest.raises(DataValidationError):
        OHLCVValidator.validate(None, "TEST")

    with pytest.raises(DataValidationError):
        OHLCVValidator.validate(pd.DataFrame(), "TEST")


def test_validation_missing_columns():
    df = pd.DataFrame({
        "Open": [100.0],
        "High": [105.0],
        "Low": [95.0],
        # Missing Close and Volume
    }, index=pd.to_datetime(["2026-11-09"]))

    with pytest.raises(DataValidationError):
        OHLCVValidator.validate(df, "TEST")


def test_validation_nan_and_inf_removal():
    dates = pd.date_range("2026-11-01", periods=4, freq="D")
    df = pd.DataFrame({
        "Open": [100.0, np.nan, 102.0, 104.0],
        "High": [105.0, 106.0, np.inf, 108.0],
        "Low": [95.0, 96.0, 97.0, 98.0],
        "Close": [102.0, 101.0, 103.0, 105.0],
        "Volume": [1000, 2000, 3000, 4000]
    }, index=dates)

    clean_df, warnings = OHLCVValidator.validate(df, "TEST")
    assert len(clean_df) == 2
    assert len(warnings) > 0
    assert dates[0] in clean_df.index
    assert dates[3] in clean_df.index


def test_validation_geometric_inconsistencies():
    dates = pd.date_range("2026-11-01", periods=1, freq="D")
    df = pd.DataFrame({
        "Open": [100.0],
        "High": [98.0],   # Impossible: High < Open & Close
        "Low": [102.0],   # Impossible: Low > Open & Close
        "Close": [105.0],
        "Volume": [1000]
    }, index=dates)

    clean_df, warnings = OHLCVValidator.validate(df, "TEST")
    assert len(clean_df) == 1
    assert clean_df["High"].iloc[0] >= 105.0
    assert clean_df["Low"].iloc[0] <= 100.0


def test_negative_volume_is_dropped_not_converted_to_zero():
    """
    Priority 2 Regression:
    Ensure negative volume candles are DROPPED with warnings, NOT converted to 0.
    """
    dates = pd.date_range("2026-11-01", periods=3, freq="D")
    df = pd.DataFrame({
        "Open": [100.0, 101.0, 102.0],
        "High": [105.0, 106.0, 107.0],
        "Low": [95.0, 96.0, 97.0],
        "Close": [102.0, 103.0, 104.0],
        "Volume": [1000, -500, 2000]  # Row 1 has corrupted negative volume
    }, index=dates)

    clean_df, warnings = OHLCVValidator.validate(df, "TEST")
    # Row 1 must be dropped, leaving 2 rows
    assert len(clean_df) == 2
    assert dates[1] not in clean_df.index
    assert any("negative volume" in w.lower() for w in warnings)
    # Ensure no negative volume remains
    assert (clean_df["Volume"] >= 0).all()


def test_valid_zero_volume_is_preserved():
    """
    Priority 2 Regression:
    Ensure legitimate zero-volume candles (circuit locks, suspensions) are PRESERVED.
    """
    dates = pd.date_range("2026-11-01", periods=2, freq="D")
    df = pd.DataFrame({
        "Open": [100.0, 105.0],
        "High": [100.0, 105.0],
        "Low": [100.0, 105.0],
        "Close": [100.0, 105.0],
        "Volume": [1000, 0]  # Row 1 is upper circuit locked with zero volume traded
    }, index=dates)

    clean_df, warnings = OHLCVValidator.validate(df, "CIRCUIT_STOCK")
    assert len(clean_df) == 2
    assert clean_df.loc[dates[1], "Volume"] == 0
    # No warning should be issued for valid zero volume
    assert not any("negative volume" in w.lower() for w in warnings)


def test_all_negative_volume_raises_validation_error():
    dates = pd.date_range("2026-11-01", periods=2, freq="D")
    df = pd.DataFrame({
        "Open": [100.0, 101.0],
        "High": [105.0, 106.0],
        "Low": [95.0, 96.0],
        "Close": [102.0, 103.0],
        "Volume": [-100, -200]
    }, index=dates)

    with pytest.raises(DataValidationError):
        OHLCVValidator.validate(df, "ALL_CORRUPT")


def test_duplicate_dates_handled():
    dates = pd.to_datetime(["2026-11-01", "2026-11-01", "2026-11-02"])
    df = pd.DataFrame({
        "Open": [100.0, 101.0, 102.0],
        "High": [105.0, 106.0, 107.0],
        "Low": [95.0, 96.0, 97.0],
        "Close": [102.0, 103.0, 104.0],
        "Volume": [1000, 2000, 3000]
    }, index=dates)

    clean_df, warnings = OHLCVValidator.validate(df, "TEST")
    assert len(clean_df) == 2
