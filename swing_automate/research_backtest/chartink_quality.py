"""Isolated Chartink-Inspired Setup Quality Filters (v6).

Evaluates point-in-time setup quality rules without touching frozen M1-M7 modules:
- Common quality checks (Ultimate Setups GOD): applied to VCP, POLE_AND_FLAG,
  FLAT_BASE_SHELF, and CONVENTIONAL_CONSOLIDATION.
- VCP-specific checks (VCP GOD): applied to VCP in addition to Common checks.
- IPO-specific checks (IPO BASE GOD): applied only to IPO_BASE (standalone young-IPO
  rules requiring `Close(60d ago)` NOT > 0, which precludes 60-120 bar Common lookbacks).
- Point-in-time Market Cap checks are explicitly deferred/omitted across all
  strategies because historical shares outstanding / market cap data is unavailable
  in `historical_foundation.db`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd


COMMON_ULTIMATE_STRATEGIES = frozenset(
    {
        "VCP",
        "POLE_AND_FLAG",
        "FLAT_BASE_SHELF",
        "CONVENTIONAL_CONSOLIDATION",
    }
)

DEFERRED_MARKET_CAP_CONDITIONS: Dict[str, Tuple[str, ...]] = {
    "VCP": (
        "DEFERRED_ULTIMATE_MARKET_CAP_500_TO_50000_UNAVAILABLE",
        "DEFERRED_VCP_MARKET_CAP_2000_TO_20000_UNAVAILABLE",
    ),
    "POLE_AND_FLAG": ("DEFERRED_ULTIMATE_MARKET_CAP_500_TO_50000_UNAVAILABLE",),
    "FLAT_BASE_SHELF": ("DEFERRED_ULTIMATE_MARKET_CAP_500_TO_50000_UNAVAILABLE",),
    "CONVENTIONAL_CONSOLIDATION": ("DEFERRED_ULTIMATE_MARKET_CAP_500_TO_50000_UNAVAILABLE",),
    "IPO_BASE": ("DEFERRED_IPO_MARKET_CAP_300_TO_50000_UNAVAILABLE",),
}

CONDITION_LABELS: Dict[str, str] = {
    # Common (Ultimate Setups GOD)
    "ULT_CLOSE_GT_EMA20": "Close > EMA(Close, 20)",
    "ULT_RSI14_50_90": "50 < RSI(14) < 90",
    "ULT_VOL_GT_10000": "Daily Volume > 10,000",
    "ULT_MAXVOL30_GT_2X_SMAVOL60": "Max(30, Volume) > SMA(Volume, 60) * 2",
    "ULT_SMAVOL5_LT_SMAVOL20": "SMA(Volume, 5) < SMA(Volume, 20)",
    "ULT_EMA20_GT_EMA50": "EMA(Close, 20) > EMA(Close, 50)",
    "ULT_EMA50_GT_EMA100": "EMA(Close, 50) > EMA(Close, 100)",
    "ULT_CONTRACTION_MOMENTUM_OR_GROUPS": (
        "At least one Ultimate Group (10d/30d/ROC60>25 OR 20d/40d/ROC60>20 OR 40d/60d/ROC120>15)"
    ),
    # VCP-specific (VCP GOD)
    "VCP_ATR7_LT_ATR14": "ATR(7) < ATR(14)",
    "VCP_RANGE10_LT_RANGE30": "Max(10, High) - Min(10, Low) < Max(30, High) - Min(30, Low)",
    "VCP_VOL_LT_SMAVOL20": "Volume < SMA(Volume, 20)",
    "VCP_SMAVOL5_LT_SMAVOL10": "SMA(Volume, 5) < SMA(Volume, 10)",
    "VCP_CLOSE_GT_SMA50": "Close > SMA(Close, 50)",
    "VCP_SMA50_GT_SMA150": "SMA(Close, 50) > SMA(Close, 150)",
    "VCP_SMA150_GT_SMA200": "SMA(Close, 150) > SMA(Close, 200)",
    "VCP_CLOSE_GE_80PCT_MAX260H": "Close >= Max(260, High) * 0.80",
    "VCP_VOL_GT_50000": "Daily Volume > 50,000",
    "VCP_RSI14_55_85": "55 < RSI(14) < 85",
    "VCP_ROC63_GT_10": "ROC(63) > 10",
    "VCP_SMA200_GT_SMA220": "SMA(Close, 200) > SMA(Close, 220)",
    # IPO-specific (IPO BASE GOD)
    "IPO_CLOSE_10D_AGO_GT_0": "Close(10 days ago) > 0",
    "IPO_CLOSE_60D_AGO_NOT_GT_0": "NOT (Close(60 days ago) > 0)",
    "IPO_VOL_GT_50000": "Daily Volume > 50,000",
    "IPO_RANGE10_LT_20PCT_MAX10H": "Max(10, High) - Min(10, Low) < Max(10, High) * 0.20",
    "IPO_CLOSE_GT_90PCT_MAX10H": "Close > Max(10, High) * 0.90",
    "IPO_SMAVOL5_LT_SMAVOL10": "SMA(Volume, 5) < SMA(Volume, 10)",
}


def _is_valid_pos(val: Any) -> bool:
    if val is None:
        return False
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return False
    return math.isfinite(fv) and fv > 0.0


def _is_valid_num(val: Any) -> bool:
    if val is None:
        return False
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return False
    return math.isfinite(fv)


def compute_chartink_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute all Chartink quality-filter indicators causally from OHLCV series `df`.
    Strictly enforces `min_periods` warmup so insufficient bars yield NaN (fail closed).
    """
    out = pd.DataFrame(index=df.index)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    vol = df["Volume"].astype(float)

    out["Close"] = close
    out["High"] = high
    out["Low"] = low
    out["Volume"] = vol

    # Close moving averages (strict warm-up)
    out["EMA20"] = close.ewm(span=20, min_periods=20, adjust=False).mean()
    out["EMA50"] = close.ewm(span=50, min_periods=50, adjust=False).mean()
    out["EMA100"] = close.ewm(span=100, min_periods=100, adjust=False).mean()

    out["SMA50"] = close.rolling(50, min_periods=50).mean()
    out["SMA150"] = close.rolling(150, min_periods=150).mean()
    out["SMA200"] = close.rolling(200, min_periods=200).mean()
    out["SMA220"] = close.rolling(220, min_periods=220).mean()

    # Volume SMAs and Max(30, Vol)
    out["VOL_SMA5"] = vol.rolling(5, min_periods=5).mean()
    out["VOL_SMA10"] = vol.rolling(10, min_periods=10).mean()
    out["VOL_SMA20"] = vol.rolling(20, min_periods=20).mean()
    out["VOL_SMA60"] = vol.rolling(60, min_periods=60).mean()
    out["VOL_MAX30"] = vol.rolling(30, min_periods=30).max()

    # Rolling price High/Low windows
    out["MAX10_H"] = high.rolling(10, min_periods=10).max()
    out["MIN10_L"] = low.rolling(10, min_periods=10).min()
    out["MAX20_H"] = high.rolling(20, min_periods=20).max()
    out["MIN20_L"] = low.rolling(20, min_periods=20).min()
    out["MAX30_H"] = high.rolling(30, min_periods=30).max()
    out["MIN30_L"] = low.rolling(30, min_periods=30).min()
    out["MAX40_H"] = high.rolling(40, min_periods=40).max()
    out["MIN40_L"] = low.rolling(40, min_periods=40).min()
    out["MAX60_H"] = high.rolling(60, min_periods=60).max()
    out["MAX260_H"] = high.rolling(260, min_periods=260).max()

    # Wilder's RSI(14): requires >= 14 price changes (i.e. >= 15 closes)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    rsi = pd.Series(np.nan, index=df.index, dtype=float)
    valid_rsi = avg_gain.notna() & avg_loss.notna()
    both_zero = valid_rsi & (avg_gain == 0.0) & (avg_loss == 0.0)
    only_gain = valid_rsi & (avg_loss == 0.0) & (avg_gain > 0.0)
    normal_rsi = valid_rsi & (avg_loss > 0.0)
    rsi.loc[both_zero] = 50.0
    rsi.loc[only_gain] = 100.0
    rs = avg_gain.loc[normal_rsi] / avg_loss.loc[normal_rsi]
    rsi.loc[normal_rsi] = 100.0 - (100.0 / (1.0 + rs))
    out["RSI14"] = rsi

    # Wilder's ATR(7) and ATR(14)
    prev_close = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    out["ATR7"] = tr.ewm(alpha=1.0 / 7.0, min_periods=7, adjust=False).mean()
    out["ATR14"] = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()

    # Rate of Change (%)
    for n in (60, 63, 120):
        prev_n = close.shift(n)
        roc_s = pd.Series(np.nan, index=df.index, dtype=float)
        valid_roc = close.notna() & prev_n.notna() & (prev_n > 0.0)
        roc_s.loc[valid_roc] = ((close.loc[valid_roc] - prev_n.loc[valid_roc]) / prev_n.loc[valid_roc]) * 100.0
        out[f"ROC{n}"] = roc_s

    # Lagged closes for IPO BASE GOD
    out["CLOSE_10D_AGO"] = close.shift(10)
    out["CLOSE_60D_AGO"] = close.shift(60)
    return out


