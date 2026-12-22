"""Integration tests for Milestone 3 Base Lifecycle Engine with Milestone 2 Cycle Engine.

Simulates an end-to-end multi-month market progression:
Cycle 1 Base 1 -> Breakout -> 25% Advance -> Base 2 -> Breakout -> 12% Advance -> Base-on-Base
-> Prolonged Decline -> Stage 4 Markdown -> PENDING_CYCLE_RESET
-> Candidate Cycle 1 Base 1 -> CONFIRMED_BREAKOUT -> Atomically confirms Cycle 2, Stage 1!
Verifies unique reset_event_id coordination, crash recovery reconciliation, and complete idempotency.
"""

from datetime import date, datetime, time, timedelta
from pathlib import Path
import zoneinfo
import numpy as np
import pandas as pd
import pytest

from swing_automate.cycle_engine.classifier import CycleClassifier
from swing_automate.cycle_engine.lifecycle import CycleLifecycleManager
from swing_automate.cycle_engine.models import (
    CycleMetrics,
    CyclePhase,
    CycleResetStatus,
    CycleState,
    DataSufficiency,
    SMASlopeCategory,
)
from swing_automate.cycle_engine.repository import CycleRepository
from swing_automate.data.calendar import MarketCalendar
from swing_automate.setup_engine.base_counter import BaseCounter
from swing_automate.setup_engine.base_detector import BaseDetector
from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseCountRecord,
    BaseGeometry,
    BaseLifecycleState,
    BaseStageType,
    BaseState,
)
from swing_automate.setup_engine.repository import BaseRepository

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


class MockCalendar(MarketCalendar):
    def is_eod_ready(self, dt: datetime = None) -> bool:
        return True


@pytest.fixture
def integrated_environment(tmp_path: Path):
    cycle_repo = CycleRepository(tmp_path / "cycle.db")
    base_repo = BaseRepository(tmp_path / "base.db")
    cycle_lifecycle = CycleLifecycleManager(repository=cycle_repo)
    base_counter = BaseCounter(repository=base_repo, cycle_lifecycle=cycle_lifecycle)
    base_detector = BaseDetector(calendar=MockCalendar(), repository=base_repo)

    return {
        "cycle_repo": cycle_repo,
        "base_repo": base_repo,
        "cycle_lifecycle": cycle_lifecycle,
        "base_counter": base_counter,
        "base_detector": base_detector,
    }


