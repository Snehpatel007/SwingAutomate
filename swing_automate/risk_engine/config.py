"""Authoritative configuration dataclass and hash integrity for Milestone 6: Risk, Regime, and Sizing."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict


@dataclass(frozen=True)
class RiskConfig:
    """Authoritative frozen configuration for Milestone 6 Risk, Regime, and Sizing."""

    # Portfolio Base Capital
    total_equity_capital: float = 500000.0

    # Regime-Specific Max Portfolio Heat Caps (as % of Total Equity)
    heat_cap_confirmed_uptrend: float = 2.50
    heat_cap_uptrend_under_pressure: float = 1.50
    heat_cap_rally_attempt: float = 0.75
    heat_cap_market_in_correction: float = 0.00
    heat_cap_defensive_preservation: float = 0.00

    # Regime-Specific Base Trade Risk (as % of Total Equity)
    base_trade_risk_confirmed_uptrend: float = 0.50
    base_trade_risk_uptrend_under_pressure: float = 0.30
    base_trade_risk_rally_attempt: float = 0.25
    base_trade_risk_market_in_correction: float = 0.00
    base_trade_risk_defensive_preservation: float = 0.00

    # Regime-Specific Daily New Risk Budgets (as % of Total Equity)
    daily_risk_confirmed_uptrend: float = 1.20
    daily_risk_uptrend_under_pressure: float = 0.60
    daily_risk_rally_attempt: float = 0.25
    daily_risk_market_in_correction: float = 0.00
    daily_risk_defensive_preservation: float = 0.00

    # Regime-Specific Max Concurrent Open Positions
    max_positions_confirmed_uptrend: int = 8
    max_positions_uptrend_under_pressure: int = 4
    max_positions_rally_attempt: int = 2
    max_positions_market_in_correction: int = 0
    max_positions_defensive_preservation: int = 0

    # Regime-Specific Max Gross Exposure Caps (as % of Total Equity)
    gross_exposure_confirmed_uptrend: float = 100.0
    gross_exposure_uptrend_under_pressure: float = 50.0
    gross_exposure_rally_attempt: float = 25.0
    gross_exposure_market_in_correction: float = 0.0
    gross_exposure_defensive_preservation: float = 0.0

    # Regime-Specific Minimum Cash Reserves (as % of Total Equity)
    cash_reserve_confirmed_uptrend: float = 0.0
    cash_reserve_uptrend_under_pressure: float = 50.0
    cash_reserve_rally_attempt: float = 75.0
    cash_reserve_market_in_correction: float = 100.0
    cash_reserve_defensive_preservation: float = 100.0

    # Capital Allocation Limits
    max_single_stock_capital_pct: float = 15.0
    max_single_stock_exceptional_pct: float = 20.0
    max_sector_capital_pct: float = 25.0
    max_industry_cluster_positions: int = 2
    max_adto_participation_pct: float = 1.0

    # Multipliers for Candidate Sizing
    multiplier_tier_exemplary: float = 1.00
    multiplier_tier_acceptable: float = 0.85
    multiplier_tier_marginal: float = 0.00

    multiplier_stage_1: float = 1.00
    multiplier_stage_2: float = 1.00
    multiplier_stage_3: float = 0.75
    multiplier_stage_4: float = 0.00

    # Order Execution Parameters
    max_marketable_slippage_pct: float = 1.50

    # FTD Lifecycle & Trend Parameters
    ftd_min_session: int = 4
    ftd_max_session: int = 7
    ftd_min_gain_pct: float = 1.20
    ftd_expiry_sessions: int = 25
    ftd_maturity_consecutive_sessions: int = 10

    # Moving Average Periods
    ma_fast_period: int = 20
    ma_intermediate_period: int = 50
    ma_slow_period: int = 200

    # Rally Day 1 Parameters
    rally_day1_min_close_range_ratio: float = 0.50

    # Distribution Day Thresholds
    dd_lookback_sessions: int = 25
    dd_decline_threshold_pct: float = 0.20
    dd_rebound_invalidation_pct: float = 5.00
    dd_pressure_threshold: int = 4
    dd_defensive_threshold: int = 6

    # Breadth Thresholds & Validity Quorums
    breadth_healthy_pct: float = 50.0
    breadth_weak_pct: float = 40.0
    breadth_collapse_pct: float = 35.0
    min_breadth_active_constituents: int = 450
    min_breadth_valid_sma20: int = 450
    min_breadth_valid_sma50: int = 425
    min_breadth_valid_sma200: int = 400

    # Circuit Clearance & Trade Lifecycle
    circuit_clearance_threshold_pct: float = 3.0
    min_benchmark_history_sessions: int = 200
    trailing_stop_breakeven_r_multiple: float = 2.0

    # Statutory Fee Schedule Parameters (Zerodha NSE Equity Delivery & Current Rates, Blocker 3)
    brokerage_delivery_pct: float = 0.0          # Zerodha ₹0 equity delivery brokerage
    brokerage_delivery_max: float = 0.0          # Zerodha ₹0 equity delivery brokerage
    stt_delivery_buy_pct: float = 0.10           # Statutory STT (0.10% on buy delivery)
    stt_delivery_sell_pct: float = 0.10          # Statutory STT (0.10% on sell delivery)
    stamp_duty_buy_pct: float = 0.015            # Statutory Stamp Duty (0.015%, Buy-side only)
    exchange_turnover_fee_pct: float = 0.00307   # Current Zerodha-listed NSE Turnover Fee (0.00307%)
    sebi_turnover_fee_pct: float = 0.0001        # Statutory SEBI Turnover Fee (0.0001%)
    gst_rate_pct: float = 18.0                   # Statutory GST (18.0% on Exchange + SEBI + DP charges)
    depository_dp_charge_base: float = 13.00     # Zerodha DP charge base (₹13.00/scrip on sell)

    def __post_init__(self) -> None:
        """Validates configuration parameters for mathematical sanity."""
        if self.total_equity_capital <= 0.0 or not math.isfinite(self.total_equity_capital):
            raise ValueError("total_equity_capital must be positive and finite")
        if self.exchange_turnover_fee_pct <= 0.0 or not math.isfinite(self.exchange_turnover_fee_pct):
            raise ValueError("exchange_turnover_fee_pct must be positive and finite")

    @property
    def buy_turnover_linear_rate(self) -> float:
        """Exact linear buy-side statutory rate (STT + Stamp + 1.18 * (NSE + SEBI + Brokerage))."""
        gst_factor = 1.0 + (self.gst_rate_pct / 100.0)
        stt = self.stt_delivery_buy_pct / 100.0
        stamp = self.stamp_duty_buy_pct / 100.0
        exch = self.exchange_turnover_fee_pct / 100.0
        sebi = self.sebi_turnover_fee_pct / 100.0
        broker_pct = self.brokerage_delivery_pct / 100.0
        return stt + stamp + gst_factor * (exch + sebi + broker_pct)

    @property
    def sell_turnover_linear_rate(self) -> float:
        """Exact linear sell-side statutory rate (STT + 1.18 * (NSE + SEBI + Brokerage))."""
        gst_factor = 1.0 + (self.gst_rate_pct / 100.0)
        stt = self.stt_delivery_sell_pct / 100.0
        exch = self.exchange_turnover_fee_pct / 100.0
        sebi = self.sebi_turnover_fee_pct / 100.0
        broker_pct = self.brokerage_delivery_pct / 100.0
        return stt + gst_factor * (exch + sebi + broker_pct)

    @property
    def exit_fixed_charges(self) -> float:
        """Fixed charges on exit: DP charge base + 18% GST (Brokerage is ₹0)."""
        gst_factor = 1.0 + (self.gst_rate_pct / 100.0)
        return self.depository_dp_charge_base * gst_factor

    def compute_content_hash(self) -> str:
        """Deterministic SHA-256 hash of all configuration fields."""
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


DEFAULT_RISK_CONFIG = RiskConfig()
DEFAULT_RISK_CONFIG_HASH = DEFAULT_RISK_CONFIG.compute_content_hash()