@dataclass(frozen=True)
class ChartinkQualityResult:
    """Detailed audit outcome for Chartink setup quality filtering at a single bar."""

    strategy: str
    passed: bool
    checked_conditions: Tuple[str, ...]
    failed_conditions: Tuple[str, ...]
    passed_common_groups: Tuple[str, ...]
    group_subfailures: Dict[str, Tuple[str, ...]]
    deferred_conditions: Tuple[str, ...]
    close_at_signal: Optional[float]
    ema20_at_signal: Optional[float]
    rsi14_at_signal: Optional[float]
    volume_at_signal: Optional[float]
    rule_family: str


class ChartinkQualityEvaluator:
    """Stateless evaluator applying exact Chartink scanner quality filters per strategy."""

    @staticmethod
    def _eval_ultimate_common(row: Dict[str, float]) -> Tuple[List[str], List[str], Tuple[str, ...], Dict[str, Tuple[str, ...]]]:
        checked: List[str] = [
            "ULT_CLOSE_GT_EMA20",
            "ULT_RSI14_50_90",
            "ULT_VOL_GT_10000",
            "ULT_MAXVOL30_GT_2X_SMAVOL60",
            "ULT_SMAVOL5_LT_SMAVOL20",
            "ULT_EMA20_GT_EMA50",
            "ULT_EMA50_GT_EMA100",
            "ULT_CONTRACTION_MOMENTUM_OR_GROUPS",
        ]
        failed: List[str] = []

        c = row.get("Close")
        v = row.get("Volume")
        e20 = row.get("EMA20")
        e50 = row.get("EMA50")
        e100 = row.get("EMA100")
        rsi14 = row.get("RSI14")
        vmax30 = row.get("VOL_MAX30")
        vsma60 = row.get("VOL_SMA60")
        vsma5 = row.get("VOL_SMA5")
        vsma20 = row.get("VOL_SMA20")

        if not (_is_valid_pos(c) and _is_valid_pos(e20) and c > e20):
            failed.append("ULT_CLOSE_GT_EMA20")

        if not (_is_valid_num(rsi14) and 50.0 < rsi14 < 90.0):
            failed.append("ULT_RSI14_50_90")

        if not (_is_valid_num(v) and v > 10_000.0):
            failed.append("ULT_VOL_GT_10000")

        if not (_is_valid_pos(vmax30) and _is_valid_pos(vsma60) and vmax30 > (vsma60 * 2.0)):
            failed.append("ULT_MAXVOL30_GT_2X_SMAVOL60")

        if not (_is_valid_num(vsma5) and _is_valid_num(vsma20) and vsma5 >= 0.0 and vsma20 > 0.0 and vsma5 < vsma20):
            failed.append("ULT_SMAVOL5_LT_SMAVOL20")

        if not (_is_valid_pos(e20) and _is_valid_pos(e50) and e20 > e50):
            failed.append("ULT_EMA20_GT_EMA50")

        if not (_is_valid_pos(e50) and _is_valid_pos(e100) and e50 > e100):
            failed.append("ULT_EMA50_GT_EMA100")

        # Three alternative contraction/momentum groups (OR between groups, AND within group)
        passed_groups: List[str] = []
        group_subfailures: Dict[str, Tuple[str, ...]] = {}

        # Group 1
        g1_fail: List[str] = []
        m10h, m10l, m30h, roc60 = row.get("MAX10_H"), row.get("MIN10_L"), row.get("MAX30_H"), row.get("ROC60")
        if not (_is_valid_pos(m10h) and _is_valid_pos(m10l) and (m10h - m10l) < (m10h * 0.10)):
            g1_fail.append("G1_RANGE10_LT_10PCT")
        if not (_is_valid_pos(m30h) and _is_valid_pos(c) and (m30h - c) < (m30h * 0.10)):
            g1_fail.append("G1_PROX30_LT_10PCT")
        if not (_is_valid_num(roc60) and roc60 > 25.0):
            g1_fail.append("G1_ROC60_GT_25")
        if not g1_fail:
            passed_groups.append("ULTIMATE_GROUP_1")
        else:
            group_subfailures["ULTIMATE_GROUP_1"] = tuple(g1_fail)

        # Group 2
        g2_fail: List[str] = []
        m20h, m20l, m40h = row.get("MAX20_H"), row.get("MIN20_L"), row.get("MAX40_H")
        if not (_is_valid_pos(m20h) and _is_valid_pos(m20l) and (m20h - m20l) < (m20h * 0.12)):
            g2_fail.append("G2_RANGE20_LT_12PCT")
        if not (_is_valid_pos(m40h) and _is_valid_pos(c) and (m40h - c) < (m40h * 0.10)):
            g2_fail.append("G2_PROX40_LT_10PCT")
        if not (_is_valid_num(roc60) and roc60 > 20.0):
            g2_fail.append("G2_ROC60_GT_20")
        if not g2_fail:
            passed_groups.append("ULTIMATE_GROUP_2")
        else:
            group_subfailures["ULTIMATE_GROUP_2"] = tuple(g2_fail)

        # Group 3
        g3_fail: List[str] = []
        m40l, m60h, roc120 = row.get("MIN40_L"), row.get("MAX60_H"), row.get("ROC120")
        if not (_is_valid_pos(m40h) and _is_valid_pos(m40l) and (m40h - m40l) < (m40h * 0.15)):
            g3_fail.append("G3_RANGE40_LT_15PCT")
        if not (_is_valid_pos(m60h) and _is_valid_pos(c) and (m60h - c) < (m60h * 0.10)):
            g3_fail.append("G3_PROX60_LT_10PCT")
        if not (_is_valid_num(roc120) and roc120 > 15.0):
            g3_fail.append("G3_ROC120_GT_15")
        if not g3_fail:
            passed_groups.append("ULTIMATE_GROUP_3")
        else:
            group_subfailures["ULTIMATE_GROUP_3"] = tuple(g3_fail)

        if not passed_groups:
            failed.append("ULT_CONTRACTION_MOMENTUM_OR_GROUPS")

        return checked, failed, tuple(passed_groups), group_subfailures

    @staticmethod
    def _eval_vcp_specific(row: Dict[str, float]) -> Tuple[List[str], List[str]]:
        checked: List[str] = [
            "VCP_ATR7_LT_ATR14",
            "VCP_RANGE10_LT_RANGE30",
            "VCP_VOL_LT_SMAVOL20",
            "VCP_SMAVOL5_LT_SMAVOL10",
            "VCP_CLOSE_GT_SMA50",
            "VCP_SMA50_GT_SMA150",
            "VCP_SMA150_GT_SMA200",
            "VCP_CLOSE_GE_80PCT_MAX260H",
            "VCP_VOL_GT_50000",
            "VCP_RSI14_55_85",
            "VCP_ROC63_GT_10",
            "VCP_SMA200_GT_SMA220",
        ]
        failed: List[str] = []

        c = row.get("Close")
        v = row.get("Volume")
        atr7, atr14 = row.get("ATR7"), row.get("ATR14")
        m10h, m10l = row.get("MAX10_H"), row.get("MIN10_L")
        m30h, m30l = row.get("MAX30_H"), row.get("MIN30_L")
        vsma5, vsma10, vsma20 = row.get("VOL_SMA5"), row.get("VOL_SMA10"), row.get("VOL_SMA20")
        s50, s150, s200, s220 = row.get("SMA50"), row.get("SMA150"), row.get("SMA200"), row.get("SMA220")
        m260h = row.get("MAX260_H")
        rsi14 = row.get("RSI14")
        roc63 = row.get("ROC63")

        if not (_is_valid_pos(atr7) and _is_valid_pos(atr14) and atr7 < atr14):
            failed.append("VCP_ATR7_LT_ATR14")

        if not (
            _is_valid_pos(m10h)
            and _is_valid_pos(m10l)
            and _is_valid_pos(m30h)
            and _is_valid_pos(m30l)
            and (m10h - m10l) < (m30h - m30l)
        ):
            failed.append("VCP_RANGE10_LT_RANGE30")

        if not (_is_valid_num(v) and v >= 0.0 and _is_valid_pos(vsma20) and v < vsma20):
            failed.append("VCP_VOL_LT_SMAVOL20")

        if not (_is_valid_num(vsma5) and vsma5 >= 0.0 and _is_valid_pos(vsma10) and vsma5 < vsma10):
            failed.append("VCP_SMAVOL5_LT_SMAVOL10")

        if not (_is_valid_pos(c) and _is_valid_pos(s50) and c > s50):
            failed.append("VCP_CLOSE_GT_SMA50")

        if not (_is_valid_pos(s50) and _is_valid_pos(s150) and s50 > s150):
            failed.append("VCP_SMA50_GT_SMA150")

        if not (_is_valid_pos(s150) and _is_valid_pos(s200) and s150 > s200):
            failed.append("VCP_SMA150_GT_SMA200")

        if not (_is_valid_pos(c) and _is_valid_pos(m260h) and c >= (m260h * 0.80)):
            failed.append("VCP_CLOSE_GE_80PCT_MAX260H")

        if not (_is_valid_num(v) and v > 50_000.0):
            failed.append("VCP_VOL_GT_50000")

        if not (_is_valid_num(rsi14) and 55.0 < rsi14 < 85.0):
            failed.append("VCP_RSI14_55_85")

        if not (_is_valid_num(roc63) and roc63 > 10.0):
            failed.append("VCP_ROC63_GT_10")

        if not (_is_valid_pos(s200) and _is_valid_pos(s220) and s200 > s220):
            failed.append("VCP_SMA200_GT_SMA220")

        return checked, failed

    @staticmethod
    def _eval_ipo_specific(row: Dict[str, float]) -> Tuple[List[str], List[str]]:
        checked: List[str] = [
            "IPO_CLOSE_10D_AGO_GT_0",
            "IPO_CLOSE_60D_AGO_NOT_GT_0",
            "IPO_VOL_GT_50000",
            "IPO_RANGE10_LT_20PCT_MAX10H",
            "IPO_CLOSE_GT_90PCT_MAX10H",
            "IPO_SMAVOL5_LT_SMAVOL10",
        ]
        failed: List[str] = []

        c = row.get("Close")
        c10 = row.get("CLOSE_10D_AGO")
        c60 = row.get("CLOSE_60D_AGO")
        v = row.get("Volume")
        m10h, m10l = row.get("MAX10_H"), row.get("MIN10_L")
        vsma5, vsma10 = row.get("VOL_SMA5"), row.get("VOL_SMA10")

        if not _is_valid_pos(c10):
            failed.append("IPO_CLOSE_10D_AGO_GT_0")

        # Scanner "fails all" condition: `Close 60 days ago > 0` must NOT hold.
        if _is_valid_pos(c60):
            failed.append("IPO_CLOSE_60D_AGO_NOT_GT_0")

        if not (_is_valid_num(v) and v > 50_000.0):
            failed.append("IPO_VOL_GT_50000")

        if not (_is_valid_pos(m10h) and _is_valid_pos(m10l) and (m10h - m10l) < (m10h * 0.20)):
            failed.append("IPO_RANGE10_LT_20PCT_MAX10H")

        if not (_is_valid_pos(c) and _is_valid_pos(m10h) and c > (m10h * 0.90)):
            failed.append("IPO_CLOSE_GT_90PCT_MAX10H")

        if not (_is_valid_num(vsma5) and vsma5 >= 0.0 and _is_valid_pos(vsma10) and vsma5 < vsma10):
            failed.append("IPO_SMAVOL5_LT_SMAVOL10")

        return checked, failed

    @classmethod
    def evaluate_row(cls, row: Dict[str, float], strategy: str) -> ChartinkQualityResult:
        """Evaluate all applicable Chartink rules at a precomputed indicator row."""
        checked: List[str] = []
        failed: List[str] = []
        passed_groups: Tuple[str, ...] = ()
        group_subfailures: Dict[str, Tuple[str, ...]] = {}

        if strategy == "IPO_BASE":
            # Standalone young-IPO scanner (`IPO BASE GOD`); Ultimate Setups Common rules
            # require 60-120 session warmups that conflict with `NOT (Close(60d ago) > 0)`.
            c_ipo, f_ipo = cls._eval_ipo_specific(row)
            checked.extend(c_ipo)
            failed.extend(f_ipo)
            rule_family = "IPO_BASE_GOD_ONLY"
        elif strategy in COMMON_ULTIMATE_STRATEGIES:
            c_com, f_com, passed_groups, group_subfailures = cls._eval_ultimate_common(row)
            checked.extend(c_com)
            failed.extend(f_com)
            if strategy == "VCP":
                c_vcp, f_vcp = cls._eval_vcp_specific(row)
                checked.extend(c_vcp)
                failed.extend(f_vcp)
                rule_family = "ULTIMATE_SETUPS_COMMON_PLUS_VCP_GOD"
            else:
                rule_family = "ULTIMATE_SETUPS_COMMON"
        else:
            rule_family = "UNMAPPED_STRATEGY_FAIL_CLOSED"
            checked.append("UNKNOWN_STRATEGY")
            failed.append("UNKNOWN_STRATEGY")

        c_val = row.get("Close")
        e20_val = row.get("EMA20")
        rsi_val = row.get("RSI14")
        vol_val = row.get("Volume")

        return ChartinkQualityResult(
            strategy=strategy,
            passed=(len(failed) == 0),
            checked_conditions=tuple(checked),
            failed_conditions=tuple(failed),
            passed_common_groups=passed_groups,
            group_subfailures=group_subfailures,
            deferred_conditions=DEFERRED_MARKET_CAP_CONDITIONS.get(strategy, ()),
            close_at_signal=(float(c_val) if _is_valid_num(c_val) else None),
            ema20_at_signal=(float(e20_val) if _is_valid_num(e20_val) else None),
            rsi14_at_signal=(float(rsi_val) if _is_valid_num(rsi_val) else None),
            volume_at_signal=(float(vol_val) if _is_valid_num(vol_val) else None),
            rule_family=rule_family,
        )

    @classmethod
    def evaluate_df_at(
        cls,
        ci_df: pd.DataFrame,
        pos: int,
        strategy: str,
    ) -> ChartinkQualityResult:
        """Evaluate Chartink filters using strictly data available at row index `pos`."""
        if pos < 0 or pos >= len(ci_df):
            return ChartinkQualityResult(
                strategy=strategy,
                passed=False,
                checked_conditions=("BAR_INDEX_VALID",),
                failed_conditions=("BAR_INDEX_INVALID",),
                passed_common_groups=(),
                group_subfailures={},
                deferred_conditions=DEFERRED_MARKET_CAP_CONDITIONS.get(strategy, ()),
                close_at_signal=None,
                ema20_at_signal=None,
                rsi14_at_signal=None,
                volume_at_signal=None,
                rule_family="INVALID_POS",
            )
        row_ser = ci_df.iloc[pos]
        row_dict = {col: float(row_ser[col]) for col in ci_df.columns}
        return cls.evaluate_row(row_dict, strategy)

