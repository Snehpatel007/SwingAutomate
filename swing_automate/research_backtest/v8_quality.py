"""V8 Chartink-Faithful Setup Quality Evaluator & Mandatory Rule Audit Matrix.

Implements ONLY the explicitly approved Section 2 additional checks alongside
ChartinkQualityEvaluator (Section 1), while explicitly excluding ALL Section 3
removed V7 restrictions (and user-confirmed removal of all three V7 operator
sub-rules).

Approved Additional Checks (strictly causal through `eval_pos`, D-1 at decision):
- A. ATR5 < ATR14 (Wilder ATR5 / ATR14 <= 1.00)
- B. Range Contraction: 5-day <= 8.00%, 10-day <= 11.50%
- C. Upper-Wick Rejection: single > 4.00% near 10d high OR >= 4 qualifying rejection candles
- D. Anti-Shock: 15-day min return >= -5.50% and max (High - Low)/Close <= 12.00%

Explicitly REMOVED V7 Setup Filters (never checked or used to reject in V8):
- Initial SL <= 8.00% setup / fill rejection
- Breakout proximity <= 4.50%
- Circuit-band downgrade (45d)
- Chronic volatility / whipsaw (60d)
- Delivery-percentage < 42% combo (20d)
- V7 consolidation-high anchor shift `max(pivot, MAX10_H)`
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd


V8_SYSTEM_VERSION = "V8_CHARTINK_FAITHFUL"

V8_APPROVED_CONDITION_LABELS: Dict[str, str] = {
    "V8_ATR5_NOT_LT_ATR14": "Wilder ATR(5) < ATR(14) (ATR5 / ATR14 <= 1.00)",
    "V8_RANGE5_GT_8PCT": "5-day range contraction <= 8.00%",
    "V8_RANGE10_GT_11_5PCT": "10-day range contraction <= 11.50%",
    "V8_ANTISHOCK_DROP_LT_NEG5_5PCT": "Min 1d return (15d ending D-1) >= -5.50%",
    "V8_ANTISHOCK_BAR_RNG_GT_12PCT": "Max (High-Low)/Close (15d ending D-1) <= 12.00%",
    "V8_UPPER_WICK_SINGLE_GT_4PCT": "No single upper wick > 4.00% near 10d high (ending D-1)",
    "V8_UPPER_WICK_REPEATED_4PLUS": "< 4 qualifying upper-wick rejection candles in 10d near high",
}

V8_REMOVED_V7_FILTERS: Tuple[str, ...] = (
    "V7_INITIAL_SL_GT_8PCT (Initial SL <= 8% setup & fill rejection)",
    "V7_BREAKOUT_PROXIMITY_GT_4_5PCT (Breakout proximity <= 4.50%)",
    "V7_OP_CIRCUIT_DOWNGRADE (Historical 45d circuit-band downgrade)",
    "V7_OP_CHRONIC_WHIPSAW (Chronic 60d volatility/whipsaw filter)",
    "V7_OP_LOW_DELIVERY_COMBO (Low 20d delivery < 42% exclusion)",
    "V7_CONSOLIDATION_HIGH_ANCHOR (max(actionable_pivot, MAX10_H) / 1.01*MAX10_H shift)",
    "V6/V7 Trailing & Profit-Lock Exit Configs (1:1 trail, ATR/EMA/Swing/Hybrid trail, +2.5R partial)",
)


@dataclass(frozen=True)
class V8QualityConfig:
    """Strictly isolated V8 setup-quality parameters (Section 2 ONLY)."""

    # A. ATR Contraction
    max_atr5_to_atr14_ratio: float = 1.00

    # B. Range Contraction
    max_range_5d_pct: float = 8.00
    max_range_10d_pct: float = 11.50

    # C. Upper-Wick Rejection (preceding 10 sessions ending D-1)
    wick_lookback: int = 10
    near_high_ratio: float = 0.97
    max_single_upper_wick_pct: float = 4.00
    max_rejection_candle_count: int = 4
    rejection_candle_min_bar_range_pct: float = 1.50
    rejection_candle_min_wick_ratio: float = 0.40

    # D. Anti-Shock (preceding 15 sessions ending D-1)
    anti_shock_lookback: int = 15
    min_daily_return_15d_pct: float = -5.50
    max_daily_bar_range_15d_pct: float = 12.00


@dataclass(frozen=True)
class V8QualityResult:
    """Point-in-time outcome for ONLY the approved V8 additional setup checks."""

    passed: bool
    failed_conditions: Tuple[str, ...]
    range_5d_pct: Optional[float]
    range_10d_pct: Optional[float]
    atr5_to_atr14: Optional[float]
    min_ret_15d_pct: Optional[float]
    max_bar_rng_15d_pct: Optional[float]
    max_upper_wick_near_high_10d_pct: Optional[float]
    rejection_candle_count_10d: int


class V8QualityEvaluator:
    """Stateless evaluator enforcing strictly V8 Section 2 additional checks (no Section 3 filters)."""

    @staticmethod
    def evaluate_at(
        v7_df: pd.DataFrame,
        d_list: Sequence[date],
        eval_pos: int,
        *,
        config: V8QualityConfig = V8QualityConfig(),
    ) -> V8QualityResult:
        """
        Evaluate V8 approved additional checks strictly using `[0..eval_pos]` ending D-1.
        Never reads bars past `eval_pos` and never applies any Section 3 removed filter.
        """
        if eval_pos < 0 or eval_pos >= len(v7_df) or eval_pos >= len(d_list):
            return V8QualityResult(
                passed=False,
                failed_conditions=("V8_INVALID_EVAL_POS",),
                range_5d_pct=None,
                range_10d_pct=None,
                atr5_to_atr14=None,
                min_ret_15d_pct=None,
                max_bar_rng_15d_pct=None,
                max_upper_wick_near_high_10d_pct=None,
                rejection_candle_count_10d=0,
            )

        row = v7_df.iloc[eval_pos]
        failed: List[str] = []

        # A. ATR5 < ATR14 (existing approved ratio <= 1.00 on Wilder ATR5/ATR14)
        atr5 = float(row["ATR5"]) if pd.notna(row["ATR5"]) else None
        atr14 = float(row["ATR14"]) if pd.notna(row["ATR14"]) else None
        atr_ratio = (atr5 / atr14) if (atr5 is not None and atr14 is not None and atr14 > 0.0) else None
        if atr_ratio is None or not math.isfinite(atr_ratio) or atr_ratio > config.max_atr5_to_atr14_ratio:
            failed.append("V8_ATR5_NOT_LT_ATR14")

        # B. Range contraction (5d <= 8.00%, 10d <= 11.50%)
        r5 = float(row["RANGE5_PCT"]) if pd.notna(row["RANGE5_PCT"]) else None
        r10 = float(row["RANGE10_PCT"]) if pd.notna(row["RANGE10_PCT"]) else None
        if r5 is None or not math.isfinite(r5) or r5 > config.max_range_5d_pct:
            failed.append("V8_RANGE5_GT_8PCT")
        if r10 is None or not math.isfinite(r10) or r10 > config.max_range_10d_pct:
            failed.append("V8_RANGE10_GT_11_5PCT")

        # C. Upper-wick rejection (10 sessions ending eval_pos, near contemporaneous Max10_H)
        cons_high_10 = float(row["MAX10_H"]) if (pd.notna(row["MAX10_H"]) and float(row["MAX10_H"]) > 0.0) else None
        max_uwick_near_h: Optional[float] = None
        rej_cnt = 0
        single_wick_fail = False
        repeated_wick_fail = False

        if eval_pos >= (config.wick_lookback - 1) and cons_high_10 is not None:
            w10 = v7_df.iloc[eval_pos - (config.wick_lookback - 1) : eval_pos + 1]
            hi_arr = w10["High"].to_numpy(dtype=float)
            rng_pct_arr = w10["BAR_RNG_PCT"].to_numpy(dtype=float)
            uw_px_arr = w10["UWICK_PX_PCT"].to_numpy(dtype=float)
            uw_r_arr = w10["UWICK_RNG_RATIO"].to_numpy(dtype=float)

            near_mask = hi_arr >= (cons_high_10 * config.near_high_ratio)
            if np.any(near_mask):
                valid_uw = uw_px_arr[near_mask]
                valid_uw = valid_uw[np.isfinite(valid_uw)]
                if len(valid_uw) > 0:
                    max_uwick_near_h = float(np.max(valid_uw))
                    if max_uwick_near_h > config.max_single_upper_wick_pct:
                        single_wick_fail = True
                qual_mask = (
                    near_mask
                    & np.isfinite(rng_pct_arr)
                    & (rng_pct_arr >= config.rejection_candle_min_bar_range_pct)
                    & np.isfinite(uw_r_arr)
                    & (uw_r_arr >= config.rejection_candle_min_wick_ratio)
                )
                rej_cnt = int(np.sum(qual_mask))
                if rej_cnt >= config.max_rejection_candle_count:
                    repeated_wick_fail = True
        else:
            single_wick_fail = True
            repeated_wick_fail = True

        if single_wick_fail:
            failed.append("V8_UPPER_WICK_SINGLE_GT_4PCT")
        if repeated_wick_fail:
            failed.append("V8_UPPER_WICK_REPEATED_4PLUS")

        # D. Anti-shock over preceding 15 sessions ending eval_pos
        s15 = max(0, eval_pos - (config.anti_shock_lookback - 1))
        w15 = v7_df.iloc[s15 : eval_pos + 1]
        min_ret15: Optional[float] = None
        max_rng15: Optional[float] = None
        if len(w15) >= config.anti_shock_lookback:
            ret_vals = w15["RET1D_PCT"].dropna()
            rng_vals = w15["BAR_RNG_PCT"].dropna()
            if len(ret_vals) >= (config.anti_shock_lookback - 1):
                min_ret15 = float(ret_vals.min())
            if len(rng_vals) == config.anti_shock_lookback:
                max_rng15 = float(rng_vals.max())

        if min_ret15 is None or not math.isfinite(min_ret15) or min_ret15 < config.min_daily_return_15d_pct:
            failed.append("V8_ANTISHOCK_DROP_LT_NEG5_5PCT")
        if max_rng15 is None or not math.isfinite(max_rng15) or max_rng15 > config.max_daily_bar_range_15d_pct:
            failed.append("V8_ANTISHOCK_BAR_RNG_GT_12PCT")

        return V8QualityResult(
            passed=(len(failed) == 0),
            failed_conditions=tuple(failed),
            range_5d_pct=(round(r5, 4) if r5 is not None else None),
            range_10d_pct=(round(r10, 4) if r10 is not None else None),
            atr5_to_atr14=(round(atr_ratio, 4) if atr_ratio is not None else None),
            min_ret_15d_pct=(round(min_ret15, 4) if min_ret15 is not None else None),
            max_bar_rng_15d_pct=(round(max_rng15, 4) if max_rng15 is not None else None),
            max_upper_wick_near_high_10d_pct=(round(max_uwick_near_h, 4) if max_uwick_near_h is not None else None),
            rejection_candle_count_10d=rej_cnt,
        )


def build_v8_rule_audit_rows() -> List[Dict[str, str]]:
    """Build exact Section 9 Rule-Level Audit Table rows for every V8 strategy."""
    strategies = (
        "VCP",
        "POLE_AND_FLAG",
        "FLAT_BASE_SHELF",
        "CONVENTIONAL_CONSOLIDATION",
        "IPO_BASE",
    )
    rows: List[Dict[str, str]] = []

    def _add(strat: str, rule: str, source: str, applied: str, formula: str, cls_lbl: str) -> None:
        rows.append(
            {
                "Strategy": strat,
                "Rule": rule,
                "Source": source,
                "Applied": applied,
                "Threshold_Formula": formula,
                "Classification": cls_lbl,
            }
        )

    ultimate_rules = [
        ("Ultimate Setups GOD: Close > EMA20", "Chartink Screenshot", "Yes", "Close > EMA(Close, 20)", "Scanner"),
        ("Ultimate Setups GOD: 50 < RSI(14) < 90", "Chartink Screenshot", "Yes", "50 < Wilder RSI(14) < 90", "Scanner"),
        ("Ultimate Setups GOD: Daily Volume > 10,000", "Chartink Screenshot", "Yes", "Volume > 10,000", "Scanner"),
        ("Ultimate Setups GOD: Volume Spike", "Chartink Screenshot", "Yes", "Max(30, Vol) > SMA(Vol, 60) * 2", "Scanner"),
        ("Ultimate Setups GOD: Volume Contraction", "Chartink Screenshot", "Yes", "SMA(Vol, 5) < SMA(Vol, 20)", "Scanner"),
        ("Ultimate Setups GOD: EMA Alignment", "Chartink Screenshot", "Yes", "EMA(20) > EMA(50) > EMA(100)", "Scanner"),
        ("Ultimate Setups GOD: Contraction/Momentum OR Groups (1|2|3)", "Chartink Screenshot", "Yes", "G1(Rng10<10%,Prox30<10%,ROC60>25) OR G2(Rng20<12%,Prox40<10%,ROC60>20) OR G3(Rng40<15%,Prox60<10%,ROC120>15)", "Scanner"),
        ("Ultimate Setups GOD: Market Cap 500..50,000 Cr floor", "Chartink Screenshot", "No", "Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor", "Removed"),
    ]
    vcp_rules = [
        ("VCP GOD: ATR(7) < ATR(14)", "Chartink Screenshot", "Yes", "Wilder ATR(7) < Wilder ATR(14)", "Scanner"),
        ("VCP GOD: Range10 < Range30", "Chartink Screenshot", "Yes", "(Max10H - Min10L) < (Max30H - Min30L)", "Scanner"),
        ("VCP GOD: Volume < SMA(Vol, 20)", "Chartink Screenshot", "Yes", "Volume < SMA(Volume, 20)", "Scanner"),
        ("VCP GOD: SMA(Vol, 5) < SMA(Vol, 10)", "Chartink Screenshot", "Yes", "SMA(Volume, 5) < SMA(Volume, 10)", "Scanner"),
        ("VCP GOD: Close > SMA50", "Chartink Screenshot", "Yes", "Close > SMA(Close, 50)", "Scanner"),
        ("VCP GOD: SMA50 > SMA150 > SMA200", "Chartink Screenshot", "Yes", "SMA(50) > SMA(150) AND SMA(150) > SMA(200)", "Scanner"),
        ("VCP GOD: Close >= 0.80 * Max(260, High)", "Chartink Screenshot", "Yes", "Close >= Max(260, High) * 0.80", "Scanner"),
        ("VCP GOD: Daily Volume > 50,000", "Chartink Screenshot", "Yes", "Volume > 50,000", "Scanner"),
        ("VCP GOD: 55 < RSI(14) < 85", "Chartink Screenshot", "Yes", "55 < Wilder RSI(14) < 85", "Scanner"),
        ("VCP GOD: ROC(63) > 10", "Chartink Screenshot", "Yes", "ROC(63) > 10", "Scanner"),
        ("VCP GOD: SMA200 > SMA220", "Chartink Screenshot", "Yes", "SMA(Close, 200) > SMA(Close, 220)", "Scanner"),
        ("VCP GOD: Market Cap 2,000..20,000 Cr", "Chartink Screenshot", "No", "Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor", "Removed"),
    ]
    ipo_rules = [
        ("Ultimate Setups GOD Common Stacking", "N/A (Do Not Stack)", "No", "IPO BASE GOD runs standalone per Section 1 (no Common rules stacked)", "Removed"),
        ("IPO BASE GOD: Close(10d ago) > 0", "Chartink Screenshot", "Yes", "Close.shift(10) > 0", "Scanner"),
        ("IPO BASE GOD: NOT (Close(60d ago) > 0)", "Chartink Screenshot", "Yes", "NOT (Close.shift(60) > 0)", "Scanner"),
        ("IPO BASE GOD: Daily Volume > 50,000", "Chartink Screenshot", "Yes", "Volume > 50,000", "Scanner"),
        ("IPO BASE GOD: 10d Range Contraction", "Chartink Screenshot", "Yes", "Max(10, High) - Min(10, Low) < Max(10, High) * 0.20", "Scanner"),
        ("IPO BASE GOD: Close > 0.90 * Max(10, High)", "Chartink Screenshot", "Yes", "Close > Max(10, High) * 0.90", "Scanner"),
        ("IPO BASE GOD: SMA(Vol, 5) < SMA(Vol, 10)", "Chartink Screenshot", "Yes", "SMA(Volume, 5) < SMA(Volume, 10)", "Scanner"),
        ("IPO BASE GOD: Market Cap 300..50,000 Cr", "Chartink Screenshot", "No", "Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor", "Removed"),
    ]

    approved_additional = [
        ("ATR5 < ATR14 Volatility Contraction", "Approved user check (2.A)", "Yes", "Wilder ATR(5) / ATR(14) <= 1.00 (at D-1)", "Additional approved"),
        ("5-day Range Contraction", "Approved user check (2.B)", "Yes", "(Max5H - Min5L) / Max5H * 100 <= 8.00%", "Additional approved"),
        ("10-day Range Contraction", "Approved user check (2.B)", "Yes", "(Max10H - Min10L) / Max10H * 100 <= 11.50%", "Additional approved"),
        ("Upper-Wick Rejection (Single Severe & >=4 Repeated)", "Approved user check (2.C)", "Yes", "Near Max10H (>=0.97): single (H-max(O,C))/C > 4.0% OR >=4 bars with range>=1.5% & wick/rng>=0.40", "Additional approved"),
        ("Anti-Shock Filter (15d Return & 15d Bar Range)", "Approved user check (2.D)", "Yes", "15d min 1d return >= -5.50% AND 15d max (H-L)/C <= 12.00%", "Additional approved"),
    ]

    removed_v7 = [
        ("Initial Stop-Loss <= 8.00% Setup & Fill Gate", "Legacy V7 (Section 3)", "No", "N/A (removed as setup/fill filter; M4 structural SL still used for sizing)", "Removed"),
        ("Breakout Proximity <= 4.50%", "Legacy V7 (Section 3)", "No", "N/A (removed)", "Removed"),
        ("Operator: Historical 45d Circuit-Band Downgrade", "Legacy V7 (Section 3 + User Confirm)", "No", "N/A (removed; frozen M5 Gate 10 circuit filter retained)", "Removed"),
        ("Operator: Chronic 60d Volatility / Whipsaw", "Legacy V7 (Section 3 + User Confirm)", "No", "N/A (removed)", "Removed"),
        ("Operator: 20d Low-Delivery < 42% Combo", "Legacy V7 (Section 3 + User Confirm)", "No", "N/A (removed)", "Removed"),
        ("Consolidation-High Anchor Override max(pivot, MAX10H)", "Legacy V7 (Section 4)", "No", "N/A (uses original Chartink/M4/M5 actionable pivot)", "Removed"),
        ("Legacy V6/V7 Exit Configs (+2.5R / Trailing Stops / Profit Lock)", "Legacy V6/V7 (Section 6)", "No", "N/A (V8 universal exit: 50% @ +2.0R net -> S_net_be -> EMA20 runner)", "Removed"),
    ]

    architecture_rules = [
        ("Universe Cleanup (NSE EQ Common Equities, <= 70k Cr, Excl INF*/IN9*/ETFs/Missing MCap)", "Approved Section 5", "Yes", "Snapshot 2026-12-18 (PR181226.zip), Market Cap <= 70,000 Cr retrospective", "Universe/Architecture"),
        ("Frozen M2/M4 Lifecycle, Setup & Structural SL + M5 11-Gate Eligibility + M6 Max Positions = 2", "Frozen M1-M7 (Section 7)", "Yes", "Exact M2/M4/M5/M6 pipeline; 0.25% fixed risk, max_open_positions=2", "Architecture"),
        ("V8 Universal Exit Strategy", "Finalized Section 6", "Yes", "50% @ +2.0R net -> S_net_be breakeven stop -> Close < EMA20 next Open", "Exit"),
    ]

    for strat in strategies:
        if strat == "IPO_BASE":
            for r in ipo_rules:
                _add(strat, *r)
        else:
            for r in ultimate_rules:
                _add(strat, *r)
            if strat == "VCP":
                for r in vcp_rules:
                    _add(strat, *r)
        for r in approved_additional:
            _add(strat, *r)
        for r in removed_v7:
            _add(strat, *r)
        for r in architecture_rules:
            _add(strat, *r)

    return rows
