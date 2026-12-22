"""Deterministic 6-ceiling position sizing engine for swing trading setups."""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

from swing_automate.risk_engine.config import RiskConfig
from swing_automate.risk_engine.fee_model import estimate_buy_fees
from swing_automate.risk_engine.models import (
    MarketRegime,
    OrderType,
    PositionSizingResult,
)


def get_candidate_attr(candidate: Any, attr_name: str, default: Any = None) -> Any:
    """Safely extracts attributes from native M5 ScoredCandidate, mock objects, or dictionaries."""
    if isinstance(candidate, dict):
        if attr_name in candidate:
            return candidate[attr_name]
        for nested in ("pricing", "setup", "score", "eligibility"):
            if nested in candidate and isinstance(candidate[nested], dict) and attr_name in candidate[nested]:
                return candidate[nested][attr_name]
        return default

    if hasattr(candidate, attr_name):
        return getattr(candidate, attr_name)

    # Check nested M5 dataclasses
    for nested in ("pricing", "setup", "score", "eligibility"):
        if hasattr(candidate, nested):
            sub_obj = getattr(candidate, nested)
            if hasattr(sub_obj, attr_name):
                return getattr(sub_obj, attr_name)

    # Specific M5 setup mapping
    if attr_name == "setup_id" and hasattr(candidate, "setup") and hasattr(candidate.setup, "setup_id"):
        return candidate.setup.setup_id
    if attr_name == "pattern_type" and hasattr(candidate, "setup") and hasattr(candidate.setup, "archetype"):
        return candidate.setup.archetype
    if attr_name == "quality_tier" and hasattr(candidate, "setup") and hasattr(candidate.setup, "quality_tier"):
        return candidate.setup.quality_tier
    if attr_name == "base_stage":
        if hasattr(candidate, "base_stage"):
            return candidate.base_stage
        if hasattr(candidate, "setup"):
            if hasattr(candidate.setup, "base_stage"):
                return candidate.setup.base_stage
            if hasattr(candidate.setup, "cycle_number"):
                return candidate.setup.cycle_number
        return default
    if attr_name == "adto_20":
        if hasattr(candidate, "adto_20"):
            return candidate.adto_20
        if hasattr(candidate, "adto_cr"):
            return candidate.adto_cr * 10000000.0
        return default
    if attr_name == "sim_entry" and hasattr(candidate, "pricing") and hasattr(candidate.pricing, "sim_entry"):
        return candidate.pricing.sim_entry
    if attr_name == "stop_loss" and hasattr(candidate, "pricing") and hasattr(candidate.pricing, "stop_loss"):
        return candidate.pricing.stop_loss
    if attr_name == "risk_pct" and hasattr(candidate, "pricing") and hasattr(candidate.pricing, "risk_pct"):
        return candidate.pricing.risk_pct
    if attr_name == "net_score" and hasattr(candidate, "score") and hasattr(candidate.score, "net_score"):
        return candidate.score.net_score
    if attr_name == "circuit_band_pct" and hasattr(candidate, "eligibility"):
        cb = getattr(candidate.eligibility, "circuit_band", None)
        if cb and hasattr(cb, "reported_pct"):
            return cb.reported_pct

    return default


def is_exceptional(candidate: Any) -> bool:
    """Checks whether candidate qualifies for exceptional single-stock capital cap (20%)."""
    explicit_flag = get_candidate_attr(candidate, "is_exceptional", False)
    if bool(explicit_flag):
        return True
    tier = str(get_candidate_attr(candidate, "quality_tier", "")).upper()
    net_score = get_candidate_attr(candidate, "net_score", 0.0)
    return "EXEMPLARY" in tier and net_score is not None and float(net_score) >= 90.0


def determine_candidate_order_type(candidate: Any) -> OrderType:
    """Determines default order type: BUY_LIMIT or BUY_MARKETABLE_LIMIT."""
    req_type = get_candidate_attr(candidate, "order_type", None)
    if req_type:
        if isinstance(req_type, OrderType):
            return req_type
        if str(req_type).upper() in ("BUY_MARKETABLE_LIMIT", "MARKETABLE_LIMIT"):
            return OrderType.BUY_MARKETABLE_LIMIT
    return OrderType.BUY_LIMIT