def test_end_to_end_base_counting_and_cycle_reset(integrated_environment):
    """End-to-end multi-month simulation:

    Base 1 -> Base 2 -> Base-on-Base -> Markdown -> PENDING_CYCLE_RESET -> Cycle 2 Base 1 Reset.
    """
    env = integrated_environment
    symbol = "AXISBANK"

    # 1. Initialize Cycle 1 in MARKUP
    init_cycle = CycleState(
        symbol=symbol,
        as_of_date=date(2025, 1, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.ACTIVE,
        cycle_number=1,
    )
    env["cycle_repo"].save_state(init_cycle)

    # 2. Confirm Base 1 breakout at pivot 100.0 on 2025-01-15
    geom_b1 = BaseGeometry(
        base_id=f"{symbol}_2025-01-01",
        symbol=symbol,
        start_date=date(2025, 1, 1),
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=85.0,
        depth_pct=15.0,
        length_days=20,
        pivot_price=100.0,
    )
    state_b1 = BaseState(
        symbol=symbol,
        as_of_date=date(2025, 1, 15),
        base_id=geom_b1.base_id,
        geometry=geom_b1,
        lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
        base_stage=1,
        cycle_number=1,
        breakout_date=date(2025, 1, 15),
        breakout_price=104.0,
        breakout_volume_ratio=2.0,
    )
    env["base_counter"].confirm_breakout(state_b1, latest_cycle_state=init_cycle)

    count_rec = env["base_repo"].get_latest_count_record(symbol)
    assert count_rec.cycle_number == 1
    assert count_rec.current_base_stage == 1
    assert count_rec.last_pivot_price == 100.0

    # 3. Stock advances +25.0% to 125.0 and forms Base 2
    stage_b2, stage_type_b2, is_bob_b2, near_esc_b2 = env["base_counter"].evaluate_advance_and_stage(
        symbol=symbol, base_high=125.0, cycle_number=1
    )
    assert stage_b2 == 2  # Escalated to Base 2!
    assert stage_type_b2 == BaseStageType.STAGE_2
    assert is_bob_b2 is False

    # Confirm Base 2 breakout at pivot 124.0 on 2025-03-01
    geom_b2 = BaseGeometry(
        base_id=f"{symbol}_2025-02-01",
        symbol=symbol,
        start_date=date(2025, 2, 1),
        original_anchor_high=125.0,
        base_high=125.0,
        base_low=110.0,
        depth_pct=12.0,
        length_days=20,
        pivot_price=124.0,
    )
    state_b2 = BaseState(
        symbol=symbol,
        as_of_date=date(2025, 3, 1),
        base_id=geom_b2.base_id,
        geometry=geom_b2,
        lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
        base_stage=stage_b2,
        cycle_number=1,
        breakout_date=date(2025, 3, 1),
        breakout_price=128.0,
    )
    env["base_counter"].confirm_breakout(state_b2, latest_cycle_state=init_cycle)

    count_rec = env["base_repo"].get_latest_count_record(symbol)
    assert count_rec.current_base_stage == 2
    assert count_rec.last_pivot_price == 124.0

    # 4. Stock advances +12.0% to 138.88 from 124.0 -> Forms Base-on-Base
    stage_bob, stage_type_bob, is_bob, near_esc = env["base_counter"].evaluate_advance_and_stage(
        symbol=symbol, base_high=138.88, cycle_number=1
    )
    assert stage_bob == 2  # Stage preserved!
    assert stage_type_bob == BaseStageType.BASE_ON_BASE
    assert is_bob is True

    # 5. Severe Downtrend: Stock enters Stage 4 Markdown, then Accumulation with PENDING_CYCLE_RESET
    markdown_cycle = CycleState(
        symbol=symbol,
        as_of_date=date(2025, 7, 1),
        phase=CyclePhase.ACCUMULATION,
        confidence=0.75,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.PENDING_CYCLE_RESET,
        cycle_number=1,  # Still Cycle 1 until breakout!
    )
    env["cycle_repo"].save_state(markdown_cycle)

    # 6. Candidate Base 1 forms during PENDING_CYCLE_RESET
    geom_reset = BaseGeometry(
        base_id=f"{symbol}_2025-08-01",
        symbol=symbol,
        start_date=date(2025, 8, 1),
        original_anchor_high=110.0,
        base_high=110.0,
        base_low=92.0,
        depth_pct=16.36,
        length_days=25,
        pivot_price=108.0,
    )
    candidate_base = BaseState(
        symbol=symbol,
        as_of_date=date(2025, 9, 1),
        base_id=geom_reset.base_id,
        geometry=geom_reset,
        lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
        base_stage=1,
        cycle_number=1,  # Candidate in Cycle 1
        breakout_date=date(2025, 9, 1),
        breakout_price=112.0,
        breakout_volume_ratio=2.5,
    )

    # Confirm breakout: Triggers atomic cycle reset to Cycle 2!
    confirmed_base = env["base_counter"].confirm_breakout(
        candidate_base, latest_cycle_state=markdown_cycle
    )

    # Verify Cycle Increment: 1 -> 2
    assert confirmed_base.cycle_number == 2
    assert confirmed_base.base_stage == 1
    assert confirmed_base.reset_event_id == f"RESET_{symbol}_1_2025-09-01"

    # Verify Milestone 2 state was updated to Cycle 2 ACTIVE
    m2_latest = env["cycle_repo"].get_latest_state(symbol)
    assert m2_latest.cycle_number == 2
    assert m2_latest.reset_status == CycleResetStatus.ACTIVE
    assert m2_latest.phase == CyclePhase.MARKUP
    assert m2_latest.cycle_origin_date == date(2025, 9, 1)

    # 7. Idempotency Check: Invoking again with the same event does NOT increment to Cycle 3!
    duplicate_confirmed = env["base_counter"].confirm_breakout(
        candidate_base, latest_cycle_state=m2_latest
    )
    assert duplicate_confirmed.cycle_number == 2
    assert duplicate_confirmed.base_stage == 1

    m2_after_duplicate = env["cycle_repo"].get_latest_state(symbol)
    assert m2_after_duplicate.cycle_number == 2  # Idempotent!


def test_crash_recovery_reconciliation(integrated_environment):
    """Crash Recovery: If Milestone 2 confirms cycle reset but Milestone 3 crashes before persistence,

    reconcile_cycle_reset automatically syncs Milestone 3 without duplicate cycle increments.
    """
    env = integrated_environment
    symbol = "SUNPHARMA"

    # Milestone 2 confirmed Cycle 2 reset with reset_event_id
    m2_state = CycleState(
        symbol=symbol,
        as_of_date=date(2025, 6, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.ACTIVE,
        cycle_number=2,
        cycle_origin_date=date(2025, 6, 1),
        cycle_origin_price=1500.0,
        reset_event_id=f"RESET_{symbol}_1_2025-06-01",
    )
    env["cycle_repo"].save_state(m2_state)

    # Milestone 3 had crashed, so base_repo has only Cycle 1 count record
    rec_c1 = BaseCountRecord(
        symbol=symbol,
        cycle_number=1,
        current_base_stage=3,
        last_pivot_price=1400.0,
        last_breakout_date=date(2025, 1, 10),
        total_bases_confirmed=3,
    )
    env["base_repo"].save_count_record(rec_c1)

    # Run Crash Recovery Reconciliation
    reconciled_rec = env["base_counter"].reconcile_cycle_reset(symbol, latest_cycle_state=m2_state)

    assert reconciled_rec is not None
    assert reconciled_rec.cycle_number == 2
    assert reconciled_rec.current_base_stage == 1
    assert reconciled_rec.last_pivot_price == 1500.0
    assert reconciled_rec.last_reset_event_id == f"RESET_{symbol}_1_2025-06-01"

    # Check persistence
    latest_rec = env["base_repo"].get_latest_count_record(symbol)
    assert latest_rec.cycle_number == 2
    assert latest_rec.current_base_stage == 1



def test_cycle_reset_persistence_and_restart_idempotency(tmp_path: Path):
    """Test safe persistence of reset_event_id across engine restarts and verify restart idempotency."""
    db_path = tmp_path / "cycle_restart.db"
    symbol = "INFY"

    # 1. First run: PENDING_CYCLE_RESET state
    repo1 = CycleRepository(db_path)
    lifecycle1 = CycleLifecycleManager(repository=repo1)

    pending_state = CycleState(
        symbol=symbol,
        as_of_date=date(2025, 5, 1),
        phase=CyclePhase.ACCUMULATION,
        confidence=0.80,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.PENDING_CYCLE_RESET,
        cycle_number=1,
    )
    repo1.save_state(pending_state)

    # 2. Confirm cycle reset with reset_event_id
    reset_id = f"RESET_{symbol}_1_2025-05-15"
    confirmed_state = lifecycle1.confirm_cycle_reset(
        symbol=symbol,
        breakout_date=date(2025, 5, 15),
        breakout_price=1850.0,
        base_stage_number=1,
        reset_event_id=reset_id,
    )
    assert confirmed_state.cycle_number == 2
    assert confirmed_state.reset_event_id == reset_id

    # 3. Simulate Application Restart: recreate repository and lifecycle manager
    repo2 = CycleRepository(db_path)
    lifecycle2 = CycleLifecycleManager(repository=repo2)

    # Reload state from disk
    reloaded_state = repo2.get_latest_state(symbol)
    assert reloaded_state is not None
    assert reloaded_state.cycle_number == 2
    assert reloaded_state.reset_status == CycleResetStatus.ACTIVE
    assert reloaded_state.reset_event_id == reset_id  # Restored from SQLite!

    # 4. Verify duplicate reset attempt after restart remains idempotent
    idempotent_state = lifecycle2.confirm_cycle_reset(
        symbol=symbol,
        breakout_date=date(2025, 5, 15),
        breakout_price=1850.0,
        base_stage_number=1,
        reset_event_id=reset_id,
    )
    assert idempotent_state.cycle_number == 2
    assert idempotent_state.reset_status == CycleResetStatus.ACTIVE

    # Verify no duplicate row or increment in database
    history = repo2.get_history(symbol)
    assert len(history) == 2  # pending + confirmed


def test_total_bases_confirmed_idempotency_regression(integrated_environment):
    """Regression test: calling confirm_breakout multiple times for same event must not increment total_bases_confirmed."""
    env = integrated_environment
    symbol = "TCS"

    geom = BaseGeometry(
        base_id=f"{symbol}_2025-01-01",
        symbol=symbol,
        start_date=date(2025, 1, 1),
        original_anchor_high=3500.0,
        base_high=3500.0,
        base_low=3200.0,
        depth_pct=8.57,
        length_days=20,
        pivot_price=3480.0,
    )
    base_state = BaseState(
        symbol=symbol,
        as_of_date=date(2025, 1, 20),
        base_id=geom.base_id,
        geometry=geom,
        lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
        base_stage=1,
        cycle_number=1,
        breakout_date=date(2025, 1, 20),
        breakout_price=3520.0,
    )

    # Call 1: initial confirmation
    s1 = env["base_counter"].confirm_breakout(base_state)
    rec1 = env["base_repo"].get_latest_count_record(symbol)
    assert rec1.total_bases_confirmed == 1
    assert rec1.current_base_stage == 1
    assert rec1.cycle_number == 1

    # Call 2: duplicate confirmation
    s2 = env["base_counter"].confirm_breakout(base_state)
    rec2 = env["base_repo"].get_latest_count_record(symbol)
    assert rec2.total_bases_confirmed == 1  # Did NOT increment!
    assert rec2.current_base_stage == 1

    # Call 3: third duplicate confirmation
    s3 = env["base_counter"].confirm_breakout(base_state)
    rec3 = env["base_repo"].get_latest_count_record(symbol)
    assert rec3.total_bases_confirmed == 1  # Still 1!
    assert rec3.current_base_stage == 1


def test_crash_recovery_reconciles_both_count_and_base_history(integrated_environment):
    """Crash Recovery: Reconciles both BaseCountRecord and base_history snapshot, and is idempotent."""
    env = integrated_environment
    symbol = "MARUTI"

    # 1. Candidate base was saved in base_history in BREAKOUT_PENDING
    geom = BaseGeometry(
        base_id=f"{symbol}_2025-03-01",
        symbol=symbol,
        start_date=date(2025, 3, 1),
        original_anchor_high=12000.0,
        base_high=12000.0,
        base_low=10500.0,
        depth_pct=12.5,
        length_days=25,
        pivot_price=11900.0,
    )
    pending_base = BaseState(
        symbol=symbol,
        as_of_date=date(2025, 4, 1),
        base_id=geom.base_id,
        geometry=geom,
        lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING,
        base_stage=1,
        cycle_number=1,
    )
    env["base_repo"].save_base_state(pending_base)

    # 2. Cycle Engine confirms reset to Cycle 2
    reset_id = f"RESET_{symbol}_1_2025-04-01"
    m2_state = CycleState(
        symbol=symbol,
        as_of_date=date(2025, 4, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.ACTIVE,
        cycle_number=2,
        cycle_origin_date=date(2025, 4, 1),
        cycle_origin_price=12100.0,
        reset_event_id=reset_id,
    )
    env["cycle_repo"].save_state(m2_state)

    # 3. Simulate crash before Base Engine persistence: run reconciliation
    rec = env["base_counter"].reconcile_cycle_reset(symbol, latest_cycle_state=m2_state)
    assert rec is not None
    assert rec.cycle_number == 2
    assert rec.current_base_stage == 1
    assert rec.last_reset_event_id == reset_id

    # 4. Verify that base_history snapshot was also updated to CONFIRMED_BREAKOUT
    reconciled_base = env["base_repo"].get_active_base_as_of(symbol, date(2025, 4, 1))
    # It is no longer in FORMING or BREAKOUT_PENDING
    assert reconciled_base is None

    # Retrieve specific base history
    history = env["base_repo"].get_base_history(symbol, geom.base_id)
    assert len(history) == 1
    assert history[0].lifecycle_state == BaseLifecycleState.CONFIRMED_BREAKOUT
    assert history[0].cycle_number == 2
    assert history[0].base_stage == 1
    assert history[0].reset_event_id == reset_id

    # 5. Run reconciliation again: must be idempotent without creating extra records
    rec_second = env["base_counter"].reconcile_cycle_reset(symbol, latest_cycle_state=m2_state)
    assert rec_second.cycle_number == 2
    assert rec_second.total_bases_confirmed == 1
    history_after = env["base_repo"].get_base_history(symbol, geom.base_id)
    assert len(history_after) == 1


def test_cycle_repository_migration_safely_adds_reset_event_id(tmp_path: Path):
    """Test that CycleRepository safely migrates legacy databases lacking reset_event_id."""
    import sqlite3
    db_path = tmp_path / "legacy_cycle.db"

    # Create legacy table without reset_event_id
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE cycle_history (
                symbol TEXT NOT NULL,
                as_of_date TEXT NOT NULL,
                phase TEXT NOT NULL,
                confidence REAL NOT NULL,
                is_confirmed INTEGER NOT NULL,
                data_sufficiency TEXT NOT NULL,
                reset_status TEXT NOT NULL,
                transition_date TEXT,
                cycle_origin_date TEXT,
                cycle_origin_price REAL,
                cycle_number INTEGER NOT NULL,
                supporting_evidence TEXT NOT NULL,
                contradicting_evidence TEXT NOT NULL,
                metrics_json TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (symbol, as_of_date)
            );
            """
        )
        conn.execute(
            """
            INSERT INTO cycle_history VALUES (
                'LEGACY', '2025-01-01', 'MARKUP', 0.8, 1, 'SUFFICIENT', 'ACTIVE',
                NULL, NULL, NULL, 1, '[]', '[]', NULL, '2025-01-01T00:00:00'
            );
            """
        )

    # Initialize CycleRepository on legacy db: triggers safe migration
    repo = CycleRepository(db_path)
    state = repo.get_latest_state("LEGACY")
    assert state is not None
    assert state.symbol == "LEGACY"
    assert state.reset_event_id is None

    # Save a new state with reset_event_id to prove the column now works
    state.reset_event_id = "RESET_LEGACY_1_2025-02-01"
    state.as_of_date = date(2025, 2, 1)
    repo.save_state(state)

    updated = repo.get_latest_state("LEGACY")
    assert updated.reset_event_id == "RESET_LEGACY_1_2025-02-01"
