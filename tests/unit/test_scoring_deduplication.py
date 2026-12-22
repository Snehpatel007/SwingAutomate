"""Unit tests for DeduplicationEngine, Canonical Data Hash, and 9-Tuple Sort Key.

Tests Section 8 of Milestone 5:
- IEEE-754 -0.0 -> +0.0 normalization.
- Non-finite fallback defaults.
- Canonical Data Hash (schema_version="M5_DATA_HASH_v2.0", SHA-256).
- Deterministic 9-tuple shortlist ranking with exact priority hierarchy.
- Symbol-level deduplication retaining strictly top-ranked setup.
"""

from datetime import date
import pytest

from swing_automate.scoring_engine.config import (
    DEFAULT_CONFIG_CONTENT_HASH,
    DEFAULT_SCORING_CONFIG,
    ScoringConfig,
)
from swing_automate.scoring_engine.deduplication import (
    DeduplicationEngine,
    normalize_float,
)
from swing_automate.scoring_engine.models import (
    ComponentScore,
    EligibilityReport,
    EligibilityStatus,
    PricingGeometry,
    ScoreBreakdown,
    ScoredCandidate,
    SupplyRegime,
    TargetType,
)
from swing_automate.setup_engine.models import (
    BaseGeometry,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)


def make_dummy_scored_candidate(
    symbol: str = "TCS",
    net_score: float = 85.0,
    tier: SetupQualityTier = SetupQualityTier.EXEMPLARY,
    archetype: SetupPatternType = SetupPatternType.VCP,
    lifecycle: SetupLifecycleState = SetupLifecycleState.NEAR_TRIGGER,
    rr: float = 2.5,
    risk: float = 5.0,
    adto: float = 10.0,
    breakout_date: date = date(2025, 1, 15),
) -> ScoredCandidate:
    setup = SetupPatternResult(
        setup_id=f"SETUP_{symbol}",
        symbol=symbol,
        archetype=archetype,
        lifecycle_state=lifecycle,
        quality_tier=tier,
        is_valid=True,
        cycle_number=1,
        base_id=f"BASE_{symbol}",
        as_of_date=date(2025, 1, 15),
        pivot_price=100.0,
        breakout_date=breakout_date,
    )
    pricing = PricingGeometry(
        pivot_price=100.0,
        entry_ref=100.10,
        sim_entry=100.35,
        stop_loss=95.0,
        risk_unit=5.35,
        risk_pct=risk,
        target_price=115.0,
        target_type=TargetType.BLUE_SKY_EXPANSION_TARGET,
        supply_regime=SupplyRegime.BLUE_SKY_EXPANSION,
        reward_to_risk=rr,
        overhead_deduction=0.0,
        base_high=100.0,
        base_low=92.0,
        ath_lifetime=100.0,
    )
    c_score = ComponentScore(code="C", name="C", raw_value=str(adto), points=5.0, max_points=5.0, is_valid=True)
    score = ScoreBreakdown(
        c1_1=c_score, c1_2=c_score, c1_3=c_score, c1_total=25.0,
        c2_1=c_score, c2_2=c_score, c2_total=20.0,
        c3_1=c_score, c3_2=c_score, c3_total=20.0,
        c4_1=c_score, c4_2=c_score, c4_total=15.0,
        c5_1=c_score, c5_2=c_score, c5_total=10.0,
        c6_1=c_score, c6_2=c_score, c6_total=10.0,
        gross_score=net_score,
        overhead_deduction=0.0,
        net_score=net_score,
    )
    eligibility = EligibilityReport(
        status=EligibilityStatus.BUY_ELIGIBLE,
        gates=[],
        failing_gates=[],
        restricting_gates=[],
        passed_all_gates=True,
        primary_diagnostic="ALL_GATES_PASSED",
    )
    cand = ScoredCandidate(
        symbol=symbol,
        eval_date=date(2025, 1, 15),
        setup=setup,
        pricing=pricing,
        score=score,
        eligibility=eligibility,
        data_hash="",
        sort_key=(),
    )
    cand.data_hash = DeduplicationEngine.compute_data_hash(
        symbol=symbol,
        eval_date=date(2025, 1, 15),
        setup=setup,
        pricing=pricing,
        score=score,
        eligibility=eligibility,
        config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
    )
    cand.sort_key = DeduplicationEngine.build_sort_key(cand)
    return cand


