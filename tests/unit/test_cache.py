"""
Unit and regression tests for OHLCVCache SQLite storage.
Verifies metadata-driven corporate actions, split vs dividend vs unexplained revision distinction.
"""

from datetime import date
from pathlib import Path
import tempfile
import pandas as pd
import pytest

from swing_automate.data.cache import CorporateActionInfo, OHLCVCache


@pytest.fixture
def temp_cache():
    with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
        cache = OHLCVCache(db_path=Path(tmp.name))
        yield cache


def test_cache_store_and_retrieve(temp_cache):
    dates = pd.date_range("2026-11-01", periods=3, freq="D")
    df = pd.DataFrame({
        "Open": [100.0, 102.0, 104.0],
        "High": [105.0, 107.0, 109.0],
        "Low": [95.0, 97.0, 99.0],
        "Close": [103.0, 105.0, 107.0],
        "Volume": [1000, 2000, 3000]
    }, index=dates)

    stored_count = temp_cache.store_bars("JINDALSAW", df)
    assert stored_count == 3

    retrieved = temp_cache.get_bars("JINDALSAW")
    assert len(retrieved) == 3
    assert retrieved["Close"].iloc[0] == 103.0
    assert retrieved["Volume"].iloc[2] == 3000


def test_cache_upsert_no_duplicates(temp_cache):
    dates = pd.date_range("2026-11-01", periods=1, freq="D")
    df1 = pd.DataFrame({
        "Open": [100.0],
        "High": [105.0],
        "Low": [95.0],
        "Close": [103.0],
        "Volume": [1000]
    }, index=dates)

    temp_cache.store_bars("TATASTEEL", df1)

    df2 = pd.DataFrame({
        "Open": [100.0],
        "High": [105.0],
        "Low": [95.0],
        "Close": [104.5],
        "Volume": [1500]
    }, index=dates)

    temp_cache.store_bars("TATASTEEL", df2)

    retrieved = temp_cache.get_bars("TATASTEEL")
    assert len(retrieved) == 1
    assert retrieved["Close"].iloc[0] == 104.5
    assert retrieved["Volume"].iloc[0] == 1500


def test_confirmed_stock_split_detection_and_refresh(temp_cache):
    """
    Test confirmed 1:10 stock split:
    Prices change from ~1000 to ~100.
    Metadata confirms split ratio 10.0.
    """
    dates = pd.date_range("2026-09-01", periods=30, freq="B")
    pre_split_df = pd.DataFrame({
        "Open": [1000.0 + i for i in range(30)],
        "High": [1010.0 + i for i in range(30)],
        "Low":  [990.0 + i for i in range(30)],
        "Close": [1005.0 + i for i in range(30)],
        "Volume": [50000] * 30
    }, index=dates)

    temp_cache.store_bars("SPLIT_STOCK", pre_split_df)

    post_split_df = pd.DataFrame({
        "Open": [(1000.0 + i) / 10.0 for i in range(30)],
        "High": [(1010.0 + i) / 10.0 for i in range(30)],
        "Low":  [(990.0 + i) / 10.0 for i in range(30)],
        "Close": [(1005.0 + i) / 10.0 for i in range(30)],
        "Volume": [500000] * 30
    }, index=dates)

    action_meta = [
        CorporateActionInfo(action_type="SPLIT", ratio=10.0, ex_date=date(2026, 9, 20), is_confirmed=True)
    ]

    has_rev, rev_type, reason = temp_cache.check_for_adjustment_revision(
        "SPLIT_STOCK", post_split_df, action_metadata=action_meta
    )
    assert has_rev
    assert rev_type == "CONFIRMED_SPLIT"
    assert "confirmed corporate action split" in reason.lower()

    # Store post-split data
    temp_cache.store_bars("SPLIT_STOCK", post_split_df, action_metadata=action_meta)
    cached_post = temp_cache.get_bars("SPLIT_STOCK")
    assert cached_post["Close"].iloc[0] == 100.5


def test_small_corporate_action_bonus_issue(temp_cache):
    """
    Test small corporate action (1:10 bonus issue):
    Causes a ~9.09% price reduction.
    """
    dates = pd.date_range("2026-09-01", periods=30, freq="B")
    base_df = pd.DataFrame({
        "Open": [110.0] * 30,
        "High": [115.0] * 30,
        "Low":  [108.0] * 30,
        "Close": [110.0] * 30,
        "Volume": [10000] * 30
    }, index=dates)
    temp_cache.store_bars("BONUS_STOCK", base_df)

    # 1:10 bonus -> price becomes 110 / 1.10 = 100.0 (~9.09% drop)
    bonus_df = pd.DataFrame({
        "Open": [100.0] * 30,
        "High": [104.5] * 30,
        "Low":  [98.2] * 30,
        "Close": [100.0] * 30,
        "Volume": [11000] * 30
    }, index=dates)

    action_meta = [
        CorporateActionInfo(action_type="BONUS", ratio=0.10, ex_date=date(2026, 9, 20), is_confirmed=True)
    ]
    has_rev, rev_type, reason = temp_cache.check_for_adjustment_revision(
        "BONUS_STOCK", bonus_df, action_metadata=action_meta
    )
    assert has_rev
    assert rev_type == "CONFIRMED_BONUS"


