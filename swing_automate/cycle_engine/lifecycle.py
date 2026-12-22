"""Lifecycle manager and state machine for Milestone 2 Cycle Lifecycle Engine.

Tracks state transitions across time, protects against false cycle resets during normal
Stage 2 pullbacks, manages the PENDING_CYCLE_RESET protocol, and provides the explicit
integration contract for Milestone 3/4 breakout confirmations.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import List, Optional

from swing_automate.cycle_engine.classifier import CycleClassifier
from swing_automate.cycle_engine.models import (
    CycleMetrics,
    CyclePhase,
    CycleResetStatus,
    CycleState,
    DataSufficiency,
    SMASlopeCategory,
)
from swing_automate.cycle_engine.repository import CycleRepository

logger = logging.getLogger(__name__)


class CycleLifecycleManager:
    """Manages cycle state progression across time and enforces lifecycle transition rules."""

    def __init__(
        self,
        classifier: Optional[CycleClassifier] = None,
        repository: Optional[CycleRepository] = None,
    ) -> None:
        self.classifier = classifier or CycleClassifier()
        self.repository = repository

    def step(
        self,
        symbol: str,
        current_metrics: CycleMetrics,
        prev_state: Optional[CycleState] = None,
    ) -> CycleState:
        """Advance the cycle state machine for symbol given the latest completed weekly metrics.

        Args:
            symbol: Stock symbol.
            current_metrics: Computed weekly indicators.
            prev_state: Previous CycleState. If None and repository is set, queries latest from repository.

        Returns:
            Updated CycleState.
        """
        if prev_state is None and self.repository is not None:
            prev_state = self.repository.get_latest_state(symbol)

        # Classify purely on current quantitative evidence
        (
            classified_phase,
            confidence,
            is_confirmed,
            scores,
            supporting,
            contradicting,
        ) = self.classifier.classify(current_metrics)

        # Default state values
        active_phase = classified_phase
        reset_status = CycleResetStatus.ACTIVE
        cycle_number = prev_state.cycle_number if prev_state else 1
        cycle_origin_date = prev_state.cycle_origin_date if prev_state else None
        cycle_origin_price = prev_state.cycle_origin_price if prev_state else None
        transition_date = current_metrics.as_of_date

        if prev_state is not None:
            # 1. Protection Against False Resets During Normal Stage 2 Corrections (15-25% pullback)
            if prev_state.phase == CyclePhase.MARKUP and classified_phase != CyclePhase.MARKUP:
                is_normal_pullback = self._is_normal_stage2_correction(current_metrics, classified_phase)
                if is_normal_pullback:
                    active_phase = CyclePhase.MARKUP
                    confidence = max(0.60, confidence)
                    is_confirmed = prev_state.is_confirmed
                    cycle_origin_date = prev_state.cycle_origin_date
                    cycle_origin_price = prev_state.cycle_origin_price
                    cycle_number = prev_state.cycle_number
                    transition_date = prev_state.transition_date
                    supporting.append(
                        "Preserved in MARKUP: Normal Stage 2 pullback (15-25%) with rising/flattening 30w SMA and higher-lows intact"
                    )

            # 2. PENDING_CYCLE_RESET Protocol
            # If previous state witnessed confirmed distribution/markdown or prolonged decline:
            had_prior_markdown = (
                prev_state.phase in (CyclePhase.DISTRIBUTION, CyclePhase.MARKDOWN)
                or prev_state.reset_status == CycleResetStatus.PENDING_CYCLE_RESET
                or current_metrics.consecutive_weeks_below_declining_ma30 >= 6
            )

            if had_prior_markdown and active_phase == CyclePhase.ACCUMULATION:
                # Potential new accumulation base forming after markdown
                reset_status = CycleResetStatus.PENDING_CYCLE_RESET
                # Strict requirement: cycle_number does NOT increment until confirmed breakout
                cycle_number = prev_state.cycle_number
                cycle_origin_date = prev_state.cycle_origin_date
                cycle_origin_price = prev_state.cycle_origin_price
                supporting.append(
                    "PENDING_CYCLE_RESET: Basing detected after markdown. Cycle number preserved until breakout confirmation."
                )
            elif prev_state.reset_status == CycleResetStatus.PENDING_CYCLE_RESET:
                if active_phase in (CyclePhase.ACCUMULATION, CyclePhase.TRANSITION):
                    # Maintain pending reset state while basing continues
                    reset_status = CycleResetStatus.PENDING_CYCLE_RESET
                    cycle_number = prev_state.cycle_number
                    cycle_origin_date = prev_state.cycle_origin_date
                    cycle_origin_price = prev_state.cycle_origin_price
                elif active_phase == CyclePhase.MARKDOWN:
                    # Basing failed; resumes active markdown
                    reset_status = CycleResetStatus.ACTIVE
                    supporting.append("Base failed; resumed active MARKDOWN")

            # 3. Transition Date Tracking
            if active_phase == prev_state.phase:
                transition_date = prev_state.transition_date or current_metrics.as_of_date
            else:
                transition_date = current_metrics.as_of_date

            # 4. First Entry into Stage 2 Markup (initial cycle)
            if prev_state.phase != CyclePhase.MARKUP and active_phase == CyclePhase.MARKUP:
                if prev_state.reset_status != CycleResetStatus.PENDING_CYCLE_RESET:
                    if cycle_origin_date is None:
                        cycle_origin_date = current_metrics.as_of_date
                        cycle_origin_price = current_metrics.close_price

        else:
            # First observation
            if active_phase == CyclePhase.MARKUP:
                cycle_origin_date = current_metrics.as_of_date
                cycle_origin_price = current_metrics.close_price

        new_state = CycleState(
            symbol=symbol,
            as_of_date=current_metrics.as_of_date,
            phase=active_phase,
            confidence=confidence,
            is_confirmed=is_confirmed,
            data_sufficiency=current_metrics.data_sufficiency,
            reset_status=reset_status,
            transition_date=transition_date,
            cycle_origin_date=cycle_origin_date,
            cycle_origin_price=cycle_origin_price,
            cycle_number=cycle_number,
            supporting_evidence=supporting,
            contradicting_evidence=contradicting,
            metrics=current_metrics,
        )

        if self.repository is not None:
            self.repository.save_state(new_state)

        return new_state

    def confirm_cycle_reset(
        self,
        symbol: str,
        breakout_date: date,
        breakout_price: float,
        base_stage_number: int = 1,
        reset_event_id: Optional[str] = None,
    ) -> CycleState:
        """Integration contract for Milestones 3 & 4.

        Invoked when base detection and breakout verification confirm a valid Stage 2 breakout.
        Increments the cycle number, sets the new cycle origin date and price, and resets status to ACTIVE.

        Guarantees:
        - Idempotency: Repeated confirmation for the identical symbol and breakout event
          (or matching reset_event_id) returns the existing confirmed state and does not increment cycle_number twice.
        - Safety: Rejects premature or invalid resets when stock is not in PENDING_CYCLE_RESET.
        """
        latest = self.repository.get_latest_state(symbol) if self.repository else None
        if latest is None:
            raise ValueError(f"Cannot confirm cycle reset for unknown symbol: {symbol}")

        # 1. Idempotency Check: if already confirmed for this exact breakout event or reset_event_id
        is_already_confirmed = (
            latest.reset_status == CycleResetStatus.ACTIVE
            and (
                (latest.cycle_origin_date == breakout_date and latest.cycle_origin_price == breakout_price)
                or (reset_event_id is not None and latest.reset_event_id == reset_event_id)
            )
        )
        if is_already_confirmed:
            logger.info(
                f"[{symbol}] Cycle reset already confirmed for {breakout_date} at {breakout_price:.2f} "
                f"(reset_event_id={reset_event_id}). Idempotent invocation; returning existing state."
            )
            return latest

        # 2. Premature / Invalid Reset Protection
        if latest.reset_status != CycleResetStatus.PENDING_CYCLE_RESET:
            raise ValueError(
                f"Cannot confirm cycle reset for {symbol}: current status is {latest.reset_status.value} "
                f"(must be {CycleResetStatus.PENDING_CYCLE_RESET.value}). Premature reset prevented."
            )

        new_cycle_number = latest.cycle_number + 1
        supporting = [
            f"Cycle reset confirmed via breakout at {breakout_price:.2f} on {breakout_date.isoformat()} (Base Stage {base_stage_number}).",
            f"Cycle incremented from {latest.cycle_number} to {new_cycle_number}.",
        ]
        if reset_event_id:
            supporting.append(f"Reset Event ID: {reset_event_id}")

        data_suff = latest.data_sufficiency
        metrics = latest.metrics

        updated_state = CycleState(
            symbol=symbol,
            as_of_date=breakout_date,
            phase=CyclePhase.MARKUP,
            confidence=0.85,
            is_confirmed=True,
            data_sufficiency=data_suff,
            reset_status=CycleResetStatus.ACTIVE,
            transition_date=breakout_date,
            cycle_origin_date=breakout_date,
            cycle_origin_price=breakout_price,
            cycle_number=new_cycle_number,
            reset_event_id=reset_event_id,
            supporting_evidence=supporting,
            contradicting_evidence=[],
            metrics=metrics,
        )

        if self.repository is not None:
            self.repository.save_state(updated_state)

        logger.info(
            f"[{symbol}] Cycle reset confirmed: Cycle {new_cycle_number} originated on {breakout_date} at {breakout_price:.2f}"
        )
        return updated_state

    def _is_normal_stage2_correction(
        self, metrics: CycleMetrics, classified_phase: CyclePhase
    ) -> bool:
        """Check if current metrics represent a normal 15-25% pullback within Stage 2 Markup.

        Conservative Protection Rules:
        1. Cannot override genuine distribution or markdown evidence:
           If the classifier deterministically assigned DISTRIBUTION or MARKDOWN,
           correction protection is strictly disabled.
        2. Trend Direction: 30w SMA slope must remain non-declining (Slope_norm >= -0.10%/week)
           and category must not be DECLINING.
        3. Structural Integrity: Strict requirement of NO confirmed lower lows (lower_lows == 0)
           AND swing structure must not be DESCENDING. Mixed swing structures with confirmed
           lower lows immediately disqualify correction protection.
        4. Pullback Depth: Drawdown from 52-week high must be <= 25%.
           A drawdown > 25% disables correction protection, but does not independently force
           MARKDOWN; the stock transitions into the classifier's evidence-based phase (e.g. TRANSITION).
        5. Consecutive Weeks Below Declining MA: Must be < 6.
        """
        # 1. Never override genuine distribution or markdown evidence
        if classified_phase in (CyclePhase.DISTRIBUTION, CyclePhase.MARKDOWN):
            return False

        # 2. SMA Slope must not be in active decline
        if metrics.ma30_slope_category == SMASlopeCategory.DECLINING:
            return False
        slope_ok = metrics.ma30_slope_norm is not None and metrics.ma30_slope_norm >= -0.10

        # 3. Structural integrity: confirmed lower lows strictly forbidden
        structure_ok = (metrics.lower_lows == 0) and (metrics.swing_structure != "DESCENDING")

        # 4. Pullback depth: limited to 25%
        depth_ok = metrics.drawdown_from_52w_high is not None and metrics.drawdown_from_52w_high <= 0.25

        # 5. Consecutive weeks below declining MA30
        consec_ok = metrics.consecutive_weeks_below_declining_ma30 < 6

        return slope_ok and consec_ok and structure_ok and depth_ok

