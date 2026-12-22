"""Targeted Regression Tests for M6 Implementation Defect Resolution.

Verifies:
- Issue 1: FTD Lifecycle Persistence across Sessions (Invalidation, Expiry, Maturity, Saturation).
- Issue 2: Deterministic, Date-Aware Daily Risk Budget Reset and Heat Preservation across Sessions.
- Issue 3: Broker Fill Validation and Event Idempotency (Atomic execution, retry on error, invalid input handling).
"""

from datetime import date, datetime
import math
import pytest

from swing_automate.risk_engine.config import DEFAULT_RISK_CONFIG, RiskConfig
from swing_automate.risk_engine.ledger import (
    PortfolioLedger,
    TransactionalAllocationState,
    allocate_candidates_batch,
)
from swing_automate.risk_engine.market_regime import (
    classify_benchmark_state,
    classify_market_regime,
)
from swing_automate.risk_engine.models import (
    BenchmarkData,
    BenchmarkPosture,
    BenchmarkRallyState,
    BreachType,
    BrokerExecutionProtocolError,
    FTDPhase,
    FTDStatus,
    MarketRegime,
    OrderStatus,
    OrderType,
    Position,
)
from tests.unit.test_risk_engine_t01_t97 import MockCandidate, make_benchmark_data


# =============================================================================
# Issue 1: FTD Lifecycle Persistence Across Sessions
# =============================================================================

