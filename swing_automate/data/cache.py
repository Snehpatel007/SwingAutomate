"""
Local SQLite Caching Layer for Daily OHLCV Data.
Includes WAL mode, metadata-driven corporate action distinction, and auditable cache refreshes.
"""

from dataclasses import dataclass
from datetime import date, datetime
import logging
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Tuple
import pandas as pd

from swing_automate.config.settings import config

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CorporateActionInfo:
    """Explicit corporate action metadata to distinguish confirmed actions from provider errors."""
    action_type: str             # "SPLIT", "BONUS", "DIVIDEND", "UNEXPLAINED_REVISION", "NONE"
    ratio: Optional[float] = None  # e.g. 10.0 for 10:1 split, 0.1 for 1:10 bonus
    amount: Optional[float] = None # Dividend payout amount in rupees
    ex_date: Optional[date] = None
    is_confirmed: bool = False
    notes: str = ""


class OHLCVCache:
    """
    Manages local SQLite storage for historical daily price/volume bars.
    Distinguishes confirmed splits/bonuses from dividend adjustments and unexplained data revisions.
    """

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path if db_path is not None else config.cache_db_path
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        """Create tables, indexes, and PRAGMA settings."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._get_connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS daily_bars (
                    symbol TEXT NOT NULL,
                    date TEXT NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume INTEGER NOT NULL,
                    PRIMARY KEY (symbol, date)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_symbol_date ON daily_bars (symbol, date)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cache_metadata (
                    symbol TEXT PRIMARY KEY,
                    version INTEGER DEFAULT 1,
                    last_checkpoint_date TEXT,
                    last_checkpoint_close REAL,
                    last_revision_type TEXT,
                    updated_at TEXT
                )
            """)
            conn.commit()

    def check_for_adjustment_revision(
        self,
        symbol: str,
        new_df: pd.DataFrame,
        action_metadata: Optional[List[CorporateActionInfo]] = None
    ) -> Tuple[bool, str, Optional[str]]:
        """
        Check if incoming historical data diverged from cached historical settlement prices.
        Distinguishes:
        - Confirmed splits / bonuses (from metadata or exact structural ratios)
        - Total return dividend adjustments
        - Unexplained provider revisions (refreshed cautiously without misclassification)
        - Ordinary settlement corrections (< 1.5%, which are preserved without purge)
        
        Returns:
            (has_revision: bool, revision_type: str, explanation: Optional[str])
            revision_type in ["NONE", "CONFIRMED_SPLIT", "CONFIRMED_BONUS", "DIVIDEND_ADJUSTMENT", "UNEXPLAINED_REVISION"]
        """
        if new_df.empty:
            return False, "NONE", None

        clean_symbol = symbol.strip().upper()
        # Look back at least 5 days into settled history
        candidate_dates = [
            pd.to_datetime(d).strftime("%Y-%m-%d")
            for d in new_df.index[:-5]
        ]
        if not candidate_dates:
            return False, "NONE", None

        checkpoint_date_str = candidate_dates[-1] if len(candidate_dates) < 15 else candidate_dates[-15]

        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT close FROM daily_bars WHERE symbol = ? AND date = ?",
                [clean_symbol, checkpoint_date_str]
            )
            row = cursor.fetchone()

        if not row:
            return False, "NONE", None

        cached_close = float(row["close"])
        checkpoint_ts = pd.Timestamp(checkpoint_date_str)
        if checkpoint_ts not in new_df.index:
            return False, "NONE", None

        raw_val = new_df.loc[checkpoint_ts, "Close"]
        new_close = float(raw_val.iloc[-1]) if isinstance(raw_val, pd.Series) else float(raw_val)
        if cached_close <= 0:
            return False, "NONE", None

        pct_diff = abs(new_close - cached_close) / cached_close * 100.0

        # 1. Ordinary minor settlement revisions (< 1.5%) do not trigger cache purges
        if pct_diff <= 1.5:
            return False, "NONE", None

        # 2. Check corporate-action metadata if provided
        if action_metadata:
            for act in action_metadata:
                if act.is_confirmed:
                    if act.action_type in ("SPLIT", "BONUS"):
                        return True, f"CONFIRMED_{act.action_type}", (
                            f"Confirmed corporate action {act.action_type} (ratio {act.ratio}) "
                            f"on {act.ex_date}. Historical close changed by {pct_diff:.1f}%."
                        )
                    elif act.action_type == "DIVIDEND":
                        return True, "DIVIDEND_ADJUSTMENT", (
                            f"Confirmed dividend adjustment (amount ₹{act.amount}) on {act.ex_date}. "
                            f"Total return adjustment of {pct_diff:.1f}%."
                        )

        # 3. Without confirmed metadata, DO NOT guess or assume a split or bonus!
        # Treat any significant price divergence (> 1.5%) as an UNEXPLAINED_REVISION,
        # flag for audit, and refresh cautiously without assigning a speculative corporate-action type.
        return True, "UNEXPLAINED_REVISION", (
            f"Unexplained historical price divergence of {pct_diff:.1f}% on {checkpoint_date_str} "
            f"(cached={cached_close}, new={new_close}). Flagged for audit and refreshed cautiously."
        )

    def store_bars(
        self,
        symbol: str,
        df: pd.DataFrame,
        force_refresh: bool = False,
        action_metadata: Optional[List[CorporateActionInfo]] = None
    ) -> int:
        """
        Store or upsert daily bars for a symbol.
        Automatically invalidates cache on confirmed corporate actions or unexplained revisions,
        logging the exact classification in cache_metadata.
        """
        if df is None or df.empty:
            return 0

        clean_symbol = symbol.strip().upper()
        revision_type = "NONE"

        if not force_refresh:
            has_revision, rev_type, reason = self.check_for_adjustment_revision(
                clean_symbol, df, action_metadata=action_metadata
            )
            if has_revision:
                revision_type = rev_type
                if rev_type.startswith("CONFIRMED"):
                    logger.info(f"[{clean_symbol}] {reason}")
                else:
                    logger.warning(f"[{clean_symbol}] {reason}")
                force_refresh = True

        if force_refresh:
            self.clear_cache(clean_symbol)

        records = []
        for dt, row in df.iterrows():
            date_str = pd.to_datetime(dt).strftime("%Y-%m-%d")
            records.append((
                clean_symbol,
                date_str,
                float(row["Open"]),
                float(row["High"]),
                float(row["Low"]),
                float(row["Close"]),
                int(row["Volume"])
            ))

        checkpoint_date = records[0][1] if records else None
        checkpoint_close = records[0][5] if records else None

        with self._get_connection() as conn:
            conn.executemany("""
                INSERT INTO daily_bars (symbol, date, open, high, low, close, volume)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, date) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=excluded.volume
            """, records)

            # Record revision classification in metadata
            conn.execute("""
                INSERT INTO cache_metadata (symbol, version, last_checkpoint_date, last_checkpoint_close, last_revision_type, updated_at)
                VALUES (?, 1, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    version = version + 1,
                    last_checkpoint_date = excluded.last_checkpoint_date,
                    last_checkpoint_close = excluded.last_checkpoint_close,
                    last_revision_type = excluded.last_revision_type,
                    updated_at = excluded.updated_at
            """, (clean_symbol, checkpoint_date, checkpoint_close, revision_type, datetime.now().isoformat()))

            conn.commit()

        return len(records)

    def get_bars(
        self,
        symbol: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None
    ) -> pd.DataFrame:
        """Retrieve cached daily bars for a symbol within optional date bounds."""
        clean_symbol = symbol.strip().upper()
        query = "SELECT date, open, high, low, close, volume FROM daily_bars WHERE symbol = ?"
        params = [clean_symbol]

        if start_date:
            query += " AND date >= ?"
            params.append(start_date.strftime("%Y-%m-%d"))
        if end_date:
            query += " AND date <= ?"
            params.append(end_date.strftime("%Y-%m-%d"))

        query += " ORDER BY date ASC"

        with self._get_connection() as conn:
            cursor = conn.execute(query, params)
            rows = cursor.fetchall()

        if not rows:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

        data = [{
            "Date": r["date"],
            "Open": r["open"],
            "High": r["high"],
            "Low": r["low"],
            "Close": r["close"],
            "Volume": r["volume"]
        } for r in rows]

        df = pd.DataFrame(data)
        df["Date"] = pd.to_datetime(df["Date"])
        df = df.set_index("Date")
        return df

    def get_latest_date(self, symbol: str) -> Optional[date]:
        """Get the most recent cached date for a symbol, if any."""
        clean_symbol = symbol.strip().upper()
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT MAX(date) as max_date FROM daily_bars WHERE symbol = ?",
                [clean_symbol]
            )
            row = cursor.fetchone()
            if row and row["max_date"]:
                return date.fromisoformat(row["max_date"])
        return None

    def clear_cache(self, symbol: Optional[str] = None) -> int:
        """Clear cache for a specific symbol, or all symbols if symbol is None."""
        with self._get_connection() as conn:
            if symbol:
                cursor = conn.execute("DELETE FROM daily_bars WHERE symbol = ?", [symbol.strip().upper()])
                conn.execute("DELETE FROM cache_metadata WHERE symbol = ?", [symbol.strip().upper()])
            else:
                cursor = conn.execute("DELETE FROM daily_bars")
                conn.execute("DELETE FROM cache_metadata")
            conn.commit()
            return cursor.rowcount
