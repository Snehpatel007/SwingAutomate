"""Current-cycle base counting and cycle integration engine for Milestone 3.

Enforces exhaustive advance bucketing, Base-on-Base tracking, STAGED_EXTENSION preservation,
and coordinates cycle resets with Milestone 2 CycleLifecycleManager using unique reset event IDs
and crash recovery reconciliation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import logging
from typing import Optional, Tuple

from swing_automate.cycle_engine.lifecycle import CycleLifecycleManager
from swing_automate.cycle_engine.models import CycleResetStatus, CycleState
from swing_automate.setup_engine.models import (
    BaseCountRecord,
    BaseLifecycleState,
    BaseStageType,
    BaseState,
)
from swing_automate.setup_engine.repository import BaseRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BaseCounterConfig:
    """Configurable numerical hypotheses for base counting and advance categorization."""

    failed_advance_max_pct: float = 8.0  # < 8.0%: FAILED_ADVANCE (preserves stage)
    base_on_base_max_pct: float = 15.0  # 8.0% <= Adv < 15.0%: BASE_ON_BASE (preserves stage)
    staged_extension_max_pct: float = 20.0  # 15.0% <= Adv < 20.0%: STAGED_EXTENSION (preserves stage)
    new_stage_min_pct: float = 20.0  # >= 20.0%: NEW_BASE_STAGE (escalates stage by 1)


class BaseCounter:
    """Tracks and assigns base stage counts within active market cycles."""

    def __init__(
        self,
        repository: Optional[BaseRepository] = None,
        cycle_lifecycle: Optional[CycleLifecycleManager] = None,
        config: Optional[BaseCounterConfig] = None,
    ) -> None:
        self.repository = repository
        self.cycle_lifecycle = cycle_lifecycle
        self.config = config or BaseCounterConfig()

    def evaluate_advance_and_stage(
        self,
        symbol: str,
        base_high: float,
        cycle_number: int,
        is_ipo: bool = False,
    ) -> Tuple[int, BaseStageType, bool, bool]:
        """Determine base stage number and classification based on advance from prior pivot.

        Args:
            symbol: Stock symbol.
            base_high: Anchor high of the new base.
            cycle_number: Active macro cycle number.
            is_ipo: Whether the stock is an IPO listing with limited trading history.

        Returns:
            Tuple of:
            - assigned_stage: int (1, 2, 3, 4)
            - stage_type: BaseStageType enum
            - is_base_on_base: bool
            - near_escalation: bool
        """
        # IPO handling: first base is unconditionally Stage 1
        if is_ipo:
            return 1, BaseStageType.STAGE_1, False, False

        count_rec = self.repository.get_latest_count_record(symbol) if self.repository else None

        # First base in a new cycle or fresh symbol
        if count_rec is None or count_rec.cycle_number != cycle_number:
            return 1, BaseStageType.STAGE_1, False, False

        prior_pivot = count_rec.last_pivot_price
        if prior_pivot <= 0:
            return count_rec.current_base_stage, BaseStageType.STAGE_1, False, False

        # Calculate percentage advance from prior confirmed pivot
        advance_pct = round(((base_high - prior_pivot) / prior_pivot) * 100.0, 4)

        # Bucket 1: < +8.0% -> Failed advance / extension (stage preserved)
        if advance_pct < self.config.failed_advance_max_pct:
            return count_rec.current_base_stage, BaseStageType.UNKNOWN, False, False

        # Bucket 2: +8.0% <= Adv < +15.0% -> BASE_ON_BASE (stage preserved)
        if advance_pct < self.config.base_on_base_max_pct:
            return count_rec.current_base_stage, BaseStageType.BASE_ON_BASE, True, False

        # Bucket 3: +15.0% <= Adv < +20.0% -> STAGED_EXTENSION (stage preserved, flagged near_escalation)
        if advance_pct < self.config.staged_extension_max_pct:
            return count_rec.current_base_stage, BaseStageType.STAGED_EXTENSION, False, True

        # Bucket 4: >= +20.0% -> NEW_BASE_STAGE (stage escalates by 1)
        new_stage = count_rec.current_base_stage + 1
        stage_enum = BaseStageType.STAGE_4_PLUS if new_stage >= 4 else BaseStageType(f"STAGE_{new_stage}")
        return new_stage, stage_enum, False, False

    def confirm_breakout(
        self,
        base_state: BaseState,
        latest_cycle_state: Optional[CycleState] = None,
    ) -> BaseState:
        """Confirm breakout execution, coordinate cycle reset if pending, and update persistent count.

        Guarantees:
        - Unique reset event ID generation.
        - Atomic/idempotent cycle reset in Milestone 2.
        - Two-phase crash recovery and reconciliation.
        """
        symbol = base_state.symbol
        breakout_date = base_state.breakout_date or base_state.as_of_date
        breakout_price = base_state.breakout_price or base_state.geometry.pivot_price
        assigned_stage = base_state.base_stage
        target_cycle = base_state.cycle_number

        # 1. Cycle Reset Coordination if macro cycle is in PENDING_CYCLE_RESET
        is_pending_reset = (
            latest_cycle_state is not None
            and latest_cycle_state.reset_status == CycleResetStatus.PENDING_CYCLE_RESET
        )

        reset_event_id = None
        if is_pending_reset and self.cycle_lifecycle is not None:
            reset_event_id = f"RESET_{symbol}_{latest_cycle_state.cycle_number}_{breakout_date.isoformat()}"
            try:
                updated_cycle = self.cycle_lifecycle.confirm_cycle_reset(
                    symbol=symbol,
                    breakout_date=breakout_date,
                    breakout_price=breakout_price,
                    base_stage_number=1,
                    reset_event_id=reset_event_id,
                )
                target_cycle = updated_cycle.cycle_number
                assigned_stage = 1  # Reset to Stage 1 in new cycle
                logger.info(
                    f"[{symbol}] Cycle reset confirmed: Cycle {target_cycle}, Stage 1, reset_event_id={reset_event_id}"
                )
            except Exception as e:
                logger.error(f"[{symbol}] Failed to confirm cycle reset with Milestone 2: {e}")
                raise

        # 2. Update persistent BaseCountRecord
        count_rec = self.repository.get_latest_count_record(symbol) if self.repository else None
        is_already_confirmed = (
            count_rec is not None
            and count_rec.cycle_number == target_cycle
            and count_rec.last_breakout_date == breakout_date
            and count_rec.last_pivot_price == base_state.geometry.pivot_price
        )
        if is_already_confirmed:
            total_confirmed = count_rec.total_bases_confirmed
        else:
            total_confirmed = (count_rec.total_bases_confirmed + 1) if count_rec else 1

        new_count_rec = BaseCountRecord(
            symbol=symbol,
            cycle_number=target_cycle,
            current_base_stage=assigned_stage,
            last_pivot_price=base_state.geometry.pivot_price,
            last_breakout_date=breakout_date,
            is_base_on_base=base_state.is_base_on_base,
            near_escalation=base_state.near_escalation,
            total_bases_confirmed=total_confirmed,
            last_reset_event_id=reset_event_id or (count_rec.last_reset_event_id if count_rec else None),
            updated_at=breakout_date,
        )

        if self.repository is not None:
            self.repository.save_count_record(new_count_rec)

        # 3. Return updated BaseState with cycle and stage confirmed
        base_state.cycle_number = target_cycle
        base_state.base_stage = assigned_stage
        base_state.reset_event_id = reset_event_id
        if self.repository is not None:
            self.repository.save_base_state(base_state)

        return base_state

    def reconcile_cycle_reset(
        self,
        symbol: str,
        latest_cycle_state: CycleState,
    ) -> Optional[BaseCountRecord]:
        """Crash recovery reconciliation between Milestone 2 and Milestone 3.

        If Milestone 2 confirmed a cycle reset (ACTIVE status with reset_event_id)
        but Milestone 3 crashed before recording the count record or base confirmation,
        automatically recovers state and syncs Milestone 3 with Cycle K+1, Stage 1.
        """
        if latest_cycle_state.reset_status != CycleResetStatus.ACTIVE:
            return None

        m2_reset_id = latest_cycle_state.reset_event_id
        if not m2_reset_id:
            return None

        count_rec = self.repository.get_latest_count_record(symbol) if self.repository else None
        if count_rec is not None and count_rec.last_reset_event_id == m2_reset_id:
            # Already synchronized
            return count_rec

        # Orphan confirmed cycle detected in Milestone 2 -> Reconcile into Milestone 3
        logger.warning(
            f"[{symbol}] Detected orphaned confirmed cycle {latest_cycle_state.cycle_number} "
            f"with reset_event_id={m2_reset_id}. Reconciling Milestone 3 base counter."
        )

        reconciled_rec = BaseCountRecord(
            symbol=symbol,
            cycle_number=latest_cycle_state.cycle_number,
            current_base_stage=1,
            last_pivot_price=latest_cycle_state.cycle_origin_price or 0.0,
            last_breakout_date=latest_cycle_state.cycle_origin_date,
            is_base_on_base=False,
            near_escalation=False,
            total_bases_confirmed=(count_rec.total_bases_confirmed + 1) if count_rec else 1,
            last_reset_event_id=m2_reset_id,
            updated_at=latest_cycle_state.as_of_date,
        )

        if self.repository is not None:
            self.repository.save_count_record(reconciled_rec)
            # Also reconcile active base in base_history if one was pending
            active_base = self.repository.get_active_base_as_of(symbol, latest_cycle_state.as_of_date)
            if active_base is not None and active_base.lifecycle_state in (
                BaseLifecycleState.FORMING,
                BaseLifecycleState.BREAKOUT_PENDING,
            ):
                active_base.as_of_date = latest_cycle_state.as_of_date
                active_base.lifecycle_state = BaseLifecycleState.CONFIRMED_BREAKOUT
                active_base.cycle_number = latest_cycle_state.cycle_number
                active_base.base_stage = 1
                active_base.breakout_date = latest_cycle_state.cycle_origin_date
                active_base.breakout_price = latest_cycle_state.cycle_origin_price
                active_base.reset_event_id = m2_reset_id
                self.repository.save_base_state(active_base)

        return reconciled_rec

