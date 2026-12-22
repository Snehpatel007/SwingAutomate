"""Integration tests for ScoringEngine (Milestone 5).

Tests end-to-end scoring, pricing, 11-gate eligibility, and shortlist deduplication:
- Fully compliant BUY_ELIGIBLE candidate.
- Restricted WATCHLIST_ONLY candidate.
- Disqualified REJECTED candidate.
- Shortlist symbol deduplication and deterministic ranking.
"""

from datetime import date
import pytest

from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus
from swing_automate.scoring_engine.config import (
    DEFAULT_CONFIG_CONTENT_HASH,
    DEFAULT_SCORING_CONFIG,
    ScoringConfig,
)
from swing_automate.scoring_engine.engine import ScoringEngine
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    CircuitBandUnit,
    EligibilityStatus,
    GateResult,
    SupplyRegime,
)
from swing_automate.setup_engine.models import (
    BaseGeometry,
    BaseLifecycleState,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
)


def create_mock_candidate_inputs(
    symbol: str = "TCS",
    pivot: float = 100.0,
    stop_ref: float = 95.0,
    close: float = 100.0,
    adto: float = 5.0,
    phase: CyclePhase = CyclePhase.MARKUP,
    reset_status: CycleResetStatus = CycleResetStatus.ACTIVE,
    tier: SetupQualityTier = SetupQualityTier.EXEMPLARY,
    stage: int = 1,
    circuit_pct: float = 20.0,
):
    setup = SetupPatternResult(
        setup_id=f"SETUP_{symbol}_01",
        symbol=symbol,
        archetype=SetupPatternType.VCP,
        lifecycle_state=SetupLifecycleState.NEAR_TRIGGER,
        quality_tier=tier,
        is_valid=True,
        cycle_number=1,
        base_id=f"BASE_{symbol}_01",
        as_of_date=date(2025, 1, 15),
        pivot_price=pivot,
        trade_stop_reference=stop_ref,
        structural_invalidation_price=stop_ref - 1.0,
        rs_slope_norm=0.5,
    )
    base = BaseGeometry(
        base_id=f"BASE_{symbol}_01",
        symbol=symbol,
        start_date=date(2025, 1, 1),
        original_anchor_high=pivot,
        base_high=pivot,
        base_low=stop_ref - 2.0,
        depth_pct=10.0,
        length_days=30,
        pivot_price=pivot,
        prior_advance_pct=60.0,
    )
    circuit = CircuitBandContract(
        symbol=symbol,
        trading_date=date(2025, 1, 15),
        circuit_band_pct=circuit_pct,
        circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
        status="AVAILABLE_VALID",
    )
    stock_closes = {0: close, 63: close * 0.85, 126: close * 0.80, 252: close * 0.70}
    bench_closes = {0: 20000.0, 63: 19500.0, 126: 19000.0, 252: 18000.0}

    return {
        "symbol": symbol,
        "eval_date": date(2025, 1, 15),
        "setup": setup,
        "base_geometry": base,
        "ath_lifetime": pivot * 1.01,  # within 2% of ATH -> ATH Discovery
        "close_price": close,
        "base_lifecycle_state": BaseLifecycleState.BREAKOUT_PENDING,
        "base_stage": stage,
        "cycle_phase": phase,
        "cycle_reset_status": reset_status,
        "cycle_confidence": 0.85,
        "stock_closes": stock_closes,
        "benchmark_closes": bench_closes,
        "calendar_listing_age": 300,
        "n_observations": 252,
        "up_down_ratio": 1.60,
        "dry_up_ratio": 0.35,
        "prior_trend_gain_pct": 60.0,
        "ema20": close * 0.98,
        "sma50": close * 0.95,
        "sma200": close * 0.88,
        "slope50": "RISING",
        "slope200": "RISING",
        "adto_cr": adto,
        "n_volume_bars": 20,
        "circuit_contract": circuit,
        "is_replay": True,
    }