def test_large_dividend_adjustment_distinction(temp_cache):
    """
    Test large cash dividend (e.g. ₹50 payout on ₹500 stock = 10% dividend yield):
    Must be categorized as DIVIDEND_ADJUSTMENT, NOT misclassified as a split!
    """
    dates = pd.date_range("2026-09-01", periods=30, freq="B")
    base_df = pd.DataFrame({
        "Open": [500.0] * 30, "High": [510.0] * 30, "Low": [495.0] * 30, "Close": [500.0] * 30, "Volume": [20000] * 30
    }, index=dates)
    temp_cache.store_bars("PSU_DIVIDEND", base_df)

    # 10% dividend adjustment -> historical price discounted to 450.0
    div_df = pd.DataFrame({
        "Open": [450.0] * 30, "High": [459.0] * 30, "Low": [445.5] * 30, "Close": [450.0] * 30, "Volume": [20000] * 30
    }, index=dates)

    action_meta = [
        CorporateActionInfo(action_type="DIVIDEND", amount=50.0, ex_date=date(2026, 9, 15), is_confirmed=True)
    ]

    has_rev, rev_type, reason = temp_cache.check_for_adjustment_revision(
        "PSU_DIVIDEND", div_df, action_metadata=action_meta
    )
    assert has_rev
    assert rev_type == "DIVIDEND_ADJUSTMENT"
    assert "dividend adjustment" in reason.lower()
    assert "split" not in rev_type.lower()


def test_ordinary_minor_settlement_correction_is_not_purged(temp_cache):
    """
    Ordinary settlement corrections (< 1.5%) must NOT be treated as revisions.
    """
    dates = pd.date_range("2026-09-01", periods=30, freq="B")
    base_df = pd.DataFrame({
        "Open": [100.0] * 30, "High": [105.0] * 30, "Low": [95.0] * 30, "Close": [100.0] * 30, "Volume": [1000] * 30
    }, index=dates)
    temp_cache.store_bars("ORDINARY_STOCK", base_df)

    # 1.0% minor closing price settlement revision
    mod_df = base_df.copy()
    mod_df.loc[mod_df.index[15], "Close"] = 101.0

    has_rev, rev_type, _ = temp_cache.check_for_adjustment_revision("ORDINARY_STOCK", mod_df)
    assert not has_rev
    assert rev_type == "NONE"


def test_unexplained_provider_revision_cautious_refresh(temp_cache):
    """
    When prices diverge without corporate action metadata or structural split ratios,
    it must be flagged as UNEXPLAINED_REVISION rather than assumed to be a split or bonus.
    """
    dates = pd.date_range("2026-09-01", periods=30, freq="B")
    base_df = pd.DataFrame({
        "Open": [200.0] * 30, "High": [205.0] * 30, "Low": [195.0] * 30, "Close": [200.0] * 30, "Volume": [5000] * 30
    }, index=dates)
    temp_cache.store_bars("MYSTERY_STOCK", base_df)

    # Price mysteriously revised to 185.0 (-7.5% drop), no metadata, not a standard split
    unexplained_df = pd.DataFrame({
        "Open": [185.0] * 30, "High": [189.0] * 30, "Low": [180.0] * 30, "Close": [185.0] * 30, "Volume": [5000] * 30
    }, index=dates)

    has_rev, rev_type, reason = temp_cache.check_for_adjustment_revision("MYSTERY_STOCK", unexplained_df)
    assert has_rev
    assert rev_type == "UNEXPLAINED_REVISION"
    assert "unexplained" in reason.lower()
    assert "split" not in rev_type.lower()
    assert "bonus" not in rev_type.lower()


def test_cache_clear(temp_cache):
    dates = pd.date_range("2026-11-01", periods=1, freq="D")
    df = pd.DataFrame({
        "Open": [100.0], "High": [105.0], "Low": [95.0], "Close": [103.0], "Volume": [1000]
    }, index=dates)
    temp_cache.store_bars("INFY", df)
    assert len(temp_cache.get_bars("INFY")) == 1

    temp_cache.clear_cache("INFY")
    assert len(temp_cache.get_bars("INFY")) == 0