class TestFTDLifecyclePersistence:
    """Verifies that FTD lifecycle transitions persist back to BenchmarkData across sessions."""

    def test_ftd_active_invalidated_by_low_breach_persists_across_sessions(self):
        """Active FTD breached by low < ftd_low must persist as INVALIDATED and cannot resurrect on recovery."""
        cfg = DEFAULT_RISK_CONFIG
        b_data = make_benchmark_data(close=18500.0, low=18000.0, ma50=18000.0, ma200=17000.0, dd=1)
        # Session 10: FTD is ACTIVE with ftd_low = 18000.0
        b_data.ftd_status = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=18000.0)

        # Session 11: Low breaches below ftd_low (17950.0 < 18000.0)
        b_data.low = 17950.0
        b_data.close = 18100.0
        posture_11, ftd_11 = classify_benchmark_state(b_data, current_session=11, config=cfg)

        assert ftd_11.phase == FTDPhase.INVALIDATED
        # Verify state is persisted directly back to b_data.ftd_status
        assert b_data.ftd_status.phase == FTDPhase.INVALIDATED
        assert not b_data.ftd_status.is_active

        # Session 12: Price rebounds strongly above 18000.0
        b_data.low = 18200.0
        b_data.close = 18600.0
        posture_12, ftd_12 = classify_benchmark_state(b_data, current_session=12, config=cfg)

        # Old FTD must remain INVALIDATED; it CANNOT resurrect to ACTIVE
        assert ftd_12.phase == FTDPhase.INVALIDATED
        assert b_data.ftd_status.phase == FTDPhase.INVALIDATED
        assert not b_data.ftd_status.is_active

    def test_ftd_expiry_persists_across_sessions(self):
        """Active FTD exceeding ftd_expiry_sessions (25 sessions) must transition to EXPIRED and persist."""
        cfg = DEFAULT_RISK_CONFIG
        b_data = make_benchmark_data(close=18500.0, low=18100.0, ma50=18000.0, ma200=17000.0, dd=1)
        # Session 10: FTD confirmed
        b_data.ftd_status = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=18000.0)

        # Session 35: 10 + 25 = 35 -> still active on session 35
        _, ftd_35 = classify_benchmark_state(b_data, current_session=35, config=cfg)
        assert ftd_35.phase == FTDPhase.ACTIVE
        assert b_data.ftd_status.phase == FTDPhase.ACTIVE

        # Session 36: 36 > 35 -> Expiry occurs
        _, ftd_36 = classify_benchmark_state(b_data, current_session=36, config=cfg)
        assert ftd_36.phase == FTDPhase.EXPIRED
        assert b_data.ftd_status.phase == FTDPhase.EXPIRED
        assert not b_data.ftd_status.is_active

        # Session 37: Follow-on evaluation must remain EXPIRED
        _, ftd_37 = classify_benchmark_state(b_data, current_session=37, config=cfg)
        assert ftd_37.phase == FTDPhase.EXPIRED
        assert b_data.ftd_status.phase == FTDPhase.EXPIRED
        assert not b_data.ftd_status.is_active

    def test_ftd_maturity_persists_across_sessions(self):
        """Active FTD holding bullish MA stack for configured consecutive sessions must transition to MATURED and persist."""
        cfg = RiskConfig(ftd_maturity_consecutive_sessions=3)
        b_data = make_benchmark_data(close=19000.0, low=18500.0, ma20=18400.0, ma50=18000.0, ma200=17000.0, dd=1)
        # Bullish stack: close (19000) > ma20 (18400) > ma50 (18000) > ma200 (17000)
        b_data.ftd_status = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=18000.0, consecutive_mature_sessions=0)

        # Day 1 of mature stack
        _, ftd_11 = classify_benchmark_state(b_data, current_session=11, config=cfg)
        assert ftd_11.phase == FTDPhase.ACTIVE
        assert ftd_11.consecutive_mature_sessions == 1
        assert b_data.ftd_status.consecutive_mature_sessions == 1

        # Day 2 of mature stack
        _, ftd_12 = classify_benchmark_state(b_data, current_session=12, config=cfg)
        assert ftd_12.phase == FTDPhase.ACTIVE
        assert ftd_12.consecutive_mature_sessions == 2
        assert b_data.ftd_status.consecutive_mature_sessions == 2

        # Day 3 of mature stack -> Transitions to MATURED
        _, ftd_13 = classify_benchmark_state(b_data, current_session=13, config=cfg)
        assert ftd_13.phase == FTDPhase.MATURED
        assert b_data.ftd_status.phase == FTDPhase.MATURED
        assert not b_data.ftd_status.is_active

        # Day 4: Must persist as MATURED
        _, ftd_14 = classify_benchmark_state(b_data, current_session=14, config=cfg)
        assert ftd_14.phase == FTDPhase.MATURED
        assert b_data.ftd_status.phase == FTDPhase.MATURED

    def test_ftd_dd_saturation_persists_invalidation_across_sessions(self):
        """Active FTD invalidated by DD saturation (DD >= 6) persists INVALIDATED and does not resurrect when DD subsides."""
        cfg = DEFAULT_RISK_CONFIG
        b_data = make_benchmark_data(close=18500.0, low=18100.0, ma50=18000.0, ma200=17000.0, dd=1)
        b_data.ftd_status = FTDStatus(phase=FTDPhase.ACTIVE, ftd_session_index=10, ftd_low=18000.0)

        # Session 15: DD saturation (DD = 6)
        b_data.distribution_days_25 = 6
        posture_15, ftd_15 = classify_benchmark_state(b_data, current_session=15, config=cfg)
        assert posture_15 == BenchmarkPosture.DEFENSIVE_DISTRIBUTION
        assert ftd_15.phase == FTDPhase.INVALIDATED
        assert b_data.ftd_status.phase == FTDPhase.INVALIDATED

        # Session 16: DD drops back to 4
        b_data.distribution_days_25 = 4
        posture_16, ftd_16 = classify_benchmark_state(b_data, current_session=16, config=cfg)
        assert ftd_16.phase == FTDPhase.INVALIDATED
        assert b_data.ftd_status.phase == FTDPhase.INVALIDATED
        assert not b_data.ftd_status.is_active

    def test_rally_state_serialization_and_multi_session_copy(self):
        """BenchmarkData helper methods correctly copy and restore lifecycle state across session payloads."""
        source = make_benchmark_data(close=18000.0, low=17800.0, ma50=18200.0, ma200=17500.0, dd=2)
        source.rally_attempt_active = True
        source.rally_day = 5
        source.rally_low = 17500.0
        source.ftd_status = FTDStatus(phase=FTDPhase.INVALIDATED, ftd_session_index=None, ftd_low=None)

        state = source.get_rally_state()
        state_dict = state.to_dict()
        recovered_state = BenchmarkRallyState.from_dict(state_dict)

        dest = make_benchmark_data(close=18200.0, low=17900.0, ma50=18200.0, ma200=17500.0, dd=2)
        dest.apply_rally_state(recovered_state)

        assert dest.rally_attempt_active is True
        assert dest.rally_day == 5
        assert dest.rally_low == 17500.0
        assert dest.ftd_status.phase == FTDPhase.INVALIDATED


