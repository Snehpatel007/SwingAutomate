"""Configurable numerical hypotheses and weights for Milestone 5 Scoring Engine.

Centralizes all numerical weights, thresholds, and parameters for:
- Multi-factor scoring (C1 through C6 components, weights summing to 100.0)
- 11-gate fail-closed eligibility thresholds
- Pricing buffers and risk parameters
- Content hash generation for immutable canonical provenance tracking
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any, Dict


@dataclass(frozen=True)
class ScoringConfig:
    """Authoritative frozen scoring configuration for Milestone 5."""

    # Multi-factor Component Maximum Points (sum = 100.0)
    c1_setup_structure_max: float = 25.0
    c2_volume_accumulation_max: float = 20.0
    c3_relative_strength_max: float = 20.0
    c4_base_stage_max: float = 15.0
    c5_trend_regime_max: float = 10.0
    c6_liquidity_execution_max: float = 10.0

    # Gate 6: Technical Risk Thresholds (R%)
    max_risk_pct_buy: float = 8.00
    max_risk_pct_watch: float = 12.00

    # Gate 7: Reward-to-Risk Thresholds (R:R)
    min_rr_buy: float = 2.00
    min_rr_watch: float = 1.50

    # Gate 9: Institutional Liquidity Thresholds (ADTO in ₹ Cr)
    min_adto_cr_buy: float = 2.00
    min_adto_cr_watch: float = 0.75
    min_volume_bars_mature: int = 15
    min_volume_bars_ipo: int = 10

    # Gate 10: Circuit Band Thresholds (% points)
    circuit_narrow_band_pct: float = 5.0
    circuit_wide_band_pct: float = 10.0
    circuit_discrepancy_tolerance: float = 0.50

    # Gate 11: Benchmark Sufficiency
    mature_min_observations: int = 228

    # Pricing Engine Execution Buffers
    entry_buffer_pct: float = 0.10
    sim_entry_buffer_pct: float = 0.20

    # Engine and Schema Provenance Metadata
    engine_version: str = "M5_SCORING_v1.0"
    specification_version: str = "REVISION_10.9"

    def compute_content_hash(self) -> str:
        """Compute authoritative SHA-256 content hash of the configuration parameters."""
        data: Dict[str, Any] = asdict(self)
        canonical_str = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


# Authoritative default frozen instance representing Revision 10.9 baseline
DEFAULT_SCORING_CONFIG = ScoringConfig()
DEFAULT_CONFIG_CONTENT_HASH = DEFAULT_SCORING_CONFIG.compute_content_hash()

