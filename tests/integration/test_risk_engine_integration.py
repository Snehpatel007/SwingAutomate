"""Integration Tests for Milestone 6: Risk Budgeting, Market Regime Perception, and Sizing Engine.

Verifies end-to-end integration between:
1. Milestone 5 ScoringEngine (BUY_ELIGIBLE ScoredCandidates with PricingGeometry & EligibilityReport)
2. Milestone 6 RiskEngine (Regime Perception, Multi-Ceiling Sizing, Portfolio Ledger, and Order Slip Generation)
3. Full Execution Lifecycle: Order Slip -> Partial Fill -> Full Fill -> Breakeven Ratchet -> Exit
"""

from datetime import date, datetime
import pytest

from swing_automate.scoring_engine.engine import ScoringEngine
from swing_automate.scoring_engine.models import EligibilityStatus
from swing_automate.setup_engine.models import SetupQualityTier, SetupPatternType
from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from tests.integration.test_scoring_engine_integration import create_mock_candidate_inputs

from swing_automate.risk_engine.config import DEFAULT_RISK_CONFIG, RiskConfig
from swing_automate.risk_engine.engine import RiskEngine
from swing_automate.risk_engine.fee_model import (
    calculate_entry_cost_breakeven,
    calculate_gross_breakeven,
    calculate_net_breakeven,
    calculate_round_trip_pnl,
    estimate_buy_fees,
    estimate_sell_fees,
)
from swing_automate.risk_engine.models import (
    BenchmarkData,
    BenchmarkPosture,
    BreadthData,
    FTDPhase,
    FTDStatus,
    MarketRegime,
    OrderLifecycleEvent,
    OrderStatus,
    OrderType,
)