def get_regime_base_risk(regime: MarketRegime, config: RiskConfig) -> float:
    if regime == MarketRegime.CONFIRMED_UPTREND:
        return config.base_trade_risk_confirmed_uptrend
    elif regime == MarketRegime.UPTREND_UNDER_PRESSURE:
        return config.base_trade_risk_uptrend_under_pressure
    elif regime == MarketRegime.RALLY_ATTEMPT:
        return config.base_trade_risk_rally_attempt
    return 0.0


def get_regime_daily_risk(regime: MarketRegime, config: RiskConfig) -> float:
    if regime == MarketRegime.CONFIRMED_UPTREND:
        return config.daily_risk_confirmed_uptrend
    elif regime == MarketRegime.UPTREND_UNDER_PRESSURE:
        return config.daily_risk_uptrend_under_pressure
    elif regime == MarketRegime.RALLY_ATTEMPT:
        return config.daily_risk_rally_attempt
    return 0.0


def get_regime_heat_cap(regime: MarketRegime, config: RiskConfig) -> float:
    if regime == MarketRegime.CONFIRMED_UPTREND:
        return config.heat_cap_confirmed_uptrend
    elif regime == MarketRegime.UPTREND_UNDER_PRESSURE:
        return config.heat_cap_uptrend_under_pressure
    elif regime == MarketRegime.RALLY_ATTEMPT:
        return config.heat_cap_rally_attempt
    return 0.0


def get_regime_gross_cap(regime: MarketRegime, config: RiskConfig) -> float:
    if regime == MarketRegime.CONFIRMED_UPTREND:
        return config.gross_exposure_confirmed_uptrend
    elif regime == MarketRegime.UPTREND_UNDER_PRESSURE:
        return config.gross_exposure_uptrend_under_pressure
    elif regime == MarketRegime.RALLY_ATTEMPT:
        return config.gross_exposure_rally_attempt
    return 0.0


def get_regime_cash_reserve(regime: MarketRegime, config: RiskConfig) -> float:
    if regime == MarketRegime.CONFIRMED_UPTREND:
        return config.cash_reserve_confirmed_uptrend
    elif regime == MarketRegime.UPTREND_UNDER_PRESSURE:
        return config.cash_reserve_uptrend_under_pressure
    elif regime == MarketRegime.RALLY_ATTEMPT:
        return config.cash_reserve_rally_attempt
    elif regime == MarketRegime.MARKET_IN_CORRECTION:
        return config.cash_reserve_market_in_correction
    return config.cash_reserve_defensive_preservation


def get_regime_max_positions(regime: MarketRegime, config: RiskConfig) -> int:
    if regime == MarketRegime.CONFIRMED_UPTREND:
        return config.max_positions_confirmed_uptrend
    elif regime == MarketRegime.UPTREND_UNDER_PRESSURE:
        return config.max_positions_uptrend_under_pressure
    elif regime == MarketRegime.RALLY_ATTEMPT:
        return config.max_positions_rally_attempt
    return 0


def get_tier_multiplier(quality_tier: Any, config: RiskConfig) -> float:
    tier_str = str(quality_tier).upper()
    if "EXEMPLARY" in tier_str:
        return config.multiplier_tier_exemplary
    elif "ACCEPTABLE" in tier_str:
        return config.multiplier_tier_acceptable
    elif "MARGINAL" in tier_str:
        return config.multiplier_tier_marginal
    return config.multiplier_tier_acceptable


def get_stage_multiplier(base_stage: Any, config: RiskConfig) -> float:
    try:
        stage = int(base_stage)
    except (ValueError, TypeError):
        stage = 1
    if stage == 1:
        return config.multiplier_stage_1
    elif stage == 2:
        return config.multiplier_stage_2
    elif stage == 3:
        return config.multiplier_stage_3
    return 0.0


