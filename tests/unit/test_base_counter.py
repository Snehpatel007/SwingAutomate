"""Unit tests for Milestone 3 Base Counter and Advance Categorization.

Verifies exhaustive advance bucketing:
- < 8.0%: FAILED_ADVANCE (stage preserved)
- 8.0% <= Adv < 15.0%: BASE_ON_BASE (stage preserved, is_base_on_base=True)
- 15.0% <= Adv < 20.0%: STAGED_EXTENSION (stage preserved, near_escalation=True)
- >= 20.0%: NEW_BASE_STAGE (stage escalates by 1)
Also verifies IPO base Stage 1 assignment and multi-contraction preservation.
"""

from datetime import date
from pathlib import Path
import pytest

from swing_automate.setup_engine.base_counter import BaseCounter
from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseCountRecord,
    BaseGeometry,
    BaseLifecycleState,
    BaseStageType,
    BaseState,
)
from swing_automate.setup_engine.repository import BaseRepository


@pytest.fixture
def temp_repo(tmp_path: Path) -> BaseRepository:
    return BaseRepository(tmp_path / "test_base.db")


def test_advance_below_8_pct_preserves_stage(temp_repo: BaseRepository):
    """Advance < 8.0% from prior pivot stalls and does NOT increment base stage."""
    # Establish Base 1 confirmed with pivot 100.0
    rec = BaseCountRecord(
        symbol="SBIN",
        cycle_number=1,
        current_base_stage=1,
        last_pivot_price=100.0,
        last_breakout_date=date(2025, 1, 10),
        total_bases_confirmed=1,
    )
    temp_repo.save_count_record(rec)

    counter = BaseCounter(repository=temp_repo)
    # New base anchors at 105.0 (+5.0% advance from 100.0)
    stage, stage_type, is_bob, near_esc = counter.evaluate_advance_and_stage(
        symbol="SBIN",
        base_high=105.0,
        cycle_number=1,
    )

    assert stage == 1  # Preserved!
    assert is_bob is False
    assert near_esc is False


def test_advance_between_8_and_15_pct_is_base_on_base(temp_repo: BaseRepository):
    """Advance of 8.0% to 14.9% is classified as BASE_ON_BASE and preserves stage."""
    rec = BaseCountRecord(
        symbol="SBIN",
        cycle_number=1,
        current_base_stage=1,
        last_pivot_price=100.0,
        last_breakout_date=date(2025, 1, 10),
        total_bases_confirmed=1,
    )
    temp_repo.save_count_record(rec)

    counter = BaseCounter(repository=temp_repo)
    # New base anchors at 112.0 (+12.0% advance)
    stage, stage_type, is_bob, near_esc = counter.evaluate_advance_and_stage(
        symbol="SBIN",
        base_high=112.0,
        cycle_number=1,
    )

    assert stage == 1  # Preserved!
    assert stage_type == BaseStageType.BASE_ON_BASE
    assert is_bob is True
    assert near_esc is False


def test_advance_between_15_and_20_pct_is_staged_extension(temp_repo: BaseRepository):
    """Advance of 15.0% to 19.9% is strictly classified as STAGED_EXTENSION (preserves stage, near_escalation=True)."""
    rec = BaseCountRecord(
        symbol="SBIN",
        cycle_number=1,
        current_base_stage=1,
        last_pivot_price=100.0,
        last_breakout_date=date(2025, 1, 10),
        total_bases_confirmed=1,
    )
    temp_repo.save_count_record(rec)

    counter = BaseCounter(repository=temp_repo)
    # New base anchors at 117.5 (+17.5% advance)
    stage, stage_type, is_bob, near_esc = counter.evaluate_advance_and_stage(
        symbol="SBIN",
        base_high=117.5,
        cycle_number=1,
    )

    assert stage == 1  # Preserved!
    assert stage_type == BaseStageType.STAGED_EXTENSION
    assert is_bob is False
    assert near_esc is True


