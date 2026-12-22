"""End-to-end integration tests for Milestone 2 Cycle Lifecycle Engine.

Simulates multi-month weekly OHLCV cycles through Weinstein stages:
Tier 1/2 young history -> Accumulation -> Stage 2 Markup -> Normal Pullback ->
Markdown (>= 6 weeks confirmation) -> Basing (PENDING_CYCLE_RESET) ->
Contract-confirmed breakout (Cycle 2 increment).
"""

from datetime import date, timedelta
import numpy as np
import pandas as pd
import pytest

from swing_automate.cycle_engine import (
    CycleLifecycleManager,
    CyclePhase,
    CycleRepository,
    CycleResetStatus,
    DataSufficiency,
    compute_all_metrics,
)


def _make_bar(d: date, o: float, h: float, l: float, c: float, v: float) -> dict:
    return {"Date": pd.to_datetime(d), "Open": o, "High": h, "Low": l, "Close": c, "Volume": v}


def test_full_cycle_engine_lifecycle_integration(tmp_path):
    repo = CycleRepository(tmp_path / "integration_cycle.db")
    lifecycle = CycleLifecycleManager(repository=repo)
    symbol = "TATAMOTORS"

    start_date = date(2022, 1, 7)
    bars = []
    current_date = start_date

    # Helper to append weekly candle
    def add_candle(close_val, vol, high_mult=1.02, low_mult=0.98):
        nonlocal current_date
        bar = _make_bar(
            d=current_date,
            o=close_val * 0.99,
            h=close_val * high_mult,
            l=close_val * low_mult,
            c=close_val,
            v=vol,
        )
        bars.append(bar)
        current_date += timedelta(weeks=1)

    # 1. Weeks 1-25: Insufficient History (< 30 weeks) -> strictly Tier 1 UNKNOWN
    for i in range(25):
        add_candle(close_val=100.0, vol=100000.0)

    df_current = pd.DataFrame(bars).set_index("Date")
    metrics = compute_all_metrics(df_current)
    state = lifecycle.step(symbol, metrics)

    assert metrics.data_sufficiency == DataSufficiency.INSUFFICIENT
    assert state.phase == CyclePhase.UNKNOWN
    assert state.confidence == 0.0
    assert not state.is_confirmed

    # 2. Weeks 26-35: Immature History (35 weeks) -> Tier 2 LOW_CONFIDENCE
    for i in range(10):
        add_candle(close_val=100.0, vol=100000.0)

    df_current = pd.DataFrame(bars).set_index("Date")
    metrics = compute_all_metrics(df_current)
    state = lifecycle.step(symbol, metrics)

    assert metrics.data_sufficiency == DataSufficiency.LOW_CONFIDENCE
    assert state.confidence <= 0.50
    assert not state.is_confirmed

    # 3. Weeks 36-55: Mature Basing around 100 (55 weeks total)
    for i in range(20):
        # Oscillate tightly between 99 and 101 with dry volume
        price = 100.0 + (1.0 if i % 2 == 0 else -1.0)
        add_candle(close_val=price, vol=50000.0)

    df_current = pd.DataFrame(bars).set_index("Date")
    metrics = compute_all_metrics(df_current)
    state = lifecycle.step(symbol, metrics)

    assert metrics.data_sufficiency == DataSufficiency.SUFFICIENT
    assert state.phase == CyclePhase.ACCUMULATION

    # 4. Weeks 56-70: Stage 2 Markup advance with zigzag swing waves
    wave_pattern = [105, 110, 115, 112, 118, 125, 122, 130, 138, 134, 142, 150, 146, 155, 160]
    for p in wave_pattern:
        add_candle(close_val=float(p), vol=250000.0, high_mult=1.03, low_mult=0.97)

    df_current = pd.DataFrame(bars).set_index("Date")
    metrics = compute_all_metrics(df_current)
    state_markup = lifecycle.step(symbol, metrics)

    assert state_markup.phase == CyclePhase.MARKUP
    assert state_markup.cycle_number == 1
    assert state_markup.cycle_origin_date is not None
    assert state_markup.is_confirmed

    # 5. Weeks 71-74: Normal Stage 2 Correction (17% pullback, but 30w SMA slope intact)
    for p in [150, 142, 135, 132]:
        add_candle(close_val=float(p), vol=80000.0)

    df_current = pd.DataFrame(bars).set_index("Date")
    metrics = compute_all_metrics(df_current)
    state_pullback = lifecycle.step(symbol, metrics, prev_state=state_markup)

    # Must be preserved in MARKUP with origin and cycle number preserved
    assert state_pullback.phase == CyclePhase.MARKUP
    assert state_pullback.cycle_number == 1
    assert state_pullback.cycle_origin_date == state_markup.cycle_origin_date

    # 6. Weeks 75-99: Severe Markdown (25 weeks of decline, >= 6 weeks below declining 30w SMA)
    for p in [128, 120, 115, 118, 110, 105, 108, 98, 92, 95, 85, 80, 82, 75, 70, 68, 71, 65, 60, 62, 58, 55, 57, 52, 50]:
        add_candle(close_val=float(p), vol=250000.0, high_mult=1.02, low_mult=0.96)

    df_current = pd.DataFrame(bars).set_index("Date")
    metrics = compute_all_metrics(df_current)
    state_markdown = lifecycle.step(symbol, metrics, prev_state=state_pullback)

    assert state_markdown.phase == CyclePhase.MARKDOWN
    assert state_markdown.is_confirmed
    assert metrics.consecutive_weeks_below_declining_ma30 >= 6

    # 7. Weeks 100-134: Basing at 50 for 35 weeks (renewed accumulation after markdown)
    for i in range(35):
        price = 50.0 + (0.5 if i % 2 == 0 else -0.5)
        add_candle(close_val=price, vol=40000.0)

    df_current = pd.DataFrame(bars).set_index("Date")
    metrics = compute_all_metrics(df_current)
    state_basing = lifecycle.step(symbol, metrics, prev_state=state_markdown)

    assert state_basing.phase == CyclePhase.ACCUMULATION
    assert state_basing.reset_status == CycleResetStatus.PENDING_CYCLE_RESET
    assert state_basing.cycle_number == 1  # Cycle number NOT incremented yet!

    # 8. External Confirmation Contract: Milestone 3/4 verifies daily base and breakout
    breakout_date = current_date
    breakout_price = 58.0
    confirmed_cycle2_state = lifecycle.confirm_cycle_reset(
        symbol=symbol,
        breakout_date=breakout_date,
        breakout_price=breakout_price,
        base_stage_number=1,
    )

    assert confirmed_cycle2_state.cycle_number == 2
    assert confirmed_cycle2_state.reset_status == CycleResetStatus.ACTIVE
    assert confirmed_cycle2_state.phase == CyclePhase.MARKUP
    assert confirmed_cycle2_state.cycle_origin_date == breakout_date
    assert confirmed_cycle2_state.cycle_origin_price == breakout_price

    # 9. Verify Look-ahead Free Point-in-time Historical Reconstruction from SQLite
    history = repo.get_history(symbol)
    assert len(history) >= 4

    # Point-in-time check during pullback (should see MARKUP cycle 1)
    as_of_pullback = df_current.index[72].date()
    replay_state = repo.get_state_as_of(symbol, as_of_pullback)
    assert replay_state is not None
    assert replay_state.cycle_number == 1

    # Point-in-time check after breakout (should see Cycle 2)
    latest_replay = repo.get_state_as_of(symbol, breakout_date)
    assert latest_replay is not None
    assert latest_replay.cycle_number == 2
