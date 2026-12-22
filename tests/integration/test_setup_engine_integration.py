"""End-to-end integration tests for Milestone 4 Setup Detection Engine.

Verifies:
1. SetupManager orchestration across multi-day EOD evaluations.
2. Stable setup_id invariant across archetype evolution (FLAT_BASE_SHELF -> VCP).
3. Precedence resolution (IPO_BASE > POLE_AND_FLAG > VCP > FLAT_BASE_SHELF).
4. Chartink scanner tag merging and staleness tracking.
5. SetupRepository SQLite persistence and look-ahead free point-in-time replay.
6. Architectural rejection of ephemeral TRIGGERED state at SQLite gateway.
7. M3 / M4 integration contract: BreakoutEventContract handover to BaseCounter.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
import tempfile
import zoneinfo
import numpy as np
import pandas as pd
import pytest

from swing_automate.data.calendar import MarketCalendar, market_calendar
from swing_automate.setup_engine.base_counter import BaseCounter
from swing_automate.setup_engine.base_detector import BaseDetector
from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.models import (
    BaseCountRecord,
    BaseGeometry,
    BaseLifecycleState,
    BaseState,
    BreakoutEventContract,
    ScannerMatch,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)
from swing_automate.setup_engine.repository import BaseRepository, SetupRepository
from swing_automate.setup_engine.setup_manager import SetupManager

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


@pytest.fixture
def temp_dbs():
    with tempfile.TemporaryDirectory() as tmp_dir:
        base_db = Path(tmp_dir) / "test_bases.db"
        setup_db = Path(tmp_dir) / "test_setups.db"
        base_repo = BaseRepository(base_db)
        setup_repo = SetupRepository(setup_db)
        yield base_repo, setup_repo


def _generate_evolving_series() -> tuple[pd.DataFrame, list[date], str]:
    """Generate series where a flat shelf consolidates and later develops VCP contractions."""
    trading_days = market_calendar.get_trading_days(date(2023, 6, 1), date(2024, 6, 1))
    symbol = "EVOLVESTOCK"

    # 150 bars mature history baseline: 60.0 flat to ensure equity is mature (> 150d)
    prices = [60.0] * 130
    # 20 bars pre-base runup: 60 -> 100
    p = 60.0
    for i in range(20):
        prices.append(p)
        p += (100.0 - 60.0) / 19.0

    # Base starts at index 150 (anchor high 100.0)
    base_start_idx = len(prices)
    # Days 150 to 165 (16 bars): tight flat shelf (depth 4%)
    for j in range(16):
        prices.append(100.0 - (j / 15.0) * 4.0)

    # Days 166 onwards: develops successive contractions:
    # T1: 100.5 -> 78.0 -> 96.5
    # T2: 96.5 -> 86.0 -> 94.5
    # T3: 94.5 -> 90.0 -> 93.0
    vcp_curve = [
        95.0, 90.0, 84.0, 80.0, 78.0, 82.0, 88.0, 92.0, 95.0, 96.5,
        93.0, 89.0, 86.0, 89.0, 92.0, 94.5,
        92.0, 90.0, 91.5, 92.5, 93.0
    ]
    prices.extend(vcp_curve)

    total_len = len(prices)
    dates = trading_days[:total_len]

    highs = [pr + 0.5 for pr in prices]
    lows = [pr - 0.5 for pr in prices]
    highs[base_start_idx] = 100.5
    # Set explicit swing points:
    # T1 low
    lows[base_start_idx + 16 + 4] = 77.5
    # T2 high
    highs[base_start_idx + 16 + 9] = 96.8
    # T2 low
    lows[base_start_idx + 16 + 12] = 85.5
    # T3 high
    highs[base_start_idx + 16 + 15] = 94.8
    # T3 low
    lows[base_start_idx + 16 + 17] = 89.5

    volumes = [50000] * (total_len - 5) + [20000] * 5

    df = pd.DataFrame(
        {
            "Open": prices,
            "High": highs,
            "Low": lows,
            "Close": prices,
            "Volume": volumes,
        },
        index=pd.to_datetime(dates),
    )
    return df, dates, symbol


def test_setup_id_stability_across_archetype_evolution(temp_dbs):
    """Verify setup_id remains constant when pattern evolves from FLAT_BASE_SHELF to VCP."""
    base_repo, setup_repo = temp_dbs
    manager = SetupManager(repository=setup_repo)
    df, dates, symbol = _generate_evolving_series()

    base_start_idx = 150
    base_start_date = dates[base_start_idx]
    base_id = f"BASE_{symbol}_{base_start_date.isoformat()}"
    eval_idx_shelf = base_start_idx + 15

    base_geom_shelf = BaseGeometry(
        base_id=base_id,
        symbol=symbol,
        start_date=base_start_date,
        original_anchor_high=100.5,
        base_high=100.5,
        base_low=float(df.loc[base_start_date : dates[eval_idx_shelf], "Low"].min()),
        depth_pct=4.5,
        length_days=16,
        pivot_price=100.5,
        prior_advance_pct=35.0,
    )
    base_state_shelf = BaseState(
        symbol=symbol,
        as_of_date=dates[eval_idx_shelf],
        base_id=base_id,
        geometry=base_geom_shelf,
        lifecycle_state=BaseLifecycleState.FORMING,
        base_stage=1,
        cycle_number=1,
    )
    base_repo.save_base_state(base_state_shelf)

    # 1. Evaluate in Flat Shelf phase
    eval_dt_shelf = datetime.combine(dates[eval_idx_shelf], time(17, 0), tzinfo=IST)
    setup_shelf, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[: dates[eval_idx_shelf]],
        base_state=base_state_shelf,
        eval_dt=eval_dt_shelf,
        cycle_number=1,
    )

    assert setup_shelf is not None
    assert setup_shelf.archetype == SetupPatternType.FLAT_BASE_SHELF
    expected_setup_id = f"SETUP_{symbol}_{base_id}"
    assert setup_shelf.setup_id == expected_setup_id

    # 2. Evaluate in VCP phase after waves developed
    base_geom_final = BaseGeometry(
        base_id=base_id,
        symbol=symbol,
        start_date=base_start_date,
        original_anchor_high=100.5,
        base_high=100.5,
        base_low=77.5,
        depth_pct=22.8,
        length_days=len(dates) - base_start_idx,
        pivot_price=100.5,
        prior_advance_pct=35.0,
        contractions_count=3,
    )
    base_state_final = BaseState(
        symbol=symbol,
        as_of_date=dates[-1],
        base_id=base_id,
        geometry=base_geom_final,
        lifecycle_state=BaseLifecycleState.FORMING,
        base_stage=1,
        cycle_number=1,
    )
    base_repo.save_base_state(base_state_final)

    eval_dt_final = datetime.combine(dates[-1], time(17, 0), tzinfo=IST)
    setup_final, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[: dates[-1]],
        base_state=base_state_final,
        eval_dt=eval_dt_final,
        cycle_number=1,
    )

    assert setup_final is not None
    # Crucial invariant: setup_id must remain strictly identical
    assert setup_final.setup_id == expected_setup_id
    assert setup_final.archetype == SetupPatternType.VCP
    assert setup_final.previous_archetype == SetupPatternType.FLAT_BASE_SHELF
    assert any("FLAT_BASE_SHELF -> VCP" in ev for ev in setup_final.archetype_evolution)


def test_chartink_scanner_tag_merging_and_staleness(temp_dbs):
    """Verify multiple Chartink scanner matches merge tags and mark stale hits."""
    _, setup_repo = temp_dbs
    manager = SetupManager(repository=setup_repo)
    df, dates, symbol = _generate_evolving_series()

    base_id = f"BASE_{symbol}_{dates[30].isoformat()}"
    base_geom = BaseGeometry(
        base_id=base_id,
        symbol=symbol,
        start_date=dates[30],
        original_anchor_high=100.5,
        base_high=100.5,
        base_low=93.5,
        depth_pct=7.0,
        length_days=16,
        pivot_price=100.5,
        prior_advance_pct=30.0,
    )
    base_state = BaseState(
        symbol=symbol,
        as_of_date=dates[45],
        base_id=base_id,
        geometry=base_geom,
        lifecycle_state=BaseLifecycleState.FORMING,
        base_stage=1,
        cycle_number=1,
    )

    # Ingest two scanner hits
    hit1 = ScannerMatch(scanner_id="CHARTINK_VCP", detection_date=dates[45], tags=["vcp", "minervini"])
    hit2 = ScannerMatch(scanner_id="CHARTINK_VCP", detection_date=dates[45], tags=["breakout_watch", "vcp"])

    eval_dt = datetime.combine(dates[45], time(17, 0), tzinfo=IST)
    setup, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[: dates[45]],
        base_state=base_state,
        eval_dt=eval_dt,
        scanner_matches=[hit1, hit2],
    )

    assert setup is not None
    assert len(setup.scanner_matches) == 1
    # Tags should be merged and deduplicated
    merged_tags = setup.scanner_matches[0].tags
    assert sorted(merged_tags) == ["breakout_watch", "minervini", "vcp"]
    assert setup.scanner_matches[0].is_stale is False


def test_ephemeral_triggered_state_rejection_at_database_gateway(temp_dbs):
    """Verify architectural invariant: TRIGGERED state cannot be persisted to SQLite."""
    _, setup_repo = temp_dbs
    
    triggered_setup = SetupPatternResult(
        setup_id="SETUP_TEST_TRIGGERED",
        symbol="TEST",
        archetype=SetupPatternType.VCP,
        lifecycle_state=SetupLifecycleState.TRIGGERED,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_1",
        as_of_date=date(2024, 3, 15),
        pivot_price=100.0,
    )

    with pytest.raises(ValueError, match="TRIGGERED is strictly an ephemeral intraday"):
        setup_repo.save_setup(triggered_setup)


def test_point_in_time_sqlite_query_look_ahead_free(temp_dbs):
    """Verify that querying SetupRepository as of historical dates returns past snapshots without look-ahead."""
    _, setup_repo = temp_dbs
    d1 = date(2024, 2, 1)
    d2 = date(2024, 2, 15)

    s1 = SetupPatternResult(
        setup_id="SETUP_PIT_1",
        symbol="PITSTOCK",
        archetype=SetupPatternType.FLAT_BASE_SHELF,
        lifecycle_state=SetupLifecycleState.FORMING,
        quality_tier=SetupQualityTier.ACCEPTABLE,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_PIT",
        as_of_date=d1,
        pivot_price=100.0,
        depth_pct=6.0,
    )
    s2 = SetupPatternResult(
        setup_id="SETUP_PIT_1",
        symbol="PITSTOCK",
        archetype=SetupPatternType.VCP,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        quality_tier=SetupQualityTier.EXEMPLARY,
        is_valid=True,
        cycle_number=1,
        base_id="BASE_PIT",
        as_of_date=d2,
        pivot_price=100.0,
        depth_pct=12.0,
    )

    setup_repo.save_setup(s1)
    setup_repo.save_setup(s2)

    # Query as of d1: must return s1
    res_at_d1 = setup_repo.get_setup_as_of("PITSTOCK", "BASE_PIT", d1)
    assert res_at_d1 is not None
    assert res_at_d1.archetype == SetupPatternType.FLAT_BASE_SHELF
    assert res_at_d1.lifecycle_state == SetupLifecycleState.FORMING
    assert res_at_d1.as_of_date == d1

    # Query as of d2: must return s2
    res_at_d2 = setup_repo.get_setup_as_of("PITSTOCK", "BASE_PIT", d2)
    assert res_at_d2 is not None
    assert res_at_d2.archetype == SetupPatternType.VCP
    assert res_at_d2.lifecycle_state == SetupLifecycleState.NEAR_TRIGGER
    assert res_at_d2.as_of_date == d2


def test_m3_m4_breakout_handover_integration(temp_dbs):
    """Verify BreakoutEventContract handover from Milestone 4 SetupManager to Milestone 3 BaseCounter."""
    base_repo, setup_repo = temp_dbs
    manager = SetupManager(repository=setup_repo)
    base_counter = BaseCounter(repository=base_repo)

    symbol = "HANDOVERSTOCK"
    today = date(2024, 3, 20)
    base_id = f"BASE_{symbol}_{today.isoformat()}"
    base_geom = BaseGeometry(
        base_id=base_id,
        symbol=symbol,
        start_date=date(2024, 2, 20),
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=92.0,
        depth_pct=8.0,
        length_days=20,
        pivot_price=100.0,
        prior_advance_pct=25.0,
    )
    base_state = BaseState(
        symbol=symbol,
        as_of_date=today,
        base_id=base_id,
        geometry=base_geom,
        lifecycle_state=BaseLifecycleState.BREAKOUT_PENDING,
        base_stage=1,
        cycle_number=1,
    )
    base_repo.save_base_state(base_state)

    # 180 bars df with breakout bar on today for mature equity
    trading_days = market_calendar.get_trading_days(date(2023, 6, 1), today)
    dates = trading_days[-180:]
    prices = [80.0] * 155 + [95.0] * 24 + [104.0]  # Today broke out above 100.0
    highs = [81.0] * 155 + [96.0] * 24 + [105.0]
    lows = [79.0] * 155 + [94.0] * 24 + [100.5]
    highs[155] = 100.0  # Anchor high of base
    volumes = [50000] * 179 + [160000]  # 3.2x volume expansion

    df = pd.DataFrame(
        {"Open": prices, "High": highs, "Low": lows, "Close": prices, "Volume": volumes},
        index=pd.to_datetime(dates),
    )

    # EOD settlement time
    eval_dt = datetime.combine(today, time(17, 0), tzinfo=IST)
    updated_setup, breakout_event = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df,
        base_state=base_state,
        eval_dt=eval_dt,
        cycle_number=1,
    )

    # 1. Milestone 4 Confirms Setup Breakout & Prepares Contract
    assert updated_setup is not None
    assert updated_setup.lifecycle_state == SetupLifecycleState.CONFIRMED
    assert breakout_event is not None
    assert isinstance(breakout_event, BreakoutEventContract)
    assert breakout_event.symbol == symbol
    assert breakout_event.breakout_price == 104.0
    assert breakout_event.macro_pivot_price == 100.0
    assert breakout_event.eod_finality_verified is True

    # 2. Handover to Milestone 3 BaseCounter
    confirmed_base_state = BaseState(
        symbol=symbol,
        as_of_date=today,
        base_id=base_id,
        geometry=base_geom,
        lifecycle_state=BaseLifecycleState.CONFIRMED_BREAKOUT,
        base_stage=base_state.base_stage,
        cycle_number=base_state.cycle_number,
        breakout_date=breakout_event.breakout_date,
        breakout_price=breakout_event.breakout_price,
        breakout_volume_ratio=breakout_event.breakout_volume_ratio,
    )
    m3_result = base_counter.confirm_breakout(confirmed_base_state)

    assert m3_result.lifecycle_state == BaseLifecycleState.CONFIRMED_BREAKOUT
    # Persistent count updated in Milestone 3
    count_record = base_repo.get_latest_count_record(symbol)
    assert count_record is not None
    assert count_record.last_pivot_price == 100.0
    assert count_record.last_breakout_date == today
    assert count_record.total_bases_confirmed == 1


def test_micro_handle_child_setup_does_not_increment_m3_base_count(temp_dbs):
    """Verify that an internal micro-handle child setup preserves parent base container and does not increment M3 counts."""
    base_repo, setup_repo = temp_dbs
    manager = SetupManager(repository=setup_repo)

    symbol = "HANDLECORP"
    today = date(2024, 3, 20)

    # Establish existing M3 base count record (e.g. Stage 1, total_bases_confirmed = 1)
    base_repo.save_count_record(
        BaseCountRecord(
            symbol=symbol,
            cycle_number=1,
            current_base_stage=1,
            last_pivot_price=90.0,
            last_breakout_date=date(2024, 1, 15),
            total_bases_confirmed=1,
        )
    )

    # 180 bars daily series for mature equity
    trading_days = market_calendar.get_trading_days(date(2023, 6, 1), today)
    dates = trading_days[-180:]
    handle_start_date = dates[173]

    parent_base_id = f"BASE_{symbol}_{handle_start_date.isoformat()}"
    parent_geom = BaseGeometry(
        base_id=parent_base_id,
        symbol=symbol,
        start_date=handle_start_date,
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=95.0,
        depth_pct=5.0,
        length_days=7,  # 7 bars: qualifies as micro-handle (>= 5 and < 15)
        pivot_price=100.0,
        prior_advance_pct=25.0,
    )
    parent_base_state = BaseState(
        symbol=symbol,
        as_of_date=today,
        base_id=parent_base_id,
        geometry=parent_geom,
        lifecycle_state=BaseLifecycleState.FORMING,
        base_stage=1,
        cycle_number=1,
    )
    base_repo.save_base_state(parent_base_state)

    prices = [75.0] * 150 + [90.0] * 23 + [97.0, 96.0, 95.5, 96.5, 97.5, 98.0, 98.5]
    highs = [pr + 1.0 for pr in prices]
    lows = [pr - 1.0 for pr in prices]
    highs[173] = 100.0  # Anchor high
    lows[175] = 95.0   # Depth 5%
    volumes = [50000] * 175 + [20000] * 5  # volume dryup

    df = pd.DataFrame(
        {"Open": prices, "High": highs, "Low": lows, "Close": prices, "Volume": volumes},
        index=pd.to_datetime(dates),
    )

    eval_dt = datetime.combine(today, time(17, 0), tzinfo=IST)
    setup_result, breakout_event = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df,
        base_state=parent_base_state,
        eval_dt=eval_dt,
        cycle_number=1,
    )

    assert setup_result is not None
    assert setup_result.is_valid is True
    assert setup_result.archetype == SetupPatternType.FLAT_BASE_SHELF
    assert setup_result.secondary_metrics_json.get("is_micro_handle") is True
    # Crucial M3/M4 boundary invariants:
    # 1. Base ID is the parent macro base ID
    assert setup_result.base_id == parent_base_id
    assert setup_result.setup_id == f"SETUP_{symbol}_{parent_base_id}"
    # 2. No breakout event contract generated while still forming
    assert breakout_event is None
    # 3. M3 base count record is completely unchanged
    m3_count = base_repo.get_latest_count_record(symbol)
    assert m3_count is not None
    assert m3_count.total_bases_confirmed == 1
    assert m3_count.current_base_stage == 1


def test_scanner_staleness_trading_sessions_not_calendar_days(temp_dbs):
    """Verify scanner staleness calculation uses MarketCalendar trading sessions, not calendar days.

    Verifies:
    1. Weekends and exchange holidays do not count as elapsed trading sessions.
    2. Exactly 10 trading sessions elapsed preserves is_stale=False (even though 15 calendar days passed).
    3. Exactly 11 trading sessions elapsed marks is_stale=True.
    4. Original scanner detection_date is strictly preserved across multi-day replay.
    5. Mid-weekend and holiday evaluations do not advance trading session count.
    """
    _, setup_repo = temp_dbs
    config = SetupEngineConfig(scanner_stale_window=10)
    manager = SetupManager(config=config, repository=setup_repo)

    symbol = "SCNSTALE"
    base_id = f"BASE_{symbol}_20240108"
    cycle_num = 1

    # Date progression in January 2024 with exchange holiday on Monday Jan 22 (Ram Mandir Inauguration):
    # Detection: 2024-01-08 (Mon, Session 0)
    # Session 1: 2024-01-09 (Tue)
    # Session 2: 2024-01-10 (Wed)
    # Session 3: 2024-01-11 (Thu)
    # Session 4: 2024-01-12 (Fri)
    # [Jan 13-14: Weekend]
    # Session 5: 2024-01-15 (Mon)
    # Session 6: 2024-01-16 (Tue)
    # Session 7: 2024-01-17 (Wed)
    # Session 8: 2024-01-18 (Thu)
    # Session 9: 2024-01-19 (Fri) -> 11 calendar days elapsed, 9 trading sessions
    # [Jan 20-21: Weekend]
    # [Jan 22: Special Holiday - Market closed] -> 14 calendar days elapsed, 9 trading sessions
    # Session 10: 2024-01-23 (Tue) -> 15 calendar days elapsed, exactly 10 trading sessions
    # Session 11: 2024-01-24 (Wed) -> 16 calendar days elapsed, exactly 11 trading sessions (stale)

    trading_days = market_calendar.get_trading_days(date(2023, 6, 1), date(2024, 1, 25))
    prices = [100.0] * len(trading_days)
    df = pd.DataFrame(
        {"Open": prices, "High": prices, "Low": prices, "Close": prices, "Volume": [50000] * len(prices)},
        index=pd.to_datetime(trading_days),
    )

    base_geom = BaseGeometry(
        base_id=base_id,
        symbol=symbol,
        start_date=date(2024, 1, 8),
        original_anchor_high=100.0,
        base_high=100.0,
        base_low=95.0,
        depth_pct=5.0,
        length_days=5,
        pivot_price=100.0,
        prior_advance_pct=25.0,
    )
    base_state = BaseState(
        symbol=symbol,
        as_of_date=date(2024, 1, 8),
        base_id=base_id,
        geometry=base_geom,
        lifecycle_state=BaseLifecycleState.FORMING,
        base_stage=1,
        cycle_number=cycle_num,
    )

    det_date = date(2024, 1, 8)
    initial_match = ScannerMatch(
        scanner_id="CHARTINK_VCP_NEAR",
        detection_date=det_date,
        tags=["tight_consolidation"],
        is_stale=False,
    )

    # Initial evaluation on detection date
    eval_dt_0 = datetime.combine(det_date, time(17, 0), tzinfo=IST)
    res_0, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[:pd.to_datetime(det_date)],
        base_state=base_state,
        eval_dt=eval_dt_0,
        cycle_number=cycle_num,
        scanner_matches=[initial_match],
    )
    assert len(res_0.scanner_matches) == 1
    assert res_0.scanner_matches[0].detection_date == det_date
    assert res_0.scanner_matches[0].is_stale is False

    # Day 9: 2024-01-19 (Friday) - 11 calendar days elapsed, but only 9 trading sessions
    date_9 = date(2024, 1, 19)
    res_9, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[:pd.to_datetime(date_9)],
        base_state=base_state,
        eval_dt=datetime.combine(date_9, time(17, 0), tzinfo=IST),
        cycle_number=cycle_num,
    )
    assert len(res_9.scanner_matches) == 1
    assert res_9.scanner_matches[0].detection_date == det_date
    assert res_9.scanner_matches[0].is_stale is False  # 9 trading sessions <= 10 -> NOT stale

    # Sunday Jan 21 (Weekend, calendar days = 13, trading sessions = 9)
    date_sun = date(2024, 1, 21)
    res_sun, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[:pd.to_datetime(date_9)],
        base_state=base_state,
        eval_dt=datetime.combine(date_sun, time(17, 0), tzinfo=IST),
        cycle_number=cycle_num,
    )
    assert res_sun.scanner_matches[0].detection_date == det_date
    assert res_sun.scanner_matches[0].is_stale is False

    # Monday Jan 22 (Special Holiday, calendar days = 14, trading sessions = 9)
    date_hol = date(2024, 1, 22)
    res_hol, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[:pd.to_datetime(date_9)],
        base_state=base_state,
        eval_dt=datetime.combine(date_hol, time(17, 0), tzinfo=IST),
        cycle_number=cycle_num,
    )
    assert res_hol.scanner_matches[0].detection_date == det_date
    assert res_hol.scanner_matches[0].is_stale is False

    # Session 10: 2024-01-23 (Tuesday) - 15 calendar days elapsed, exactly 10 trading sessions
    date_10 = date(2024, 1, 23)
    res_10, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[:pd.to_datetime(date_10)],
        base_state=base_state,
        eval_dt=datetime.combine(date_10, time(17, 0), tzinfo=IST),
        cycle_number=cycle_num,
    )
    assert res_10.scanner_matches[0].detection_date == det_date
    assert res_10.scanner_matches[0].is_stale is False  # Exactly 10 sessions -> NOT stale

    # Session 11: 2024-01-24 (Wednesday) - 16 calendar days elapsed, 11 trading sessions
    date_11 = date(2024, 1, 24)
    res_11, _ = manager.evaluate_symbol_eod(
        symbol=symbol,
        df=df.loc[:pd.to_datetime(date_11)],
        base_state=base_state,
        eval_dt=datetime.combine(date_11, time(17, 0), tzinfo=IST),
        cycle_number=cycle_num,
    )
    assert res_11.scanner_matches[0].detection_date == det_date
    assert res_11.scanner_matches[0].is_stale is True  # 11 sessions > 10 -> STALE!


def test_ipo_setup_with_m3_parent_base_at_listing_sessions_121_and_150(temp_dbs):
    """Verify IPO setup compatibility with M3 parent base at listing sessions 120, 121, 149 and 150.

    Verifies:
    1. M3 120-session limit governs base container duration (length_days <= 120), NOT equity listing age.
    2. IPO listing age can reach up to 150 sessions (ipo_listing_max_days=150) with an active M3 parent base.
    3. At listing sessions 120, 121, 149 and 150, SetupManager evaluates archetype as IPO_BASE.
    4. If listing age exceeds 150 sessions (> 150), archetype falls back (not IPO_BASE).
    5. If parent base itself expires (> 120 sessions base duration) and is INVALIDATED/FAILED in M3,
       M4 immediately disqualifies the setup and refuses to continue it.
    """
    _, setup_repo = temp_dbs
    manager = SetupManager(repository=setup_repo)

    import dataclasses
    from tests.unit.test_ipo_detector import _generate_synthetic_ipo

    for listing_age, base_len in [(120, 20), (121, 20), (149, 25), (150, 25)]:
        symbol = f"IPOTEST_{listing_age}"
        df, today, raw_geom = _generate_synthetic_ipo(
            listing_sessions=listing_age,
            base_bars=base_len,
            base_low=90.0,
            base_high=120.0,
            accumulation_days=3,
        )
        base_id = f"BASE_{symbol}_{raw_geom.start_date.strftime('%Y%m%d')}"
        base_geom = dataclasses.replace(raw_geom, base_id=base_id, symbol=symbol)

        base_state = BaseState(
            symbol=symbol,
            as_of_date=today,
            base_id=base_id,
            geometry=base_geom,
            lifecycle_state=BaseLifecycleState.FORMING,
            base_stage=1,
            cycle_number=1,
        )

        eval_dt = datetime.combine(today, time(17, 0), tzinfo=IST)
        setup_res, _ = manager.evaluate_symbol_eod(
            symbol=symbol,
            df=df,
            base_state=base_state,
            eval_dt=eval_dt,
            cycle_number=1,
        )

        assert setup_res is not None
        assert setup_res.is_valid is True
        assert setup_res.archetype == SetupPatternType.IPO_BASE, f"Failed at listing age {listing_age}"
        assert setup_res.setup_id == f"SETUP_{symbol}_{base_id}"

        # Verify persisted setup can be retrieved
        saved_setup = setup_repo.get_setup_as_of(symbol, base_id, today)
        assert saved_setup is not None
        assert saved_setup.archetype == SetupPatternType.IPO_BASE

    # Boundary test: listing age 151 (> 150 sessions) falls back away from IPO_BASE
    df_151, today_151, geom_151 = _generate_synthetic_ipo(
        listing_sessions=151,
        base_bars=20,
    )
    symbol_151 = "IPOTEST_151"
    geom_151 = dataclasses.replace(geom_151, base_id=f"BASE_{symbol_151}_001", symbol=symbol_151)
    base_state_151 = BaseState(
        symbol=symbol_151,
        as_of_date=today_151,
        base_id=geom_151.base_id,
        geometry=geom_151,
        lifecycle_state=BaseLifecycleState.FORMING,
        base_stage=1,
        cycle_number=1,
    )
    setup_151, _ = manager.evaluate_symbol_eod(
        symbol=symbol_151,
        df=df_151,
        base_state=base_state_151,
        eval_dt=datetime.combine(today_151, time(17, 0), tzinfo=IST),
        cycle_number=1,
    )
    assert setup_151.archetype != SetupPatternType.IPO_BASE, "IPO_BASE must not be assigned when listing age > 150"

    # Invalidation test: If parent base itself expired or failed in M3, M4 must DISQUALIFY the setup
    symbol_failed = "IPO_BASE_EXPIRED"
    base_state_failed = BaseState(
        symbol=symbol_failed,
        as_of_date=today,
        base_id=f"BASE_{symbol_failed}_001",
        geometry=base_geom,
        lifecycle_state=BaseLifecycleState.INVALIDATED,
        base_stage=1,
        cycle_number=1,
        notes="Base exceeded max duration: 125 > 120d",
    )
    setup_failed, _ = manager.evaluate_symbol_eod(
        symbol=symbol_failed,
        df=df,
        base_state=base_state_failed,
        eval_dt=eval_dt,
        cycle_number=1,
    )
    assert setup_failed.is_valid is False
    assert setup_failed.quality_tier == SetupQualityTier.DISQUALIFIED
    assert setup_failed.lifecycle_state == SetupLifecycleState.FAILED
    assert any("MACRO_BASE_INVALIDATED" in factor for factor in setup_failed.disqualifying_factors)

