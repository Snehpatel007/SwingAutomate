"""Unit tests for Milestone 2 Cycle Classifier.

Tests phase scoring models, 3-tier history gating, strict Markdown confirmation criteria,
transition gating, and audit trails.
"""

from datetime import date
import pytest

from swing_automate.cycle_engine.classifier import CycleClassifier
from swing_automate.cycle_engine.models import (
    CycleMetrics,
    CyclePhase,
    DataSufficiency,
    SMASlopeCategory,
)


@pytest.fixture
def classifier():
    return CycleClassifier()


def test_tier1_history_strictly_unknown(classifier):
    """Fewer than 30 weeks must strictly evaluate to UNKNOWN with confidence 0.0 and never Accumulation."""
    metrics = CycleMetrics(
        as_of_date=date(2023, 6, 1),
        close_price=150.0,
        weekly_candles_count=20,
        data_sufficiency=DataSufficiency.INSUFFICIENT,
        ma30=None,
    )

    phase, conf, is_confirmed, scores, sup, con = classifier.classify(metrics)

    assert phase == CyclePhase.UNKNOWN
    assert conf == 0.0
    assert not is_confirmed
    assert any("Must not be classified as Accumulation" in msg for msg in con)


def test_tier2_immature_history_capped_confidence(classifier):
    """30-39 weeks must evaluate to provisional phase, with confidence capped at 0.50 and unconfirmed."""
    metrics = CycleMetrics(
        as_of_date=date(2023, 8, 1),
        close_price=120.0,
        weekly_candles_count=35,
        data_sufficiency=DataSufficiency.LOW_CONFIDENCE,
        ma30=100.0,
        ma30_slope_norm=0.50,
        ma30_slope_category=SMASlopeCategory.RISING,
        price_to_ma30_ratio=1.20,
        higher_highs=2,
        higher_lows=2,
        rs_slope=0.10,
        up_down_volume_ratio=1.5,
    )

    phase, conf, is_confirmed, scores, sup, con = classifier.classify(metrics)

    assert phase == CyclePhase.MARKUP
    assert conf <= 0.50  # Strictly capped at 0.50
    assert not is_confirmed  # Cannot be confirmed with immature history
    assert any("Immature weekly history" in msg for msg in con)


def test_tier3_mature_markup_confirmed(classifier):
    """40+ weeks with strong Stage 2 metrics must confirm Stage 2 Markup."""
    metrics = CycleMetrics(
        as_of_date=date(2023, 10, 1),
        close_price=120.0,
        weekly_candles_count=52,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=0.60,
        ma30_slope_category=SMASlopeCategory.RISING,
        price_to_ma30_ratio=1.20,
        higher_highs=3,
        higher_lows=3,
        rs_slope=0.15,
        up_down_volume_ratio=1.60,
    )

    phase, conf, is_confirmed, scores, sup, con = classifier.classify(metrics)

    assert phase == CyclePhase.MARKUP
    assert conf >= 0.75
    assert is_confirmed
    assert scores.markup >= 75.0


def test_markdown_strict_confirmation_requires_6_weeks(classifier):
    """Markdown requires >= 6 consecutive weeks below declining MA30 to confirm."""
    # Case A: Only 4 consecutive weeks below declining MA30 -> unconfirmed
    metrics_unconfirmed = CycleMetrics(
        as_of_date=date(2023, 10, 1),
        close_price=80.0,
        weekly_candles_count=52,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=-0.50,
        ma30_slope_category=SMASlopeCategory.DECLINING,
        price_to_ma30_ratio=0.80,
        lower_highs=2,
        lower_lows=2,
        rs_slope=-0.15,
        up_down_volume_ratio=0.65,
        consecutive_weeks_below_declining_ma30=4,  # < 6
    )

    phase_a, conf_a, is_conf_a, _, _, con_a = classifier.classify(metrics_unconfirmed)
    assert phase_a == CyclePhase.MARKDOWN
    assert not is_conf_a  # Unconfirmed because < 6 weeks
    assert any("consecutive weeks below declining" in msg for msg in con_a)

    # Case B: 6 consecutive weeks below declining MA30 + structural breakdown -> confirmed
    metrics_confirmed = CycleMetrics(
        as_of_date=date(2023, 10, 15),
        close_price=75.0,
        weekly_candles_count=54,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=-0.50,
        ma30_slope_category=SMASlopeCategory.DECLINING,
        price_to_ma30_ratio=0.75,
        lower_highs=2,
        lower_lows=2,
        rs_slope=-0.15,
        up_down_volume_ratio=0.65,
        consecutive_weeks_below_declining_ma30=6,  # >= 6
    )

    phase_b, conf_b, is_conf_b, _, sup_b, _ = classifier.classify(metrics_confirmed)
    assert phase_b == CyclePhase.MARKDOWN
    assert is_conf_b
    assert any("Confirmed Markdown" in msg for msg in sup_b)


def test_stage1_accumulation_classification(classifier):
    """Flat MA30 with price hugging within 8% and dried up volume classifies as Accumulation."""
    metrics = CycleMetrics(
        as_of_date=date(2023, 5, 1),
        close_price=102.0,
        weekly_candles_count=60,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=0.05,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.02,
        lower_lows=0,
        up_down_volume_ratio=1.20,
        rs_slope=0.00,
    )

    phase, conf, is_confirmed, scores, _, _ = classifier.classify(metrics)
    assert phase == CyclePhase.ACCUMULATION
    assert scores.accumulation >= 60.0


def test_transition_on_conflicting_evidence(classifier):
    """When scores are closely tied or top score is below threshold, classifier returns TRANSITION."""
    # Construct metrics with mixed/conflicting signals where no phase dominates
    metrics = CycleMetrics(
        as_of_date=date(2023, 7, 1),
        close_price=118.0,
        weekly_candles_count=50,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=0.05,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.18,
        higher_highs=0,
        higher_lows=0,
        lower_highs=1,
        lower_lows=1,
        rs_slope=0.0,
        up_down_volume_ratio=0.95,
    )

    phase, conf, is_confirmed, scores, sup, con = classifier.classify(metrics)
    assert phase == CyclePhase.TRANSITION
    assert not is_confirmed
    assert scores.accumulation < 60.0
    assert any("Conflicting phase evidence" in msg for msg in sup)


def test_missing_volume_ratio_treated_as_missing_evidence(classifier):
    """When up_down_volume_ratio is None, classifier treats it as missing evidence, not neutral."""
    metrics_no_vol = CycleMetrics(
        as_of_date=date(2023, 7, 1),
        close_price=102.0,
        weekly_candles_count=50,
        data_sufficiency=DataSufficiency.SUFFICIENT,
        ma30=100.0,
        ma30_slope_norm=0.0,
        ma30_slope_category=SMASlopeCategory.FLATTENING,
        price_to_ma30_ratio=1.02,
        lower_lows=0,
        up_down_volume_ratio=None,  # Missing / zero directional volume
        rs_slope=0.0,
    )

    s_acc, sup_acc, con_acc = classifier.score_accumulation(metrics_no_vol)
    # Does NOT get the +15 volume bonus (max possible without volume is 85; with volume is 100)
    assert s_acc == 85.0
    assert any("Missing/insufficient directional volume evidence" in msg for msg in con_acc)

    # In Markdown scoring, missing volume must not grant supply volume points
    s_mrd, _, con_mrd = classifier.score_markdown(metrics_no_vol)
    assert any("Missing/insufficient directional volume evidence" in msg for msg in con_mrd)
