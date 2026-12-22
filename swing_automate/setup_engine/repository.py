"""Persistence repository for Milestone 3 Base Lifecycle Engine.

Stores and queries base consolidation states, historical progression snapshots,
and current-cycle base counts in SQLite with point-in-time replay guarantees.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseCountRecord,
    BaseFailureReason,
    BaseGeometry,
    BaseLifecycleState,
    BaseState,
    ScannerMatch,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)

logger = logging.getLogger(__name__)


class BaseRepository:
    """Manages SQLite persistence for BaseState and BaseCountRecord entities."""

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
                CREATE TABLE IF NOT EXISTS base_history (
                    symbol TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    base_id TEXT NOT NULL,
                    base_stage INTEGER NOT NULL,
                    is_base_on_base INTEGER NOT NULL,
                    lifecycle_state TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    pivot_price REAL NOT NULL,
                    base_high REAL NOT NULL,
                    base_low REAL NOT NULL,
                    depth_pct REAL NOT NULL,
                    length_days INTEGER NOT NULL,
                    volume_dryup_ratio REAL,
                    breakout_date TEXT,
                    breakout_price REAL,
                    breakout_volume_ratio REAL,
                    cycle_number INTEGER NOT NULL,
                    near_escalation INTEGER NOT NULL DEFAULT 0,
                    reset_event_id TEXT,
                    failure_reason TEXT NOT NULL DEFAULT 'NONE',
                    geometry_json TEXT NOT NULL,
                    notes TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, as_of_date)
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_base_history_base_id 
                ON base_history (symbol, base_id);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_base_history_cycle 
                ON base_history (symbol, cycle_number);
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS base_count_state (
                    symbol TEXT NOT NULL PRIMARY KEY,
                    cycle_number INTEGER NOT NULL,
                    current_base_stage INTEGER NOT NULL,
                    last_pivot_price REAL NOT NULL,
                    last_breakout_date TEXT,
                    is_base_on_base INTEGER NOT NULL DEFAULT 0,
                    near_escalation INTEGER NOT NULL DEFAULT 0,
                    total_bases_confirmed INTEGER NOT NULL DEFAULT 0,
                    last_reset_event_id TEXT,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def save_base_state(self, state: BaseState) -> None:
        """Upsert a BaseState daily evaluation into SQLite."""
        geom_json = json.dumps(state.geometry.to_dict())
        now_utc = datetime.utcnow().isoformat()

        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO base_history (
                    symbol, as_of_date, base_id, base_stage, is_base_on_base,
                    lifecycle_state, start_date, pivot_price, base_high, base_low,
                    depth_pct, length_days, volume_dryup_ratio, breakout_date,
                    breakout_price, breakout_volume_ratio, cycle_number, near_escalation,
                    reset_event_id, failure_reason, geometry_json, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, as_of_date) DO UPDATE SET
                    base_id = excluded.base_id,
                    base_stage = excluded.base_stage,
                    is_base_on_base = excluded.is_base_on_base,
                    lifecycle_state = excluded.lifecycle_state,
                    start_date = excluded.start_date,
                    pivot_price = excluded.pivot_price,
                    base_high = excluded.base_high,
                    base_low = excluded.base_low,
                    depth_pct = excluded.depth_pct,
                    length_days = excluded.length_days,
                    volume_dryup_ratio = excluded.volume_dryup_ratio,
                    breakout_date = excluded.breakout_date,
                    breakout_price = excluded.breakout_price,
                    breakout_volume_ratio = excluded.breakout_volume_ratio,
                    cycle_number = excluded.cycle_number,
                    near_escalation = excluded.near_escalation,
                    reset_event_id = excluded.reset_event_id,
                    failure_reason = excluded.failure_reason,
                    geometry_json = excluded.geometry_json,
                    notes = excluded.notes,
                    created_at = excluded.created_at;
                """,
                (
                    state.symbol,
                    state.as_of_date.isoformat(),
                    state.base_id,
                    state.base_stage,
                    1 if state.is_base_on_base else 0,
                    state.lifecycle_state.value,
                    state.geometry.start_date.isoformat(),
                    state.geometry.pivot_price,
                    state.geometry.base_high,
                    state.geometry.base_low,
                    state.geometry.depth_pct,
                    state.geometry.length_days,
                    state.geometry.volume_dryup_ratio,
                    state.breakout_date.isoformat() if state.breakout_date else None,
                    state.breakout_price,
                    state.breakout_volume_ratio,
                    state.cycle_number,
                    1 if state.near_escalation else 0,
                    state.reset_event_id,
                    state.failure_reason.value,
                    geom_json,
                    state.notes,
                    now_utc,
                ),
            )

    def get_base_state_as_of(
        self, symbol: str, base_id: str, as_of_date: date
    ) -> Optional[BaseState]:
        """Look-ahead free retrieval of a specific base as of a given date."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM base_history
                WHERE symbol = ? AND base_id = ? AND as_of_date <= ?
                ORDER BY as_of_date DESC
                LIMIT 1;
                """,
                (symbol, base_id, as_of_date.isoformat()),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_state(row)

    def get_active_base_as_of(self, symbol: str, as_of_date: date) -> Optional[BaseState]:
        """Retrieve the active macro base container (FORMING or BREAKOUT_PENDING) as of date."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM base_history
                WHERE symbol = ? AND as_of_date <= ?
                ORDER BY as_of_date DESC
                LIMIT 1;
                """,
                (symbol, as_of_date.isoformat()),
            )
            row = cursor.fetchone()
            if not row:
                return None
            state = self._row_to_state(row)
            if state.lifecycle_state in (
                BaseLifecycleState.FORMING,
                BaseLifecycleState.BREAKOUT_PENDING,
            ):
                return state
            return None

    def get_bases_for_cycle(self, symbol: str, cycle_number: int) -> List[BaseState]:
        """Retrieve all confirmed bases established within a specific macro cycle."""
        with self._get_connection() as conn:
            # Query confirmed breakouts grouped by base_id
            cursor = conn.execute(
                """
                SELECT * FROM base_history
                WHERE symbol = ? AND cycle_number = ? AND lifecycle_state = 'CONFIRMED_BREAKOUT'
                ORDER BY as_of_date ASC;
                """,
                (symbol, cycle_number),
            )
            rows = cursor.fetchall()
            seen_bases = set()
            results = []
            for row in rows:
                base_id = row["base_id"]
                if base_id not in seen_bases:
                    seen_bases.add(base_id)
                    results.append(self._row_to_state(row))
            return results

    def get_base_history(self, symbol: str, base_id: str) -> List[BaseState]:
        """Retrieve chronological history of state progression for a base."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM base_history
                WHERE symbol = ? AND base_id = ?
                ORDER BY as_of_date ASC;
                """,
                (symbol, base_id),
            )
            return [self._row_to_state(row) for row in cursor.fetchall()]

    def save_count_record(self, record: BaseCountRecord) -> None:
        """Upsert current-cycle base count record."""
        now_iso = record.updated_at.isoformat()
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO base_count_state (
                    symbol, cycle_number, current_base_stage, last_pivot_price,
                    last_breakout_date, is_base_on_base, near_escalation,
                    total_bases_confirmed, last_reset_event_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    cycle_number = excluded.cycle_number,
                    current_base_stage = excluded.current_base_stage,
                    last_pivot_price = excluded.last_pivot_price,
                    last_breakout_date = excluded.last_breakout_date,
                    is_base_on_base = excluded.is_base_on_base,
                    near_escalation = excluded.near_escalation,
                    total_bases_confirmed = excluded.total_bases_confirmed,
                    last_reset_event_id = excluded.last_reset_event_id,
                    updated_at = excluded.updated_at;
                """,
                (
                    record.symbol,
                    record.cycle_number,
                    record.current_base_stage,
                    record.last_pivot_price,
                    record.last_breakout_date.isoformat() if record.last_breakout_date else None,
                    1 if record.is_base_on_base else 0,
                    1 if record.near_escalation else 0,
                    record.total_bases_confirmed,
                    record.last_reset_event_id,
                    now_iso,
                ),
            )

    def get_latest_count_record(self, symbol: str) -> Optional[BaseCountRecord]:
        """Retrieve latest base count record for a symbol."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM base_count_state WHERE symbol = ?;", (symbol,)
            )
            row = cursor.fetchone()
            if not row:
                return None
            return BaseCountRecord(
                symbol=row["symbol"],
                cycle_number=row["cycle_number"],
                current_base_stage=row["current_base_stage"],
                last_pivot_price=float(row["last_pivot_price"]),
                last_breakout_date=(
                    date.fromisoformat(row["last_breakout_date"])
                    if row["last_breakout_date"]
                    else None
                ),
                is_base_on_base=bool(row["is_base_on_base"]),
                near_escalation=bool(row["near_escalation"]),
                total_bases_confirmed=int(row["total_bases_confirmed"]),
                last_reset_event_id=row["last_reset_event_id"],
                updated_at=date.fromisoformat(row["updated_at"]),
            )

    def _row_to_state(self, row: sqlite3.Row) -> BaseState:
        """Deserialize BaseState from SQLite row."""
        geom_dict = json.loads(row["geometry_json"])
        geom = BaseGeometry.from_dict(geom_dict)

        return BaseState(
            symbol=row["symbol"],
            as_of_date=date.fromisoformat(row["as_of_date"]),
            base_id=row["base_id"],
            geometry=geom,
            lifecycle_state=BaseLifecycleState(row["lifecycle_state"]),
            base_stage=row["base_stage"],
            is_base_on_base=bool(row["is_base_on_base"]),
            near_escalation=bool(row["near_escalation"]),
            cycle_number=row["cycle_number"],
            failure_reason=BaseFailureReason(row["failure_reason"]),
            breakout_date=date.fromisoformat(row["breakout_date"]) if row["breakout_date"] else None,
            breakout_price=float(row["breakout_price"]) if row["breakout_price"] is not None else None,
            breakout_volume_ratio=float(row["breakout_volume_ratio"]) if row["breakout_volume_ratio"] is not None else None,
            reset_event_id=row["reset_event_id"],
            notes=row["notes"],
        )


