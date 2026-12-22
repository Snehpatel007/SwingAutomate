"""Unit tests for Milestone 2 Cycle Lifecycle Manager.

Tests state-transition tracking, preservation during normal Stage 2 corrections,
the PENDING_CYCLE_RESET protocol, and the confirm_cycle_reset integration contract.
"""

from datetime import date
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


@pytest.fixture
def lifecycle():
    return CycleLifecycleManager(classifier=CycleClassifier())


def test_first_entry_into_markup_sets_cycle_origin(lifecycle):
    metrics = CycleMetrics(
        as_of_date=date(2023, 5, 5),
        close_price=120.0,
        weekly_candles_count=52,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=0.50,
        ma30_slope_category=SMASlopeCategory.RISING,
        price_to_ma30_ratio=1.20,
        higher_highs=2,
        higher_lows=2,
        rs_slope=0.10,
        up_down_volume_ratio=1.4,
    )

    state = lifecycle.step("INFY", metrics, prev_state=None)

    assert state.phase == CyclePhase.MARKUP
    assert state.cycle_number == 1
    assert state.cycle_origin_date == date(2023, 5, 5)
    assert state.cycle_origin_price == 120.0
    assert state.reset_status == CycleResetStatus.ACTIVE


def test_preserves_markup_during_normal_stage2_correction(lifecycle):
    """An 18% pullback with 30w SMA slope intact and no LL must remain in Stage 2 Markup."""
    prev_state = CycleState(
        symbol="TCS",
        as_of_date=date(2023, 6, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_origin_date=date(2023, 1, 15),
        cycle_origin_price=3000.0,
        cycle_number=1,
    )

    # Temporary dip causing classification to look like TRANSITION or ACCUMULATION
    metrics_pullback = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=3300.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=3200.0,
        ma30_slope_norm=0.10,  # Still flattening-positive (>= -0.10)
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.03,
        higher_highs=1,
        higher_lows=1,
        lower_lows=0,  # No structural breakdown
        consecutive_weeks_below_declining_ma30=0,
        drawdown_from_52w_high=0.18,  # 18% correction (<= 25%)
    )

    state = lifecycle.step("TCS", metrics_pullback, prev_state=prev_state)

    assert state.phase == CyclePhase.MARKUP
    assert state.cycle_number == 1
    assert state.cycle_origin_date == date(2023, 1, 15)  # Origin strictly preserved
    assert state.cycle_origin_price == 3000.0
    assert any("Normal Stage 2 pullback" in msg for msg in state.supporting_evidence)


def test_pending_cycle_reset_protocol(lifecycle):
    """Basing after confirmed Markdown enters PENDING_CYCLE_RESET and does not increment cycle number."""
    prev_markdown = CycleState(
        symbol="WIPRO",
        as_of_date=date(2023, 8, 1),
        phase=CyclePhase.MARKDOWN,
        confidence=0.80,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_origin_date=date(2022, 1, 10),
        cycle_origin_price=400.0,
        cycle_number=1,
    )

    # Fresh accumulation base begins forming after markdown
    metrics_basing = CycleMetrics(
        as_of_date=date(2023, 9, 1),
        close_price=380.0,
        weekly_candles_count=70,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=380.0,
        ma30_slope_norm=0.0,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.0,
        lower_lows=0,
        up_down_volume_ratio=1.1,
        rs_slope=0.01,
        consecutive_weeks_below_declining_ma30=0,
    )

    state = lifecycle.step("WIPRO", metrics_basing, prev_state=prev_markdown)

    assert state.phase == CyclePhase.ACCUMULATION
    assert state.reset_status == CycleResetStatus.PENDING_CYCLE_RESET
    assert state.cycle_number == 1  # Strictly unchanged in Milestone 2
    assert state.cycle_origin_date == date(2022, 1, 10)  # Preserved until breakout


def test_confirm_cycle_reset_contract(tmp_path):
    """confirm_cycle_reset integration contract increments cycle number and updates origin."""
    from swing_automate.cycle_engine.repository import CycleRepository

    repo = CycleRepository(tmp_path / "test_cycles.db")
    mgr = CycleLifecycleManager(repository=repo)

    # Initial state in PENDING_CYCLE_RESET
    initial_state = CycleState(
        symbol="RELIANCE",
        as_of_date=date(2023, 9, 1),
        phase=CyclePhase.ACCUMULATION,
        confidence=0.70,
        is_confirmed=False,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.PENDING_CYCLE_RESET,
        cycle_origin_date=date(2021, 5, 10),
        cycle_origin_price=2000.0,
        cycle_number=1,
    )
    repo.save_state(initial_state)

    # Milestone 3/4 verifies daily base and breakout
    breakout_date = date(2023, 10, 15)
    breakout_price = 2450.0
    updated_state = mgr.confirm_cycle_reset(
        symbol="RELIANCE",
        breakout_date=breakout_date,
        breakout_price=breakout_price,
        base_stage_number=1,
    )

    assert updated_state.cycle_number == 2  # Incremented from 1 to 2
    assert updated_state.cycle_origin_date == breakout_date
    assert updated_state.cycle_origin_price == breakout_price
    assert updated_state.reset_status == CycleResetStatus.ACTIVE
    assert updated_state.phase == CyclePhase.MARKUP
    assert updated_state.is_confirmed

    # Verify persisted in repository
    persisted = repo.get_latest_state("RELIANCE")
    assert persisted is not None
    assert persisted.cycle_number == 2
    assert persisted.cycle_origin_date == breakout_date


