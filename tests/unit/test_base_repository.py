"""Unit tests for Milestone 3 Base Repository.

Verifies SQLite persistence, single active macro container invariance per symbol per date,
typed query contracts without ambiguous LIMIT 1 behavior, full progression history tracking,
and look-ahead free point-in-time replay.
"""

from datetime import date, timedelta
from pathlib import Path
import pytest

from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseCountRecord,
    BaseFailureReason,
    BaseGeometry,
    BaseLifecycleState,
    BaseState,
)
from swing_automate.setup_engine.repository import BaseRepository


@pytest.fixture
def repo(tmp_path: Path) -> BaseRepository:
    return BaseRepository(tmp_path / "test_repo.db")


def create_sample_state(
    symbol: str,
    as_of: date,
    base_id: str,
    lifecycle_state: BaseLifecycleState,
    cycle_number: int = 1,
    base_stage: int = 1,
) -> BaseState:
    geom = BaseGeometry(
        base_id=base_id,
        symbol=symbol,
        start_date=as_of - timedelta(days=20),
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=85.0,
        depth_pct=15.0,
        length_days=20,
        pivot_price=98.0,
    )
    return BaseState(
        symbol=symbol,
        as_of_date=as_of,
        base_id=base_id,
        geometry=geom,
        lifecycle_state=lifecycle_state,
        base_stage=base_stage,
        cycle_number=cycle_number,
    )


def test_single_active_container_per_symbol_per_date(repo: BaseRepository):
    """Enforces exactly one active macro base record per symbol on a given date (PRIMARY KEY symbol, as_of_date)."""
    d1 = date(2025, 2, 1)
    state1 = create_sample_state("TCS", d1, "TCS_2025-01-10", BaseLifecycleState.FORMING)
    repo.save_base_state(state1)

    # An update on the same date replaces the active container snapshot
    state2 = create_sample_state("TCS", d1, "TCS_2025-01-10", BaseLifecycleState.BREAKOUT_PENDING)
    repo.save_base_state(state2)

    active = repo.get_active_base_as_of("TCS", d1)
    assert active is not None
    assert active.lifecycle_state == BaseLifecycleState.BREAKOUT_PENDING


def test_point_in_time_replay_look_ahead_free(repo: BaseRepository):
    """get_base_state_as_of retrieves only data available on or before as_of_date, ignoring future changes."""
    base_id = "INFY_2025-01-01"
    d10 = date(2025, 1, 10)
    d15 = date(2025, 1, 15)
    d20 = date(2025, 1, 20)

    # State at day 10: FORMING
    s10 = create_sample_state("INFY", d10, base_id, BaseLifecycleState.FORMING)
    repo.save_base_state(s10)

    # State at day 15: BREAKOUT_PENDING
    s15 = create_sample_state("INFY", d15, base_id, BaseLifecycleState.BREAKOUT_PENDING)
    repo.save_base_state(s15)

    # State at day 20: CONFIRMED_BREAKOUT
    s20 = create_sample_state("INFY", d20, base_id, BaseLifecycleState.CONFIRMED_BREAKOUT)
    s20.breakout_date = d20
    s20.breakout_price = 105.0
    repo.save_base_state(s20)

    # Point-in-time check as of day 12: must see state from day 10 (FORMING)
    replay_12 = repo.get_base_state_as_of("INFY", base_id, date(2025, 1, 12))
    assert replay_12 is not None
    assert replay_12.as_of_date == d10
    assert replay_12.lifecycle_state == BaseLifecycleState.FORMING

    # Point-in-time check as of day 16: must see state from day 15 (BREAKOUT_PENDING)
    replay_16 = repo.get_base_state_as_of("INFY", base_id, date(2025, 1, 16))
    assert replay_16 is not None
    assert replay_16.as_of_date == d15
    assert replay_16.lifecycle_state == BaseLifecycleState.BREAKOUT_PENDING

    # Point-in-time check as of day 25: must see confirmed breakout from day 20
    replay_25 = repo.get_base_state_as_of("INFY", base_id, date(2025, 1, 25))
    assert replay_25 is not None
    assert replay_25.as_of_date == d20
    assert replay_25.lifecycle_state == BaseLifecycleState.CONFIRMED_BREAKOUT