class TestNormalization:
    """Tests for IEEE-754 float normalization and defaults."""

    def test_ieee_754_negative_zero_normalization(self):
        import math
        neg_zero = -0.0
        assert math.copysign(1.0, neg_zero) == -1.0
        norm = normalize_float(neg_zero)
        assert norm == 0.0
        assert math.copysign(1.0, norm) == 1.0

    def test_non_finite_normalization(self):
        assert normalize_float(float("nan"), default=-1.0) == -1.0
        assert normalize_float(float("inf"), default=-1.0) == -1.0
        assert normalize_float(None, default=-1.0) == -1.0
        assert normalize_float(12.5, default=-1.0) == 12.5


class TestCanonicalDataHash:
    """Tests for Section 8.1: SHA-256 data hash."""

    def test_hash_is_valid_sha256(self):
        cand = make_dummy_scored_candidate(symbol="RELIANCE")
        assert len(cand.data_hash) == 64
        assert all(c in "0123456789abcdef" for c in cand.data_hash)

    def test_hash_deterministic(self):
        c1 = make_dummy_scored_candidate(symbol="INFY", net_score=90.0)
        c2 = make_dummy_scored_candidate(symbol="INFY", net_score=90.0)
        assert c1.data_hash == c2.data_hash

    def test_hash_changes_on_metric_difference(self):
        c1 = make_dummy_scored_candidate(symbol="INFY", net_score=90.0)
        c2 = make_dummy_scored_candidate(symbol="INFY", net_score=85.0)
        assert c1.data_hash != c2.data_hash

    def test_hash_includes_historical_overhead_supply(self):
        """Historical overhead supply must explicitly alter canonical data hash."""
        cand = make_dummy_scored_candidate(symbol="TCS")
        h1 = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            historical_overhead_supply={"high_overhead": 120.0, "supply_regime": "TRAPPED_OVERHEAD_SUPPLY"},
        )
        h2 = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            historical_overhead_supply={"high_overhead": 130.0, "supply_regime": "TRAPPED_OVERHEAD_SUPPLY"},
        )
        assert h1 != h2

    def test_hash_preserves_none_provenance_distinct_from_empty_dict(self):
        """None provenance dependencies must serialize honestly as null, distinct from empty dict {}."""
        cand = make_dummy_scored_candidate(symbol="TCS")
        # All None
        h_none = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            corporate_actions=None,
            provider_metadata=None,
            benchmark_summary=None,
            stock_series_summary=None,
            historical_overhead_supply=None,
        )
        # Corporate actions empty dict
        h_empty_ca = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            corporate_actions={},
            provider_metadata=None,
            benchmark_summary=None,
            stock_series_summary=None,
            historical_overhead_supply=None,
        )
        # Benchmark empty dict
        h_empty_bench = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            corporate_actions=None,
            provider_metadata=None,
            benchmark_summary={},
            stock_series_summary=None,
            historical_overhead_supply=None,
        )
        # Historical overhead supply empty dict
        h_empty_supply = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            corporate_actions=None,
            provider_metadata=None,
            benchmark_summary=None,
            stock_series_summary=None,
            historical_overhead_supply={},
        )
        assert h_none != h_empty_ca
        assert h_none != h_empty_bench
        assert h_none != h_empty_supply

    def test_hash_changes_on_provenance_dependencies(self):
        """Altering corporate actions or provider metadata must alter hash."""
        cand = make_dummy_scored_candidate(symbol="TCS")
        h_base = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            corporate_actions={"split": "1:2"},
        )
        h_diff = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
            corporate_actions={"split": "1:5"},
        )
        assert h_base != h_diff

    def test_compute_data_hash_rejects_missing_and_default_config_hash(self):
        """compute_data_hash must raise ValueError on missing, empty, or DEFAULT_CONFIG."""
        cand = make_dummy_scored_candidate(symbol="TCS")
        invalid_hashes = [None, "", "   ", "DEFAULT_CONFIG", "default_config"]
        for bad_hash in invalid_hashes:
            with pytest.raises(ValueError, match="CONFIG_CONTENT_HASH_UNAVAILABLE"):
                DeduplicationEngine.compute_data_hash(
                    symbol="TCS",
                    eval_date=cand.eval_date,
                    setup=cand.setup,
                    pricing=cand.pricing,
                    score=cand.score,
                    eligibility=cand.eligibility,
                    config_content_hash=bad_hash,  # type: ignore
                )

    def test_compute_data_hash_changes_on_config_content_hash(self):
        """Differing configuration content hashes must produce differing canonical data hashes."""
        cand = make_dummy_scored_candidate(symbol="TCS")
        h1 = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash="hash_alpha_1111111111111111111111111111111111111111111111111111111111111111",
        )
        h2 = DeduplicationEngine.compute_data_hash(
            symbol="TCS",
            eval_date=cand.eval_date,
            setup=cand.setup,
            pricing=cand.pricing,
            score=cand.score,
            eligibility=cand.eligibility,
            config_content_hash="hash_beta_2222222222222222222222222222222222222222222222222222222222222222",
        )
        assert h1 != h2

    def test_scoring_config_computes_sha256_content_hash(self):
        """ScoringConfig computes a deterministic 64-char SHA-256 content hash."""
        cfg = ScoringConfig()
        h = cfg.compute_content_hash()
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)
        assert h != "DEFAULT_CONFIG"

        # Modifying any parameter changes hash
        cfg_modified = ScoringConfig(min_rr_buy=2.50)
        assert cfg_modified.compute_content_hash() != h


