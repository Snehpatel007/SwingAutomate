"""Canonical Data Hash and Deterministic Shortlist Deduplication.

Implements Section 8 of Milestone 5:
- Canonical Data Hash (SHA-256 over standardized canonical JSON payload).
- IEEE-754 -0.0 -> +0.0 float normalization.
- 9-Tuple deterministic candidate sort key with non-finite defaults.
- Symbol-level shortlist deduplication keeping strictly the highest-ranked setup.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    EligibilityReport,
    PricingGeometry,
    ScoreBreakdown,
    ScoredCandidate,
)
from swing_automate.setup_engine.models import (
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)


def normalize_float(val: Optional[float], default: float = -1.0) -> float:
    """Normalize float value, replacing None/NaN/Inf with default, and -0.0 with +0.0."""
    if val is None or not math.isfinite(val):
        return default
    # IEEE-754 -0.0 check
    if val == 0.0:
        return 0.0
    return float(val)


def map_quality_tier_ordinal(tier: Optional[SetupQualityTier]) -> int:
    """Map SetupQualityTier to descending integer rank."""
    if tier == SetupQualityTier.EXEMPLARY:
        return 4
    if tier == SetupQualityTier.ACCEPTABLE:
        return 3
    if tier == SetupQualityTier.MARGINAL:
        return 2
    if tier == SetupQualityTier.DISQUALIFIED:
        return 1
    return -1


def map_archetype_ordinal(archetype: Optional[Any]) -> int:
    """Map setup archetype to descending integer rank."""
    if archetype is None:
        return -1
    arch_val = archetype.value if hasattr(archetype, "value") else str(archetype)
    if arch_val == SetupPatternType.VCP.value or arch_val == "VCP":
        return 4
    if arch_val == SetupPatternType.POLE_AND_FLAG.value or arch_val == "POLE_AND_FLAG":
        return 3
    if arch_val == SetupPatternType.IPO_BASE.value or arch_val == "IPO_BASE":
        return 2
    if "FLAT" in arch_val:
        return 1
    return 0


def map_lifecycle_ordinal(state: Optional[SetupLifecycleState]) -> int:
    """Map SetupLifecycleState to descending integer rank."""
    if state is None:
        return -1
    s_val = state.value if hasattr(state, "value") else str(state)
    if s_val in (SetupLifecycleState.CONFIRMED.value, "CONFIRMED_BREAKOUT"):
        return 5
    if s_val == SetupLifecycleState.TRIGGERED.value:
        return 4
    if s_val == SetupLifecycleState.NEAR_TRIGGER.value:
        return 3
    if s_val == SetupLifecycleState.FORMING.value:
        return 2
    if s_val == SetupLifecycleState.FAILED.value:
        return 1
    if s_val == SetupLifecycleState.EXPIRED.value:
        return 0
    return -1


class DeduplicationEngine:
    """Computes canonical data hash and deterministic 9-tuple shortlist ranking."""

    SCHEMA_VERSION: str = "M5_DATA_HASH_v2.0"
    ENGINE_VERSION: str = "M5_SCORING_v1.0"
    DEFAULT_EPOCH: date = date(1900, 1, 1)

    @classmethod
    def compute_data_hash(
        cls,
        symbol: str,
        eval_date: date,
        setup: SetupPatternResult,
        pricing: PricingGeometry,
        score: ScoreBreakdown,
        eligibility: EligibilityReport,
        circuit_contract: Optional[CircuitBandContract] = None,
        config_content_hash: Optional[str] = None,
        universe_id: str = "NIFTY_TOTAL_MARKET",
        corporate_actions: Optional[Any] = None,
        provider_metadata: Optional[Any] = None,
        benchmark_summary: Optional[Any] = None,
        stock_series_summary: Optional[Any] = None,
        historical_overhead_supply: Optional[Any] = None,
    ) -> str:
        """Compute authoritative SHA-256 canonical data hash.

        Payload strictly captures all dependencies:
        schema_version, engine_version, config_content_hash, corporate_actions,
        provider_metadata, benchmark, universe_id, historical_overhead_supply,
        stock_series, circuit_contract, and upstream_states.
        """
        if (
            config_content_hash is None
            or not isinstance(config_content_hash, str)
            or not config_content_hash.strip()
            or config_content_hash.strip().upper() == "DEFAULT_CONFIG"
        ):
            raise ValueError(
                "CONFIG_CONTENT_HASH_UNAVAILABLE: Actual configuration content hash is required "
                "and cannot be empty, None, or 'DEFAULT_CONFIG'."
            )

        payload: Dict[str, Any] = {
            "schema_version": cls.SCHEMA_VERSION,
            "engine_version": cls.ENGINE_VERSION,
            "symbol": symbol.strip().upper(),
            "eval_date": eval_date.isoformat(),
            "config_content_hash": config_content_hash.strip(),
            "universe_id": universe_id,
            "corporate_actions": corporate_actions,
            "provider_metadata": provider_metadata,
            "benchmark": benchmark_summary,
            "historical_overhead_supply": historical_overhead_supply,
            "stock_series": stock_series_summary,
            "upstream_states": {
                "setup_id": setup.setup_id,
                "base_id": setup.base_id,
                "archetype": setup.archetype.value if hasattr(setup.archetype, "value") else str(setup.archetype),
                "lifecycle_state": setup.lifecycle_state.value if hasattr(setup.lifecycle_state, "value") else str(setup.lifecycle_state),
                "quality_tier": setup.quality_tier.value if hasattr(setup.quality_tier, "value") else str(setup.quality_tier),
                "cycle_number": setup.cycle_number,
                "pivot_price": round(setup.pivot_price, 4),
            },
            "pricing": pricing.to_dict(),
            "score": score.to_dict(),
            "eligibility": eligibility.to_dict(),
            "circuit_contract": circuit_contract.to_dict() if circuit_contract else None,
        }

        canonical_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    @classmethod
    def build_sort_key(
        cls,
        candidate: ScoredCandidate,
    ) -> Tuple[float, int, int, int, float, float, float, date, str]:
        """Build the authoritative 9-tuple SortKey for display and inspection:

        SortKey = (
            net_score DESC,
            tier DESC,
            archetype DESC,
            lifecycle DESC,
            rr DESC,
            risk ASC,
            adto DESC,
            breakout_date DESC,
            symbol ASC
        )
        """
        setup = candidate.setup
        score = candidate.score
        pricing = candidate.pricing

        net_score = normalize_float(score.net_score, default=-1.0)
        tier_ord = map_quality_tier_ordinal(getattr(setup, "quality_tier", None))
        arch_ord = map_archetype_ordinal(getattr(setup, "archetype", None))
        life_ord = map_lifecycle_ordinal(getattr(setup, "lifecycle_state", None))
        rr = normalize_float(pricing.reward_to_risk, default=-1.0)
        risk = normalize_float(pricing.risk_pct, default=999.0)
        if risk < 0.0 or not math.isfinite(risk):
            risk = 999.0

        # ADTO from score breakdown C6.2 raw_value if available, or 0.0
        c6_2 = score.c6_2
        try:
            raw_adto = float(c6_2.raw_value) if c6_2.raw_value is not None else -1.0
        except (ValueError, TypeError):
            raw_adto = -1.0
        adto = normalize_float(raw_adto, default=-1.0)

        breakout_date = getattr(setup, "breakout_date", None) or cls.DEFAULT_EPOCH
        symbol = str(candidate.symbol).strip().upper()

        return (
            net_score,
            tier_ord,
            arch_ord,
            life_ord,
            rr,
            risk,
            adto,
            breakout_date,
            symbol,
        )

    @classmethod
    def build_comparison_key(
        cls,
        candidate: ScoredCandidate,
    ) -> Tuple[float, int, int, int, float, float, float, int, str]:
        """Build a Python-sortable tuple where standard sort order matches priority order.

        Descending fields are negated.
        Ascending fields (risk, symbol) remain positive.
        """
        (
            net_score,
            tier_ord,
            arch_ord,
            life_ord,
            rr,
            risk,
            adto,
            breakout_date,
            symbol,
        ) = cls.build_sort_key(candidate)

        date_days = (breakout_date - cls.DEFAULT_EPOCH).days

        return (
            -net_score,     # net_score DESC
            -tier_ord,      # tier DESC
            -arch_ord,      # archetype DESC
            -life_ord,      # lifecycle DESC
            -rr,            # rr DESC
            risk,           # risk ASC (smaller is better)
            -adto,          # adto DESC
            -date_days,     # breakout_date DESC
            symbol,         # symbol ASC (A-Z)
        )

    @classmethod
    def rank_and_deduplicate(
        cls,
        candidates: List[ScoredCandidate],
    ) -> List[ScoredCandidate]:
        """Deduplicate candidates by symbol, retaining strictly the top-ranked candidate.

        The resulting shortlist is returned sorted deterministically in descending priority order.
        """
        if not candidates:
            return []

        # Sort all candidates by deterministic comparison key
        sorted_candidates = sorted(candidates, key=cls.build_comparison_key)

        # Deduplicate by symbol keeping first (top-ranking)
        seen_symbols: set = set()
        deduped: List[ScoredCandidate] = []

        for cand in sorted_candidates:
            sym = cand.symbol.strip().upper()
            if sym not in seen_symbols:
                seen_symbols.add(sym)
                deduped.append(cand)

        return deduped

