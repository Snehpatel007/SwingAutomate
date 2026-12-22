"""M7EffectiveCloseSeries, Gate 1 bar integrity, PIT universe, PIT CA adjustment, and historical loader."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import logging
import math
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Set, Tuple

import pandas as pd
import yfinance as yf

from swing_automate.backtest_engine.calendar_engine import M7SessionCalendar
from swing_automate.backtest_engine.models import (
    CorporateActionEvent,
    CorporateActionType,
    DataIntegrityAbortError,
    SimulationMode,
    UniverseScope,
)
from swing_automate.data.symbol_mapping import SymbolMapper

logger = logging.getLogger(__name__)


# =============================================================================
# SEBI 15-Oct-2026 §4.3.2 CAS Reference Price & M7EffectiveCloseSeries (B4)
# =============================================================================


@dataclass(frozen=True)
class CASResolutionRecord:
    symbol: str
    session_date: date
    ref_price: float
    ref_tier: str  # "FINAL_15M_VWAP", "INTRADAY_LTP", "PREV_CLOSE_CA_ADJ"
    equilibrium_price: Optional[float]
    official_close_price: float
    equilibrium_matched: bool


class M7EffectiveCloseSeries:
    """
    Downstream effective valuation & closing-price series preserving frozen M1 OHLCVCache.Close 100% untouched.
    Resolves P_cas_official via SEBI §4.3.2 ladder when CAS applies, otherwise passes through M1 Close.
    Also builds read-only projected DataFrames so frozen M2-M6 read identical effective closes.
    """

    def __init__(self) -> None:
        self._overrides: Dict[Tuple[str, date], float] = {}
        self._cas_records: Dict[Tuple[str, date], CASResolutionRecord] = {}
        self.finalized_cas_dates: Set[date] = set()

    @staticmethod
    def compute_sebi_432_reference_price(
        final_15m_trades: Optional[List[Tuple[float, int]]] = None,
        earlier_continuous_ltp: Optional[float] = None,
        prev_effective_close: Optional[float] = None,
        ex_date_ca_multiplier: float = 1.0,
    ) -> Tuple[float, str]:
        """
        SEBI HO/47/11/11(3)2025-MRD-POD2/I/23843/2026 §4.3.2 three-tier reference price hierarchy:
        1. VWAP of trades in final 15 mins prior to continuous cutoff.
        2. Earlier continuous session LTP if zero trades in final 15 mins.
        3. Corporate-action-adjusted previous effective close if zero trades all day.
        """
        if final_15m_trades:
            total_vol = sum(v for _, v in final_15m_trades if v > 0)
            if total_vol > 0:
                vwap = sum(p * v for p, v in final_15m_trades if v > 0) / float(total_vol)
                return round(vwap, 4), "FINAL_15M_VWAP"

        if earlier_continuous_ltp is not None and math.isfinite(earlier_continuous_ltp) and earlier_continuous_ltp > 0:
            return float(earlier_continuous_ltp), "INTRADAY_LTP"

        if prev_effective_close is not None and math.isfinite(prev_effective_close) and prev_effective_close > 0:
            adj_prev = float(prev_effective_close) / float(ex_date_ca_multiplier)
            return round(adj_prev, 4), "PREV_CLOSE_CA_ADJ"

        raise ValueError("Cannot compute SEBI §4.3.2 reference price: all three inputs unavailable")

    def record_cas_finality(
        self,
        symbol: str,
        session_date: date,
        ref_price: float,
        ref_tier: str,
        equilibrium_price: Optional[float],
    ) -> CASResolutionRecord:
        sym = symbol.strip().upper()
        matched = equilibrium_price is not None and math.isfinite(equilibrium_price) and equilibrium_price > 0
        official = float(equilibrium_price) if matched else float(ref_price)
        rec = CASResolutionRecord(
            symbol=sym,
            session_date=session_date,
            ref_price=float(ref_price),
            ref_tier=ref_tier,
            equilibrium_price=float(equilibrium_price) if matched else None,
            official_close_price=official,
            equilibrium_matched=matched,
        )
        self._overrides[(sym, session_date)] = official
        self._cas_records[(sym, session_date)] = rec
        self.finalized_cas_dates.add(session_date)
        return rec

    def set_effective_close(self, symbol: str, session_date: date, close_price: float) -> None:
        self._overrides[(symbol.strip().upper(), session_date)] = float(close_price)

    def get_effective_close(self, symbol: str, session_date: date, raw_close: float) -> float:
        return self._overrides.get((symbol.strip().upper(), session_date), float(raw_close))

    def get_cas_record(self, symbol: str, session_date: date) -> Optional[CASResolutionRecord]:
        return self._cas_records.get((symbol.strip().upper(), session_date))

    def project_dataframe(self, symbol: str, raw_df: pd.DataFrame) -> pd.DataFrame:
        """
        Return a read-only view (or modified copy when CAS overrides exist) with Close updated
        from M7EffectiveCloseSeries, leaving M1 OHLCVCache SQLite completely untouched.
        """
        if raw_df is None or raw_df.empty:
            return raw_df
        sym = symbol.strip().upper()
        has_any = any(s == sym for (s, _) in self._overrides)
        if not has_any:
            return raw_df
        projected = raw_df.copy(deep=True)

        for idx in projected.index:
            d = idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date()
            if (sym, d) in self._overrides:
                eff = self._overrides[(sym, d)]
                projected.at[idx, "Close"] = eff
                if eff > float(projected.at[idx, "High"]):
                    projected.at[idx, "High"] = eff
                if eff < float(projected.at[idx, "Low"]):
                    projected.at[idx, "Low"] = eff
        return projected


# =============================================================================
# Gate 1 Bar Integrity Validator (§4.1.4 & §7.1.2)
# =============================================================================


@dataclass(frozen=True)
class BarIntegrityResult:
    is_valid: bool
    is_halt_bar: bool
    is_fatal_defect: bool
    reason_code: str


class BarIntegrityValidator:
    """Enforces zero-volume / OHLC structural integrity per Mode A vs Mode B."""

    @staticmethod
    def validate_bar(
        symbol: str,
        session_date: date,
        open_p: float,
        high_p: float,
        low_p: float,
        close_p: float,
        volume: int,
        mode: SimulationMode,
        has_exchange_halt_log: bool = False,
    ) -> BarIntegrityResult:
        vals = (open_p, high_p, low_p, close_p)
        if any(v is None or not math.isfinite(v) or v <= 0.0 for v in vals) or volume < 0:
            msg = f"Corrupted OHLCV values for {symbol} on {session_date}"
            if mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
                raise DataIntegrityAbortError(msg)
            return BarIntegrityResult(False, False, True, "NON_POSITIVE_OR_NAN_OHLCV")

        if low_p > min(open_p, close_p) or high_p < max(open_p, close_p) or low_p > high_p:
            msg = f"OHLC geometric violation for {symbol} on {session_date}"
            if mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
                raise DataIntegrityAbortError(msg)
            return BarIntegrityResult(False, False, True, "OHLC_GEOMETRIC_VIOLATION")

        if volume == 0:
            if high_p > low_p:
                msg = f"Zero-volume wide-range anomaly (Vol=0, High={high_p}>Low={low_p}) for {symbol} on {session_date}"
                if mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
                    raise DataIntegrityAbortError(msg)
                return BarIntegrityResult(False, False, True, "ZERO_VOL_WIDE_RANGE_ANOMALY")

            # Vol == 0 and O == H == L == C -> valid ONLY if corroborated by exchange halt metadata
            if not (open_p == high_p == low_p == close_p):
                msg = f"Zero-volume bar with non-flat prices for {symbol} on {session_date}"
                if mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
                    raise DataIntegrityAbortError(msg)
                return BarIntegrityResult(False, False, True, "UNVERIFIED_ZERO_VOLUME_BAR")

            if has_exchange_halt_log:
                return BarIntegrityResult(True, True, False, "EXCHANGE_HALT_VERIFIED")
            msg = f"Unverified zero-volume flat bar lacking halt flag for {symbol} on {session_date}"
            if mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
                raise DataIntegrityAbortError(msg)
            return BarIntegrityResult(False, False, True, "UNVERIFIED_ZERO_VOLUME_BAR")

        return BarIntegrityResult(True, False, False, "VALID_BAR")


# =============================================================================
# Dual-Layer Point-in-Time Historical Universe (§7.1)
# =============================================================================


@dataclass
class PITConstituentMetadata:
    symbol: str
    is_etf: bool = False
    is_new_gold_etf: bool = False
    listing_date: Optional[date] = None
    delisting_date: Optional[date] = None
    suspended_dates: Set[date] = field(default_factory=set)
    cas_effective_date: Optional[date] = None
    pcas_dates: Set[date] = field(default_factory=set)
    spos_events: Dict[date, str] = field(default_factory=dict)  # date -> SPOSCategory value
    nifty50_intervals: List[Tuple[date, Optional[date]]] = field(default_factory=list)
    nifty500_intervals: List[Tuple[date, Optional[date]]] = field(default_factory=list)
    sector: str = "General"
    industry: str = "General"


class PITUniverseManager:
    """
    Separates Layer A (Nifty 50 / Nifty 500 strictly for M6 breadth & benchmarks)
    from Layer B (PIT or Constructed Research equity universe for M1-M5 screening).
    Never fabricates Nifty 500 membership when effective-dated index records are absent.
    """

    def __init__(
        self,
        metadata: Optional[Dict[str, PITConstituentMetadata]] = None,
        universe_scope: UniverseScope = UniverseScope.ALL_NSE_EQ_PIT,
        has_pit_rebalance_logs: bool = False,
        has_delisted_securities: bool = False,
        has_listing_dates: Optional[bool] = None,
        nifty500_source: str = "UNSPECIFIED",
    ) -> None:
        self.metadata: Dict[str, PITConstituentMetadata] = {
            k.strip().upper(): v for k, v in (metadata or {}).items()
        }
        self.requested_universe_scope = universe_scope
        self.has_pit_rebalance_logs = has_pit_rebalance_logs
        self.has_delisted_securities = has_delisted_securities
        self.has_listing_dates = (
            has_listing_dates
            if has_listing_dates is not None
            else any(m.listing_date is not None for m in self.metadata.values())
        )
        self.nifty500_source = nifty500_source
        self.warnings: List[str] = []

        if not has_pit_rebalance_logs and universe_scope in (
            UniverseScope.ALL_NSE_EQ_PIT,
            UniverseScope.NIFTY_500_PIT_ONLY,
        ):
            self.effective_universe_scope = UniverseScope.CONSTRUCTED_RESEARCH_UNIVERSE
            self.warnings.append(
                "UNIVERSE_DOWNGRADED_TO_CONSTRUCTED_RESEARCH_UNIVERSE: PIT rebalance/delisting archives unavailable"
            )
        else:
            self.effective_universe_scope = universe_scope

        self.universe_scope = universe_scope
        if not has_pit_rebalance_logs:
            self.warnings.append("SURVIVORSHIP_BIAS_WARNING: Static equity/index list without PIT rebalance/delisting archives")
        if not has_delisted_securities:
            self.warnings.append("MISSING_DELISTED_SECURITIES_WARNING: Delisted/merged NSE tickers absent from historical sample")

    @staticmethod
    def _in_intervals(d: date, intervals: List[Tuple[date, Optional[date]]]) -> bool:
        for start, end in intervals:
            if d >= start and (end is None or d < end):
                return True
        return False

    def is_in_nifty500(self, symbol: str, d: date) -> bool:
        meta = self.metadata.get(symbol.strip().upper())
        if meta is None or not meta.nifty500_intervals:
            return False
        return self._in_intervals(d, meta.nifty500_intervals)

    def is_in_nifty50(self, symbol: str, d: date) -> bool:
        meta = self.metadata.get(symbol.strip().upper())
        if meta is None or not meta.nifty50_intervals:
            return False
        return self._in_intervals(d, meta.nifty50_intervals)

    def is_etf(self, symbol: str) -> bool:
        sym = symbol.strip().upper()
        meta = self.metadata.get(sym)
        if meta is not None:
            return meta.is_etf
        return sym.endswith("BEES") or sym.endswith("ETF")

    def is_cas_eligible(self, symbol: str, d: date) -> bool:
        if d < M7SessionCalendar.CAS_PHASE1_START:
            return False
        meta = self.metadata.get(symbol.strip().upper())
        if meta is None or meta.cas_effective_date is None:
            return False
        return d >= meta.cas_effective_date

    def evaluate_candidate_eligibility(self, symbol: str, d: date) -> Tuple[bool, str]:
        sym = symbol.strip().upper()
        if self.is_etf(sym):
            return False, "NON_EQUITY_ETF_EXCLUDED"

        meta = self.metadata.get(sym)
        if meta is not None:
            if meta.listing_date is not None and d < meta.listing_date:
                return False, "PRE_IPO_NOT_LISTED"
            if meta.delisting_date is not None and d >= meta.delisting_date:
                return False, "DELISTED_EXCLUDED"
            if d in meta.suspended_dates:
                return False, "SUSPENDED_EXCLUDED"
            if d in meta.pcas_dates:
                return False, "PCAS_ILLIQUID_EXCLUDED"
            if d in meta.spos_events:
                cat = meta.spos_events[d]
                return False, f"{cat}_EXCLUDED" if not cat.endswith("EXCLUDED") else cat

        if self.universe_scope == UniverseScope.NIFTY_500_PIT_ONLY and not self.is_in_nifty500(sym, d):
            return False, "OUTSIDE_NIFTY_500_PIT"

        if self.effective_universe_scope == UniverseScope.CONSTRUCTED_RESEARCH_UNIVERSE:
            return True, "CONSTRUCTED_RESEARCH_ELIGIBLE"
        return True, "PIT_ELIGIBLE"

    def get_universe_quality_metadata(self) -> Dict[str, Any]:
        return {
            "requested_scope": self.requested_universe_scope.value,
            "effective_scope": self.effective_universe_scope.value,
            "is_genuine_pit": bool(self.has_pit_rebalance_logs and self.has_delisted_securities),
            "has_pit_rebalance_logs": self.has_pit_rebalance_logs,
            "has_delisted_securities": self.has_delisted_securities,
            "has_listing_dates": self.has_listing_dates,
            "nifty500_source": self.nifty500_source,
            "total_symbols_registered": len(self.metadata),
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_effective_dated_csvs(
        cls,
        listing_delisting_csv: Optional[Path] = None,
        index_intervals_csv: Optional[Path] = None,
        universe_scope: UniverseScope = UniverseScope.ALL_NSE_EQ_PIT,
    ) -> "PITUniverseManager":
        """Load genuine effective-dated listing/delisting & Nifty 50/500 membership records when supplied."""
        import csv

        meta: Dict[str, PITConstituentMetadata] = {}
        has_delisted = False
        has_listings = False
        has_rebal = False

        if listing_delisting_csv is not None and listing_delisting_csv.exists():
            with open(listing_delisting_csv, "r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    sym = (r.get("symbol") or r.get("Symbol") or "").strip().upper()
                    if not sym:
                        continue
                    list_s = (r.get("listing_date") or "").strip()
                    delist_s = (r.get("delisting_date") or "").strip()
                    ld = date.fromisoformat(list_s) if list_s else None
                    dd = date.fromisoformat(delist_s) if delist_s else None
                    if ld is not None:
                        has_listings = True
                    if dd is not None:
                        has_delisted = True
                    meta[sym] = PITConstituentMetadata(
                        symbol=sym,
                        is_etf=(r.get("is_etf", "").strip().lower() in ("1", "true", "yes")),
                        listing_date=ld,
                        delisting_date=dd,
                        sector=(r.get("sector") or "General").strip(),
                        industry=(r.get("industry") or "General").strip(),
                    )

        if index_intervals_csv is not None and index_intervals_csv.exists():
            with open(index_intervals_csv, "r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    sym = (r.get("symbol") or r.get("Symbol") or "").strip().upper()
                    idx_name = (r.get("index_name") or r.get("index") or "").strip().upper()
                    s_str = (r.get("start_date") or r.get("entry_date") or "").strip()
                    e_str = (r.get("end_date") or r.get("exit_date") or "").strip()
                    if not sym or not s_str:
                        continue
                    has_rebal = True
                    sd = date.fromisoformat(s_str)
                    ed = date.fromisoformat(e_str) if e_str else None
                    m = meta.setdefault(sym, PITConstituentMetadata(symbol=sym))
                    if idx_name in ("NIFTY50", "NIFTY 50"):
                        m.nifty50_intervals.append((sd, ed))
                    elif idx_name in ("NIFTY500", "NIFTY 500"):
                        m.nifty500_intervals.append((sd, ed))

        return cls(
            metadata=meta,
            universe_scope=universe_scope,
            has_pit_rebalance_logs=has_rebal,
            has_delisted_securities=has_delisted,
            has_listing_dates=has_listings,
            nifty500_source=str(index_intervals_csv) if has_rebal else "NONE",
        )


# =============================================================================
# Mode B Point-in-Time Corporate Action Price/Volume Adjuster (§6.2)
# =============================================================================


class PITCorporateActionAdjuster:
    """Applies causal Mode B P/k and V*k adjustments strictly on ex-date T_ex."""

    @staticmethod
    def apply_ex_date_adjustment(
        df: pd.DataFrame,
        ex_date: date,
        multiplier_k: float,
    ) -> pd.DataFrame:
        if df is None or df.empty or multiplier_k <= 0.0:
            return df
        adj = df.copy(deep=True)
        mask = adj.index.map(lambda ts: (ts.date() if hasattr(ts, "date") else pd.Timestamp(ts).date()) < ex_date)
        for col in ("Open", "High", "Low", "Close"):
            adj.loc[mask, col] = adj.loc[mask, col].astype(float) / float(multiplier_k)
        adj.loc[mask, "Volume"] = (adj.loc[mask, "Volume"].astype(float) * float(multiplier_k)).round().astype(int)
        return adj


# =============================================================================
# Historical OHLCV Data Loader & Dedicated Backtest SQLite Cache
# =============================================================================


# Verified liquid NSE EQ universe spanning multiple sectors (~50 core Nifty/midcap stocks)
# plus benchmark indices NIFTY50 (^NSEI) and NIFTY500 (^CRSLDX)
DEFAULT_BACKTEST_EQUITIES: Dict[str, Tuple[str, str]] = {
    "RELIANCE": ("Energy", "Oil & Gas"),
    "TCS": ("IT", "IT Services"),
    "HDFCBANK": ("Financials", "Private Banks"),
    "ICICIBANK": ("Financials", "Private Banks"),
    "INFY": ("IT", "IT Services"),
    "SBIN": ("Financials", "Public Banks"),
    "BHARTIARTL": ("Telecom", "Telecom Services"),
    "LT": ("Industrials", "Engineering & Construction"),
    "ITC": ("Consumer", "FMCG"),
    "AXISBANK": ("Financials", "Private Banks"),
    "KOTAKBANK": ("Financials", "Private Banks"),
    "BAJFINANCE": ("Financials", "NBFC"),
    "HINDUNILVR": ("Consumer", "FMCG"),
    "SUNPHARMA": ("Healthcare", "Pharmaceuticals"),
    "MARUTI": ("Auto", "Automobiles"),
    "M&M": ("Auto", "Automobiles"),
    "TATAMOTORS": ("Auto", "Automobiles"),
    "TATASTEEL": ("Metals", "Steel"),
    "JSWSTEEL": ("Metals", "Steel"),
    "HINDALCO": ("Metals", "Aluminium"),
    "NTPC": ("Utilities", "Power"),
    "POWERGRID": ("Utilities", "Power"),
    "TITAN": ("Consumer", "Jewellery & Retail"),
    "TRENT": ("Consumer", "Apparel Retail"),
    "BEL": ("Industrials", "Defence Electronics"),
    "HAL": ("Industrials", "Aerospace & Defence"),
    "SIEMENS": ("Industrials", "Capital Goods"),
    "ABB": ("Industrials", "Capital Goods"),
    "CGPOWER": ("Industrials", "Capital Goods"),
    "CUMMINSIND": ("Industrials", "Industrial Machinery"),
    "DIXON": ("Consumer", "Consumer Electronics"),
    "PERSISTENT": ("IT", "IT Services"),
    "COFORGE": ("IT", "IT Services"),
    "HCLTECH": ("IT", "IT Services"),
    "TECHM": ("IT", "IT Services"),
    "DRREDDY": ("Healthcare", "Pharmaceuticals"),
    "CIPLA": ("Healthcare", "Pharmaceuticals"),
    "DIVISLAB": ("Healthcare", "Pharmaceuticals"),
    "APOLLOHOSP": ("Healthcare", "Hospitals"),
    "ULTRACEMCO": ("Materials", "Cement"),
    "GRASIM": ("Materials", "Cement & Textiles"),
    "ADANIPORTS": ("Industrials", "Ports & Logistics"),
    "COALINDIA": ("Energy", "Mining"),
    "ONGC": ("Energy", "Oil & Gas"),
    "BPCL": ("Energy", "Refining & Marketing"),
    "BAJAJ-AUTO": ("Auto", "Two Wheelers"),
    "TVSMOTOR": ("Auto", "Two Wheelers"),
    "EICHERMOT": ("Auto", "Commercial & Two Wheelers"),
    "INDHOTEL": ("Consumer", "Hotels"),
    "JINDALSAW": ("Metals", "Steel Pipes"),
    "DEEPAKFERT": ("Materials", "Chemicals"),
}


class HistoricalBacktestDataLoader:
    """
    Manages isolated M7 historical OHLCV storage (evaluations/m7_ohlcv_cache.db)
    so frozen M1 data_cache.db is never mutated.
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or (
            Path(__file__).resolve().parent.parent.parent / "evaluations" / "m7_ohlcv_cache.db"
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ohlcv_bars (
                    symbol TEXT NOT NULL,
                    date TEXT NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume INTEGER NOT NULL,
                    PRIMARY KEY (symbol, date)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_ohlcv_bars (
                    symbol TEXT NOT NULL,
                    date TEXT NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume INTEGER NOT NULL,
                    PRIMARY KEY (symbol, date)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS corporate_actions (
                    symbol TEXT NOT NULL,
                    ex_date TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    ratio REAL NOT NULL DEFAULT 1.0,
                    dividend_per_share REAL NOT NULL DEFAULT 0.0,
                    source TEXT NOT NULL DEFAULT 'UNKNOWN',
                    PRIMARY KEY (symbol, ex_date, action_type)
                )
                """
            )
            conn.commit()

    def save_symbol_df(self, symbol: str, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        sym = symbol.strip().upper()
        rows = []
        for idx, row in df.iterrows():
            d_str = idx.date().isoformat() if hasattr(idx, "date") else str(idx)[:10]
            rows.append(
                (
                    sym,
                    d_str,
                    float(row["Open"]),
                    float(row["High"]),
                    float(row["Low"]),
                    float(row["Close"]),
                    int(row["Volume"]),
                )
            )
        with self._connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO ohlcv_bars (symbol, date, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

    def load_symbol_df(
        self,
        symbol: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> pd.DataFrame:
        sym = symbol.strip().upper()
        query = "SELECT date, open, high, low, close, volume FROM ohlcv_bars WHERE symbol = ?"
        params: List[str] = [sym]
        if start_date is not None:
            query += " AND date >= ?"
            params.append(start_date.isoformat())
        if end_date is not None:
            query += " AND date <= ?"
            params.append(end_date.isoformat())
        query += " ORDER BY date ASC"

        with self._connect() as conn:
            df = pd.read_sql_query(query, conn, params=params)
        if df.empty:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        df["Date"] = pd.to_datetime(df["date"])
        df = df.set_index("Date")[["open", "high", "low", "close", "volume"]]
        df.columns = ["Open", "High", "Low", "Close", "Volume"]
        return df

    def list_cached_symbols(self) -> List[str]:
        with self._connect() as conn:
            cur = conn.execute("SELECT DISTINCT symbol FROM ohlcv_bars ORDER BY symbol ASC")
            return [r[0] for r in cur.fetchall()]

    def list_raw_cached_symbols(self) -> List[str]:
        with self._connect() as conn:
            cur = conn.execute("SELECT DISTINCT symbol FROM raw_ohlcv_bars ORDER BY symbol ASC")
            return [r[0] for r in cur.fetchall()]

    def has_raw_and_ca_cache(self) -> bool:
        with self._connect() as conn:
            raw_cnt = conn.execute("SELECT COUNT(*) FROM raw_ohlcv_bars").fetchone()[0]
            return raw_cnt > 0

    def save_raw_symbol_df(self, symbol: str, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        sym = symbol.strip().upper()
        rows = []
        for idx, row in df.iterrows():
            d_str = idx.date().isoformat() if hasattr(idx, "date") else str(idx)[:10]
            rows.append(
                (
                    sym,
                    d_str,
                    float(row["Open"]),
                    float(row["High"]),
                    float(row["Low"]),
                    float(row["Close"]),
                    int(row["Volume"]),
                )
            )
        with self._connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO raw_ohlcv_bars (symbol, date, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

    def load_raw_symbol_df(
        self,
        symbol: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> pd.DataFrame:
        sym = symbol.strip().upper()
        query = "SELECT date, open, high, low, close, volume FROM raw_ohlcv_bars WHERE symbol = ?"
        params: List[str] = [sym]
        if start_date is not None:
            query += " AND date >= ?"
            params.append(start_date.isoformat())
        if end_date is not None:
            query += " AND date <= ?"
            params.append(end_date.isoformat())
        query += " ORDER BY date ASC"

        with self._connect() as conn:
            df = pd.read_sql_query(query, conn, params=params)
        if df.empty:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        df["Date"] = pd.to_datetime(df["date"])
        df = df.set_index("Date")[["open", "high", "low", "close", "volume"]]
        df.columns = ["Open", "High", "Low", "Close", "Volume"]
        return df

    def save_corporate_actions(self, events: List[CorporateActionEvent], source: str = "EXCHANGE_FEED") -> None:
        if not events:
            return
        rows = [
            (
                ev.symbol.strip().upper(),
                ev.ex_date.isoformat(),
                ev.action_type.value,
                float(ev.multiplier),
                float(ev.dividend_per_share),
                source,
            )
            for ev in events
        ]
        with self._connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO corporate_actions (symbol, ex_date, action_type, ratio, dividend_per_share, source) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

    def load_corporate_actions(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> Dict[Tuple[str, date], List[CorporateActionEvent]]:
        query = "SELECT symbol, ex_date, action_type, ratio, dividend_per_share FROM corporate_actions WHERE 1=1"
        params: List[str] = []
        if start_date is not None:
            query += " AND ex_date >= ?"
            params.append(start_date.isoformat())
        if end_date is not None:
            query += " AND ex_date <= ?"
            params.append(end_date.isoformat())
        query += " ORDER BY ex_date ASC, symbol ASC"

        _ca_priority = {
            CorporateActionType.SPLIT: 0,
            CorporateActionType.BONUS: 1,
            CorporateActionType.REVERSE_SPLIT: 2,
            CorporateActionType.CASH_DIVIDEND: 3,
            CorporateActionType.UNSUPPORTED_RESTRUCTURING: 4,
        }
        out: Dict[Tuple[str, date], List[CorporateActionEvent]] = {}
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        for sym, ex_s, at_s, ratio, div_ps in rows:
            ex_d = date.fromisoformat(ex_s)
            at = CorporateActionType(at_s)
            cum_d = ex_d - timedelta(days=1)
            ev = CorporateActionEvent(
                symbol=sym,
                action_type=at,
                ex_date=ex_d,
                cum_date=cum_d,
                split_new=float(ratio) if at in (CorporateActionType.SPLIT, CorporateActionType.REVERSE_SPLIT) else 1.0,
                split_old=1.0,
                bonus_x=(float(ratio) - 1.0) if at == CorporateActionType.BONUS else 0.0,
                bonus_y=1.0,
                dividend_per_share=float(div_ps),
            )
            out.setdefault((sym, ex_d), []).append(ev)
        for key in out:
            out[key].sort(key=lambda e: (_ca_priority.get(e.action_type, 9), e.action_type.value))
        return out

    def fetch_raw_and_ca_yfinance(
        self,
        symbols: List[str],
        start_date: date = date(2023, 1, 1),
        end_date: date = date(2026, 12, 2),
        force_refresh: bool = False,
    ) -> Tuple[Dict[str, pd.DataFrame], Dict[Tuple[str, date], List[CorporateActionEvent]]]:
        """Download unadjusted raw OHLCV (auto_adjust=False) plus splits/dividends into separate M7 tables."""
        results: Dict[str, pd.DataFrame] = {}
        ca_out: Dict[Tuple[str, date], List[CorporateActionEvent]] = {}
        existing_raw = set(self.list_raw_cached_symbols())
        to_download: List[str] = []
        for sym in symbols:
            clean = SymbolMapper.clean_symbol(sym)
            if not force_refresh and clean in existing_raw:
                df = self.load_raw_symbol_df(clean, start_date=start_date, end_date=end_date)
                if not df.empty:
                    results[clean] = df
                    continue
            to_download.append(clean)

        if to_download:
            yf_map = {SymbolMapper.to_yfinance(s): s for s in to_download}
            tickers = list(yf_map.keys())
            for i in range(0, len(tickers), 25):
                chunk = tickers[i : i + 25]
                raw = yf.download(
                    chunk,
                    start=start_date.isoformat(),
                    end=(end_date + timedelta(days=1)).isoformat(),
                    auto_adjust=False,
                    actions=True,
                    group_by="ticker",
                    progress=False,
                    threads=True,
                )
                if raw is None or raw.empty:
                    continue
                for yf_t in chunk:
                    orig_sym = yf_map[yf_t]
                    try:
                        sub = raw[yf_t].copy() if isinstance(raw.columns, pd.MultiIndex) else raw.copy()
                        ohlc = sub[["Open", "High", "Low", "Close", "Volume"]].dropna()
                        if getattr(ohlc.index, "tz", None) is not None:
                            ohlc.index = ohlc.index.tz_localize(None)
                        ohlc = ohlc[(ohlc["Open"] > 0) & (ohlc["High"] > 0) & (ohlc["Low"] > 0) & (ohlc["Close"] > 0)]
                        if ohlc.empty:
                            continue
                        self.save_raw_symbol_df(orig_sym, ohlc)
                        results[orig_sym] = ohlc

                        ca_list: List[CorporateActionEvent] = []
                        if "Stock Splits" in sub.columns:
                            splits = sub["Stock Splits"].dropna()
                            for idx, ratio in splits.items():
                                r_val = float(ratio)
                                if r_val > 0 and abs(r_val - 1.0) > 1e-6:
                                    ex_d = idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date()
                                    at = CorporateActionType.SPLIT if r_val > 1.0 else CorporateActionType.REVERSE_SPLIT
                                    ca_ev = CorporateActionEvent(
                                        symbol=orig_sym, action_type=at, ex_date=ex_d, cum_date=ex_d - timedelta(days=1),
                                        split_new=r_val, split_old=1.0,
                                    )
                                    ca_list.append(ca_ev)
                                    ca_out.setdefault((orig_sym, ex_d), []).append(ca_ev)
                        if "Dividends" in sub.columns:
                            divs = sub["Dividends"].dropna()
                            for idx, d_amt in divs.items():
                                amt = float(d_amt)
                                if amt > 0:
                                    ex_d = idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date()
                                    ca_ev = CorporateActionEvent(
                                        symbol=orig_sym, action_type=CorporateActionType.CASH_DIVIDEND, ex_date=ex_d,
                                        cum_date=ex_d - timedelta(days=1), payout_date=ex_d + timedelta(days=7),
                                        dividend_per_share=amt,
                                    )
                                    ca_list.append(ca_ev)
                                    ca_out.setdefault((orig_sym, ex_d), []).append(ca_ev)
                        self.save_corporate_actions(ca_list, source="YFINANCE_RAW_ACTIONS")
                    except Exception as exc:
                        logger.warning("Skipping raw %s (%s): %s", orig_sym, yf_t, exc)

        ca_cached = self.load_corporate_actions(start_date=start_date, end_date=end_date)
        return results, ca_cached

    def fetch_and_cache_yfinance(
        self,
        symbols: List[str],
        start_date: date = date(2023, 1, 1),
        end_date: date = date(2026, 12, 2),
        force_refresh: bool = False,
    ) -> Dict[str, pd.DataFrame]:
        results: Dict[str, pd.DataFrame] = {}
        existing = set(self.list_cached_symbols())

        to_download: List[str] = []
        for sym in symbols:
            clean = SymbolMapper.clean_symbol(sym)
            if not force_refresh and clean in existing:
                cached = self.load_symbol_df(clean, start_date=start_date, end_date=end_date)
                if not cached.empty:
                    results[clean] = cached
                    continue
            to_download.append(clean)

        if not to_download:
            return results

        yf_map = {SymbolMapper.to_yfinance(s): s for s in to_download}
        tickers = list(yf_map.keys())
        # Batch download in chunks of 25 for speed and stability
        for i in range(0, len(tickers), 25):
            chunk = tickers[i : i + 25]
            raw = yf.download(
                chunk,
                start=start_date.isoformat(),
                end=(end_date + timedelta(days=1)).isoformat(),
                auto_adjust=True,
                group_by="ticker",
                progress=False,
                threads=True,
            )
            if raw is None or raw.empty:
                continue

            for yf_t in chunk:
                orig_sym = yf_map[yf_t]
                try:
                    if isinstance(raw.columns, pd.MultiIndex):
                        if yf_t not in raw.columns.get_level_values(0):
                            continue
                        sub = raw[yf_t].copy()
                    else:
                        sub = raw.copy()
                    sub = sub[["Open", "High", "Low", "Close", "Volume"]].dropna()
                    if getattr(sub.index, "tz", None) is not None:
                        sub.index = sub.index.tz_localize(None)
                    sub = sub[(sub["Open"] > 0) & (sub["High"] > 0) & (sub["Low"] > 0) & (sub["Close"] > 0)]
                    if sub.empty:
                        continue
                    self.save_symbol_df(orig_sym, sub)
                    results[orig_sym] = sub
                except Exception as exc:
                    logger.warning("Skipping %s (%s): %s", orig_sym, yf_t, exc)

        return results