def calculate_position_size(
    candidate: Any,
    regime: MarketRegime,
    state: Any,
    order_type: OrderType,
    config: RiskConfig,
) -> PositionSizingResult:
    """
    Evaluates six independent physical sizing ceilings for a candidate:
    1. Risk Budget Ceiling (Q_risk)
    2. Single-Stock Capital Ceiling (Q_stock)
    3. Sector Concentration Ceiling (Q_sector)
    4. Gross Exposure Capacity Ceiling (Q_gross)
    5. Cash Availability Ceiling with exact statutory fees (Q_cash)
    6. Liquidity Participation Ceiling (Q_liq)
    """
    sim_entry = float(get_candidate_attr(candidate, "sim_entry", 0.0))
    stop_loss = float(get_candidate_attr(candidate, "stop_loss", 0.0))
    symbol = str(get_candidate_attr(candidate, "symbol", ""))
    sector = str(get_candidate_attr(candidate, "sector", "General"))
    quality_tier = get_candidate_attr(candidate, "quality_tier", "ACCEPTABLE")
    base_stage = get_candidate_attr(candidate, "base_stage", 1)
    adto_20 = float(get_candidate_attr(candidate, "adto_20", 100000000.0))

    if sim_entry <= 0.0 or stop_loss <= 0.0 or not math.isfinite(sim_entry) or not math.isfinite(stop_loss):
        return PositionSizingResult.rejected(reason="INVALID_PRICE_OR_STOP_GEOMETRY")

    # 1. Determine Reservation Price
    if order_type == OrderType.BUY_MARKETABLE_LIMIT:
        reserve_price = round(sim_entry * (1.0 + config.max_marketable_slippage_pct / 100.0), 4)
    else:
        reserve_price = sim_entry

    unit_risk_reserved = reserve_price - stop_loss
    if unit_risk_reserved <= 0.0:
        return PositionSizingResult.rejected(reason="INVALID_ZERO_OR_NEGATIVE_RISK")

    # 2. Base Trade Risk & Multipliers
    r_base = get_regime_base_risk(regime, config)
    tier_mult = get_tier_multiplier(quality_tier, config)
    stage_mult = get_stage_multiplier(base_stage, config)
    target_risk_pct = r_base * tier_mult * stage_mult

    # 3. Risk Budget Clamping (Ceiling 1)
    target_risk_rupees = state.total_equity * (target_risk_pct / 100.0)
    daily_risk_allowance = state.total_equity * (get_regime_daily_risk(regime, config) / 100.0)
    daily_risk_rem_rupees = max(0.0, daily_risk_allowance - (state.same_day_risk_filled + state.same_day_risk_pending))
    heat_cap_allowance = state.total_equity * (get_regime_heat_cap(regime, config) / 100.0)
    heat_rem_rupees = max(0.0, heat_cap_allowance - (state.open_heat_rupees + state.pending_heat_rupees))

    final_risk_budget = max(0.0, min(target_risk_rupees, daily_risk_rem_rupees, heat_rem_rupees))
    q_risk = math.floor(final_risk_budget / unit_risk_reserved) if unit_risk_reserved > 0 else 0

    # 4. Single-Stock Capital Ceiling (Ceiling 2)
    stock_cap_pct = config.max_single_stock_exceptional_pct if is_exceptional(candidate) else config.max_single_stock_capital_pct
    max_stock_capital = state.total_equity * (stock_cap_pct / 100.0)
    committed_stock_exp = state.committed_stock_exp.get(symbol, 0.0)
    rem_stock_capacity = max(0.0, max_stock_capital - committed_stock_exp)
    q_stock = math.floor(rem_stock_capacity / reserve_price) if reserve_price > 0 else 0

    # 5. Sector Concentration Ceiling (Ceiling 3)
    max_sector_capital = state.total_equity * (config.max_sector_capital_pct / 100.0)
    committed_sector_exp = state.committed_sector_exp.get(sector, 0.0)
    rem_sector_capacity = max(0.0, max_sector_capital - committed_sector_exp)
    q_sector = math.floor(rem_sector_capacity / reserve_price) if reserve_price > 0 else 0

    # 6. Gross Exposure Ceiling (Ceiling 4)
    gross_cap_pct = get_regime_gross_cap(regime, config)
    max_gross_capital = state.total_equity * (gross_cap_pct / 100.0)
    rem_gross_capacity = max(0.0, max_gross_capital - state.committed_gross_exp)
    q_gross = math.floor(rem_gross_capacity / reserve_price) if reserve_price > 0 else 0

    # 7. Available Cash Ceiling with Exact Statutory Fees (Ceiling 5)
    min_cash_reserve = state.total_equity * (get_regime_cash_reserve(regime, config) / 100.0)
    usable_cash = max(0.0, state.free_cash - min_cash_reserve)

    q_cash_guess = math.floor(usable_cash / reserve_price) if reserve_price > 0 else 0
    while q_cash_guess > 0:
        total_cost = (q_cash_guess * reserve_price) + estimate_buy_fees(q_cash_guess, reserve_price, config)
        if total_cost <= usable_cash:
            break
        q_cash_guess -= 1
    q_cash = q_cash_guess

    # 8. Liquidity Participation Ceiling (Ceiling 6)
    max_liquidity_capital = adto_20 * (config.max_adto_participation_pct / 100.0)
    q_liq = math.floor(max_liquidity_capital / reserve_price) if reserve_price > 0 else 0

    # Resolve Final Quantity
    ceilings = [
        ("RISK_CEILING", q_risk),
        ("STOCK_CAP", q_stock),
        ("SECTOR_CAP", q_sector),
        ("GROSS_CAP", q_gross),
        ("CASH_LIMIT", q_cash),
        ("LIQUIDITY_CAP", q_liq),
    ]

    min_ceiling_name, q_final = min(ceilings, key=lambda x: x[1])

    if q_final < 1:
        # Determine exact rejection reason
        if q_risk < 1:
            if heat_rem_rupees <= 0.0:
                reason = "HEAT_CAP_EXHAUSTED"
            elif daily_risk_rem_rupees <= 0.0:
                reason = "DAILY_RISK_BUDGET_EXHAUSTED"
            else:
                reason = "RISK_BUDGET_INSUFFICIENT_FOR_SINGLE_SHARE"
        elif q_stock < 1:
            reason = "STOCK_CAPACITY_EXHAUSTED"
        elif q_sector < 1:
            reason = "SECTOR_CAPACITY_EXHAUSTED"
        elif q_gross < 1:
            reason = "GROSS_EXPOSURE_CAP_EXHAUSTED"
        elif q_cash < 1:
            reason = "INSUFFICIENT_USABLE_CASH"
        elif q_liq < 1:
            reason = "LIQUIDITY_PARTICIPATION_EXCEEDED"
        else:
            reason = "SUB_UNIT_ALLOCATION_BELOW_MIN_ONE_SHARE"

        return PositionSizingResult.rejected(reason=reason, limiting_ceiling=min_ceiling_name)

    principal_cost = q_final * reserve_price
    buy_fees = estimate_buy_fees(q_final, reserve_price, config)
    total_cash_required = principal_cost + buy_fees
    risk_rupees = q_final * unit_risk_reserved
    planned_heat_pct = (risk_rupees / state.total_equity) * 100.0

    return PositionSizingResult.approved(
        shares=q_final,
        reserve_price=reserve_price,
        principal_cost=principal_cost,
        estimated_buy_fees=buy_fees,
        total_cash_required=total_cash_required,
        risk_rupees=risk_rupees,
        planned_heat_pct=planned_heat_pct,
        limiting_ceiling=min_ceiling_name,
        q_risk=q_risk,
        q_stock=q_stock,
        q_sector=q_sector,
        q_gross=q_gross,
        q_cash=q_cash,
        q_liq=q_liq,
    )