class SetupRepository:
    """Manages SQLite persistence for SetupPatternResult entities with point-in-time querying."""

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
                CREATE TABLE IF NOT EXISTS setup_history (
                    setup_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    archetype TEXT NOT NULL,
                    lifecycle_state TEXT NOT NULL,
                    quality_tier TEXT NOT NULL,
                    is_valid INTEGER NOT NULL,
                    cycle_number INTEGER NOT NULL,
                    base_id TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    pivot_price REAL NOT NULL,
                    breakout_date TEXT,
                    structural_invalidation_price REAL NOT NULL,
                    trade_stop_reference REAL NOT NULL,
                    cheat_pivot_price REAL,
                    is_early_cheat INTEGER NOT NULL DEFAULT 0,
                    previous_archetype TEXT,
                    depth_pct REAL NOT NULL,
                    length_days INTEGER NOT NULL,
                    contractions_count INTEGER NOT NULL DEFAULT 1,
                    wave_depths_json TEXT NOT NULL DEFAULT '[]',
                    flag_slope_norm REAL,
                    pole_advance_pct REAL,
                    secondary_archetype TEXT,
                    volume_dryup_ratio REAL,
                    breakout_volume_mult REAL,
                    accumulation_days_count INTEGER NOT NULL DEFAULT 0,
                    rs_slope_norm REAL,
                    benchmark_relative_strength TEXT NOT NULL DEFAULT 'UNKNOWN',
                    scanner_matches_json TEXT NOT NULL DEFAULT '[]',
                    supporting_factors_json TEXT NOT NULL DEFAULT '[]',
                    disqualifying_factors_json TEXT NOT NULL DEFAULT '[]',
                    missing_data_warnings_json TEXT NOT NULL DEFAULT '[]',
                    secondary_metrics_json TEXT NOT NULL DEFAULT '{}',
                    archetype_evolution_json TEXT NOT NULL DEFAULT '[]',
                    eval_timestamp TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, base_id, as_of_date),
                    UNIQUE (symbol, as_of_date)
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_setup_history_lookup
                ON setup_history (symbol, as_of_date);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_setup_history_setup_id
                ON setup_history (symbol, setup_id);
                """
            )
            try:
                conn.execute("ALTER TABLE setup_history ADD COLUMN breakout_date TEXT;")
            except sqlite3.OperationalError:
                pass

    def save_setup(self, setup: SetupPatternResult) -> None:
        """Upsert a SetupPatternResult snapshot into SQLite.

        Enforces architectural invariant: TRIGGERED is an ephemeral intraday alert
        and must never be written to persistent storage.
        """
        if setup.lifecycle_state == SetupLifecycleState.TRIGGERED:
            raise ValueError(
                f"Cannot persist setup {setup.setup_id}: TRIGGERED is strictly an "
                f"ephemeral intraday monitoring alert and cannot be written to SQLite."
            )

        now_utc = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO setup_history (
                    setup_id, symbol, archetype, lifecycle_state, quality_tier,
                    is_valid, cycle_number, base_id, as_of_date, pivot_price,
                    breakout_date, structural_invalidation_price, trade_stop_reference,
                    cheat_pivot_price, is_early_cheat, previous_archetype,
                    depth_pct, length_days, contractions_count, wave_depths_json,
                    flag_slope_norm, pole_advance_pct, secondary_archetype,
                    volume_dryup_ratio, breakout_volume_mult, accumulation_days_count,
                    rs_slope_norm, benchmark_relative_strength, scanner_matches_json,
                    supporting_factors_json, disqualifying_factors_json,
                    missing_data_warnings_json, secondary_metrics_json,
                    archetype_evolution_json, eval_timestamp, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, as_of_date) DO UPDATE SET
                    setup_id = excluded.setup_id,
                    archetype = excluded.archetype,
                    lifecycle_state = excluded.lifecycle_state,
                    quality_tier = excluded.quality_tier,
                    is_valid = excluded.is_valid,
                    cycle_number = excluded.cycle_number,
                    base_id = excluded.base_id,
                    pivot_price = excluded.pivot_price,
                    breakout_date = excluded.breakout_date,
                    structural_invalidation_price = excluded.structural_invalidation_price,
                    trade_stop_reference = excluded.trade_stop_reference,
                    cheat_pivot_price = excluded.cheat_pivot_price,
                    is_early_cheat = excluded.is_early_cheat,
                    previous_archetype = excluded.previous_archetype,
                    depth_pct = excluded.depth_pct,
                    length_days = excluded.length_days,
                    contractions_count = excluded.contractions_count,
                    wave_depths_json = excluded.wave_depths_json,
                    flag_slope_norm = excluded.flag_slope_norm,
                    pole_advance_pct = excluded.pole_advance_pct,
                    secondary_archetype = excluded.secondary_archetype,
                    volume_dryup_ratio = excluded.volume_dryup_ratio,
                    breakout_volume_mult = excluded.breakout_volume_mult,
                    accumulation_days_count = excluded.accumulation_days_count,
                    rs_slope_norm = excluded.rs_slope_norm,
                    benchmark_relative_strength = excluded.benchmark_relative_strength,
                    scanner_matches_json = excluded.scanner_matches_json,
                    supporting_factors_json = excluded.supporting_factors_json,
                    disqualifying_factors_json = excluded.disqualifying_factors_json,
                    missing_data_warnings_json = excluded.missing_data_warnings_json,
                    secondary_metrics_json = excluded.secondary_metrics_json,
                    archetype_evolution_json = excluded.archetype_evolution_json,
                    eval_timestamp = excluded.eval_timestamp,
                    created_at = excluded.created_at;
                """,
                (
                    setup.setup_id,
                    setup.symbol,
                    setup.archetype.value,
                    setup.lifecycle_state.value,
                    setup.quality_tier.value,
                    1 if setup.is_valid else 0,
                    setup.cycle_number,
                    setup.base_id,
                    setup.as_of_date.isoformat(),
                    setup.pivot_price,
                    setup.breakout_date.isoformat() if setup.breakout_date else None,
                    setup.structural_invalidation_price,
                    setup.trade_stop_reference,
                    setup.cheat_pivot_price,
                    1 if setup.is_early_cheat else 0,
                    setup.previous_archetype.value if setup.previous_archetype else None,
                    setup.depth_pct,
                    setup.length_days,
                    setup.contractions_count,
                    json.dumps(setup.wave_depths),
                    setup.flag_slope_norm,
                    setup.pole_advance_pct,
                    setup.secondary_archetype.value if setup.secondary_archetype else None,
                    setup.volume_dryup_ratio,
                    setup.breakout_volume_mult,
                    setup.accumulation_days_count,
                    setup.rs_slope_norm,
                    setup.benchmark_relative_strength,
                    json.dumps([m.to_dict() for m in setup.scanner_matches]),
                    json.dumps(setup.supporting_factors),
                    json.dumps(setup.disqualifying_factors),
                    json.dumps(setup.missing_data_warnings),
                    json.dumps(setup.secondary_metrics_json),
                    json.dumps(setup.archetype_evolution),
                    setup.eval_timestamp.isoformat() if setup.eval_timestamp else None,
                    now_utc,
                ),
            )

    def get_setup_as_of(
        self, symbol: str, base_id: str, as_of_date: date
    ) -> Optional[SetupPatternResult]:
        """Look-ahead free point-in-time query for a setup within a base."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM setup_history
                WHERE symbol = ? AND base_id = ? AND as_of_date <= ?
                ORDER BY as_of_date DESC
                LIMIT 1;
                """,
                (symbol, base_id, as_of_date.isoformat()),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_setup(row)

    def get_active_setup_as_of(self, symbol: str, as_of_date: date) -> Optional[SetupPatternResult]:
        """Retrieve the active setup (FORMING or NEAR_TRIGGER) as of date."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM setup_history
                WHERE symbol = ? AND as_of_date <= ?
                ORDER BY as_of_date DESC
                LIMIT 1;
                """,
                (symbol, as_of_date.isoformat()),
            )
            row = cursor.fetchone()
            if not row:
                return None
            setup = self._row_to_setup(row)
            if setup.lifecycle_state in (
                SetupLifecycleState.FORMING,
                SetupLifecycleState.NEAR_TRIGGER,
            ):
                return setup
            return None

    def get_setup_history(self, symbol: str, setup_id: str) -> List[SetupPatternResult]:
        """Retrieve chronological history of state progression for a setup."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM setup_history
                WHERE symbol = ? AND setup_id = ?
                ORDER BY as_of_date ASC;
                """,
                (symbol, setup_id),
            )
            return [self._row_to_setup(row) for row in cursor.fetchall()]

    def get_setups_for_date(
        self, as_of_date: date, valid_only: bool = True
    ) -> List[SetupPatternResult]:
        """Query all setups evaluated on a specific date."""
        with self._get_connection() as conn:
            query = "SELECT * FROM setup_history WHERE as_of_date = ?"
            params: List[Any] = [as_of_date.isoformat()]
            if valid_only:
                query += " AND is_valid = 1"
            query += " ORDER BY symbol ASC;"

            cursor = conn.execute(query, params)
            return [self._row_to_setup(row) for row in cursor.fetchall()]

    def _row_to_setup(self, row: sqlite3.Row) -> SetupPatternResult:
        """Deserialize SetupPatternResult from SQLite row."""
        return SetupPatternResult(
            setup_id=row["setup_id"],
            symbol=row["symbol"],
            archetype=SetupPatternType(row["archetype"]),
            lifecycle_state=SetupLifecycleState(row["lifecycle_state"]),
            quality_tier=SetupQualityTier(row["quality_tier"]),
            is_valid=bool(row["is_valid"]),
            cycle_number=row["cycle_number"],
            base_id=row["base_id"],
            as_of_date=date.fromisoformat(row["as_of_date"]),
            pivot_price=float(row["pivot_price"]),
            breakout_date=date.fromisoformat(row["breakout_date"]) if ("breakout_date" in row.keys() and row["breakout_date"]) else None,
            structural_invalidation_price=float(row["structural_invalidation_price"]),
            trade_stop_reference=float(row["trade_stop_reference"]),
            cheat_pivot_price=float(row["cheat_pivot_price"]) if row["cheat_pivot_price"] is not None else None,
            is_early_cheat=bool(row["is_early_cheat"]),
            previous_archetype=SetupPatternType(row["previous_archetype"]) if row["previous_archetype"] else None,
            depth_pct=float(row["depth_pct"]),
            length_days=int(row["length_days"]),
            contractions_count=int(row["contractions_count"]),
            wave_depths=[float(d) for d in json.loads(row["wave_depths_json"])],
            flag_slope_norm=float(row["flag_slope_norm"]) if row["flag_slope_norm"] is not None else None,
            pole_advance_pct=float(row["pole_advance_pct"]) if row["pole_advance_pct"] is not None else None,
            secondary_archetype=SetupPatternType(row["secondary_archetype"]) if row["secondary_archetype"] else None,
            volume_dryup_ratio=float(row["volume_dryup_ratio"]) if row["volume_dryup_ratio"] is not None else None,
            breakout_volume_mult=float(row["breakout_volume_mult"]) if row["breakout_volume_mult"] is not None else None,
            accumulation_days_count=int(row["accumulation_days_count"]),
            rs_slope_norm=float(row["rs_slope_norm"]) if row["rs_slope_norm"] is not None else None,
            benchmark_relative_strength=row["benchmark_relative_strength"],
            scanner_matches=[ScannerMatch.from_dict(m) for m in json.loads(row["scanner_matches_json"])],
            supporting_factors=list(json.loads(row["supporting_factors_json"])),
            disqualifying_factors=list(json.loads(row["disqualifying_factors_json"])),
            missing_data_warnings=list(json.loads(row["missing_data_warnings_json"])),
            secondary_metrics_json=dict(json.loads(row["secondary_metrics_json"])),
            archetype_evolution=list(json.loads(row["archetype_evolution_json"])),
            eval_timestamp=datetime.fromisoformat(row["eval_timestamp"]) if row["eval_timestamp"] else None,
        )


