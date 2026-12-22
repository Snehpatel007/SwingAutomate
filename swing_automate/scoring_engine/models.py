"""Domain models for Milestone 5: Scoring & Eligibility Engine.

Establishes authoritative dataclasses, enums, and data structures for:
1. CircuitBandContract validation and source normalization.
2. Honest structural pricing, stop calculation, and supply model partitioning.
3. Multi-factor scoring components (C1 through C6, gross, deduction, net).
4. Universal 11-gate fail-closed eligibility framework.
5. Canonical data hash and 9-tuple deterministic shortlist sorting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class EligibilityStatus(str, Enum):
    """Authoritative 3-tier candidate status for Milestone 5."""

    BUY_ELIGIBLE = "BUY_ELIGIBLE"  # All 11 gates passed; standard actionable swing candidate
    WATCHLIST_ONLY = "WATCHLIST_ONLY"  # Structurally constructive; restricted sizing / watch only
    REJECTED = "REJECTED"  # Hard disqualified / fail-closed rejection on any gate breach


class GateResult(str, Enum):
    """Result of an individual eligibility gate evaluation."""

    PASSED = "PASSED"  # Satisfies BUY criteria
    RESTRICTED = "RESTRICTED"  # Satisfies WATCHLIST criteria; blocks BUY
    FAILED = "FAILED"  # Breaches threshold; triggers REJECTED status


class CircuitBandUnit(str, Enum):
    """Mandatory source unit metadata for reported circuit percentage."""

    PERCENTAGE_POINTS = "PERCENTAGE_POINTS"  # E.g., 5.0, 10.0, 20.0
    DECIMAL_FRACTION = "DECIMAL_FRACTION"  # E.g., 0.05, 0.10, 0.20


class CircuitSourceStatus(str, Enum):
    """Source availability status for circuit limit feeds."""

    AVAILABLE_VALID = "AVAILABLE_VALID"
    SKIPPED_HISTORICAL_INCOMPLETE = "SKIPPED_HISTORICAL_INCOMPLETE"
    UNAVAILABLE_OR_UNKNOWN = "UNAVAILABLE_OR_UNKNOWN"
    CORRUPTED = "CORRUPTED"


class SupplyRegime(str, Enum):
    """4-tier mutually exclusive structural supply models."""

    ALL_TIME_HIGH_DISCOVERY = "ALL_TIME_HIGH_DISCOVERY"  # BaseHigh within 2.0% of Lifetime ATH
    BLUE_SKY_EXPANSION = "BLUE_SKY_EXPANSION"  # Breakout clears Lifetime ATH (blue-sky)
    CLEAN_52W_HIGH_STRUCTURAL = "CLEAN_52W_HIGH_STRUCTURAL"  # Clears 52w high, below Lifetime ATH
    TRAPPED_OVERHEAD_SUPPLY = "TRAPPED_OVERHEAD_SUPPLY"  # Prior fractal high above pivot


class TargetType(str, Enum):
    """Resolved technical price target formulation."""

    BLUE_SKY_EXPANSION_TARGET = "BLUE_SKY_EXPANSION_TARGET"  # Measured move or 2.5R expansion
    ATH_RETEST_TARGET = "ATH_RETEST_TARGET"  # Prior Lifetime ATH level
    OVERHEAD_SUPPLY_TARGET = "OVERHEAD_SUPPLY_TARGET"  # Prior fractal peak High_overhead


@dataclass
class CircuitBandContract:
    """Formal circuit band contract with mandatory unit metadata."""

    symbol: Optional[str] = None
    trading_date: Optional[date] = None
    observation_timestamp: Optional[datetime] = None
    upper_circuit_limit: Optional[float] = None
    lower_circuit_limit: Optional[float] = None
    circuit_band_pct: Optional[float] = None
    circuit_band_pct_unit: Optional[Any] = None  # Accepts CircuitBandUnit or str
    source: str = "HISTORICAL_REPLAY"
    status: Optional[str] = None
    source_status: CircuitSourceStatus = CircuitSourceStatus.AVAILABLE_VALID
    diagnostic_code: Optional[str] = None

    def __post_init__(self):
        if self.status is not None:
            status_str = str(self.status).strip()
            if status_str in ("CORRUPTED_LIMITS", "CORRUPTED"):
                self.source_status = CircuitSourceStatus.CORRUPTED
            elif status_str in (
                "SKIPPED_HISTORICAL_DATA_UNAVAILABLE",
                "SKIPPED_HISTORICAL_INCOMPLETE",
            ):
                self.source_status = CircuitSourceStatus.SKIPPED_HISTORICAL_INCOMPLETE
            elif status_str == "AVAILABLE_VALID":
                self.source_status = CircuitSourceStatus.AVAILABLE_VALID
            elif status_str == "UNAVAILABLE_OR_UNKNOWN":
                self.source_status = CircuitSourceStatus.UNAVAILABLE_OR_UNKNOWN
            else:
                self.source_status = CircuitSourceStatus.UNAVAILABLE_OR_UNKNOWN

        if isinstance(self.circuit_band_pct_unit, str):
            try:
                self.circuit_band_pct_unit = CircuitBandUnit(self.circuit_band_pct_unit.strip())
            except ValueError:
                pass  # Keep as string for validation failure in filter

    def to_dict(self) -> Dict[str, Any]:
        """Serialize for canonical hashing."""
        unit_val = (
            self.circuit_band_pct_unit.value
            if isinstance(self.circuit_band_pct_unit, CircuitBandUnit)
            else (str(self.circuit_band_pct_unit) if self.circuit_band_pct_unit else None)
        )
        return {
            "symbol": self.symbol,
            "upper_circuit_limit": self.upper_circuit_limit,
            "lower_circuit_limit": self.lower_circuit_limit,
            "circuit_band_pct": self.circuit_band_pct,
            "circuit_band_pct_unit": unit_val,
            "source": self.source,
            "source_status": self.source_status.value,
            "status": self.status or self.source_status.value,
            "trading_date": self.trading_date.isoformat() if self.trading_date else None,
            "observation_timestamp": (
                self.observation_timestamp.isoformat() if self.observation_timestamp else None
            ),
            "diagnostic_code": self.diagnostic_code,
        }


@dataclass
class PricingGeometry:
    """Honest structural pricing, stops, targets, and risk parameters."""

    pivot_price: float
    entry_ref: float
    sim_entry: float
    stop_loss: float
    risk_unit: float
    risk_pct: float
    target_price: float
    target_type: TargetType
    supply_regime: SupplyRegime
    reward_to_risk: Optional[float]
    overhead_deduction: float
    base_high: float
    base_low: float
    ath_lifetime: float
    high_overhead: Optional[float] = None
    high_52w: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pivot_price": self.pivot_price,
            "entry_ref": self.entry_ref,
            "sim_entry": self.sim_entry,
            "stop_loss": self.stop_loss,
            "risk_unit": self.risk_unit,
            "risk_pct": self.risk_pct,
            "target_price": self.target_price,
            "target_type": self.target_type.value,
            "supply_regime": self.supply_regime.value,
            "reward_to_risk": self.reward_to_risk,
            "overhead_deduction": self.overhead_deduction,
            "base_high": self.base_high,
            "base_low": self.base_low,
            "ath_lifetime": self.ath_lifetime,
            "high_overhead": self.high_overhead,
            "high_52w": self.high_52w,
        }


@dataclass
class ComponentScore:
    """Individual scoring factor evaluation."""

    code: str
    name: str
    raw_value: Any
    points: float
    max_points: float
    is_valid: bool
    diagnostic: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "raw_value": str(self.raw_value) if self.raw_value is not None else None,
            "points": round(self.points, 4),
            "max_points": round(self.max_points, 4),
            "is_valid": self.is_valid,
            "diagnostic": self.diagnostic,
        }


@dataclass
class ScoreBreakdown:
    """Complete 6-factor score breakdown with 100-point gross and net score."""

    c1_1: ComponentScore
    c1_2: ComponentScore
    c1_3: ComponentScore
    c1_total: float

    c2_1: ComponentScore
    c2_2: ComponentScore
    c2_total: float

    c3_1: ComponentScore
    c3_2: ComponentScore
    c3_total: float

    c4_1: ComponentScore
    c4_2: ComponentScore
    c4_total: float

    c5_1: ComponentScore
    c5_2: ComponentScore
    c5_total: float

    c6_1: ComponentScore
    c6_2: ComponentScore
    c6_total: float

    gross_score: float
    overhead_deduction: float
    net_score: float

    components: Dict[str, ComponentScore] = field(default_factory=dict)

    def __post_init__(self):
        if not self.components:
            self.components = {
                "C1.1": self.c1_1,
                "C1.2": self.c1_2,
                "C1.3": self.c1_3,
                "C2.1": self.c2_1,
                "C2.2": self.c2_2,
                "C3.1": self.c3_1,
                "C3.2": self.c3_2,
                "C4.1": self.c4_1,
                "C4.2": self.c4_2,
                "C5.1": self.c5_1,
                "C5.2": self.c5_2,
                "C6.1": self.c6_1,
                "C6.2": self.c6_2,
            }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "c1_total": round(self.c1_total, 4),
            "c2_total": round(self.c2_total, 4),
            "c3_total": round(self.c3_total, 4),
            "c4_total": round(self.c4_total, 4),
            "c5_total": round(self.c5_total, 4),
            "c6_total": round(self.c6_total, 4),
            "gross_score": round(self.gross_score, 4),
            "overhead_deduction": round(self.overhead_deduction, 4),
            "net_score": round(self.net_score, 4),
            "components": {k: v.to_dict() for k, v in self.components.items()},
        }


@dataclass
class GateEvaluation:
    """Evaluation result for one of the 11 eligibility gates."""

    gate_number: int
    gate_name: str
    result: GateResult
    diagnostic: str
    observed_value: Any
    threshold_rule: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gate_number": self.gate_number,
            "gate_name": self.gate_name,
            "result": self.result.value,
            "diagnostic": self.diagnostic,
            "observed_value": str(self.observed_value) if self.observed_value is not None else None,
            "threshold_rule": self.threshold_rule,
        }


@dataclass
class EligibilityReport:
    """Summary of 11-gate fail-closed evaluation."""

    status: EligibilityStatus
    gates: List[GateEvaluation]
    failing_gates: List[int]
    restricting_gates: List[int]
    passed_all_gates: bool
    primary_diagnostic: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "passed_all_gates": self.passed_all_gates,
            "failing_gates": self.failing_gates,
            "restricting_gates": self.restricting_gates,
            "primary_diagnostic": self.primary_diagnostic,
            "gates": [g.to_dict() for g in self.gates],
        }


@dataclass
class ScoredCandidate:
    """Final unified scored and ranked swing candidate."""

    symbol: str
    eval_date: date
    setup: Any  # SetupPatternResult from Milestone 4
    pricing: PricingGeometry
    score: ScoreBreakdown
    eligibility: EligibilityReport
    data_hash: str
    sort_key: Tuple[Any, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "eval_date": self.eval_date.isoformat(),
            "setup_id": getattr(self.setup, "setup_id", ""),
            "pricing": self.pricing.to_dict(),
            "score": self.score.to_dict(),
            "eligibility": self.eligibility.to_dict(),
            "data_hash": self.data_hash,
            "sort_key": [str(x) for x in self.sort_key],
        }