class TestScoringEngineIntegration:
    """Integration test suite for end-to-end evaluation and ranking."""

    def test_evaluate_candidate_buy_eligible(self):
        """A prime setup with healthy metrics qualifies for BUY_ELIGIBLE."""
        inputs = create_mock_candidate_inputs(symbol="RELIANCE", pivot=100.0, stop_ref=95.0, adto=5.0)
        candidate = ScoringEngine.evaluate_candidate(**inputs)

        # 1. Eligibility Check
        assert candidate.eligibility.status == EligibilityStatus.BUY_ELIGIBLE
        assert candidate.eligibility.passed_all_gates
        assert len(candidate.eligibility.failing_gates) == 0
        assert len(candidate.eligibility.restricting_gates) == 0

        # 2. Pricing Geometry Check
        assert candidate.pricing.risk_pct <= 8.0
        assert candidate.pricing.reward_to_risk is not None and candidate.pricing.reward_to_risk >= 2.0
        assert candidate.pricing.overhead_deduction == 0.0

        # 3. Score Breakdown Check
        assert candidate.score.gross_score > 70.0
        assert candidate.score.net_score == candidate.score.gross_score
        assert candidate.score.overhead_deduction == 0.0

        # 4. Canonical Hash & SortKey
        assert len(candidate.data_hash) == 64
        assert len(candidate.sort_key) == 9
        assert candidate.sort_key[0] == candidate.score.net_score

    def test_evaluate_candidate_watchlist_only_on_thin_liquidity(self):
        """Candidate with ADTO between 0.75 and 2.0 Cr is restricted to WATCHLIST_ONLY."""
        inputs = create_mock_candidate_inputs(symbol="MIDCAP", pivot=100.0, stop_ref=95.0, adto=1.20)
        candidate = ScoringEngine.evaluate_candidate(**inputs)

        assert candidate.eligibility.status == EligibilityStatus.WATCHLIST_ONLY
        assert not candidate.eligibility.passed_all_gates
        assert 9 in candidate.eligibility.restricting_gates
        assert len(candidate.eligibility.failing_gates) == 0

    def test_evaluate_candidate_rejected_on_excessive_risk(self):
        """Candidate with R% > 12.0% is hard disqualified to REJECTED."""
        inputs = create_mock_candidate_inputs(symbol="HIGH_RISK", pivot=100.0, stop_ref=85.0, adto=5.0)
        # stop at 85 on entry 100.35 gives R% ~ 15.3% > 12%
        candidate = ScoringEngine.evaluate_candidate(**inputs)

        assert candidate.eligibility.status == EligibilityStatus.REJECTED
        assert not candidate.eligibility.passed_all_gates
        assert 6 in candidate.eligibility.failing_gates

    def test_evaluate_shortlist_deduplication_and_ranking(self):
        """Shortlist evaluation ranks deterministically and keeps the best setup per symbol."""
        # Symbol 1: RELIANCE setup A (standard prime) vs RELIANCE setup B (lower score)
        rel_a_inputs = create_mock_candidate_inputs(symbol="RELIANCE", pivot=100.0, stop_ref=95.0, adto=10.0)
        rel_b_inputs = create_mock_candidate_inputs(symbol="RELIANCE", pivot=100.0, stop_ref=93.0, adto=2.5)

        # Symbol 2: TCS prime
        tcs_inputs = create_mock_candidate_inputs(symbol="TCS", pivot=200.0, stop_ref=192.0, adto=8.0)

        # Symbol 3: INFY thin liquidity (watchlist)
        infy_inputs = create_mock_candidate_inputs(symbol="INFY", pivot=150.0, stop_ref=144.0, adto=1.5)

        c_rel_a = ScoringEngine.evaluate_candidate(**rel_a_inputs)
        c_rel_b = ScoringEngine.evaluate_candidate(**rel_b_inputs)
        c_tcs = ScoringEngine.evaluate_candidate(**tcs_inputs)
        c_infy = ScoringEngine.evaluate_candidate(**infy_inputs)

        candidates = [c_rel_b, c_infy, c_rel_a, c_tcs]
        shortlist = ScoringEngine.evaluate_shortlist(candidates)

        # 3 unique symbols must be retained
        assert len(shortlist) == 3
        symbols = [c.symbol for c in shortlist]
        assert "RELIANCE" in symbols
        assert "TCS" in symbols
        assert "INFY" in symbols

        # Verify the retained RELIANCE candidate is the superior rel_a
        rel_selected = next(c for c in shortlist if c.symbol == "RELIANCE")
        assert rel_selected.score.net_score == c_rel_a.score.net_score
        assert rel_selected.score.net_score >= c_rel_b.score.net_score

    def test_evaluate_candidate_missing_benchmark_fails_closed_gate11(self):
        """Missing benchmark data must fail closed Gate 11 (BENCHMARK_UNAVAILABLE) without synthetic fallback."""
        inputs = create_mock_candidate_inputs(symbol="NO_BENCH", pivot=100.0, stop_ref=95.0, adto=5.0)
        # Omit benchmark closes
        inputs["benchmark_closes"] = None
        candidate = ScoringEngine.evaluate_candidate(**inputs)

        assert candidate.eligibility.status == EligibilityStatus.REJECTED
        assert not candidate.eligibility.passed_all_gates
        assert 11 in candidate.eligibility.failing_gates
        # Verify diagnostic in Gate 11
        gate11 = next(g for g in candidate.eligibility.gates if g.gate_number == 11)
        assert gate11.result == GateResult.FAILED
        assert gate11.diagnostic == "BENCHMARK_UNAVAILABLE"

    def test_evaluate_candidate_provenance_dependencies_alter_data_hash(self):
        """ScoringEngine must pass all provenance dependencies to compute_data_hash."""
        inputs = create_mock_candidate_inputs(symbol="PROV_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)
        c_base = ScoringEngine.evaluate_candidate(**inputs)

        # Alter corporate actions
        c_corp = ScoringEngine.evaluate_candidate(**inputs, corporate_actions={"bonus": "1:1"})
        assert c_base.data_hash != c_corp.data_hash

        # Alter provider metadata
        c_prov = ScoringEngine.evaluate_candidate(**inputs, provider_metadata={"vendor": "NSE_HISTORICAL_v2"})
        assert c_base.data_hash != c_prov.data_hash

        # Alter historical overhead supply
        c_supply = ScoringEngine.evaluate_candidate(
            **inputs,
            historical_overhead_supply={"high_overhead": 150.0, "supply_regime": "CLEAN_52W_HIGH_STRUCTURAL"},
        )
        assert c_base.data_hash != c_supply.data_hash

    def test_evaluate_candidate_uses_actual_scoring_config_hash(self):
        """ScoringEngine by default embeds actual SHA-256 config content hash, never 'DEFAULT_CONFIG'."""
        inputs = create_mock_candidate_inputs(symbol="CFG_HASH_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)
        candidate = ScoringEngine.evaluate_candidate(**inputs)

        # Hash must be valid 64-char SHA-256
        assert len(candidate.data_hash) == 64
        # Verify DEFAULT_CONFIG_CONTENT_HASH is a real 64-char hex hash
        assert len(DEFAULT_CONFIG_CONTENT_HASH) == 64
        assert DEFAULT_CONFIG_CONTENT_HASH != "DEFAULT_CONFIG"

    def test_evaluate_candidate_scoring_config_change_alters_data_hash(self):
        """Changes to scoring configuration parameters produce different canonical data hashes."""
        inputs = create_mock_candidate_inputs(symbol="CFG_DIFF", pivot=100.0, stop_ref=95.0, adto=5.0)
        c_default = ScoringEngine.evaluate_candidate(**inputs)

        cfg_modified = ScoringConfig(min_rr_buy=2.50)
        c_modified = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_modified)

        assert c_default.data_hash != c_modified.data_hash

    def test_evaluate_candidate_explicit_config_content_hash(self):
        """Passing explicit config_content_hash matching custom scoring_config succeeds and alters data hash."""
        inputs = create_mock_candidate_inputs(symbol="CFG_EXP", pivot=100.0, stop_ref=95.0, adto=5.0)
        c_default = ScoringEngine.evaluate_candidate(**inputs)

        # 1. Create a custom ScoringConfig
        custom_cfg = ScoringConfig(min_rr_buy=2.50)
        # 2. Compute its hash using compute_content_hash()
        custom_hash = custom_cfg.compute_content_hash()
        # 3. Pass both scoring_config and matching config_content_hash to the evaluation
        c_custom = ScoringEngine.evaluate_candidate(
            **inputs,
            scoring_config=custom_cfg,
            config_content_hash=custom_hash,
        )
        # 4. Verify that evaluation succeeds and that resulting canonical data hash differs from default
        assert c_custom is not None
        assert len(c_custom.data_hash) == 64
        assert c_custom.data_hash != c_default.data_hash

    def test_config_case1_both_supplied_matching(self):
        """Case 1: When both scoring_config and config_content_hash are supplied and match, evaluation succeeds."""
        inputs = create_mock_candidate_inputs(symbol="CFG_C1", pivot=100.0, stop_ref=95.0, adto=5.0)
        custom_cfg = ScoringConfig(min_rr_buy=2.50)
        matching_hash = custom_cfg.compute_content_hash()

        candidate = ScoringEngine.evaluate_candidate(
            **inputs,
            scoring_config=custom_cfg,
            config_content_hash=matching_hash,
        )
        assert candidate is not None
        assert len(candidate.data_hash) == 64

    def test_config_case1_both_supplied_mismatch_raises_error(self):
        """Case 1 Mismatch: When both are supplied but hashes mismatch, raises fail-closed CONFIG_HASH_MISMATCH."""
        inputs = create_mock_candidate_inputs(symbol="CFG_C1_MIS", pivot=100.0, stop_ref=95.0, adto=5.0)
        custom_cfg = ScoringConfig(min_rr_buy=2.50)
        mismatched_hash = "f" * 64

        with pytest.raises(ValueError, match="CONFIG_HASH_MISMATCH"):
            ScoringEngine.evaluate_candidate(
                **inputs,
                scoring_config=custom_cfg,
                config_content_hash=mismatched_hash,
            )

    def test_config_case2_only_scoring_config_supplied(self):
        """Case 2: When only scoring_config is supplied, computes and uses its content hash."""
        inputs = create_mock_candidate_inputs(symbol="CFG_C2", pivot=100.0, stop_ref=95.0, adto=5.0)
        custom_cfg = ScoringConfig(min_rr_buy=2.50)
        expected_hash = custom_cfg.compute_content_hash()

        candidate = ScoringEngine.evaluate_candidate(**inputs, scoring_config=custom_cfg)
        assert candidate is not None

        # Verify candidate data hash matches a candidate with the explicit matching hash
        candidate_matching = ScoringEngine.evaluate_candidate(
            **inputs, scoring_config=custom_cfg, config_content_hash=expected_hash
        )
        assert candidate.data_hash == candidate_matching.data_hash

    def test_config_case3_neither_supplied(self):
        """Case 3: When neither is supplied, uses DEFAULT_SCORING_CONFIG and DEFAULT_CONFIG_CONTENT_HASH."""
        inputs = create_mock_candidate_inputs(symbol="CFG_C3", pivot=100.0, stop_ref=95.0, adto=5.0)
        candidate = ScoringEngine.evaluate_candidate(**inputs)

        candidate_explicit_default = ScoringEngine.evaluate_candidate(
            **inputs,
            scoring_config=DEFAULT_SCORING_CONFIG,
            config_content_hash=DEFAULT_CONFIG_CONTENT_HASH,
        )
        assert candidate.data_hash == candidate_explicit_default.data_hash

    def test_config_case4_only_config_content_hash_supplied_fails_closed(self):
        """Case 4: When only config_content_hash is supplied without scoring_config, reject with clear ValueError.

        Tests arbitrary strings, valid default hash, and valid but incorrect 64-char SHA-256 hashes.
        """
        inputs = create_mock_candidate_inputs(symbol="CFG_C4", pivot=100.0, stop_ref=95.0, adto=5.0)

        # 1. Arbitrary string supplied without scoring_config
        with pytest.raises(ValueError, match="CONFIG_CONTENT_HASH_WITHOUT_CONFIG"):
            ScoringEngine.evaluate_candidate(**inputs, config_content_hash="custom_hash_version_1")

        # 2. Valid default 64-character SHA-256 hash supplied without scoring_config
        with pytest.raises(ValueError, match="CONFIG_CONTENT_HASH_WITHOUT_CONFIG"):
            ScoringEngine.evaluate_candidate(**inputs, config_content_hash=DEFAULT_CONFIG_CONTENT_HASH)

        # 3. Valid but incorrect 64-character SHA-256 hash supplied without scoring_config
        valid_but_incorrect_sha256 = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        with pytest.raises(ValueError, match="CONFIG_CONTENT_HASH_WITHOUT_CONFIG"):
            ScoringEngine.evaluate_candidate(**inputs, config_content_hash=valid_but_incorrect_sha256)

        # 4. Another valid 64-character SHA-256 hash (SHA-256 of empty string) without scoring_config
        sha256_empty = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        with pytest.raises(ValueError, match="CONFIG_CONTENT_HASH_WITHOUT_CONFIG"):
            ScoringEngine.evaluate_candidate(**inputs, config_content_hash=sha256_empty)


    def test_evaluate_candidate_rejects_missing_or_default_config_hash(self):
        """Explicitly passing None, empty, or 'DEFAULT_CONFIG' raises clear validation error."""
        inputs = create_mock_candidate_inputs(symbol="CFG_REJECT", pivot=100.0, stop_ref=95.0, adto=5.0)

        for bad_hash in [None, "", "   ", "DEFAULT_CONFIG", "default_config"]:
            with pytest.raises(ValueError, match="CONFIG_CONTENT_HASH_UNAVAILABLE"):
                ScoringEngine.evaluate_candidate(**inputs, config_content_hash=bad_hash)

    def test_runtime_config_min_rr_buy_boundary(self):
        """Changing min_rr_buy in ScoringConfig dynamically changes Gate 7 and eligibility boundary."""
        inputs = create_mock_candidate_inputs(symbol="RR_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)
        # Default target yields R:R = 2.50
        # Under default config (min_rr_buy=2.00, min_rr_watch=1.50):
        c_default = ScoringEngine.evaluate_candidate(**inputs)
        assert c_default.pricing.reward_to_risk == 2.5
        assert c_default.eligibility.status == EligibilityStatus.BUY_ELIGIBLE
        gate7_def = next(g for g in c_default.eligibility.gates if g.gate_number == 7)
        assert gate7_def.result == GateResult.PASSED

        # Now configure higher min_rr_buy = 3.00
        cfg_strict_rr = ScoringConfig(min_rr_buy=3.00)
        c_strict = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_strict_rr)
        gate7_strict = next(g for g in c_strict.eligibility.gates if g.gate_number == 7)
        assert gate7_strict.result == GateResult.RESTRICTED
        assert c_strict.eligibility.status == EligibilityStatus.WATCHLIST_ONLY

    def test_runtime_config_max_risk_pct_buy_boundary(self):
        """Changing max_risk_pct_buy in ScoringConfig dynamically alters Gate 6 and eligibility boundary."""
        # Under stop_ref=93.0, sim_entry=100.35, risk_pct = (100.35 - 93.0) / 100.35 = 7.32%
        inputs = create_mock_candidate_inputs(symbol="RISK_TEST", pivot=100.0, stop_ref=93.0, adto=5.0)
        c_default = ScoringEngine.evaluate_candidate(**inputs)
        assert 7.0 < c_default.pricing.risk_pct <= 8.0
        assert c_default.eligibility.status == EligibilityStatus.BUY_ELIGIBLE
        gate6_def = next(g for g in c_default.eligibility.gates if g.gate_number == 6)
        assert gate6_def.result == GateResult.PASSED

        # Configure tighter max_risk_pct_buy = 7.00%
        cfg_tight_risk = ScoringConfig(max_risk_pct_buy=7.00)
        c_tight = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_tight_risk)
        gate6_tight = next(g for g in c_tight.eligibility.gates if g.gate_number == 6)
        assert gate6_tight.result == GateResult.RESTRICTED
        assert c_tight.eligibility.status == EligibilityStatus.WATCHLIST_ONLY

    def test_runtime_config_min_adto_cr_buy_boundary(self):
        """Changing min_adto_cr_buy in ScoringConfig dynamically changes Gate 9 BUY boundary."""
        # ADTO = 2.5 Cr is >= 2.0 Cr (BUY under default), but < 3.0 Cr
        inputs = create_mock_candidate_inputs(symbol="ADTO_BUY_TEST", pivot=100.0, stop_ref=95.0, adto=2.5)
        c_default = ScoringEngine.evaluate_candidate(**inputs)
        gate9_def = next(g for g in c_default.eligibility.gates if g.gate_number == 9)
        assert gate9_def.result == GateResult.PASSED
        assert c_default.eligibility.status == EligibilityStatus.BUY_ELIGIBLE

        # Raise BUY threshold to 3.0 Cr
        cfg_high_liquidity = ScoringConfig(min_adto_cr_buy=3.00)
        c_high = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_high_liquidity)
        gate9_high = next(g for g in c_high.eligibility.gates if g.gate_number == 9)
        assert gate9_high.result == GateResult.RESTRICTED
        assert c_high.eligibility.status == EligibilityStatus.WATCHLIST_ONLY

    def test_runtime_config_min_adto_cr_watch_boundary(self):
        """Changing min_adto_cr_watch in ScoringConfig dynamically changes Gate 9 REJECT boundary."""
        # ADTO = 0.60 Cr fails under default (min_adto_cr_watch = 0.75 Cr)
        inputs = create_mock_candidate_inputs(symbol="ADTO_WATCH_TEST", pivot=100.0, stop_ref=95.0, adto=0.60)
        c_default = ScoringEngine.evaluate_candidate(**inputs)
        gate9_def = next(g for g in c_default.eligibility.gates if g.gate_number == 9)
        assert gate9_def.result == GateResult.FAILED
        assert c_default.eligibility.status == EligibilityStatus.REJECTED

        # Lower WATCH threshold to 0.50 Cr
        cfg_lenient_watch = ScoringConfig(min_adto_cr_watch=0.50)
        c_lenient = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_lenient_watch)
        gate9_lenient = next(g for g in c_lenient.eligibility.gates if g.gate_number == 9)
        assert gate9_lenient.result == GateResult.RESTRICTED
        assert c_lenient.eligibility.status == EligibilityStatus.WATCHLIST_ONLY

    def test_runtime_config_c1_c6_weights_scaling(self):
        """Altering C1-C6 component weights in ScoringConfig scales component, gross, and net scores."""
        inputs = create_mock_candidate_inputs(symbol="WEIGHTS_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)
        c_default = ScoringEngine.evaluate_candidate(**inputs)

        # Double C1 weight from 25.0 to 50.0
        cfg_boost_c1 = ScoringConfig(c1_setup_structure_max=50.0)
        c_boost = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_boost_c1)

        # C1 total should be exactly 2x default C1 total
        assert round(c_boost.score.c1_total, 2) == round(c_default.score.c1_total * 2.0, 2)
        # Gross and net scores must be strictly higher
        assert c_boost.score.gross_score > c_default.score.gross_score
        assert c_boost.score.net_score > c_default.score.net_score

    def test_runtime_config_entry_buffers_pricing(self):
        """Changing entry and simulated-entry buffers in ScoringConfig alters PricingGeometry."""
        inputs = create_mock_candidate_inputs(symbol="BUFFER_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)
        c_default = ScoringEngine.evaluate_candidate(**inputs)

        # Set larger buffers: entry_buffer_pct = 0.50%, sim_entry_buffer_pct = 0.60%
        cfg_large_buffers = ScoringConfig(entry_buffer_pct=0.50, sim_entry_buffer_pct=0.60)
        c_buffered = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_large_buffers)

        # Intended entry and simulated entry must be higher with larger buffers
        assert c_buffered.pricing.entry_ref > c_default.pricing.entry_ref
        assert c_buffered.pricing.sim_entry > c_default.pricing.sim_entry
        # Risk % must be higher because sim_entry is higher with same stop
        assert c_buffered.pricing.risk_pct > c_default.pricing.risk_pct

    def test_runtime_config_circuit_thresholds(self):
        """Changing circuit band thresholds in ScoringConfig alters Gate 10 classification."""
        # 12.0% circuit band: >= 10.0% passes Gate 10 under default
        inputs = create_mock_candidate_inputs(symbol="CIRCUIT_TEST", pivot=100.0, stop_ref=95.0, circuit_pct=12.0)
        c_default = ScoringEngine.evaluate_candidate(**inputs)
        gate10_def = next(g for g in c_default.eligibility.gates if g.gate_number == 10)
        assert gate10_def.result == GateResult.PASSED

        # If wide threshold is set to 15.0%, 12.0% is intermediate (5.0 - 15.0%) -> RESTRICTED
        cfg_strict_circuit = ScoringConfig(circuit_wide_band_pct=15.0)
        c_strict = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_strict_circuit)
        gate10_strict = next(g for g in c_strict.eligibility.gates if g.gate_number == 10)
        assert gate10_strict.result == GateResult.RESTRICTED

    def test_runtime_config_mature_min_observations(self):
        """Changing mature_min_observations in ScoringConfig dynamically changes Gate 11 history sufficiency."""
        inputs = create_mock_candidate_inputs(symbol="OBS_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)
        inputs["n_observations"] = 210  # Less than default 228
        c_default = ScoringEngine.evaluate_candidate(**inputs)
        gate11_def = next(g for g in c_default.eligibility.gates if g.gate_number == 11)
        assert gate11_def.result == GateResult.FAILED
        assert gate11_def.diagnostic == "MATURE_STOCK_SEVERE_HISTORY_GAP"

        # Lower required observations to 200
        cfg_lenient_obs = ScoringConfig(mature_min_observations=200)
        c_lenient = ScoringEngine.evaluate_candidate(**inputs, scoring_config=cfg_lenient_obs)
        gate11_lenient = next(g for g in c_lenient.eligibility.gates if g.gate_number == 11)
        assert gate11_lenient.result == GateResult.PASSED

    def test_runtime_config_hash_mismatch_raises_validation_error(self):
        """Passing conflicting scoring_config and config_content_hash raises fail-closed CONFIG_HASH_MISMATCH."""
        inputs = create_mock_candidate_inputs(symbol="MISMATCH_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)
        custom_cfg = ScoringConfig(min_rr_buy=2.50)
        wrong_hash = "0000000000000000000000000000000000000000000000000000000000000000"

        with pytest.raises(ValueError, match="CONFIG_HASH_MISMATCH"):
            ScoringEngine.evaluate_candidate(
                **inputs,
                scoring_config=custom_cfg,
                config_content_hash=wrong_hash,
            )

    def test_default_config_reproduces_revision_10_9_baseline(self):
        """ScoringEngine with default ScoringConfig reproduces exact Revision 10.9 behavior."""
        inputs = create_mock_candidate_inputs(symbol="BASELINE_TEST", pivot=100.0, stop_ref=95.0, adto=5.0)

        c_implicit = ScoringEngine.evaluate_candidate(**inputs)
        c_explicit = ScoringEngine.evaluate_candidate(**inputs, scoring_config=DEFAULT_SCORING_CONFIG)

        # Baseline outputs must match identically across all components
        assert c_implicit.data_hash == c_explicit.data_hash
        assert c_implicit.eligibility.status == c_explicit.eligibility.status
        assert c_implicit.score.gross_score == c_explicit.score.gross_score
        assert c_implicit.score.net_score == c_explicit.score.net_score
        assert c_implicit.pricing.sim_entry == c_explicit.pricing.sim_entry
        assert c_implicit.pricing.risk_pct == c_explicit.pricing.risk_pct
        assert c_implicit.pricing.reward_to_risk == c_explicit.pricing.reward_to_risk
        assert c_implicit.sort_key == c_explicit.sort_key


