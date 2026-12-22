"""Milestone 5: Institutional Scoring & Eligibility Engine.

Exports authoritative public interfaces, domain models, pricing calculators,
circuit filters, multi-factor scoring components, 11-gate eligibility framework,
canonical hashing, and deterministic shortlist deduplication.
"""

from swing_automate.scoring_engine.circuit_filter import CircuitFilter
from swing_automate.scoring_engine.config import (
    DEFAULT_CONFIG_CONTENT_HASH,
    DEFAULT_SCORING_CONFIG,
    ScoringConfig,
)
from swing_automate.scoring_engine.deduplication import DeduplicationEngine
from swing_automate.scoring_engine.eligibility import EligibilityGateEvaluator
from swing_automate.scoring_engine.engine import ScoringEngine
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    CircuitBandUnit,
    CircuitSourceStatus,
    ComponentScore,
    EligibilityReport,
    EligibilityStatus,
    GateEvaluation,
    GateResult,
    PricingGeometry,
    ScoreBreakdown,
    ScoredCandidate,
    SupplyRegime,
    TargetType,
)
from swing_automate.scoring_engine.multi_factor import MultiFactorScorer, is_valid_base_stage
from swing_automate.scoring_engine.pricing import PricingEngine

__all__ = [
    "ScoringConfig",
    "DEFAULT_SCORING_CONFIG",
    "DEFAULT_CONFIG_CONTENT_HASH",
    "ScoringEngine",
    "PricingEngine",
    "PricingGeometry",
    "SupplyRegime",
    "TargetType",
    "MultiFactorScorer",
    "ScoreBreakdown",
    "ComponentScore",
    "is_valid_base_stage",
    "CircuitFilter",
    "CircuitBandContract",
    "CircuitBandUnit",
    "CircuitSourceStatus",
    "EligibilityGateEvaluator",
    "EligibilityReport",
    "EligibilityStatus",
    "GateEvaluation",
    "GateResult",
    "DeduplicationEngine",
    "ScoredCandidate",
]