def test_confirm_cycle_reset_idempotency_and_invalid_reset(tmp_path):
    """Verify confirm_cycle_reset idempotency and rejection of premature/invalid resets."""
    from swing_automate.cycle_engine.repository import CycleRepository

    repo = CycleRepository(tmp_path / "test_idempotency.db")
    mgr = CycleLifecycleManager(repository=repo)
    symbol = "INFY"

    # 1. Calling for unknown symbol must raise ValueError
    with pytest.raises(ValueError, match="Cannot confirm cycle reset for unknown symbol"):
        mgr.confirm_cycle_reset(symbol, date(2023, 10, 1), 1400.0)

    # 2. Symbol is active in MARKUP (not PENDING_CYCLE_RESET) -> Premature reset must be rejected
    active_markup_state = CycleState(
        symbol=symbol,
        as_of_date=date(2023, 9, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.ACTIVE,
        cycle_number=1,
    )
    repo.save_state(active_markup_state)

    with pytest.raises(ValueError, match="Premature reset prevented"):
        mgr.confirm_cycle_reset(symbol, date(2023, 10, 1), 1400.0)

    # 3. Transition to PENDING_CYCLE_RESET
    pending_state = CycleState(
        symbol=symbol,
        as_of_date=date(2023, 9, 15),
        phase=CyclePhase.ACCUMULATION,
        confidence=0.70,
        is_confirmed=False,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        reset_status=CycleResetStatus.PENDING_CYCLE_RESET,
        cycle_number=1,
    )
    repo.save_state(pending_state)

    # First valid confirmation -> Cycle increments to 2
    b_date = date(2023, 10, 1)
    b_price = 1450.0
    confirmed = mgr.confirm_cycle_reset(symbol, b_date, b_price)
    assert confirmed.cycle_number == 2
    assert confirmed.reset_status == CycleResetStatus.ACTIVE

    # Repeated confirmation for the identical event (idempotency check)
    # Must NOT increment to 3! Must return identical state with cycle_number == 2
    repeated = mgr.confirm_cycle_reset(symbol, b_date, b_price)
    assert repeated.cycle_number == 2
    assert repeated.cycle_origin_date == b_date
    assert repeated.cycle_origin_price == b_price

    # Verify repository has not incremented to 3
    repo_state = repo.get_latest_state(symbol)
    assert repo_state.cycle_number == 2


def test_genuine_markdown_not_suppressed_by_stage2_protection(lifecycle):
    """Verify genuine markdown/distribution evidence is not suppressed by Stage 2 correction logic."""
    prev_state = CycleState(
        symbol="BAJFINANCE",
        as_of_date=date(2023, 6, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_origin_date=date(2023, 1, 15),
        cycle_origin_price=6000.0,
        cycle_number=1,
    )

    # Scenario A: Excessive Drawdown (32% > 25% threshold)
    metrics_deep_drop = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=5100.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=6000.0,
        ma30_slope_norm=0.05,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=0.85,
        drawdown_from_52w_high=0.32,  # 32% drawdown (> 25%)
        lower_lows=1,
    )
    state_a = lifecycle.step("BAJFINANCE", metrics_deep_drop, prev_state=prev_state)
    # Must NOT be preserved in MARKUP
    assert state_a.phase != CyclePhase.MARKUP

    # Scenario B: Declining MA30 Slope (< -0.10%/wk) and lower lows
    metrics_declining_slope = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=5700.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=6000.0,
        ma30_slope_norm=-0.35,  # Plunging slope (< -0.10)
        ma30_slope_category=SMASlopeCategory.DECLINING,
        price_to_ma30_ratio=0.95,
        drawdown_from_52w_high=0.15,
        lower_lows=2,
        swing_structure="DESCENDING",
    )
    state_b = lifecycle.step("BAJFINANCE", metrics_declining_slope, prev_state=prev_state)
    # Must NOT be preserved in MARKUP
    assert state_b.phase != CyclePhase.MARKUP


