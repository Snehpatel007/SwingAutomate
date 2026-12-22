"""Persistence repository for Milestone 2 Cycle Lifecycle Engine.

Stores and queries weekly cycle classifications in SQLite with strict point-in-time replay
guarantees to ensure look-ahead safety during backtesting.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from swing_automate.cycle_engine.models import (
    CycleMetrics,
    CyclePhase,
    CycleResetStatus,
    CycleState,
    DataSufficiency,
    SMASlopeCategory,
)

logger = logging.getLogger(__name__)


class CycleRepository:
    """Manages SQLite persistence for CycleState entities with point-in-time replay."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cycle_history (
                    symbol TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    is_confirmed INTEGER NOT NULL,
                    data_sufficiency TEXT NOT NULL,
                    reset_status TEXT NOT NULL,
                    transition_date TEXT,
                    cycle_origin_date TEXT,
                    cycle_origin_price REAL,
                    cycle_number INTEGER NOT NULL,
                    reset_event_id TEXT,
                    supporting_evidence TEXT NOT NULL,
                    contradicting_evidence TEXT NOT NULL,
                    metrics_json TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, as_of_date)
                );
                """
            )
            try:
                conn.execute("ALTER TABLE cycle_history ADD COLUMN reset_event_id TEXT;")
            except sqlite3.OperationalError:
                pass

            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_cycle_lookup 
                ON cycle_history (symbol, as_of_date);
                """
            )

    def save_state(self, state: CycleState) -> None:
        """Upsert a CycleState evaluation into SQLite."""
        metrics_json = json.dumps(state.metrics.to_dict()) if state.metrics else None
        now_utc = datetime.utcnow().isoformat()

        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO cycle_history (
                    symbol, as_of_date, phase, confidence, is_confirmed,
                    data_sufficiency, reset_status, transition_date,
                    cycle_origin_date, cycle_origin_price, cycle_number,
                    reset_event_id, supporting_evidence, contradicting_evidence,
                    metrics_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, as_of_date) DO UPDATE SET
                    phase = excluded.phase,
                    confidence = excluded.confidence,
                    is_confirmed = excluded.is_confirmed,
                    data_sufficiency = excluded.data_sufficiency,
                    reset_status = excluded.reset_status,
                    transition_date = excluded.transition_date,
                    cycle_origin_date = excluded.cycle_origin_date,
                    cycle_origin_price = excluded.cycle_origin_price,
                    cycle_number = excluded.cycle_number,
                    reset_event_id = excluded.reset_event_id,
                    supporting_evidence = excluded.supporting_evidence,
                    contradicting_evidence = excluded.contradicting_evidence,
                    metrics_json = excluded.metrics_json,
                    created_at = excluded.created_at;
                """,
                (
                    state.symbol,
                    state.as_of_date.isoformat(),
                    state.phase.value,
                    float(state.confidence),
                    1 if state.is_confirmed else 0,
                    state.data_sufficiency.value,
                    state.reset_status.value,
                    state.transition_date.isoformat() if state.transition_date else None,
                    state.cycle_origin_date.isoformat() if state.cycle_origin_date else None,
                    state.cycle_origin_price,
                    state.cycle_number,
                    state.reset_event_id,
                    json.dumps(state.supporting_evidence),
                    json.dumps(state.contradicting_evidence),
                    metrics_json,
                    now_utc,
                ),
            )

    def get_state_as_of(self, symbol: str, as_of_date: date) -> Optional[CycleState]:
        """Look-ahead free point-in-time state retrieval.

        Returns the latest known evaluation on or prior to as_of_date.
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM cycle_history
                WHERE symbol = ? AND as_of_date <= ?
                ORDER BY as_of_date DESC
                LIMIT 1;
                """,
                (symbol, as_of_date.isoformat()),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_state(row)

    def get_latest_state(self, symbol: str) -> Optional[CycleState]:
        """Get the most recent cycle evaluation for symbol."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM cycle_history
                WHERE symbol = ?
                ORDER BY as_of_date DESC
                LIMIT 1;
                """,
                (symbol,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_state(row)

    def get_history(
        self,
        symbol: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> List[CycleState]:
        """Retrieve historical state evaluations in chronological order."""
        query = "SELECT * FROM cycle_history WHERE symbol = ?"
        params: List[Any] = [symbol]

        if start_date:
            query += " AND as_of_date >= ?"
            params.append(start_date.isoformat())
        if end_date:
            query += " AND as_of_date <= ?"
            params.append(end_date.isoformat())

        query += " ORDER BY as_of_date ASC"

        with self._get_connection() as conn:
            cursor = conn.execute(query, params)
            return [self._row_to_state(row) for row in cursor.fetchall()]

    def _row_to_state(self, row: sqlite3.Row) -> CycleState:
        """Reconstruct a CycleState instance from an SQLite row."""
        metrics = None
        if row["metrics_json"]:
            try:
                m_dict = json.loads(row["metrics_json"])
                metrics = CycleMetrics(
                    as_of_date=date.fromisoformat(m_dict["as_of_date"]),
                    close_price=m_dict["close_price"],
                    weekly_candles_count=m_dict["weekly_candles_count"],
                    data_sufficiency=DataSufficiency(m_dict["data_sufficiency"]),
                    ma30=m_dict.get("ma30"),
                    ma30_slope_norm=m_dict.get("ma30_slope_norm"),
                    ma30_slope_category=SMASlopeCategory(m_dict.get("ma30_slope_category", "UNKNOWN")),
                    price_to_ma30_ratio=m_dict.get("price_to_ma30_ratio"),
                    rs_slope=m_dict.get("rs_slope"),
                    up_down_volume_ratio=m_dict.get("up_down_volume_ratio"),
                    swing_structure=m_dict.get("swing_structure", "NEUTRAL"),
                    higher_highs=m_dict.get("higher_highs", 0),
                    higher_lows=m_dict.get("higher_lows", 0),
                    lower_highs=m_dict.get("lower_highs", 0),
                    lower_lows=m_dict.get("lower_lows", 0),
                    consecutive_weeks_below_declining_ma30=m_dict.get("consecutive_weeks_below_declining_ma30", 0),
                    drawdown_from_52w_high=m_dict.get("drawdown_from_52w_high"),
                )
            except Exception as e:
                logger.warning(f"Failed to deserialise metrics_json for {row['symbol']}: {e}")

        return CycleState(
            symbol=row["symbol"],
            as_of_date=date.fromisoformat(row["as_of_date"]),
            phase=CyclePhase(row["phase"]),
            confidence=float(row["confidence"]),
            is_confirmed=bool(row["is_confirmed"]),
            data_sufficiency=DataSufficiency(row["data_sufficiency"]),
            reset_status=CycleResetStatus(row["reset_status"]),
            transition_date=date.fromisoformat(row["transition_date"]) if row["transition_date"] else None,
            cycle_origin_date=date.fromisoformat(row["cycle_origin_date"]) if row["cycle_origin_date"] else None,
            cycle_origin_price=row["cycle_origin_price"],
            cycle_number=row["cycle_number"],
            reset_event_id=row["reset_event_id"] if "reset_event_id" in row.keys() else None,
            supporting_evidence=json.loads(row["supporting_evidence"]),
            contradicting_evidence=json.loads(row["contradicting_evidence"]),
            metrics=metrics,
        )

