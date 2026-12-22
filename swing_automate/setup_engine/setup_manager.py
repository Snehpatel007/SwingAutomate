"""Setup Detection Orchestration & Lifecycle Manager for Milestone 4.

Coordinates multi-archetype setup detection (IPO Base, Pole & Flag, VCP, Flat Base / Tight Shelf,
Conventional Consolidation), resolves pattern precedence, preserves stable setup IDs, tracks archetype
evolution, aggregates Chartink scanner alerts, and delegates EOD breakout confirmation to produce
BreakoutEventContract events for Milestone 3 integration.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Dict, List, Optional, Tuple

import pandas as pd

from swing_automate.data.calendar import MarketCalendar, market_calendar
from swing_automate.setup_engine.breakout_detector import BreakoutDetector
from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.flag_detector import FlagDetector
from swing_automate.setup_engine.ipo_detector import IPODetector
from swing_automate.setup_engine.models import (
    BaseGeometry,
    BaseLifecycleState,
    BaseState,
    BreakoutEventContract,
    ScannerMatch,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)
from swing_automate.setup_engine.repository import SetupRepository
from swing_automate.setup_engine.shelf_detector import ShelfDetector
from swing_automate.setup_engine.vcp_detector import VCPDetector

logger = logging.getLogger(__name__)


class SetupManager:
    """Central orchestrator for Milestone 4 setup pattern detection."""

    def __init__(
        self,
        config: Optional[SetupEngineConfig] = None,
        calendar: Optional[MarketCalendar] = None,
        repository: Optional[SetupRepository] = None,
    ):
        self.config = config or SetupEngineConfig()
        self.calendar = calendar or market_calendar
        self.repository = repository

        # Initialize pattern detectors
        self.vcp_detector = VCPDetector(config=self.config)
        self.flag_detector = FlagDetector(config=self.config)
        self.ipo_detector = IPODetector(config=self.config)
        self.shelf_detector = ShelfDetector(config=self.config)
        self.breakout_detector = BreakoutDetector(config=self.config, calendar=self.calendar)

    def evaluate_symbol_eod(
        self,
        symbol: str,
        df: pd.DataFrame,
        base_state: Optional[BaseState],
        eval_dt: datetime,
        cycle_number: int = 1,
        rs_slope_norm: Optional[float] = None,
        benchmark_relative_strength: str = "UNKNOWN",
        scanner_matches: Optional[List[ScannerMatch]] = None,
    ) -> Tuple[Optional[SetupPatternResult], Optional[BreakoutEventContract]]:
        """Perform full EOD setup evaluation for a symbol.

        Enforces architectural boundary:
        - Setup patterns exist strictly within a valid active macro base container.
        - Preserves stable setup ID: SETUP_{symbol}_{base_id}.
        - Tracks pattern archetype evolution when consolidation dynamics shift.
        - Precedence order: IPO_BASE > POLE_AND_FLAG > VCP > FLAT_BASE_SHELF > CONVENTIONAL_CONSOLIDATION.
        - Emits BreakoutEventContract to Milestone 3 when macro pivot clears.

        Returns:
            Tuple of (SetupPatternResult, Optional[BreakoutEventContract]).
        """
        as_of_date = eval_dt.date()

        # 1. Macro Base Container Lifecycle Check
        if base_state is None:
            # Check if there was an active setup previously for this symbol
            if self.repository is not None:
                active_setup = self.repository.get_active_setup_as_of(symbol, as_of_date)
                if active_setup is not None:
                    active_setup.lifecycle_state = SetupLifecycleState.EXPIRED
                    active_setup.is_valid = False
                    active_setup.disqualifying_factors.append(
                        "MACRO_BASE_TERMINATED: Parent base container no longer active in Milestone 3"
                    )
                    self.repository.save_setup(active_setup)
                    return active_setup, None
            return None, None

        if base_state.lifecycle_state in (BaseLifecycleState.FAILED, BaseLifecycleState.INVALIDATED):
            # Base container has failed or been invalidated (e.g. timeout expired > 120d or support breakdown)
            setup_id = f"SETUP_{symbol}_{base_state.base_id}"
            is_expired = base_state.geometry.length_days > 120
            state = SetupLifecycleState.EXPIRED if is_expired else SetupLifecycleState.FAILED
            
            failed_setup = SetupPatternResult(
                setup_id=setup_id,
                symbol=symbol,
                archetype=SetupPatternType.CONVENTIONAL_CONSOLIDATION,
                lifecycle_state=state,
                quality_tier=SetupQualityTier.DISQUALIFIED,
                is_valid=False,
                cycle_number=cycle_number,
                base_id=base_state.base_id,
                as_of_date=as_of_date,
                pivot_price=round(base_state.geometry.pivot_price, 4),
                structural_invalidation_price=round(base_state.geometry.base_low, 4),
                trade_stop_reference=round(base_state.geometry.base_low, 4),
                depth_pct=base_state.geometry.depth_pct,
                length_days=base_state.geometry.length_days,
                contractions_count=1,
                wave_depths=[base_state.geometry.depth_pct],
                disqualifying_factors=[
                    f"MACRO_BASE_{base_state.lifecycle_state.value}: {base_state.failure_reason.value}"
                ],
                eval_timestamp=eval_dt,
            )
            if self.repository is not None:
                self.repository.save_setup(failed_setup)
            return failed_setup, None

        # 2. Evaluate Candidate Archetypes in Precedence Order
        chosen_setup: Optional[SetupPatternResult] = None
        secondary_archetype: Optional[SetupPatternType] = None

        # Precedence 1: IPO Base (highest priority for young listings)
        ipo_res = self.ipo_detector.detect_ipo_base(
            symbol=symbol,
            df=df,
            base_geometry=base_state.geometry,
            eval_dt=eval_dt,
            cycle_number=cycle_number,
            rs_slope_norm=rs_slope_norm,
            benchmark_relative_strength=benchmark_relative_strength,
        )
        if ipo_res is not None and ipo_res.is_valid:
            chosen_setup = ipo_res

        # Precedence 2: Pole & Flag (momentum impulse continuation)
        if chosen_setup is None:
            flag_res = self.flag_detector.detect_flag(
                symbol=symbol,
                df=df,
                base_geometry=base_state.geometry,
                eval_dt=eval_dt,
                cycle_number=cycle_number,
                rs_slope_norm=rs_slope_norm,
                benchmark_relative_strength=benchmark_relative_strength,
            )
            if flag_res is not None and flag_res.is_valid:
                chosen_setup = flag_res

        # Precedence 3: VCP (multi-wave contraction)
        vcp_res = self.vcp_detector.detect_vcp(
            symbol=symbol,
            df=df,
            base_geometry=base_state.geometry,
            eval_dt=eval_dt,
            cycle_number=cycle_number,
            rs_slope_norm=rs_slope_norm,
            benchmark_relative_strength=benchmark_relative_strength,
        )
        if chosen_setup is None and vcp_res is not None and vcp_res.is_valid:
            chosen_setup = vcp_res
        elif chosen_setup is not None and vcp_res is not None and vcp_res.is_valid:
            secondary_archetype = SetupPatternType.VCP

        # Precedence 4: Flat Base / Tight Shelf
        shelf_res = self.shelf_detector.detect_shelf(
            symbol=symbol,
            df=df,
            base_geometry=base_state.geometry,
            eval_dt=eval_dt,
            cycle_number=cycle_number,
            rs_slope_norm=rs_slope_norm,
            benchmark_relative_strength=benchmark_relative_strength,
        )
        if chosen_setup is None and shelf_res is not None and shelf_res.is_valid:
            chosen_setup = shelf_res
        elif chosen_setup is not None and shelf_res is not None and shelf_res.is_valid:
            if secondary_archetype is None:
                secondary_archetype = SetupPatternType.FLAT_BASE_SHELF

        # Fallback: Conventional Consolidation if no specialized pattern qualified
        if chosen_setup is None:
            # Construct conventional consolidation wrapper around intact macro base container
            geom = base_state.geometry
            quality = (
                SetupQualityTier.MARGINAL
                if geom.depth_pct > 30.0
                else SetupQualityTier.ACCEPTABLE
            )
            chosen_setup = SetupPatternResult(
                setup_id=f"SETUP_{symbol}_{base_state.base_id}",
                    symbol=symbol,
                    archetype=SetupPatternType.CONVENTIONAL_CONSOLIDATION,
                    lifecycle_state=SetupLifecycleState.FORMING,
                    quality_tier=quality,
                    is_valid=True,
                    cycle_number=cycle_number,
                    base_id=base_state.base_id,
                    as_of_date=as_of_date,
                    pivot_price=round(geom.pivot_price, 4),
                    structural_invalidation_price=round(geom.base_low, 4),
                    trade_stop_reference=round(geom.base_low, 4),
                    depth_pct=geom.depth_pct,
                    length_days=geom.length_days,
                    contractions_count=geom.contractions_count,
                    wave_depths=[geom.depth_pct],
                    volume_dryup_ratio=geom.volume_dryup_ratio,
                    rs_slope_norm=rs_slope_norm,
                    benchmark_relative_strength=benchmark_relative_strength,
                    supporting_factors=["CONVENTIONAL_CONSOLIDATION: Base container intact"],
                    eval_timestamp=eval_dt,
                )

        if secondary_archetype is not None:
            chosen_setup.secondary_archetype = secondary_archetype

        # 3. Archetype Evolution & Setup ID Stability
        setup_id = f"SETUP_{symbol}_{base_state.base_id}"
        chosen_setup.setup_id = setup_id

        if self.repository is not None:
            prev_date = as_of_date - timedelta(days=1)
            prev_setup = self.repository.get_setup_as_of(symbol, base_state.base_id, prev_date)
            if prev_setup is not None:
                if prev_setup.archetype != chosen_setup.archetype:
                    chosen_setup.previous_archetype = prev_setup.archetype
                    transition_str = (
                        f"{prev_setup.archetype.value} -> {chosen_setup.archetype.value} on {as_of_date.isoformat()}"
                    )
                    chosen_setup.archetype_evolution = list(prev_setup.archetype_evolution) + [transition_str]
                    logger.info(f"[{symbol}] Setup archetype evolved: {transition_str}")
                else:
                    chosen_setup.previous_archetype = prev_setup.previous_archetype
                    chosen_setup.archetype_evolution = list(prev_setup.archetype_evolution)

        # 4. Scanner Matches Integration & Tag Merging
        merged_scanners: Dict[str, ScannerMatch] = {}
        # Load previous scanner matches if available
        if self.repository is not None and prev_setup is not None:
            for sm in prev_setup.scanner_matches:
                # Check staleness based on elapsed trading sessions via MarketCalendar
                trading_days_after = [
                    d for d in self.calendar.get_trading_days(sm.detection_date, as_of_date)
                    if d > sm.detection_date
                ]
                is_stale = len(trading_days_after) > self.config.scanner_stale_window
                merged_scanners[sm.scanner_id] = ScannerMatch(
                    scanner_id=sm.scanner_id,
                    detection_date=sm.detection_date,
                    tags=list(sm.tags),
                    is_stale=is_stale,
                )

        # Ingest new scanner hits
        if scanner_matches:
            for sm in scanner_matches:
                trading_days_after = [
                    d for d in self.calendar.get_trading_days(sm.detection_date, as_of_date)
                    if d > sm.detection_date
                ]
                is_stale = len(trading_days_after) > self.config.scanner_stale_window
                if sm.scanner_id in merged_scanners:
                    existing = merged_scanners[sm.scanner_id]
                    combined_tags = sorted(list(set(existing.tags + sm.tags)))
                    merged_scanners[sm.scanner_id] = ScannerMatch(
                        scanner_id=sm.scanner_id,
                        detection_date=sm.detection_date,
                        tags=combined_tags,
                        is_stale=is_stale,
                    )
                else:
                    merged_scanners[sm.scanner_id] = ScannerMatch(
                        scanner_id=sm.scanner_id,
                        detection_date=sm.detection_date,
                        tags=list(sm.tags),
                        is_stale=is_stale,
                    )

        chosen_setup.scanner_matches = list(merged_scanners.values())

        # 5. Breakout Evaluation and EOD Finality
        updated_setup, breakout_event = self.breakout_detector.evaluate_eod(
            setup=chosen_setup,
            df=df,
            base_geometry=base_state.geometry,
            eval_dt=eval_dt,
        )

        # 6. Persistence in SQLite
        if self.repository is not None:
            self.repository.save_setup(updated_setup)

        return updated_setup, breakout_event