# =============================================================================
# Issue 2: Deterministic, Date-Aware Daily Risk Budget Reset
# =============================================================================

class TestDailyRiskBudgetReset:
    """Verifies production date-aware daily risk accounting and session boundary reset."""

    def test_same_day_repeated_calls_do_not_reset_daily_risk(self):
        """Multiple allocation calls on the same trading date must not reset same_day_risk_filled."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        day1 = date(2026, 7, 2)

        # Candidate 1: allocated and filled on Day 1
        cand1 = MockCandidate(symbol="C1", sim_entry=1000.0, stop_loss=950.0)  # unit risk 50
        res1 = allocate_candidates_batch([cand1], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, day1)
        slip1 = res1[0].order_slip
        ledger.on_fill(slip1.order_id, fill_shares=slip1.shares, fill_price=1000.0, actual_fees=20.0, event_id="f1")

        filled_risk_day1 = ledger.same_day_risk_filled
        assert filled_risk_day1 > 0.0

        # Repeated call on same date Day 1
        ledger.advance_trading_session(day1)
        assert ledger.same_day_risk_filled == filled_risk_day1  # NOT reset

        # A second candidate batch on the same date Day 1 sees the consumed daily risk
        cand2 = MockCandidate(symbol="C2", sim_entry=1000.0, stop_loss=950.0)
        res2 = allocate_candidates_batch([cand2], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, day1)
        assert ledger.same_day_risk_filled == filled_risk_day1

    def test_next_session_resets_daily_risk_budget(self):
        """Advancing to next trading session resets same_day_risk_filled to 0.0, unlocking full daily budget."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        day1 = date(2026, 7, 2)
        day2 = date(2026, 7, 3)

        cand1 = MockCandidate(symbol="C1", sim_entry=1000.0, stop_loss=950.0)
        res1 = allocate_candidates_batch([cand1], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, day1)
        slip1 = res1[0].order_slip
        ledger.on_fill(slip1.order_id, fill_shares=slip1.shares, fill_price=1000.0, actual_fees=20.0, event_id="f1")

        assert ledger.same_day_risk_filled > 0.0

        # Session boundary: advance to Day 2
        ledger.advance_trading_session(day2)
        assert ledger.same_day_risk_filled == 0.0
        assert ledger.active_trading_date == day2

        # Sizing on Day 2 has full daily risk budget (1.20% = ₹6,000 in Confirmed Uptrend)
        cand2 = MockCandidate(symbol="C2", sim_entry=1000.0, stop_loss=950.0)
        state_day2 = TransactionalAllocationState.from_ledger(ledger)
        assert state_day2.same_day_risk_filled == 0.0

        res2 = allocate_candidates_batch([cand2], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, day2)
        assert res2[0].is_approved
        assert res2[0].sizing.shares > 0

    def test_open_position_heat_preserved_across_sessions(self):
        """Open position heat is strictly preserved across session boundaries."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        day1 = date(2026, 7, 2)
        day2 = date(2026, 7, 3)

        cand = MockCandidate(symbol="STOCK1", sim_entry=100.0, stop_loss=90.0)  # unit risk 10
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, day1)
        slip = res[0].order_slip
        ledger.on_fill(slip.order_id, fill_shares=slip.shares, fill_price=100.0, actual_fees=10.0, event_id="f1")

        heat_day1 = ledger.open_heat_rupees
        assert heat_day1 > 0.0

        # Advance to Day 2
        ledger.advance_trading_session(day2)

        # Position and heat are preserved
        assert "STOCK1" in ledger.positions
        assert ledger.open_heat_rupees == heat_day1
        # Filled daily risk is reset, but open heat remains
        assert ledger.same_day_risk_filled == 0.0

    def test_pending_order_risk_preserved_across_sessions(self):
        """Unexecuted pending orders maintain their risk reservations across session boundaries."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        day1 = date(2026, 7, 2)
        day2 = date(2026, 7, 3)

        cand = MockCandidate(symbol="PENDING", sim_entry=1000.0, stop_loss=950.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, day1)
        slip = res[0].order_slip

        planned_risk = slip.planned_risk_rupees
        assert ledger.same_day_risk_pending == planned_risk
        assert ledger.pending_heat_rupees == planned_risk

        # Advance to Day 2 without fill
        ledger.advance_trading_session(day2)

        # Pending order risk reservations remain intact
        assert ledger.same_day_risk_pending == planned_risk
        assert ledger.pending_heat_rupees == planned_risk
        assert slip.order_id in ledger.pending_orders

    def test_restart_and_recovery_restores_trading_date_and_daily_risk(self):
        """Snapshot and serialization correctly preserve active_trading_date and risk accounting."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        day1 = date(2026, 7, 2)
        ledger.advance_trading_session(day1)

        cand = MockCandidate(symbol="C1", sim_entry=1000.0, stop_loss=950.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, day1)
        slip = res[0].order_slip
        ledger.on_fill(slip.order_id, 10, 1000.0, 15.0, "f_rec")

        # Snapshot / Serialize
        data = ledger.to_dict()
        assert data["active_trading_date"] == "2026-07-02"

        # Restore into fresh ledger
        recovered = PortfolioLedger.from_dict(data, config=cfg)
        assert recovered.active_trading_date == day1
        assert recovered.same_day_risk_filled == ledger.same_day_risk_filled
        assert recovered.same_day_risk_pending == ledger.same_day_risk_pending

        # Same day call on recovered ledger does not reset
        recovered.advance_trading_session(day1)
        assert recovered.same_day_risk_filled == ledger.same_day_risk_filled

        # Next day call on recovered ledger resets
        recovered.advance_trading_session(date(2026, 7, 3))
        assert recovered.same_day_risk_filled == 0.0

    def test_date_regression_fails_closed(self):
        """Attempting to regress the active trading session date raises ValueError."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        ledger.advance_trading_session(date(2026, 7, 5))

        with pytest.raises(ValueError, match="Cannot regress trading session date"):
            ledger.advance_trading_session(date(2026, 7, 4))

    def test_advance_trading_session_rejects_datetime_values(self):
        """Tightened validation: advance_trading_session accepts datetime.date but rejects datetime.datetime."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)

        # 1. Reject datetime instances
        dt_val = datetime(2026, 7, 2, 9, 15, 0)
        with pytest.raises(ValueError, match="datetime.datetime is rejected"):
            ledger.advance_trading_session(dt_val)

        with pytest.raises(ValueError, match="datetime.datetime is rejected"):
            ledger.advance_trading_session(datetime.now())

        # Also reject invalid active_trading_date at initialization
        with pytest.raises(ValueError, match="datetime.datetime is rejected"):
            PortfolioLedger(initial_cash=500000.0, config=cfg, active_trading_date=dt_val)

        # 2. Reject non-date types
        for bad_date in ("2026-07-02", 20260702, None, 123.45):
            with pytest.raises(ValueError, match="Must be a datetime.date instance"):
                ledger.advance_trading_session(bad_date)

        # 3. Accept valid datetime.date
        valid_day1 = date(2026, 7, 2)
        ledger.advance_trading_session(valid_day1)
        assert ledger.active_trading_date == valid_day1

        # 4. Same-date call is idempotent (no-op, preserves date and filled risk)
        ledger.same_day_risk_filled = 500.0
        ledger.advance_trading_session(valid_day1)
        assert ledger.active_trading_date == valid_day1
        assert ledger.same_day_risk_filled == 500.0

        # 5. Non-regressive date check preserved
        with pytest.raises(ValueError, match="Cannot regress trading session date"):
            ledger.advance_trading_session(date(2026, 7, 1))

        # 6. Valid future date advances and resets filled risk
        valid_day2 = date(2026, 7, 3)
        ledger.advance_trading_session(valid_day2)
        assert ledger.active_trading_date == valid_day2
        assert ledger.same_day_risk_filled == 0.0


# =============================================================================
# Issue 3: Broker Fill Validation and Idempotency
# =============================================================================

class TestBrokerFillValidationAndIdempotency:
    """Verifies strict input validation and atomic event recording in on_fill()."""

    def test_invalid_event_retry_succeeds(self):
        """An invalid fill event raises error, does NOT consume event_id, and allows retry with valid parameters."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="RELIANCE", sim_entry=2500.0, stop_loss=2380.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = res[0].order_slip
        initial_free = ledger.free_cash
        initial_version = ledger.version

        # 1. Attempt invalid fill (negative price) with event_id="evt_retry_1"
        with pytest.raises(ValueError, match="Invalid fill_price"):
            ledger.on_fill(slip.order_id, fill_shares=10, fill_price=-2500.0, actual_fees=30.0, event_id="evt_retry_1")

        # Verify event_id was NOT recorded and ledger was untouched
        assert "evt_retry_1" not in ledger.processed_event_ids
        assert ledger.free_cash == initial_free
        assert ledger.version == initial_version
        assert "RELIANCE" not in ledger.positions

        # 2. Retry with valid parameters under the SAME event_id="evt_retry_1"
        ledger.on_fill(slip.order_id, fill_shares=10, fill_price=2500.0, actual_fees=30.0, event_id="evt_retry_1")

        # Must succeed and now record event_id
        assert "evt_retry_1" in ledger.processed_event_ids
        assert "RELIANCE" in ledger.positions
        assert ledger.positions["RELIANCE"].shares == 10
        assert ledger.version == initial_version + 1

    def test_duplicate_valid_event_idempotent(self):
        """A valid fill processed once must silently ignore subsequent identical duplicate events."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="TCS", sim_entry=3500.0, stop_loss=3325.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = res[0].order_slip

        # First valid execution
        ledger.on_fill(slip.order_id, fill_shares=5, fill_price=3500.0, actual_fees=20.0, event_id="dup_valid_1")
        free_after_first = ledger.free_cash
        version_after_first = ledger.version
        shares_after_first = ledger.positions["TCS"].shares

        # Duplicate event replay
        ledger.on_fill(slip.order_id, fill_shares=5, fill_price=3500.0, actual_fees=20.0, event_id="dup_valid_1")

        # Invariants: no double-debit, no double-share credit, version unchanged
        assert ledger.free_cash == free_after_first
        assert ledger.version == version_after_first
        assert ledger.positions["TCS"].shares == shares_after_first

    def test_zero_or_negative_fill_shares_rejected(self):
        """fill_shares <= 0 or non-integer types are rejected fail-closed."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="INFY", sim_entry=1500.0, stop_loss=1420.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = res[0].order_slip

        for bad_shares in (0, -5, 2.5, "10", True):
            with pytest.raises(ValueError, match="Invalid fill_shares"):
                ledger.on_fill(slip.order_id, fill_shares=bad_shares, fill_price=1500.0, actual_fees=10.0, event_id=f"bad_sh_{bad_shares}")
            assert f"bad_sh_{bad_shares}" not in ledger.processed_event_ids

    def test_nan_inf_fill_price_rejected(self):
        """Non-finite or negative fill_price is rejected fail-closed."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="INFY", sim_entry=1500.0, stop_loss=1420.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = res[0].order_slip

        for bad_price in (float("nan"), float("inf"), float("-inf"), 0.0, -100.0, False):
            with pytest.raises(ValueError, match="Invalid fill_price"):
                ledger.on_fill(slip.order_id, fill_shares=5, fill_price=bad_price, actual_fees=10.0, event_id=f"bad_px_{bad_price}")
            assert f"bad_px_{bad_price}" not in ledger.processed_event_ids

    def test_nan_inf_negative_fees_rejected(self):
        """Non-finite or negative actual_fees is rejected fail-closed."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="INFY", sim_entry=1500.0, stop_loss=1420.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = res[0].order_slip

        for bad_fees in (float("nan"), float("inf"), float("-inf"), -5.0, False):
            with pytest.raises(ValueError, match="Invalid actual_fees"):
                ledger.on_fill(slip.order_id, fill_shares=5, fill_price=1500.0, actual_fees=bad_fees, event_id=f"bad_fee_{bad_fees}")
            assert f"bad_fee_{bad_fees}" not in ledger.processed_event_ids

    def test_overfill_rejected(self):
        """Fill quantity exceeding pending remaining shares is rejected fail-closed."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="LT", sim_entry=3500.0, stop_loss=3325.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = res[0].order_slip
        total_shares = slip.shares

        # Attempt to fill total_shares + 1
        with pytest.raises(ValueError, match="exceeds remaining pending shares"):
            ledger.on_fill(slip.order_id, fill_shares=total_shares + 1, fill_price=3500.0, actual_fees=20.0, event_id="overfill_1")
        assert "overfill_1" not in ledger.processed_event_ids

        # Partial fill succeeds
        half = total_shares // 2
        ledger.on_fill(slip.order_id, fill_shares=half, fill_price=3500.0, actual_fees=10.0, event_id="half_fill")

        # Attempt to fill remaining + 1
        rem = total_shares - half
        with pytest.raises(ValueError, match="exceeds remaining pending shares"):
            ledger.on_fill(slip.order_id, fill_shares=rem + 1, fill_price=3500.0, actual_fees=10.0, event_id="overfill_2")
        assert "overfill_2" not in ledger.processed_event_ids

    def test_unfillable_order_status_rejected(self):
        """Attempting to fill an order in non-fillable status (FILLED or CANCELLED) is rejected."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="WIPRO", sim_entry=400.0, stop_loss=380.0)
        res = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = res[0].order_slip

        # 1. Full fill
        ledger.on_fill(slip.order_id, fill_shares=slip.shares, fill_price=400.0, actual_fees=10.0, event_id="fill_all")
        assert ledger.pending_orders[slip.order_id].status == OrderStatus.FILLED

        # Attempt fill on already FILLED order
        with pytest.raises(ValueError, match="is in non-fillable status"):
            ledger.on_fill(slip.order_id, fill_shares=1, fill_price=400.0, actual_fees=1.0, event_id="fill_after_filled")
        assert "fill_after_filled" not in ledger.processed_event_ids

        # 2. Cancelled order
        cand2 = MockCandidate(symbol="HCLTECH", sim_entry=1200.0, stop_loss=1140.0)
        res2 = allocate_candidates_batch([cand2], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip2 = res2[0].order_slip
        ledger.on_cancellation(slip2.order_id, reason="USER_CANCELLED")
        assert ledger.pending_orders[slip2.order_id].status == OrderStatus.CANCELLED

        # Attempt fill on CANCELLED order
        with pytest.raises(ValueError, match="is in non-fillable status"):
            ledger.on_fill(slip2.order_id, fill_shares=1, fill_price=1200.0, actual_fees=1.0, event_id="fill_after_cancel")
        assert "fill_after_cancel" not in ledger.processed_event_ids


# =============================================================================
# Issue 4: Pending Order Serialization, Persistence & Recovery
# =============================================================================

class TestLedgerRecoveryAndPendingOrders:
    """Verifies complete serialization, persistence, and restoration of pending orders in PortfolioLedger."""

    def test_partially_filled_order_recovery_and_completion(self):
        """
        Regression test:
        1. Create a ledger with an approved pending order.
        2. Partially fill it.
        3. Serialize and restore via to_dict() and from_dict().
        4. Verify pending order, remaining shares, status, reserved cash, pending heat, and daily pending risk.
        5. Complete the remaining fill after recovery.
        6. Verify accounting invariants and event idempotency.
        """
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(
            symbol="TCS",
            sim_entry=3500.0,
            stop_loss=3360.0,
            sector="Technology",
            industry="IT Services",
        )
        # Allocate candidate on Day 1
        results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        assert len(results) == 1
        assert results[0].is_approved
        slip = results[0].order_slip
        order_id = slip.order_id
        total_shares = slip.shares
        assert total_shares >= 10

        # Step 2: Partially fill the order (fill 40% of shares)
        partial_shares = total_shares // 2
        fill_price_1 = 3495.0  # Slightly favorable execution
        fill_fees_1 = 35.50
        event_id_1 = "evt_fill_tcs_part1"

        ledger.on_fill(
            order_id=order_id,
            fill_shares=partial_shares,
            fill_price=fill_price_1,
            actual_fees=fill_fees_1,
            event_id=event_id_1,
        )

        # Verify pre-recovery state
        po = ledger.pending_orders[order_id]
        assert po.status == OrderStatus.PARTIALLY_FILLED
        assert po.filled_shares == partial_shares
        assert po.remaining_shares == total_shares - partial_shares
        assert math.isclose(po.filled_weighted_price, fill_price_1, abs_tol=1e-5)
        assert math.isclose(po.actual_entry_fees, fill_fees_1, abs_tol=1e-5)
        pre_reserved = ledger.reserved_cash
        pre_free = ledger.free_cash
        pre_pending_heat = ledger.pending_heat_rupees
        pre_same_day_pending = ledger.same_day_risk_pending
        pre_same_day_filled = ledger.same_day_risk_filled

        # Step 3: Serialize and restore via to_dict() and from_dict()
        serialized = ledger.to_dict()
        recovered = PortfolioLedger.from_dict(serialized, config=cfg)

        # Step 4: Verify recovered pending order, remaining shares, status, reserved cash, pending heat, daily pending risk
        assert order_id in recovered.pending_orders
        rec_po = recovered.pending_orders[order_id]
        assert rec_po.order_slip.order_id == slip.order_id
        assert rec_po.order_slip.symbol == "TCS"
        assert rec_po.status == OrderStatus.PARTIALLY_FILLED
        assert rec_po.filled_shares == partial_shares
        assert rec_po.remaining_shares == total_shares - partial_shares
        assert math.isclose(rec_po.filled_weighted_price, fill_price_1, abs_tol=1e-5)
        assert math.isclose(rec_po.actual_entry_fees, fill_fees_1, abs_tol=1e-5)

        # Verify financial metrics and risk reservations
        assert math.isclose(recovered.reserved_cash, pre_reserved, abs_tol=1e-5)
        assert math.isclose(recovered.free_cash, pre_free, abs_tol=1e-5)
        assert math.isclose(recovered.pending_heat_rupees, pre_pending_heat, abs_tol=1e-5)
        assert math.isclose(recovered.same_day_risk_pending, pre_same_day_pending, abs_tol=1e-5)
        assert math.isclose(recovered.same_day_risk_filled, pre_same_day_filled, abs_tol=1e-5)
        assert recovered.total_pending_orders == 1
        assert recovered.total_active_positions == 1
        assert recovered.total_committed_slots == 1

        # Check exposure metrics
        rem_shares = total_shares - partial_shares
        expected_stock_exp = (partial_shares * fill_price_1) + (rem_shares * slip.reservation_price)
        assert math.isclose(recovered.get_committed_stock_exposure("TCS"), expected_stock_exp, abs_tol=1e-4)
        assert math.isclose(recovered.get_committed_gross_exposure(), expected_stock_exp, abs_tol=1e-4)

        # Step 5: Complete the remaining fill on the recovered ledger
        event_id_2 = "evt_fill_tcs_part2"
        fill_price_2 = 3500.0
        fill_fees_2 = 45.00

        recovered.on_fill(
            order_id=order_id,
            fill_shares=rem_shares,
            fill_price=fill_price_2,
            actual_fees=fill_fees_2,
            event_id=event_id_2,
        )

        # Step 6: Verify completion state and accounting invariants
        assert rec_po.status == OrderStatus.FILLED
        assert rec_po.filled_shares == total_shares
        assert rec_po.remaining_shares == 0
        expected_weighted_price = ((partial_shares * fill_price_1) + (rem_shares * fill_price_2)) / total_shares
        assert math.isclose(rec_po.filled_weighted_price, expected_weighted_price, abs_tol=1e-5)
        assert math.isclose(rec_po.actual_entry_fees, fill_fees_1 + fill_fees_2, abs_tol=1e-5)

        # Position holds total shares with weighted entry price
        pos = recovered.positions["TCS"]
        assert pos.shares == total_shares
        assert math.isclose(pos.entry_price, expected_weighted_price, abs_tol=1e-5)
        assert math.isclose(pos.entry_fees, fill_fees_1 + fill_fees_2, abs_tol=1e-5)

        # Reserved cash and pending heat cleanly resolved to zero
        assert math.isclose(recovered.reserved_cash, 0.0, abs_tol=1e-5)
        assert math.isclose(recovered.pending_heat_rupees, 0.0, abs_tol=1e-5)
        assert recovered.total_pending_orders == 0
        assert recovered.total_active_positions == 1

        # Universal Accounting Identity: Total Equity == Free Cash + Reserved Cash + Market Value
        expected_equity = recovered.free_cash + recovered.reserved_cash + pos.market_value
        assert math.isclose(recovered.total_equity, expected_equity, abs_tol=1e-5)

        # Event Idempotency: Retrying event_id_2 must be a complete no-op
        state_before_dup = recovered.to_dict()
        recovered.on_fill(
            order_id=order_id,
            fill_shares=rem_shares,
            fill_price=fill_price_2,
            actual_fees=fill_fees_2,
            event_id=event_id_2,
        )
        assert recovered.to_dict() == state_before_dup

    def test_unfilled_pending_order_recovery_and_execution(self):
        """Recovery of an entirely unfilled pending order preserves all order attributes and permits subsequent fill."""
        cfg = DEFAULT_RISK_CONFIG
        ledger = PortfolioLedger(initial_cash=500000.0, config=cfg)
        cand = MockCandidate(symbol="HDFCBANK", sim_entry=1600.0, stop_loss=1520.0, sector="Financials", industry="Banks")
        results = allocate_candidates_batch([cand], MarketRegime.CONFIRMED_UPTREND, ledger, cfg, date(2026, 7, 2))
        slip = results[0].order_slip
        order_id = slip.order_id

        # Verify initial unfilled pending order
        assert ledger.total_pending_orders == 1
        assert ledger.total_active_positions == 0
        assert ledger.total_committed_slots == 1
        initial_reserved = ledger.reserved_cash
        initial_pending_heat = ledger.pending_heat_rupees

        # Serialize & restore
        serialized = ledger.to_dict()
        recovered = PortfolioLedger.from_dict(serialized, config=cfg)

        # Verify restored unfilled order
        assert order_id in recovered.pending_orders
        rec_order = recovered.pending_orders[order_id]
        assert rec_order.status == OrderStatus.APPROVED
        assert rec_order.filled_shares == 0
        assert rec_order.remaining_shares == slip.shares
        assert rec_order.filled_weighted_price == 0.0
        assert rec_order.actual_entry_fees == 0.0
        assert math.isclose(recovered.reserved_cash, initial_reserved, abs_tol=1e-5)
        assert math.isclose(recovered.pending_heat_rupees, initial_pending_heat, abs_tol=1e-5)
        assert recovered.total_pending_orders == 1
        assert recovered.total_active_positions == 0
        assert recovered.total_committed_slots == 1

        # Execute complete fill on recovered ledger
        event_id = "evt_fill_hdfc_full"
        recovered.on_fill(
            order_id=order_id,
            fill_shares=slip.shares,
            fill_price=1600.0,
            actual_fees=45.0,
            event_id=event_id,
        )

        assert rec_order.status == OrderStatus.FILLED
        assert rec_order.filled_shares == slip.shares
        assert rec_order.remaining_shares == 0
        assert "HDFCBANK" in recovered.positions
        assert recovered.positions["HDFCBANK"].shares == slip.shares
        assert math.isclose(recovered.reserved_cash, 0.0, abs_tol=1e-5)
        assert math.isclose(recovered.pending_heat_rupees, 0.0, abs_tol=1e-5)
        assert recovered.total_pending_orders == 0
        assert recovered.total_active_positions == 1

        # Invariant check
        expected_equity = recovered.free_cash + recovered.positions["HDFCBANK"].market_value
        assert math.isclose(recovered.total_equity, expected_equity, abs_tol=1e-5)