def test_stage2_correction_disqualified_by_confirmed_lower_lows(lifecycle):
    """Confirmed lower lows (even in a NEUTRAL structure) must disqualify Stage 2 correction protection."""
    prev_state = CycleState(
        symbol="TITAN",
        as_of_date=date(2023, 6, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_origin_date=date(2023, 1, 15),
        cycle_origin_price=2500.0,
        cycle_number=1,
    )

    # 18% pullback with rising SMA, but lower_lows == 1 and structure is NEUTRAL
    metrics_lower_low = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=2700.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=2600.0,
        ma30_slope_norm=0.30,
        ma30_slope_category=SMASlopeCategory.RISING,
        price_to_ma30_ratio=1.04,
        drawdown_from_52w_high=0.18,  # <= 25%
        higher_highs=0,
        higher_lows=0,
        lower_highs=0,
        lower_lows=1,  # Confirmed lower low!
        swing_structure="NEUTRAL",  # Not descending, but has lower low
    )

    state = lifecycle.step("TITAN", metrics_lower_low, prev_state=prev_state)
    # Must NOT be preserved in MARKUP because lower_lows > 0
    assert state.phase != CyclePhase.MARKUP


def test_stage2_correction_disqualified_by_mixed_swing_structure(lifecycle):
    """Mixed swing structure with both HH and LL must disqualify Stage 2 correction protection."""
    prev_state = CycleState(
        symbol="TITAN",
        as_of_date=date(2023, 6, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_origin_date=date(2023, 1, 15),
        cycle_origin_price=2500.0,
        cycle_number=1,
    )

    metrics_mixed = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=2700.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=2600.0,
        ma30_slope_norm=0.30,
        ma30_slope_category=SMASlopeCategory.RISING,
        price_to_ma30_ratio=1.04,
        drawdown_from_52w_high=0.18,
        higher_highs=1,
        higher_lows=0,
        lower_highs=0,
        lower_lows=1,  # Mixed structure with lower low
        swing_structure="NEUTRAL",
    )

    state = lifecycle.step("TITAN", metrics_mixed, prev_state=prev_state)
    assert state.phase != CyclePhase.MARKUP


def test_deep_correction_intact_structure_transitions_not_forced_markdown(lifecycle):
    """Drawdown > 25% removes correction protection, but does NOT independently force MARKDOWN."""
    prev_state = CycleState(
        symbol="KOTAKBANK",
        as_of_date=date(2023, 6, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_origin_date=date(2023, 1, 15),
        cycle_origin_price=1600.0,
        cycle_number=1,
    )

    # Baseline: If drawdown was 18% (<= 25%), correction protection WOULD preserve MARKUP
    metrics_normal = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=1720.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=1700.0,
        ma30_slope_norm=0.10,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.01,
        drawdown_from_52w_high=0.18,  # <= 25%
        higher_highs=1,
        higher_lows=1,
        lower_highs=0,
        lower_lows=0,
        rs_slope=0.01,
        up_down_volume_ratio=1.05,
    )
    state_normal = lifecycle.step("KOTAKBANK", metrics_normal, prev_state=prev_state)
    assert state_normal.phase == CyclePhase.MARKUP  # Preserved in MARKUP

    # Deep correction: Identical structure, but drawdown is 28% (> 25%)
    # Correction protection is removed. Phase transitions out of MARKUP, but is NOT forced to MARKDOWN!
    metrics_deep = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=1720.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=1700.0,
        ma30_slope_norm=0.10,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.01,
        drawdown_from_52w_high=0.28,  # > 25% deep correction
        higher_highs=1,
        higher_lows=1,
        lower_highs=0,
        lower_lows=0,
        rs_slope=0.01,
        up_down_volume_ratio=1.05,
    )

    state_deep = lifecycle.step("KOTAKBANK", metrics_deep, prev_state=prev_state)
    # Protection removed -> does NOT retain MARKUP
    assert state_deep.phase != CyclePhase.MARKUP
    # Does NOT independently force MARKDOWN (since 30w MA is flat/positive, no lower lows, etc.)
    assert state_deep.phase != CyclePhase.MARKDOWN
    assert state_deep.metrics.drawdown_from_52w_high == 0.28


def test_genuine_distribution_cannot_be_overridden_by_correction_protection(lifecycle):
    """When classifier detects genuine distribution, correction protection must not override it."""
    prev_state = CycleState(
        symbol="MARUTI",
        as_of_date=date(2023, 6, 1),
        phase=CyclePhase.MARKUP,
        confidence=0.85,
        is_confirmed=True,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        cycle_origin_date=date(2023, 1, 15),
        cycle_origin_price=8000.0,
        cycle_number=1,
    )

    # Distribution metrics: flattening SMA, heavy down-volume selling (V_U/D = 0.60), negative RS divergence
    metrics_dist = CycleMetrics(
        as_of_date=date(2023, 6, 8),
        close_price=9800.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=9500.0,
        ma30_slope_norm=0.05,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.03,
        drawdown_from_52w_high=0.10,  # Near highs
        higher_highs=0,
        higher_lows=0,
        lower_highs=2,  # Failed rallies
        lower_lows=0,
        up_down_volume_ratio=0.60,  # Heavy institutional distribution volume
        rs_slope=-0.12,  # Negative RS divergence
    )

    state = lifecycle.step("MARUTI", metrics_dist, prev_state=prev_state)
    # Must take DISTRIBUTION; not preserved in MARKUP
    assert state.phase == CyclePhase.DISTRIBUTION