def test_get_bases_for_cycle(repo: BaseRepository):
    """get_bases_for_cycle returns all confirmed bases in that cycle without duplication."""
    # Cycle 1: Base 1 confirmed, Base 2 confirmed
    b1 = create_sample_state("RELIANCE", date(2025, 1, 10), "RELIANCE_B1", BaseLifecycleState.CONFIRMED_BREAKOUT, cycle_number=1, base_stage=1)
    b2 = create_sample_state("RELIANCE", date(2025, 3, 15), "RELIANCE_B2", BaseLifecycleState.CONFIRMED_BREAKOUT, cycle_number=1, base_stage=2)
    # Cycle 2: Base 1 confirmed
    b3 = create_sample_state("RELIANCE", date(2025, 8, 20), "RELIANCE_B3", BaseLifecycleState.CONFIRMED_BREAKOUT, cycle_number=2, base_stage=1)

    repo.save_base_state(b1)
    repo.save_base_state(b2)
    repo.save_base_state(b3)

    cycle1_bases = repo.get_bases_for_cycle("RELIANCE", 1)
    assert len(cycle1_bases) == 2
    assert [b.base_id for b in cycle1_bases] == ["RELIANCE_B1", "RELIANCE_B2"]

    cycle2_bases = repo.get_bases_for_cycle("RELIANCE", 2)
    assert len(cycle2_bases) == 1
    assert cycle2_bases[0].base_id == "RELIANCE_B3"


def test_base_history_progression(repo: BaseRepository):
    """get_base_history returns full chronological progression for a specific base_id."""
    base_id = "HDFCBANK_2025-01-01"
    d1 = date(2025, 1, 10)
    d2 = date(2025, 1, 15)
    d3 = date(2025, 1, 20)

    s1 = create_sample_state("HDFCBANK", d1, base_id, BaseLifecycleState.FORMING)
    s2 = create_sample_state("HDFCBANK", d2, base_id, BaseLifecycleState.BREAKOUT_PENDING)
    s3 = create_sample_state("HDFCBANK", d3, base_id, BaseLifecycleState.CONFIRMED_BREAKOUT)

    repo.save_base_state(s1)
    repo.save_base_state(s2)
    repo.save_base_state(s3)

    history = repo.get_base_history("HDFCBANK", base_id)
    assert len(history) == 3
    assert [h.lifecycle_state for h in history] == [
        BaseLifecycleState.FORMING,
        BaseLifecycleState.BREAKOUT_PENDING,
        BaseLifecycleState.CONFIRMED_BREAKOUT,
    ]


def test_base_count_state_persistence(repo: BaseRepository):
    """Saves and retrieves BaseCountRecord accurately."""
    rec = BaseCountRecord(
        symbol="TATAMOTORS",
        cycle_number=2,
        current_base_stage=3,
        last_pivot_price=850.0,
        last_breakout_date=date(2025, 5, 20),
        is_base_on_base=False,
        near_escalation=True,
        total_bases_confirmed=4,
        last_reset_event_id="RESET_TATAMOTORS_1_2025-01-15",
        updated_at=date(2025, 5, 20),
    )
    repo.save_count_record(rec)

    retrieved = repo.get_latest_count_record("TATAMOTORS")
    assert retrieved is not None
    assert retrieved.cycle_number == 2
    assert retrieved.current_base_stage == 3
    assert retrieved.last_pivot_price == 850.0
    assert retrieved.near_escalation is True
    assert retrieved.last_reset_event_id == "RESET_TATAMOTORS_1_2025-01-15"

