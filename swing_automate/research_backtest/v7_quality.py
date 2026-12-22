"""V7 Setup Quality Overhaul, Consolidation-High Breakout & Objective Operator-Risk Filters.

All thresholds implement the approved V7 specification without altering frozen M1-M7 modules:
- Range contraction: 5d <= 8.00%, 10d <= 11.50%, Wilder ATR5/ATR14 <= 1.00.
- Anti-shock (15 sessions ending D-1): min daily return >= -5.50%, max (High-Low)/Close <= 12.00%.
- Upper-wick rejection (10 sessions ending D-1, near range high >= 0.97 * Max10_H):
  single upper wick > 4.00% of Close, OR >= 4 qualifying rejection candles
  (bar range >= 1.50% of Close and upper wick / bar range >= 0.40).
- Breakout proximity <= 4.50% vs actual 10-session consolidation high ending D-1.
- Initial stop-loss risk <= 8.00% strictly enforced at actual sim_entry (Option 1A).
- Objective operator-risk exclusion (no hardcoded symbol blacklists):
  * Downward circuit-band change (band_to < band_from) within trailing 45 sessions.
  * Chronic extreme volatility/whipsaw within trailing 60 sessions:
    count((High-Low)/Close > 7.0%) >= 8 OR whipsaw_flips >= 4.
  * Mean delivery % < 42.0% over trailing 20 sessions (>= 10 valid days) emits warning alone,
    and triggers exclusion when paired with upper-wick rejection, circuit downgrade, or chronic whipsaw.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.research_backtest.config import SetupQualityOverhaulConfig
from swing_automate.scoring_engine.pricing import round_to_tick_up


V7_CONDITION_LABELS: Dict[str, str] = {
    "V7_RANGE5_GT_8PCT": "5-day range contraction <= 8.00%",
    "V7_RANGE10_GT_11_5PCT": "10-day range contraction <= 11.50%",
    "V7_ATR5_GT_ATR14": "Wilder ATR(5) / ATR(14) <= 1.00",
    "V7_ANTISHOCK_DROP_LT_NEG5_5PCT": "Min 1d return (15d ending D-1) >= -5.50%",
    "V7_ANTISHOCK_BAR_RNG_GT_12PCT": "Max (High-Low)/Close (15d ending D-1) <= 12.00%",
    "V7_UPPER_WICK_SINGLE_GT_4PCT": "No single upper wick > 4.00% near 10d high (ending D-1)",
    "V7_UPPER_WICK_REPEATED_4PLUS": "< 4 qualifying upper-wick rejection candles in 10d near high",
    "V7_BREAKOUT_PROXIMITY_GT_4_5PCT": "Breakout proximity <= 4.50% vs 10d consolidation high",
    "V7_INITIAL_SL_GT_8PCT": "Initial SL% <= 8.00% at actual sim_entry (Option 1A)",
    "V7_OP_CIRCUIT_DOWNGRADE": "No downward circuit-band change in trailing 45 sessions",
    "V7_OP_CHRONIC_WHIPSAW": "No chronic volatility/whipsaw in trailing 60 sessions",
    "V7_OP_LOW_DELIVERY_COMBO": "Delivery < 42% paired with wick rejection / circuit downgrade / whipsaw",
}


def compute_target_at_r_multiple(
    fee_engine: FourEraFeeEngine,
    session_date: date,
    shares: int,
    entry_price: float,
    initial_stop: float,
    tick_size: float,
    r_multiple: float = 2.5,
    slab_index: int = 0,
) -> Tuple[float, float, float, float]:
    """
    Reuse `FourEraFeeEngine` fee model to compute exact fee-inclusive
    `(R_unit_fee, R_total, S_net_be, P_target_net)` at any target `r_multiple` (default `+2.5R`).
    """
    r_unit_fee, r_total, s_net_be, _ = fee_engine.compute_ex_ante_risk_and_targets(
        session_date=session_date,
        shares=shares,
        entry_price=entry_price,
        initial_stop=initial_stop,
        tick_size=tick_size,
        slab_index=slab_index,
    )
    alpha_buy, alpha_sell = fee_engine.get_marginal_rates(session_date, slab_index=slab_index)
    dp_est = fee_engine.get_dp_amount(session_date)
    raw_target = (
        entry_price * (1.0 + alpha_buy) + ((float(r_multiple) * r_total + dp_est) / float(shares))
    ) / (1.0 - alpha_sell)
    p_target_net = round_to_tick_up(raw_target, tick_size)
    return r_unit_fee, r_total, s_net_be, p_target_net


def compute_v7_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute causal daily rolling metrics for V7 setup quality & operator-risk checks.
    All columns at index `pos` depend strictly on bars `[0..pos]` (zero lookahead).
    """
    out = pd.DataFrame(index=df.index)
    op = df["Open"].astype(float)
    hi = df["High"].astype(float)
    lo = df["Low"].astype(float)
    cl = df["Close"].astype(float)

    out["Open"] = op
    out["High"] = hi
    out["Low"] = lo
    out["Close"] = cl

    # 5-day and 10-day consolidation ranges (strict warmup)
    max5_h = hi.rolling(5, min_periods=5).max()
    min5_l = lo.rolling(5, min_periods=5).min()
    max10_h = hi.rolling(10, min_periods=10).max()
    min10_l = lo.rolling(10, min_periods=10).min()

    r5 = pd.Series(np.nan, index=df.index, dtype=float)
    v5 = max5_h.notna() & min5_l.notna() & (max5_h > 0.0)
    r5.loc[v5] = ((max5_h.loc[v5] - min5_l.loc[v5]) / max5_h.loc[v5]) * 100.0
    out["MAX5_H"] = max5_h
    out["RANGE5_PCT"] = r5

    r10 = pd.Series(np.nan, index=df.index, dtype=float)
    v10 = max10_h.notna() & min10_l.notna() & (max10_h > 0.0)
    r10.loc[v10] = ((max10_h.loc[v10] - min10_l.loc[v10]) / max10_h.loc[v10]) * 100.0
    out["MAX10_H"] = max10_h
    out["RANGE10_PCT"] = r10

    # Wilder ATR(5) and ATR(14) matching Chartink/V6 convention
    prev_cl = cl.shift(1)
    tr = pd.concat([(hi - lo), (hi - prev_cl).abs(), (lo - prev_cl).abs()], axis=1).max(axis=1)
    out["ATR5"] = tr.ewm(alpha=1.0 / 5.0, min_periods=5, adjust=False).mean()
    out["ATR14"] = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()

    # Daily return (%) and intraday bar range (% of Close)
    ret1d = pd.Series(np.nan, index=df.index, dtype=float)
    vr = cl.notna() & prev_cl.notna() & (prev_cl > 0.0)
    ret1d.loc[vr] = ((cl.loc[vr] - prev_cl.loc[vr]) / prev_cl.loc[vr]) * 100.0
    out["RET1D_PCT"] = ret1d

    bar_rng = pd.Series(np.nan, index=df.index, dtype=float)
    vb = hi.notna() & lo.notna() & cl.notna() & (cl > 0.0)
    bar_rng.loc[vb] = ((hi.loc[vb] - lo.loc[vb]) / cl.loc[vb]) * 100.0
    out["BAR_RNG_PCT"] = bar_rng

    # Per-bar upper wick metrics
    body_top = np.maximum(op, cl)
    uwick = (hi - body_top).clip(lower=0.0)
    hl = hi - lo

    uwick_px_pct = pd.Series(np.nan, index=df.index, dtype=float)
    uwick_px_pct.loc[vb] = (uwick.loc[vb] / cl.loc[vb]) * 100.0
    out["UWICK_PX_PCT"] = uwick_px_pct

    uwick_rng_ratio = pd.Series(0.0, index=df.index, dtype=float)
    vhl = vb & (hl > 0.0)
    uwick_rng_ratio.loc[vhl] = uwick.loc[vhl] / hl.loc[vhl]
    out["UWICK_RNG_RATIO"] = uwick_rng_ratio
    return out


