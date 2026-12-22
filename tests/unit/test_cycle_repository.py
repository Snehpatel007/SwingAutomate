"""Unit tests for Milestone 2 Cycle Repository.

Tests SQLite persistence, schema initialization, upsert semantics,
and strictly look-ahead free point-in-time historical reconstruction.
"""

from datetime import date
import pytest

from swing_automate.cycle_engine.models import (
    CycleMetrics,
    CyclePhase,
    CycleResetStatus,
    CycleState,
    DataSufficiency,
    SMASlopeCategory,
)
from swing_automate.cycle_engine.repository import CycleRepository


@pytest.fixture
def repo(tmp_path):
    db_path = tmp_path / "test_cycle_repo.db"
    return CycleRepository(db_path)


def test_save_and_retrieve_latest_state(repo):
    metrics = CycleMetrics(
        as_of_date=date(2023, 5, 1),
        close_price=105.0,
        weekly_candles_count=45,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=0.35,
        ma30_slope_category=SMASlopeCategory.RISING,
        price_to_ma30_ratio=1.05,
    )
    state = CycleState(
        symbol="HDFCBANK",
        as_of_date=date(2023, 5, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.82,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.ACTIVE,
        transition_date=date(2023, 5, 1),
        cycle_origin_date=date(2023, 5, 1),
        cycle_origin_price=105.0,
        cycle_number=1,
        supporting_evidence=["Price above 30w SMA", "Rising slope"],
        contradicting_evidence=[],
        metrics=metrics,
    )

    repo.save_state(state)

    retrieved = repo.get_latest_state("HDFCBANK")
    assert retrieved is not None
    assert retrieved.symbol == "HDFCBANK"
    assert retrieved.as_of_date == date(2023, 5, 1)
    assert retrieved.phase == CyclePhase.MARKUP
    assert retrieved.confidence == 0.82
    assert retrieved.is_confirmed
    assert retrieved.cycle_number == 1
    assert retrieved.metrics is not None
    assert retrieved.metrics.close_price == 105.0
    assert retrieved.metrics.ma30_slope_category == SMASlopeCategory.RISING
    assert retrieved.supporting_evidence == ["Price above 30w SMA", "Rising slope"]


def test_look_ahead_free_point_in_time_query(repo):
    """Point-in-time replay must return historical state as of queried date without future leakage."""
    symbol = "SBIN"
    d1 = date(2023, 1, 6)
    d2 = date(2023, 3, 3)
    d3 = date(2023, 6, 2)

    # State 1: Accumulation
    s1 = CycleState(
        symbol=symbol,
        as_of_date=d1,
        phase=CyclePhase.ACCUMULATION,
        confidence=0.70,
        is_confirmed=False,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_number=1,
    )
    # State 2: Markup
    s2 = CycleState(
        symbol=symbol,
        as_of_date=d2,
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_number=1,
    )
    # State 3: Distribution
    s3 = CycleState(
        symbol=symbol,
        as_of_date=d3,
        phase=CyclePhase.DISTRIBUTION,
        confidence=0.78,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_number=1,
    )

    repo.save_state(s1)
    repo.save_state(s2)
    repo.save_state(s3)

    # Query before d1 -> None
    assert repo.get_state_as_of(symbol, date(2022, 12, 31)) is None

    # Query exactly at d1 -> s1 (ACCUMULATION)
    res_d1 = repo.get_state_as_of(symbol, d1)
    assert res_d1 is not None and res_d1.phase == CyclePhase.ACCUMULATION

    # Query between d1 and d2 (e.g. 2023-02-15) -> strictly s1 (no look-ahead of s2)
    res_mid = repo.get_state_as_of(symbol, date(2023, 2, 15))
    assert res_mid is not None
    assert res_mid.as_of_date == d1
    assert res_mid.phase == CyclePhase.ACCUMULATION

    # Query at d2 -> s2 (MARKUP)
    res_d2 = repo.get_state_as_of(symbol, d2)
    assert res_d2 is not None and res_d2.phase == CyclePhase.MARKUP

    # Query after d3 -> s3 (DISTRIBUTION)
    res_latest = repo.get_state_as_of(symbol, date(2023, 7, 1))
    assert res_latest is not None and res_latest.phase == CyclePhase.DISTRIBUTION


def test_upsert_no_duplicates(repo):
    """Upsert on same (symbol, as_of_date) updates in place without duplicating records."""
    symbol = "LT"
    d = date(2023, 4, 1)

    s1 = CycleState(
        symbol=symbol,
        as_of_date=d,
        phase=CyclePhase.TRANSITION,
        confidence=0.45,
        is_confirmed=False,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_number=1,
    )
    repo.save_state(s1)

    # Update with revised classification
    s2 = CycleState(
        symbol=symbol,
        as_of_date=d,
        phase=CyclePhase.MARKUP,
        confidence=0.80,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_number=1,
    )
    repo.save_state(s2)

    history = repo.get_history(symbol)
    assert len(history) == 1
    assert history[0].phase == CyclePhase.MARKUP
    assert history[0].confidence == 0.80

