"""V9 Market-Cap-Tier Index Regime Engine (CNX Smallcap / CNX Midcap / Nifty 500 20DMA)."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd


class CapTier(str, Enum):
    SMALLCAP = "SMALLCAP_0_5000CR"
    MIDCAP = "MIDCAP_5000_20000CR"
    LARGECAP = "ABOVE_20000CR"
    UNKNOWN = "UNKNOWN_MCAP"


class TierIndexRegime(str, Enum):
    UPTREND = "UPTREND"
    SIDEWAYS = "SIDEWAYS"
    DOWNTREND = "DOWNTREND"


CAP_TIER_INDEX_KEY: Dict[CapTier, str] = {
    CapTier.SMALLCAP: "CNX_SMALLCAP",
    CapTier.MIDCAP: "CNX_MIDCAP",
    CapTier.LARGECAP: "NIFTY_500",
}

IND_CLOSE_ALL_MATCH_NAMES: Dict[str, str] = {
    "NIFTY SMALLCAP 100": "CNX_SMALLCAP",
    "CNX SMALLCAP": "CNX_SMALLCAP",
    "NIFTY MIDCAP 100": "CNX_MIDCAP",
    "CNX MIDCAP": "CNX_MIDCAP",
    "NIFTY 500": "NIFTY_500",
}


@dataclass(frozen=True)
class Index20DMARegimeConfig:
    """Parameters governing causal 20DMA index trend classification & cap-tier cutoffs."""

    smallcap_max_cr: float = 5_000.0
    midcap_max_cr: float = 20_000.0
    sma_period: int = 20
    slope_lookback: int = 5
    uptrend_min_slope_pct: float = 0.0
    downtrend_max_slope_pct: float = 0.0


@dataclass(frozen=True)
class DailyIndexRegimeSnapshot:
    session_date: date
    index_key: str
    close: float
    sma20: Optional[float]
    sma20_slope_pct: Optional[float]
    pct_vs_sma20: Optional[float]
    regime: TierIndexRegime


def resolve_cap_tier(
    market_cap_cr: Optional[float],
    cfg: Index20DMARegimeConfig = Index20DMARegimeConfig(),
) -> Tuple[CapTier, str]:
    """Map INR-Crore market cap to its governing tier and benchmark index key."""
    if market_cap_cr is None or market_cap_cr <= 0.0:
        return CapTier.UNKNOWN, "NIFTY_500"
    if market_cap_cr <= cfg.smallcap_max_cr:
        return CapTier.SMALLCAP, CAP_TIER_INDEX_KEY[CapTier.SMALLCAP]
    if market_cap_cr <= cfg.midcap_max_cr:
        return CapTier.MIDCAP, CAP_TIER_INDEX_KEY[CapTier.MIDCAP]
    return CapTier.LARGECAP, CAP_TIER_INDEX_KEY[CapTier.LARGECAP]


def _parse_ind_date(raw: str) -> Optional[date]:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%d-%m-%Y", "%d-%b-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def load_tier_index_series_from_vault(
    vault_root: Path,
    *,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> Dict[str, pd.DataFrame]:
    """
    Load daily OHLC series for CNX_SMALLCAP (`NIFTY Smallcap 100`), CNX_MIDCAP (`NIFTY Midcap 100`),
    and NIFTY_500 (`Nifty 500`) from local `benchmarks/ind_close_all/*.csv` vault files.
    """
    ind_dir = Path(vault_root) / "benchmarks" / "ind_close_all"
    if not ind_dir.exists():
        raise FileNotFoundError(f"Benchmark vault directory not found: {ind_dir}")

    records: Dict[str, Dict[date, Tuple[float, float, float, float]]] = {
        "CNX_SMALLCAP": {},
        "CNX_MIDCAP": {},
        "NIFTY_500": {},
    }

    for csv_path in sorted(ind_dir.rglob("*.csv")):
        with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                idx_name = " ".join((row.get("Index Name") or "").strip().upper().split())
                idx_key = IND_CLOSE_ALL_MATCH_NAMES.get(idx_name)
                if idx_key is None:
                    continue
                dt = _parse_ind_date(row.get("Index Date", ""))
                if dt is None:
                    continue
                if start_date is not None and dt < start_date:
                    continue
                if end_date is not None and dt > end_date:
                    continue
                try:
                    c_val = float(str(row.get("Closing Index Value", "")).replace(",", "").strip())
                    o_s = str(row.get("Open Index Value", "")).replace(",", "").strip()
                    h_s = str(row.get("High Index Value", "")).replace(",", "").strip()
                    l_s = str(row.get("Low Index Value", "")).replace(",", "").strip()
                    o_val = float(o_s) if o_s and o_s not in ("-", "NA") else c_val
                    h_val = float(h_s) if h_s and h_s not in ("-", "NA") else c_val
                    l_val = float(l_s) if l_s and l_s not in ("-", "NA") else c_val
                except ValueError:
                    continue
                records[idx_key][dt] = (o_val, h_val, l_val, c_val)

    out: Dict[str, pd.DataFrame] = {}
    for idx_key, dt_map in records.items():
        if not dt_map:
            out[idx_key] = pd.DataFrame(columns=["Open", "High", "Low", "Close"])
            continue
        dates_sorted = sorted(dt_map.keys())
        vals = [dt_map[d] for d in dates_sorted]
        out[idx_key] = pd.DataFrame(
            {
                "Open": np.array([v[0] for v in vals], dtype=np.float64),
                "High": np.array([v[1] for v in vals], dtype=np.float64),
                "Low": np.array([v[2] for v in vals], dtype=np.float64),
                "Close": np.array([v[3] for v in vals], dtype=np.float64),
            },
            index=pd.to_datetime(dates_sorted),
        )
    return out


class TierIndexRegimeTable:
    """
    Forward-causal daily 20DMA regime lookup across CNX_SMALLCAP, CNX_MIDCAP, and NIFTY_500.

    On any decision date `D`, only index closes `<= D` are used to compute SMA(20) and its
    5-session slope—zero lookahead bias.
    """

    def __init__(
        self,
        index_dfs: Dict[str, pd.DataFrame],
        config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
    ) -> None:
        self.config = config
        self._snapshots: Dict[str, Dict[date, DailyIndexRegimeSnapshot]] = {}
        self._sorted_dates: Dict[str, List[date]] = {}
        for idx_key, df in index_dfs.items():
            snaps = self._build_index_snapshots(idx_key, df, config)
            self._snapshots[idx_key] = snaps
            self._sorted_dates[idx_key] = sorted(snaps.keys())

    @classmethod
    def from_vault(
        cls,
        vault_root: Path,
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
    ) -> "TierIndexRegimeTable":
        dfs = load_tier_index_series_from_vault(vault_root, start_date=start_date, end_date=end_date)
        return cls(dfs, config=config)

    @staticmethod
    def _build_index_snapshots(
        index_key: str,
        df: pd.DataFrame,
        cfg: Index20DMARegimeConfig,
    ) -> Dict[date, DailyIndexRegimeSnapshot]:
        if df.empty:
            return {}
        ordered = df.sort_index()
        closes = ordered["Close"].astype(float)
        sma20_s = closes.rolling(cfg.sma_period, min_periods=cfg.sma_period).mean()
        sma20_prev_s = sma20_s.shift(cfg.slope_lookback)

        out: Dict[date, DailyIndexRegimeSnapshot] = {}
        for ts, close_v, sma_v, sma_pv in zip(ordered.index, closes.values, sma20_s.values, sma20_prev_s.values):
            d = ts.date() if hasattr(ts, "date") else ts
            c_f = float(close_v)
            if not np.isfinite(sma_v) or not np.isfinite(sma_pv) or float(sma_pv) <= 0.0:
                out[d] = DailyIndexRegimeSnapshot(
                    session_date=d,
                    index_key=index_key,
                    close=c_f,
                    sma20=None,
                    sma20_slope_pct=None,
                    pct_vs_sma20=None,
                    regime=TierIndexRegime.DOWNTREND,
                )
                continue

            s_f = float(sma_v)
            sp_f = float(sma_pv)
            slope_pct = ((s_f - sp_f) / sp_f) * 100.0
            dist_pct = ((c_f - s_f) / s_f) * 100.0

            if c_f > s_f and slope_pct > cfg.uptrend_min_slope_pct:
                reg = TierIndexRegime.UPTREND
            elif c_f < s_f and slope_pct < cfg.downtrend_max_slope_pct:
                reg = TierIndexRegime.DOWNTREND
            else:
                reg = TierIndexRegime.SIDEWAYS

            out[d] = DailyIndexRegimeSnapshot(
                session_date=d,
                index_key=index_key,
                close=round(c_f, 4),
                sma20=round(s_f, 4),
                sma20_slope_pct=round(slope_pct, 4),
                pct_vs_sma20=round(dist_pct, 4),
                regime=reg,
            )
        return out

    def get_snapshot(self, index_key: str, decision_date: date) -> Optional[DailyIndexRegimeSnapshot]:
        """Return causal snapshot on `decision_date` or the most recent session `<= decision_date`."""
        snaps = self._snapshots.get(index_key, {})
        if decision_date in snaps:
            return snaps[decision_date]
        dates_s = self._sorted_dates.get(index_key, [])
        if not dates_s:
            return None
        from bisect import bisect_right

        pos = bisect_right(dates_s, decision_date) - 1
        if pos < 0:
            return None
        return snaps[dates_s[pos]]

    def resolve_for_stock(
        self,
        market_cap_cr: Optional[float],
        decision_date: date,
    ) -> Tuple[CapTier, str, Optional[DailyIndexRegimeSnapshot]]:
        """Resolve `(CapTier, index_key, DailyIndexRegimeSnapshot)` for a stock on `decision_date`."""
        tier, idx_key = resolve_cap_tier(market_cap_cr, self.config)
        if tier == CapTier.UNKNOWN:
            return tier, idx_key, None
        return tier, idx_key, self.get_snapshot(idx_key, decision_date)

    def all_snapshots(self) -> Iterable[DailyIndexRegimeSnapshot]:
        for idx_key in sorted(self._snapshots.keys()):
            for dt in self._sorted_dates[idx_key]:
                yield self._snapshots[idx_key][dt]
