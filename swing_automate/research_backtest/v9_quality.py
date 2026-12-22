"""V9 Index-Regime-Adaptive Setup Quality & Research Sizing Rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from swing_automate.research_backtest.v8_quality import (
    V8QualityConfig,
    V8QualityEvaluator,
    V8QualityResult,
)
from swing_automate.research_backtest.v9_regime import TierIndexRegime

V9_SYSTEM_VERSION = "V9_INDEX_REGIME_ADAPTIVE"


@dataclass(frozen=True)
class V9QualityConfig:
    """Dual-mode quality profile: relaxed in Uptrend, full strict V8/M5 in Sideways/Downtrend."""

    strict_v8: V8QualityConfig = V8QualityConfig()
    strict_max_sl_pct: float = 12.0
    strict_max_chase_pct: float = 2.0

    # Uptrend relaxed tolerances (minor quality & bigger SL / higher proximity allowed)
    uptrend_max_atr5_to_atr14: float = 1.25
    uptrend_max_range_5d_pct: float = 12.0
    uptrend_max_range_10d_pct: float = 16.0
    uptrend_max_single_upper_wick_pct: float = 5.5
    uptrend_max_rejection_candles: int = 6
    uptrend_min_daily_return_15d_pct: float = -7.0
    uptrend_max_daily_bar_range_15d_pct: float = 15.0
    uptrend_max_sl_pct: float = 18.0
    uptrend_max_chase_pct: float = 4.0


@dataclass(frozen=True)
class V9SizingConfig:
    """Capital regime-adaptive sizing & exposure rules (fixed or compounded on current equity)."""

    fixed_capital_inr: float = 1_000_000.0
    compound_capital: bool = False
    partial_target_r_multiple: float = 2.0

    # UPTREND: 10-15% per trade, up to ~100% invested
    uptrend_pos_size_min_pct: float = 10.0
    uptrend_pos_size_max_pct: float = 15.0
    uptrend_max_gross_exposure_pct: float = 100.0
    uptrend_max_open_positions: int = 10

    # SIDEWAYS: start with 5% probes (low frequency); scale to 8% moderate if working
    sideways_probe_pos_size_pct: float = 5.0
    sideways_probe_max_exposure_pct: float = 20.0
    sideways_probe_max_positions: int = 3
    sideways_probe_cooldown_sessions: int = 3

    sideways_moderate_pos_size_pct: float = 8.0
    sideways_moderate_max_exposure_pct: float = 45.0
    sideways_moderate_max_positions: int = 5
    sideways_rolling_window: int = 4
    sideways_moderate_min_wins: int = 2
    sideways_moderate_min_net_r: float = 0.0

    # DOWNTREND: 0 new trades (100% cash on new capital)
    downtrend_allow_new_trades: bool = False


def evaluate_v9_uptrend_relaxed(
    v7_df: pd.DataFrame,
    dates_list: Sequence[date],
    eval_pos: int,
    cfg: V9QualityConfig = V9QualityConfig(),
) -> V8QualityResult:
    """Evaluate relaxed Uptrend additional checks strictly up to `eval_pos` (`D-1` causal)."""
    if eval_pos < 0 or eval_pos >= len(v7_df):
        return V8QualityResult(
            passed=False,
            failed_conditions=("V9_UPTREND_OUT_OF_RANGE",),
            range_5d_pct=None,
            range_10d_pct=None,
            atr5_to_atr14=None,
            min_ret_15d_pct=None,
            max_bar_rng_15d_pct=None,
            max_upper_wick_near_high_10d_pct=None,
            rejection_candle_count_10d=0,
        )

    s_cfg = cfg.strict_v8
    up_v8_cfg = V8QualityConfig(
        max_atr5_to_atr14_ratio=cfg.uptrend_max_atr5_to_atr14,
        max_range_5d_pct=cfg.uptrend_max_range_5d_pct,
        max_range_10d_pct=cfg.uptrend_max_range_10d_pct,
        wick_lookback=s_cfg.wick_lookback,
        near_high_ratio=s_cfg.near_high_ratio,
        max_single_upper_wick_pct=cfg.uptrend_max_single_upper_wick_pct,
        max_rejection_candle_count=cfg.uptrend_max_rejection_candles,
        rejection_candle_min_bar_range_pct=s_cfg.rejection_candle_min_bar_range_pct,
        rejection_candle_min_wick_ratio=s_cfg.rejection_candle_min_wick_ratio,
        anti_shock_lookback=s_cfg.anti_shock_lookback,
        min_daily_return_15d_pct=cfg.uptrend_min_daily_return_15d_pct,
        max_daily_bar_range_15d_pct=cfg.uptrend_max_daily_bar_range_15d_pct,
    )
    res = V8QualityEvaluator.evaluate_at(v7_df, dates_list, eval_pos, config=up_v8_cfg)
    v9_failed = tuple(c.replace("V8_", "V9_UP_", 1) for c in res.failed_conditions)
    return V8QualityResult(
        passed=res.passed,
        failed_conditions=v9_failed,
        range_5d_pct=res.range_5d_pct,
        range_10d_pct=res.range_10d_pct,
        atr5_to_atr14=res.atr5_to_atr14,
        min_ret_15d_pct=res.min_ret_15d_pct,
        max_bar_rng_15d_pct=res.max_bar_rng_15d_pct,
        max_upper_wick_near_high_10d_pct=res.max_upper_wick_near_high_10d_pct,
        rejection_candle_count_10d=res.rejection_candle_count_10d,
    )


def compute_uptrend_position_pct(
    *,
    sl_pct: float,
    net_score: float,
    cfg: V9SizingConfig = V9SizingConfig(),
) -> float:
    """
    Allocate `10%–15%` fixed capital in Uptrend:
    tighter SL & higher M5 setup score receive up to `15%`, wider SL (`12%–18%`) scales toward `10%`.
    """
    lo = cfg.uptrend_pos_size_min_pct
    hi = cfg.uptrend_pos_size_max_pct
    if sl_pct <= 6.0 and net_score >= 70.0:
        return hi
    if sl_pct >= 14.0:
        return lo
    # Smooth linear interpolation between 6% SL (15%) and 14% SL (10%)
    t = max(0.0, min(1.0, (sl_pct - 6.0) / 8.0))
    raw = hi - t * (hi - lo)
    if net_score >= 75.0:
        raw = min(hi, raw + 0.5)
    return round(max(lo, min(hi, raw)), 2)


def is_m5_failure_only_g6_g7(failed_gates: Sequence[str], restricted_gates: Sequence[str]) -> bool:
    """Return True if all frozen M5 gates passed except G6 (>12% SL) and/or G7 (R:R)."""
    if restricted_gates:
        return False
    if not failed_gates:
        return False
    return all(g.startswith("G6:") or g.startswith("G7:") for g in failed_gates)


def build_v9_rule_audit_rows(
    reg_cfg: Optional[object] = None,
    q_cfg: V9QualityConfig = V9QualityConfig(),
    s_cfg: V9SizingConfig = V9SizingConfig(),
) -> List[Dict[str, str]]:
    """Build explicit rule table for V9 pre-backtest and final reports."""
    return [
        {
            "Component": "Tier Routing (Small Cap)",
            "Condition": "MCap <= ₹5,000 Cr -> CNX Smallcap (`NIFTY SMALLCAP 100`)",
            "Value": "20DMA causal regime at D-1/D",
        },
        {
            "Component": "Tier Routing (Mid Cap)",
            "Condition": "₹5,000 Cr < MCap <= ₹20,000 Cr -> CNX Midcap (`NIFTY MIDCAP 100`)",
            "Value": "20DMA causal regime at D-1/D",
        },
        {
            "Component": "Tier Routing (Large / >20k Cr)",
            "Condition": "₹20,000 Cr < MCap <= ₹70,000 Cr -> `NIFTY 500`",
            "Value": "20DMA causal regime at D-1/D",
        },
        {
            "Component": "Regime Classification",
            "Condition": "UPTREND: Close > SMA20 & SMA20 5d slope > 0; DOWNTREND: Close < SMA20 & slope < 0; else SIDEWAYS",
            "Value": "Zero lookahead",
        },
        {
            "Component": "Capital & Sizing Base",
            "Condition": "Fixed capital notional sizing",
            "Value": f"₹{s_cfg.fixed_capital_inr:,.0f}",
        },
        {
            "Component": "UPTREND Allocation",
            "Condition": "Position size 10–15% per trade, max gross exposure 100%, max 10 positions",
            "Value": f"{s_cfg.uptrend_pos_size_min_pct:.0f}%–{s_cfg.uptrend_pos_size_max_pct:.0f}% / {s_cfg.uptrend_max_gross_exposure_pct:.0f}%",
        },
        {
            "Component": "UPTREND Quality Relaxation",
            "Condition": "Relax ATR5/14, Range5/10, Wicks; bypass M5 G6/G7 up to SL<=18%, chase<=4%",
            "Value": f"SL<={q_cfg.uptrend_max_sl_pct:.0f}%, ATR5/14<={q_cfg.uptrend_max_atr5_to_atr14:.2f}, R5<={q_cfg.uptrend_max_range_5d_pct:.0f}%, R10<={q_cfg.uptrend_max_range_10d_pct:.0f}%",
        },
        {
            "Component": "SIDEWAYS Probe -> Moderate",
            "Condition": "Full strict V8 + M5 checks; 5% probe (3d cooldown) -> 8% moderate when last 4 closed trades >=2 wins & net R>0",
            "Value": f"{s_cfg.sideways_probe_pos_size_pct:.0f}% (max {s_cfg.sideways_probe_max_exposure_pct:.0f}%) -> {s_cfg.sideways_moderate_pos_size_pct:.0f}% (max {s_cfg.sideways_moderate_max_exposure_pct:.0f}%)",
        },
        {
            "Component": "DOWNTREND Rule",
            "Condition": "Stay 100% in cash on new capital (0 new entries when tier index is in Downtrend)",
            "Value": "0 new trades",
        },
        {
            "Component": "Exit Strategy",
            "Condition": "Preserved V8 unified exit: M4 initial stop -> 50% @ +2.0R net -> S_net_be -> EOD Close<EMA20 next Open",
            "Value": "0 trailing stops",
        },
    ]