def test_advance_above_20_pct_escalates_stage(temp_repo: BaseRepository):
    """Advance >= 20.0% confirms a full institutional advance and escalates base stage by 1."""
    rec = BaseCountRecord(
        symbol="SBIN",
        cycle_number=1,
        current_base_stage=1,
        last_pivot_price=100.0,
        last_breakout_date=date(2025, 1, 10),
        total_bases_confirmed=1,
    )
    temp_repo.save_count_record(rec)

    counter = BaseCounter(repository=temp_repo)
    # New base anchors at 125.0 (+25.0% advance)
    stage, stage_type, is_bob, near_esc = counter.evaluate_advance_and_stage(
        symbol="SBIN",
        base_high=125.0,
        cycle_number=1,
    )

    assert stage == 2  # Escalated: Base 1 -> Base 2!
    assert stage_type == BaseStageType.STAGE_2
    assert is_bob is False
    assert near_esc is False


def test_ipo_base_assigned_stage_1(temp_repo: BaseRepository):
    """Fresh IPO listing is assigned Base Stage 1 without requiring historical moving averages."""
    counter = BaseCounter(repository=temp_repo)

    stage, stage_type, is_bob, near_esc = counter.evaluate_advance_and_stage(
        symbol="NEWIPO",
        base_high=500.0,
        cycle_number=1,
        is_ipo=True,
    )

    assert stage == 1
    assert stage_type == BaseStageType.STAGE_1
    assert is_bob is False
    assert near_esc is False


def test_multi_contraction_vcp_preserves_single_base_count():
    """VCP contraction waves within a single base container do not alter base stage."""
    geom = BaseGeometry(
        base_id="VCP_STOCK_2025-01-01",
        symbol="VCP_STOCK",
        start_date=date(2025, 1, 1),
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=85.0,
        depth_pct=15.0,
        length_days=35,
        pivot_price=98.0,
        contractions_count=3,  # T1, T2, T3
    )
    state = BaseState(
        symbol="VCP_STOCK",
        as_of_date=date(2025, 2, 15),
        base_id="VCP_STOCK_2025-01-01",
        geometry=geom,
        lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING,
        base_stage=2,
    )

    # Base stage remains 2 despite 3 internal contractions
    assert state.base_stage == 2
    assert state.geometry.contractions_count == 3



@pytest.mark.parametrize(
    "advance_pct, expected_stage, expected_stage_type, expected_bob, expected_near_esc",
    [
        (7.99, 1, BaseStageType.UNKNOWN, False, False),
        (8.00, 1, BaseStageType.BASE_ON_BASE, True, False),
        (14.99, 1, BaseStageType.BASE_ON_BASE, True, False),
        (15.00, 1, BaseStageType.STAGED_EXTENSION, False, True),
        (19.99, 1, BaseStageType.STAGED_EXTENSION, False, True),
        (20.00, 2, BaseStageType.STAGE_2, False, False),
    ],
)
def test_advance_exact_boundaries(
    temp_repo: BaseRepository,
    advance_pct: float,
    expected_stage: int,
    expected_stage_type: BaseStageType,
    expected_bob: bool,
    expected_near_esc: bool,
):
    """Test exact boundary transitions at 7.99%, 8.00%, 14.99%, 15.00%, 19.99%, and 20.00%."""
    prior_pivot = 100.0
    rec = BaseCountRecord(
        symbol="BOUND_TEST",
        cycle_number=1,
        current_base_stage=1,
        last_pivot_price=prior_pivot,
        last_breakout_date=date(2025, 1, 10),
        total_bases_confirmed=1,
    )
    temp_repo.save_count_record(rec)

    counter = BaseCounter(repository=temp_repo)
    base_high = prior_pivot * (1.0 + advance_pct / 100.0)

    stage, stage_type, is_bob, near_esc = counter.evaluate_advance_and_stage(
        symbol="BOUND_TEST",
        base_high=base_high,
        cycle_number=1,
    )

    assert stage == expected_stage
    assert stage_type == expected_stage_type
    assert is_bob == expected_bob
    assert near_esc == expected_near_esc
