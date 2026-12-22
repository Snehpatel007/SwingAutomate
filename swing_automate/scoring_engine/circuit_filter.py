"""CircuitBandContract exhaustive decision engine and filter.

Implements the complete 30-case precedence matrix from Milestone 5 (§5),
including mandatory source-unit metadata normalization, two-phase validation,
exact derived formula, 0.50% points tolerance discrepancy guard, and strict
replay boundaries.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Optional, Tuple

from swing_automate.scoring_engine.config import ScoringConfig
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    CircuitBandUnit,
    CircuitSourceStatus,
    GateResult,
)


class CircuitFilter:
    """Evaluates circuit bands against the 30-case decision matrix."""

    DISCREPANCY_TOLERANCE_PCT_POINTS = 0.50  # Max allowable discrepancy between derived and reported
    NARROW_BAND_THRESHOLD = 5.0000  # <= 5.0% fails closed
    WIDE_BAND_THRESHOLD = 10.0000  # >= 10.0% passes for BUY

    @classmethod
    def evaluate(
        cls,
        contract: Optional[CircuitBandContract],
        eval_date: date,
        is_replay: bool = False,
        enforce_circuit_replay: bool = False,
        current_time: Optional[datetime] = None,
        config: Optional[ScoringConfig] = None,
    ) -> Tuple[GateResult, Optional[float], str]:
        """Evaluate circuit band contract and return (GateResult, active_band_pct, diagnostic_code).

        Returns:
            GateResult: PASSED, RESTRICTED, or FAILED.
            active_band_pct: Resolved band in percentage points (e.g. 10.0) or None if skipped replay.
            diagnostic_code: Authoritative diagnostic string matching §5.5.
        """
        tolerance = config.circuit_discrepancy_tolerance if config else cls.DISCREPANCY_TOLERANCE_PCT_POINTS
        narrow_thresh = config.circuit_narrow_band_pct if config else cls.NARROW_BAND_THRESHOLD
        wide_thresh = config.circuit_wide_band_pct if config else cls.WIDE_BAND_THRESHOLD
        # Steps 1-3: Missing contract
        if contract is None:
            if is_replay:
                if not enforce_circuit_replay:
                    return GateResult.PASSED, None, "CIRCUIT_HISTORICAL_UNAVAILABLE_PERMITTED"
                return GateResult.FAILED, None, "HISTORICAL_CIRCUIT_REQUIRED_BUT_UNAVAILABLE"
            return GateResult.FAILED, None, "LIVE_CIRCUIT_CONTRACT_MISSING"

        # Check status presence and unrecognized status
        status_val = contract.status or (contract.source_status.value if contract.source_status else None)
        if status_val is None:
            return GateResult.FAILED, None, "CIRCUIT_STATUS_MISSING"

        known_statuses = {
            "AVAILABLE_VALID",
            "SKIPPED_HISTORICAL_DATA_UNAVAILABLE",
            "SKIPPED_HISTORICAL_INCOMPLETE",
            "UNAVAILABLE_OR_UNKNOWN",
            "CORRUPTED_LIMITS",
            "CORRUPTED",
        }
        if status_val not in known_statuses and not isinstance(contract.source_status, CircuitSourceStatus):
            return GateResult.FAILED, None, "CIRCUIT_STATUS_UNKNOWN"

        # Step 5: Corrupted status
        if status_val in ("CORRUPTED_LIMITS", "CORRUPTED") or contract.source_status == CircuitSourceStatus.CORRUPTED:
            return GateResult.FAILED, None, "CORRUPTED_CIRCUIT_LIMITS"

        # Check raw reported percentage validity if present
        raw_pct = contract.circuit_band_pct
        norm_pct: Optional[float] = None

        if raw_pct is not None:
            # Extract and validate unit metadata
            unit_val = contract.circuit_band_pct_unit
            if isinstance(unit_val, CircuitBandUnit):
                unit_str = unit_val.value
            elif isinstance(unit_val, str):
                unit_str = unit_val.strip()
            else:
                unit_str = None

            # Step 6: Mandatory unit metadata check
            if unit_str not in ("PERCENTAGE_POINTS", "DECIMAL_FRACTION"):
                return GateResult.FAILED, None, "CIRCUIT_PERCENTAGE_UNIT_MISSING_OR_INVALID"

            # Step 7: Phase 1 Syntactic validation (Strict boolean exclusion)
            if isinstance(raw_pct, bool) or not isinstance(raw_pct, (int, float)):
                return GateResult.FAILED, None, "INVALID_RAW_CIRCUIT_PERCENTAGE"

            raw_val = float(raw_pct)
            if not math.isfinite(raw_val) or raw_val <= 0.0:
                return GateResult.FAILED, None, "INVALID_RAW_CIRCUIT_PERCENTAGE"

            if unit_str == "DECIMAL_FRACTION":
                if raw_val < 0.0005 or raw_val > 1.0000:
                    return GateResult.FAILED, None, "INVALID_RAW_CIRCUIT_PERCENTAGE"
                norm_val = raw_val * 100.0
            elif unit_str == "PERCENTAGE_POINTS":
                if raw_val < 0.05 or raw_val > 100.00:
                    return GateResult.FAILED, None, "INVALID_RAW_CIRCUIT_PERCENTAGE"
                norm_val = raw_val
            else:
                return GateResult.FAILED, None, "CIRCUIT_PERCENTAGE_UNIT_MISSING_OR_INVALID"

            # Phase 2: Normalized bounds validation (0.0 < p_norm <= 100.0)
            if not math.isfinite(norm_val) or norm_val <= 0.0 or norm_val > 100.00:
                return GateResult.FAILED, None, "CIRCUIT_PERCENTAGE_EXCEEDS_100PCT"

            norm_pct = norm_val

        # Handle limits and limit validation
        upper = contract.upper_circuit_limit
        lower = contract.lower_circuit_limit

        # Validate limits if either is provided
        has_upper = upper is not None
        has_lower = lower is not None

        # Check for non-finite or non-positive values if present
        if has_upper:
            if isinstance(upper, bool) or not isinstance(upper, (int, float)) or not math.isfinite(upper) or upper <= 0.0:
                return GateResult.FAILED, None, "CORRUPTED_CIRCUIT_LIMITS"
        if has_lower:
            if isinstance(lower, bool) or not isinstance(lower, (int, float)) or not math.isfinite(lower) or lower <= 0.0:
                return GateResult.FAILED, None, "CORRUPTED_CIRCUIT_LIMITS"

        # Check for inversion if both limits present (Row 17)
        if has_upper and has_lower:
            if upper <= lower:
                return GateResult.FAILED, None, "INVALID_CIRCUIT_LIMIT_INVERSION"

        # Evaluate Historical / Replay / Live status branches
        if contract.source_status == CircuitSourceStatus.SKIPPED_HISTORICAL_INCOMPLETE:
            # Row 11: Live mode with skipped status
            if not is_replay:
                return GateResult.FAILED, None, "CIRCUIT_STATUS_INVALID_FOR_LIVE"
            # Row 10: Strict replay enforcement
            if enforce_circuit_replay:
                return GateResult.FAILED, None, "HISTORICAL_CIRCUIT_REQUIRED_BUT_UNAVAILABLE"
            # Row 9: Permissive replay
            if not has_upper and not has_lower and norm_pct is None:
                return GateResult.PASSED, None, "CIRCUIT_HISTORICAL_UNAVAILABLE_PERMITTED"

        if contract.source_status == CircuitSourceStatus.UNAVAILABLE_OR_UNKNOWN:
            # Row 5: Replay permissive
            if is_replay and not enforce_circuit_replay:
                return GateResult.PASSED, None, "CIRCUIT_HISTORICAL_UNAVAILABLE_PERMITTED"
            # Row 4: Live or strict replay
            return GateResult.FAILED, None, "CIRCUIT_DATA_UNAVAILABLE"

        # For Live Mode, check observation timestamps and staleness (Rows 13-15)
        if not is_replay:
            if contract.observation_timestamp is None:
                return GateResult.FAILED, None, "CIRCUIT_OBSERVATION_TIMESTAMP_MISSING"
            if contract.trading_date is not None and contract.trading_date != eval_date:
                return GateResult.FAILED, None, "CIRCUIT_DATE_MISMATCH"
            obs_dt = contract.observation_timestamp
            if obs_dt.date() != eval_date:
                return GateResult.FAILED, None, "CIRCUIT_DATA_STALE"
            if current_time is not None:
                delta_sec = (current_time - obs_dt).total_seconds()
                if delta_sec > 1800:
                    return GateResult.FAILED, None, "CIRCUIT_DATA_STALE"

        # Row 8 & 26: Contradiction - status valid but all data missing
        if not has_upper and not has_lower and norm_pct is None:
            if contract.source_status == CircuitSourceStatus.AVAILABLE_VALID:
                return GateResult.FAILED, None, "CIRCUIT_STATUS_DATA_CONTRADICTION"
            return GateResult.FAILED, None, "CIRCUIT_LIMITS_AND_PCT_MISSING"

        active_band: Optional[float] = None
        alignment_diagnostic: Optional[str] = None

        # Case A: Both limits present
        if has_upper and has_lower:
            derived_band = (abs(upper - lower) / (upper + lower)) * 200.0

            if norm_pct is not None:
                discrepancy = abs(norm_pct - derived_band)
                # Row 18: Discrepancy > tolerance
                if discrepancy > tolerance:
                    return GateResult.FAILED, None, "CIRCUIT_PERCENTAGE_LIMITS_DISCREPANCY"
                # Row 19: Limits and reported percentage aligned
                active_band = derived_band
                alignment_diagnostic = "CIRCUIT_LIMITS_AND_REPORTED_PCT_ALIGNED"
            else:
                # Row 20: Derived from limits, reported pct missing
                active_band = derived_band
                alignment_diagnostic = "CIRCUIT_DERIVED_FROM_LIMITS_REPORTED_PCT_MISSING"

        # Case B: Partial limits (Upper valid, Lower missing)
        elif has_upper and not has_lower:
            if norm_pct is not None:
                # Row 21: Fallback to reported percentage
                active_band = norm_pct
                alignment_diagnostic = "CIRCUIT_PARTIAL_LOWER_MISSING_REPORTED_PCT_USED"
            else:
                # Row 23: Partial limits missing reported pct (fails closed in all modes)
                return GateResult.FAILED, None, "CIRCUIT_PARTIAL_LIMITS_PCT_MISSING"

        # Case C: Partial limits (Upper missing, Lower valid)
        elif not has_upper and has_lower:
            if norm_pct is not None:
                # Row 22: Fallback to reported percentage
                active_band = norm_pct
                alignment_diagnostic = "CIRCUIT_PARTIAL_UPPER_MISSING_REPORTED_PCT_USED"
            else:
                # Row 24: Partial limits missing reported pct (fails closed in all modes)
                return GateResult.FAILED, None, "CIRCUIT_PARTIAL_LIMITS_PCT_MISSING"

        # Case D: Both limits missing, but reported percentage present
        elif not has_upper and not has_lower and norm_pct is not None:
            # Row 25: Fallback to reported percentage
            active_band = norm_pct
            alignment_diagnostic = "CIRCUIT_LIMITS_MISSING_REPORTED_PCT_USED"

        # Band Width Classification (Rows 28-30)
        if active_band is None:
            return GateResult.FAILED, None, "CIRCUIT_LIMITS_AND_PCT_MISSING"

        # Row 28: Band <= narrow_thresh fails closed
        if active_band <= narrow_thresh:
            return GateResult.FAILED, active_band, "CIRCUIT_BAND_TOO_NARROW"

        # Row 29: Intermediate band (narrow_thresh < band < wide_thresh)
        if active_band < wide_thresh:
            diag = alignment_diagnostic or "CIRCUIT_BAND_INTERMEDIATE_RESTRICTED"
            return GateResult.RESTRICTED, active_band, diag

        # Row 30: Standard wide band (band >= wide_thresh)
        diag = alignment_diagnostic or "CIRCUIT_BAND_PASSED"
        return GateResult.PASSED, active_band, diag
