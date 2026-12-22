"""Unified Facade for Milestone 6: Risk Budgeting, Market Regime Perception, and Sizing Engine."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.risk_engine.config import DEFAULT_RISK_CONFIG, RiskConfig
from swing_automate.risk_engine.fee_model import (
    calculate_entry_cost_breakeven,
    calculate_gross_breakeven,
    calculate_net_breakeven,
    calculate_round_trip_pnl,
    estimate_buy_fees,
    estimate_sell_fees,
)
from swing_automate.risk_engine.ledger import (
    PortfolioLedger,
    allocate_candidates_batch,
    compute_allocation_batch_hash,
)
from swing_automate.risk_engine.market_regime import (
    classify_benchmark_state,
    classify_market_regime,
    evaluate_breadth_quorum,
)
from swing_automate.risk_engine.models import (
    AllocationResult,
    BenchmarkData,
    BenchmarkPosture,
    BreadthData,
    FTDStatus,
    MarketRegime,
    OrderSlip,
    PositionSizingResult,
)


class RiskEngine:
    """
    Main entry point for Milestone 6.
    Covers Phase 1 (Regime Perception), Phase 2 (Transactional Ledger), and Phase 3 (Multi-Ceiling Sizing).
    """

    def __init__(
        self,
        config: Optional[RiskConfig] = None,
        ledger: Optional[PortfolioLedger] = None,
        manual_ledger: Optional[PortfolioLedger] = None,
    ) -> None:
        self.config = config or DEFAULT_RISK_CONFIG
        self.ledger = ledger or PortfolioLedger(
            portfolio_id="AUTOMATED_PORTFOLIO",
            initial_cash=self.config.total_equity_capital,
            config=self.config,
        )
        self.manual_ledger = manual_ledger or PortfolioLedger(
            portfolio_id="MANUAL_PORTFOLIO",
            initial_cash=self.config.total_equity_capital,
            config=self.config,
        )

    def evaluate_regime(
        self,
        n50_data: BenchmarkData,
        n500_data: BenchmarkData,
        breadth_constituents: List[Dict[str, Any]],
        current_session: int,
    ) -> Tuple[MarketRegime, BenchmarkPosture, FTDStatus, BenchmarkPosture, FTDStatus, BreadthData]:
        """Evaluates dual benchmark postures, breadth quorums, and portfolio market regime."""
        n50_posture, n50_ftd = classify_benchmark_state(n50_data, current_session, self.config)
        n500_posture, n500_ftd = classify_benchmark_state(n500_data, current_session, self.config)
        breadth = evaluate_breadth_quorum(breadth_constituents, self.config)

        regime = classify_market_regime(
            n50_posture=n50_posture,
            n50_ftd=n50_ftd,
            n500_posture=n500_posture,
            n500_ftd=n500_ftd,
            n50_dd=n50_data.distribution_days_25,
            n500_dd=n500_data.distribution_days_25,
            breadth_50=breadth.pct_above_sma50,
            breadth_200=breadth.pct_above_sma200,
            breadth_valid=breadth.is_valid,
            config=self.config,
        )
        return regime, n50_posture, n50_ftd, n500_posture, n500_ftd, breadth

    def allocate_candidates(
        self,
        candidates: List[Any],
        regime: MarketRegime,
        evaluation_date: date,
    ) -> List[AllocationResult]:
        """Allocates a prioritized batch of M5 BUY_ELIGIBLE candidates against ledger."""
        return allocate_candidates_batch(
            candidates=candidates,
            regime=regime,
            ledger=self.ledger,
            config=self.config,
            evaluation_date=evaluation_date,
        )

    def advance_trading_session(self, new_date: date) -> None:
        """Advances active trading date on automated and manual ledgers (Issue 2)."""
        self.ledger.advance_trading_session(new_date)
        if self.manual_ledger is not None:
            self.manual_ledger.advance_trading_session(new_date)

    # Convenience pass-through methods
    def estimate_buy_fees(self, shares: int, price: float) -> float:
        return estimate_buy_fees(shares, price, self.config)

    def estimate_sell_fees(self, shares: int, price: float) -> float:
        return estimate_sell_fees(shares, price, self.config)

    def calculate_net_breakeven(self, entry_price: float, shares: int) -> float:
        return calculate_net_breakeven(entry_price, shares, self.config)

    def calculate_entry_cost_breakeven(self, entry_price: float) -> float:
        return calculate_entry_cost_breakeven(entry_price, self.config)

    def calculate_gross_breakeven(self, entry_price: float) -> float:
        return calculate_gross_breakeven(entry_price)