class TestRiskEngineIntegration:
    """Verifies end-to-end integration of M5 ScoredCandidates into M6 RiskEngine."""

    def test_m5_buy_eligible_candidate_allocated_into_order_slip(self):
        """End-to-end: M5 BUY_ELIGIBLE ScoredCandidate -> M6 RiskEngine allocation."""
        # 1. Generate real M5 candidate
        inputs = create_mock_candidate_inputs(
            symbol="RELIANCE",
            pivot=2500.0,
            stop_ref=2380.0,
            close=2500.0,
            adto=10.0,
            tier=SetupQualityTier.EXEMPLARY,
        )
        scored_cand = ScoringEngine.evaluate_candidate(**inputs)
        assert scored_cand.eligibility.status == EligibilityStatus.BUY_ELIGIBLE

        # 2. Allocate through M6 RiskEngine
        cfg = DEFAULT_RISK_CONFIG
        engine = RiskEngine(config=cfg)
        eval_date = date(2026, 7, 2)

        results = engine.allocate_candidates([scored_cand], MarketRegime.CONFIRMED_UPTREND, eval_date)
        assert len(results) == 1
        res = results[0]

        assert res.is_approved
        assert res.order_slip is not None
        assert res.order_slip.symbol == "RELIANCE"
        assert res.order_slip.setup_id == scored_cand.setup.setup_id
        assert res.order_slip.shares > 0
        assert res.order_slip.limit_price == scored_cand.pricing.sim_entry
        assert res.order_slip.reservation_price == scored_cand.pricing.sim_entry
        assert res.order_slip.structural_stop == scored_cand.pricing.stop_loss
        assert res.order_slip.active_stop == scored_cand.pricing.stop_loss

        # Verify fee-inclusive cash reservation in ledger
        assert engine.ledger.reserved_cash == res.order_slip.reserved_cash_total
        assert engine.ledger.free_cash == cfg.total_equity_capital - res.order_slip.reserved_cash_total
        assert engine.ledger.total_equity == cfg.total_equity_capital

    def test_m5_multi_candidate_batch_ranking_and_clamping(self):
        """Batch of multiple M5 candidates: sorted by sort_key, sequentially sized against limits."""
        inputs_rel = create_mock_candidate_inputs(symbol="RELIANCE", pivot=2500.0, stop_ref=2380.0, close=2500.0, adto=10.0)
        inputs_tcs = create_mock_candidate_inputs(symbol="TCS", pivot=3500.0, stop_ref=3325.0, close=3500.0, adto=10.0)
        inputs_infy = create_mock_candidate_inputs(symbol="INFY", pivot=1500.0, stop_ref=1420.0, close=1500.0, adto=10.0)

        c_rel = ScoringEngine.evaluate_candidate(**inputs_rel)
        c_tcs = ScoringEngine.evaluate_candidate(**inputs_tcs)
        c_infy = ScoringEngine.evaluate_candidate(**inputs_infy)

        candidates = [c_infy, c_rel, c_tcs]
        cfg = DEFAULT_RISK_CONFIG
        engine = RiskEngine(config=cfg)
        eval_date = date(2026, 7, 2)

        results = engine.allocate_candidates(candidates, MarketRegime.CONFIRMED_UPTREND, eval_date)
        assert len(results) == 3

        approved = [r for r in results if r.is_approved]
        assert len(approved) >= 2
        # Verify cumulative heat within daily and total heat caps
        total_planned_heat = sum(r.order_slip.planned_risk_rupees for r in approved)
        max_daily_risk = cfg.total_equity_capital * (cfg.daily_risk_confirmed_uptrend / 100.0)
        assert total_planned_heat <= max_daily_risk

    def test_m5_rejected_and_watchlist_candidates_filtered(self):
        """Candidates not BUY_ELIGIBLE (WATCHLIST_ONLY or REJECTED) are rejected by M6."""
        # Thin liquidity -> WATCHLIST_ONLY
        inputs_thin = create_mock_candidate_inputs(symbol="MIDCAP", pivot=100.0, stop_ref=95.0, close=100.0, adto=1.20)
        c_thin = ScoringEngine.evaluate_candidate(**inputs_thin)
        assert c_thin.eligibility.status == EligibilityStatus.WATCHLIST_ONLY

        # Excessive risk -> REJECTED
        inputs_high_risk = create_mock_candidate_inputs(symbol="HIGH_RISK", pivot=100.0, stop_ref=85.0, close=100.0, adto=5.0)
        c_high_risk = ScoringEngine.evaluate_candidate(**inputs_high_risk)
        assert c_high_risk.eligibility.status == EligibilityStatus.REJECTED

        cfg = DEFAULT_RISK_CONFIG
        engine = RiskEngine(config=cfg)
        eval_date = date(2026, 7, 2)

        results = engine.allocate_candidates([c_thin, c_high_risk], MarketRegime.CONFIRMED_UPTREND, eval_date)
        assert len(results) == 2
        assert not results[0].is_approved
        assert "INELIGIBLE" in (results[0].rejection_reason or "")
        assert not results[1].is_approved
        assert "INELIGIBLE" in (results[1].rejection_reason or "")

    def test_full_execution_lifecycle_and_accounting_reconciliation(self):
        """Full lifecycle: Allocation -> OrderSlip -> Partial Fill -> Full Fill -> Ratchet -> Exit."""
        inputs = create_mock_candidate_inputs(symbol="TITAN", pivot=2500.0, stop_ref=2380.0, close=2500.0, adto=10.0)
        cand = ScoringEngine.evaluate_candidate(**inputs)

        cfg = DEFAULT_RISK_CONFIG
        engine = RiskEngine(config=cfg)
        ledger = engine.ledger
        eval_date = date(2026, 7, 2)

        # 1. Allocation
        results = engine.allocate_candidates([cand], MarketRegime.CONFIRMED_UPTREND, eval_date)
        assert results[0].is_approved
        slip = results[0].order_slip
        total_shares = slip.shares

        # 2. Broker Acknowledgement
        ledger.on_broker_submitted(slip.order_id)
        assert ledger.pending_orders[slip.order_id].status == OrderStatus.SUBMITTED_PENDING

        # 3. Partial Fill (50%)
        half_shares = total_shares // 2
        fill_price_1 = slip.reservation_price
        est_fees_half = estimate_buy_fees(half_shares, fill_price_1, cfg)
        ledger.on_fill(slip.order_id, half_shares, fill_price_1, est_fees_half, event_id="fill_1")

        assert "TITAN" in ledger.positions
        pos = ledger.positions["TITAN"]
        assert pos.shares == half_shares
        assert ledger.pending_orders[slip.order_id].status == OrderStatus.PARTIALLY_FILLED

        # 4. Full Fill (Remaining 50%)
        rem_shares = total_shares - half_shares
        est_fees_rem = estimate_buy_fees(rem_shares, fill_price_1, cfg)
        ledger.on_fill(slip.order_id, rem_shares, fill_price_1, est_fees_rem, event_id="fill_2")

        assert pos.shares == total_shares
        assert ledger.pending_orders[slip.order_id].status == OrderStatus.FILLED
        assert ledger.reserved_cash == 0.0

        # Equity must equal initial equity minus exact total fees
        total_entry_fees = est_fees_half + est_fees_rem
        assert round(ledger.total_equity, 2) == round(cfg.total_equity_capital - total_entry_fees, 2)

        # 5. Stop Ratchet to Net Round-Trip Breakeven
        s_net_be = calculate_net_breakeven(pos.entry_price, pos.shares, cfg)
        ledger.on_stop_loss_ratcheted("TITAN", s_net_be)
        assert pos.active_stop == s_net_be
        # Ratchet to or above net breakeven extinguishes open heat
        assert pos.open_heat_rupees == 0.0

        # 6. Exit at Net Breakeven Stop
        pnl = calculate_round_trip_pnl(pos.entry_price, s_net_be, pos.shares, cfg)
        assert pnl["net_pnl"] >= 0.0  # Zero net loss invariant

        exit_fees = estimate_sell_fees(pos.shares, s_net_be, cfg)
        ledger.on_position_closed("TITAN", exit_price=s_net_be, exit_fees=exit_fees)

        assert "TITAN" not in ledger.positions
        assert len(ledger.positions) == 0
        assert ledger.reserved_cash == 0.0
        # Final Free Cash = Final Total Equity = Initial - Total Fees + Gross Gains >= Initial
        assert ledger.free_cash >= cfg.total_equity_capital

    def test_expired_order_cleanly_releases_cash_and_heat(self):
        """Cancelled or expired order slip cleanly unlocks quarantined cash and planned heat."""
        inputs = create_mock_candidate_inputs(symbol="HDFC", pivot=1600.0, stop_ref=1520.0, close=1600.0, adto=10.0)
        cand = ScoringEngine.evaluate_candidate(**inputs)

        cfg = DEFAULT_RISK_CONFIG
        engine = RiskEngine(config=cfg)
        ledger = engine.ledger
        eval_date = date(2026, 7, 2)

        results = engine.allocate_candidates([cand], MarketRegime.CONFIRMED_UPTREND, eval_date)
        slip = results[0].order_slip

        assert ledger.reserved_cash > 0.0
        assert ledger.pending_heat_rupees > 0.0

        # Cancel unexecuted order
        ledger.on_cancellation(slip.order_id, reason="MARKET_SESSION_END")
        assert ledger.pending_orders[slip.order_id].status == OrderStatus.CANCELLED
        assert ledger.reserved_cash == 0.0
        assert ledger.pending_heat_rupees == 0.0
        assert ledger.free_cash == cfg.total_equity_capital
        assert ledger.total_equity == cfg.total_equity_capital
