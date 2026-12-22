"""Statutory fee model and exact round-trip breakeven formulation for Indian equity delivery (Zerodha NSE)."""

from __future__ import annotations

import math
from typing import Any, Dict

from swing_automate.risk_engine.config import RiskConfig


def estimate_buy_fees(shares: int, price: float, config: RiskConfig) -> float:
    """
    Computes exact statutory buy-side charges for cash quarantining (Zerodha Delivery).
    Charges include:
    - Brokerage: ₹0
    - STT: 0.10%
    - NSE exchange turnover fee: 0.00307%
    - SEBI turnover fee: 0.00010%
    - Stamp Duty: 0.015%
    - GST: 18.0% on (Brokerage + Exchange + SEBI)
    """
    turnover = shares * price
    brokerage = min(config.brokerage_delivery_max, (config.brokerage_delivery_pct / 100.0) * turnover)
    stt = (config.stt_delivery_buy_pct / 100.0) * turnover
    exch = (config.exchange_turnover_fee_pct / 100.0) * turnover
    sebi = (config.sebi_turnover_fee_pct / 100.0) * turnover
    stamp = (config.stamp_duty_buy_pct / 100.0) * turnover
    gst = (config.gst_rate_pct / 100.0) * (brokerage + exch + sebi)
    return brokerage + stt + exch + sebi + stamp + gst


def estimate_sell_fees(shares: int, price: float, config: RiskConfig) -> float:
    """
    Computes exact statutory and depository sell-side charges at a given exit price.
    Charges include:
    - Brokerage: ₹0
    - STT: 0.10%
    - NSE exchange turnover fee: 0.00307%
    - SEBI turnover fee: 0.00010%
    - GST: 18.0% on (Brokerage + Exchange + SEBI)
    - DP Charges: ₹13.00 + 18% GST = ₹15.34 fixed per scrip
    """
    turnover = shares * price
    brokerage = min(config.brokerage_delivery_max, (config.brokerage_delivery_pct / 100.0) * turnover)
    stt = (config.stt_delivery_sell_pct / 100.0) * turnover
    exch = (config.exchange_turnover_fee_pct / 100.0) * turnover
    sebi = (config.sebi_turnover_fee_pct / 100.0) * turnover
    gst_turnover = (config.gst_rate_pct / 100.0) * (brokerage + exch + sebi)
    dp_charge_total = config.exit_fixed_charges
    return brokerage + stt + exch + sebi + gst_turnover + dp_charge_total


def calculate_gross_breakeven(entry_price: float) -> float:
    """Gross Breakeven stop: S_gross_be = P_entry."""
    return float(entry_price)


def calculate_entry_cost_breakeven(entry_price: float, config: RiskConfig, tick_size: float = 0.05) -> float:
    """
    Entry-Cost Breakeven stop: S_entry_be = ceil(P_entry * (1 + alpha_turnover_buy))_tick.
    At this level, gross profit covers buy-side fees, resetting structural stop heat to 0.0%.
    """
    raw_price = entry_price * (1.0 + config.buy_turnover_linear_rate)
    return math.ceil(round(raw_price / tick_size, 9)) * tick_size


def calculate_net_breakeven(entry_price: float, shares: int, config: RiskConfig, tick_size: float = 0.05) -> float:
    """
    Mathematically exact net round-trip breakeven stop:
    S^* = (Q * P_entry * (1 + alpha_buy) + DP_charges) / (Q * (1 - alpha_sell))
    S_net_be = ceil(S^*)_tick.
    Guarantees Net Realized P&L >= 0.00 after all buy fees, sell fees, and DP charges.
    """
    if shares <= 0:
        return calculate_entry_cost_breakeven(entry_price, config, tick_size)

    total_entry_cost = (shares * entry_price) + estimate_buy_fees(shares, entry_price, config)
    numerator = total_entry_cost + config.exit_fixed_charges
    denominator = shares * (1.0 - config.sell_turnover_linear_rate)
    s_star = numerator / denominator
    return math.ceil(round(s_star / tick_size, 9)) * tick_size


def calculate_round_trip_pnl(entry_price: float, exit_price: float, shares: int, config: RiskConfig) -> Dict[str, float]:
    """Calculates complete gross and net realized P&L and itemized statutory fee breakdown."""
    buy_turnover = shares * entry_price
    sell_turnover = shares * exit_price
    buy_fees = estimate_buy_fees(shares, entry_price, config)
    sell_fees = estimate_sell_fees(shares, exit_price, config)
    gross_pnl = sell_turnover - buy_turnover
    total_fees = buy_fees + sell_fees
    net_pnl = gross_pnl - total_fees
    return {
        "buy_turnover": buy_turnover,
        "sell_turnover": sell_turnover,
        "buy_fees": buy_fees,
        "sell_fees": sell_fees,
        "total_fees": total_fees,
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl,
    }