@dataclass(frozen=True)
class V7QualityResult:
    """Point-in-time audit outcome for all V7 setup quality & operator-risk checks."""

    passed: bool
    failed_conditions: Tuple[str, ...]
    warnings: Tuple[str, ...]
    range_5d_pct: Optional[float]
    range_10d_pct: Optional[float]
    atr5_to_atr14: Optional[float]
    min_ret_15d_pct: Optional[float]
    max_bar_rng_15d_pct: Optional[float]
    max_upper_wick_near_high_10d_pct: Optional[float]
    rejection_candle_count_10d: int
    consolidation_high_10d: Optional[float]
    breakout_proximity_pct: Optional[float]
    initial_sl_pct: Optional[float]
    circuit_downgrades_45d: Tuple[str, ...]
    wide_range_days_60d: int
    whipsaw_flips_60d: int
    avg_delivery_20d_pct: Optional[float]
    delivery_valid_days_20d: int
    operator_contributing_signals: Tuple[str, ...]


class V7QualityEvaluator:
    """Stateless evaluator for V7 quality overhaul & objective operator-risk exclusions."""

    @staticmethod
    def evaluate_at(
        v7_df: pd.DataFrame,
        d_list: Sequence[date],
        eval_pos: int,
        *,
        sim_entry_price: Optional[float],
        initial_stop_loss: Optional[float],
        band_downgrades: Sequence[Tuple[date, str, str]] = (),
        delivery_by_date: Optional[Dict[date, float]] = None,
        config: SetupQualityOverhaulConfig = SetupQualityOverhaulConfig(),
    ) -> V7QualityResult:
        """
        Evaluate V7 quality and operator-risk rules strictly using `[0..eval_pos]` ending D-1.
        Never looks past `eval_pos`.
        """
        if eval_pos < 0 or eval_pos >= len(v7_df) or eval_pos >= len(d_list):
            return V7QualityResult(
                passed=False,
                failed_conditions=("V7_INVALID_EVAL_POS",),
                warnings=(),
                range_5d_pct=None,
                range_10d_pct=None,
                atr5_to_atr14=None,
                min_ret_15d_pct=None,
                max_bar_rng_15d_pct=None,
                max_upper_wick_near_high_10d_pct=None,
                rejection_candle_count_10d=0,
                consolidation_high_10d=None,
                breakout_proximity_pct=None,
                initial_sl_pct=None,
                circuit_downgrades_45d=(),
                wide_range_days_60d=0,
                whipsaw_flips_60d=0,
                avg_delivery_20d_pct=None,
                delivery_valid_days_20d=0,
                operator_contributing_signals=(),
            )

        row = v7_df.iloc[eval_pos]
        d_eval = d_list[eval_pos]
        failed: List[str] = []
        warnings: List[str] = []

        # 1. Range contraction (5d <= 8.00%, 10d <= 11.50%, ATR5/ATR14 <= 1.00)
        r5 = float(row["RANGE5_PCT"]) if pd.notna(row["RANGE5_PCT"]) else None
        r10 = float(row["RANGE10_PCT"]) if pd.notna(row["RANGE10_PCT"]) else None
        atr5 = float(row["ATR5"]) if pd.notna(row["ATR5"]) else None
        atr14 = float(row["ATR14"]) if pd.notna(row["ATR14"]) else None
        atr_ratio = (atr5 / atr14) if (atr5 is not None and atr14 is not None and atr14 > 0.0) else None

        if r5 is None or not math.isfinite(r5) or r5 > config.max_range_5d_pct:
            failed.append("V7_RANGE5_GT_8PCT")
        if r10 is None or not math.isfinite(r10) or r10 > config.max_range_10d_pct:
            failed.append("V7_RANGE10_GT_11_5PCT")
        if atr_ratio is None or not math.isfinite(atr_ratio) or atr_ratio > config.max_atr5_to_atr14_ratio:
            failed.append("V7_ATR5_GT_ATR14")

        # 2. Anti-shock over preceding 15 sessions ending eval_pos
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
            failed.append("V7_ANTISHOCK_DROP_LT_NEG5_5PCT")
        if max_rng15 is None or not math.isfinite(max_rng15) or max_rng15 > config.max_daily_bar_range_15d_pct:
            failed.append("V7_ANTISHOCK_BAR_RNG_GT_12PCT")

        # 3. Upper-wick rejection over preceding 10 sessions ending eval_pos (contemporaneous 10d high)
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
            failed.append("V7_UPPER_WICK_SINGLE_GT_4PCT")
        if repeated_wick_fail:
            failed.append("V7_UPPER_WICK_REPEATED_4PLUS")

        # 4. Breakout proximity <= 4.50% vs actual 10d consolidation high ending eval_pos
        close_eval = float(row["Close"]) if (pd.notna(row["Close"]) and float(row["Close"]) > 0.0) else None
        prox_pct: Optional[float] = None
        if cons_high_10 is not None and close_eval is not None:
            prox_pct = ((cons_high_10 - close_eval) / close_eval) * 100.0
        if prox_pct is None or not math.isfinite(prox_pct) or prox_pct > config.max_breakout_proximity_pct:
            failed.append("V7_BREAKOUT_PROXIMITY_GT_4_5PCT")

        # 5. Initial Stop-Loss Risk <= 8.00% at actual sim_entry (Option 1A)
        sl_pct: Optional[float] = None
        if (
            sim_entry_price is not None
            and initial_stop_loss is not None
            and math.isfinite(sim_entry_price)
            and math.isfinite(initial_stop_loss)
            and sim_entry_price > 0.0
            and initial_stop_loss > 0.0
            and initial_stop_loss < sim_entry_price
        ):
            sl_pct = ((sim_entry_price - initial_stop_loss) / sim_entry_price) * 100.0
        if sl_pct is None or not math.isfinite(sl_pct) or sl_pct > config.max_initial_stop_loss_pct:
            failed.append("V7_INITIAL_SL_GT_8PCT")

        # 6. Objective Operator-Risk Exclusion (causal <= eval_pos)
        op_signals: List[str] = []

        # 6a. Circuit-band downgrade in preceding 45 sessions ending eval_pos
        d45_start = d_list[max(0, eval_pos - (config.circuit_downgrade_lookback - 1))]
        cb_downs = tuple(
            f"{ev_dt.isoformat()}:{bf}->{bt}"
            for (ev_dt, bf, bt) in band_downgrades
            if d45_start <= ev_dt <= d_eval
        )
        has_cb_downgrade = len(cb_downs) > 0
        if has_cb_downgrade:
            failed.append("V7_OP_CIRCUIT_DOWNGRADE")
            op_signals.append(f"CIRCUIT_DOWNGRADE({';'.join(cb_downs)})")

        # 6b. Chronic extreme volatility / whipsaw over preceding 60 sessions ending eval_pos
        s60 = max(0, eval_pos - (config.whipsaw_lookback - 1))
        w60 = v7_df.iloc[s60 : eval_pos + 1]
        wide_days = int((w60["BAR_RNG_PCT"] > config.whipsaw_wide_range_threshold_pct).sum())
        ret60 = w60["RET1D_PCT"].to_numpy(dtype=float)
        flips = 0
        for idx in range(len(ret60) - 1):
            r_cur = ret60[idx]
            r_nxt = ret60[idx + 1]
            if not (math.isfinite(r_cur) and math.isfinite(r_nxt)):
                continue
            if (
                abs(r_cur) > config.whipsaw_flip_abs_ret_pct
                and (r_cur * r_nxt) < 0.0
                and abs(r_nxt) > config.whipsaw_flip_next_abs_ret_pct
            ):
                flips += 1
        has_chronic_whipsaw = (wide_days >= config.whipsaw_wide_range_min_days) or (
            flips >= config.whipsaw_flip_min_count
        )
        if has_chronic_whipsaw:
            failed.append("V7_OP_CHRONIC_WHIPSAW")
            op_signals.append(f"CHRONIC_WHIPSAW(wide7pct_days={wide_days},flips={flips})")

        # 6c. Delivery % (< 42.0% over trailing 20 sessions with >= 10 valid observations)
        s20 = max(0, eval_pos - (config.delivery_lookback - 1))
        d20_vals: List[float] = []
        if delivery_by_date:
            for d_i in d_list[s20 : eval_pos + 1]:
                dv = delivery_by_date.get(d_i)
                if dv is not None and math.isfinite(dv):
                    d20_vals.append(float(dv))
        avg_deliv = (sum(d20_vals) / float(len(d20_vals))) if len(d20_vals) >= config.delivery_min_valid_days else None
        low_deliv = avg_deliv is not None and avg_deliv < config.delivery_warning_threshold_pct
        if low_deliv:
            warnings.append("DELIVERY_BELOW_42PCT_WARNING")
            op_signals.append(f"DELIVERY_LT_42PCT({avg_deliv:.2f}%)")
            has_other_abnormal = (
                single_wick_fail
                or repeated_wick_fail
                or has_cb_downgrade
                or has_chronic_whipsaw
            )
            if has_other_abnormal:
                failed.append("V7_OP_LOW_DELIVERY_COMBO")
                if single_wick_fail or repeated_wick_fail:
                    op_signals.append(f"WICK_REJECTION(max={max_uwick_near_h},cnt={rej_cnt})")

        return V7QualityResult(
            passed=(len(failed) == 0),
            failed_conditions=tuple(failed),
            warnings=tuple(warnings),
            range_5d_pct=(round(r5, 4) if r5 is not None else None),
            range_10d_pct=(round(r10, 4) if r10 is not None else None),
            atr5_to_atr14=(round(atr_ratio, 4) if atr_ratio is not None else None),
            min_ret_15d_pct=(round(min_ret15, 4) if min_ret15 is not None else None),
            max_bar_rng_15d_pct=(round(max_rng15, 4) if max_rng15 is not None else None),
            max_upper_wick_near_high_10d_pct=(round(max_uwick_near_h, 4) if max_uwick_near_h is not None else None),
            rejection_candle_count_10d=rej_cnt,
            consolidation_high_10d=(round(cons_high_10, 4) if cons_high_10 is not None else None),
            breakout_proximity_pct=(round(prox_pct, 4) if prox_pct is not None else None),
            initial_sl_pct=(round(sl_pct, 4) if sl_pct is not None else None),
            circuit_downgrades_45d=cb_downs,
            wide_range_days_60d=wide_days,
            whipsaw_flips_60d=flips,
            avg_delivery_20d_pct=(round(avg_deliv, 2) if avg_deliv is not None else None),
            delivery_valid_days_20d=len(d20_vals),
            operator_contributing_signals=tuple(op_signals),
        )