class TestDeterministicSortKey:
    """Tests for Section 8.2: 9-tuple sort key and shortlist ranking."""

    def test_sort_key_priority_net_score(self):
        """Higher net score must rank before lower net score."""
        c_high = make_dummy_scored_candidate(symbol="HIGH", net_score=95.0)
        c_low = make_dummy_scored_candidate(symbol="LOW", net_score=80.0)
        ranked = DeduplicationEngine.rank_and_deduplicate([c_low, c_high])
        assert [c.symbol for c in ranked] == ["HIGH", "LOW"]

    def test_sort_key_priority_quality_tier_tiebreaker(self):
        """When net score is identical, higher tier wins."""
        c_ex = make_dummy_scored_candidate(symbol="EX", net_score=80.0, tier=SetupQualityTier.EXEMPLARY)
        c_acc = make_dummy_scored_candidate(symbol="ACC", net_score=80.0, tier=SetupQualityTier.ACCEPTABLE)
        ranked = DeduplicationEngine.rank_and_deduplicate([c_acc, c_ex])
        assert [c.symbol for c in ranked] == ["EX", "ACC"]

    def test_sort_key_priority_risk_ascending(self):
        """When scores, tiers, archetypes, and lifecycle are identical, SMALLER risk ranks first (ASCENDING)."""
        c_tight_risk = make_dummy_scored_candidate(symbol="TIGHT", net_score=80.0, risk=4.0)
        c_wide_risk = make_dummy_scored_candidate(symbol="WIDE", net_score=80.0, risk=7.5)
        ranked = DeduplicationEngine.rank_and_deduplicate([c_wide_risk, c_tight_risk])
        assert [c.symbol for c in ranked] == ["TIGHT", "WIDE"]

    def test_sort_key_priority_symbol_alphabetical(self):
        """Final tiebreaker is symbol ascending ASCII."""
        c_b = make_dummy_scored_candidate(symbol="BBBB", net_score=80.0)
        c_a = make_dummy_scored_candidate(symbol="AAAA", net_score=80.0)
        ranked = DeduplicationEngine.rank_and_deduplicate([c_b, c_a])
        assert [c.symbol for c in ranked] == ["AAAA", "BBBB"]

    def test_shortlist_deduplication_by_symbol(self):
        """Multiple setups for the same symbol keep strictly the highest-ranked one."""
        c_rel_good = make_dummy_scored_candidate(symbol="RELIANCE", net_score=90.0)
        c_rel_bad = make_dummy_scored_candidate(symbol="RELIANCE", net_score=75.0)
        c_tcs = make_dummy_scored_candidate(symbol="TCS", net_score=85.0)

        shortlist = DeduplicationEngine.rank_and_deduplicate([c_rel_bad, c_tcs, c_rel_good])
        assert len(shortlist) == 2
        assert [c.symbol for c in shortlist] == ["RELIANCE", "TCS"]
        # Verify the retained RELIANCE candidate is the one with 90.0 net score
        assert shortlist[0].score.net_score == 90.0
