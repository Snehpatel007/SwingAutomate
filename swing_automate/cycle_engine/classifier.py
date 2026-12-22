"""Quantitative classifier for Milestone 2 Cycle Lifecycle Engine.

Evaluates evidence models for Weinstein/Wyckoff stages, applies 3-tier history gating,
determines confirmation status, and provides audit trails of supporting/contradicting evidence.
"""

from __future__ import annotations

import logging
from typing import List, Tuple

from swing_automate.cycle_engine.models import (
    CycleMetrics,
    CyclePhase,
    DataSufficiency,
    PhaseScores,
    SMASlopeCategory,
)

logger = logging.getLogger(__name__)


class CycleClassifier:
    """Classifies weekly stock metrics into Weinstein / Wyckoff cycle phases."""

    def __init__(
        self,
        min_score_threshold: float = 60.0,
        min_lead_margin: float = 15.0,
        confirmed_score_threshold: float = 75.0,
    ) -> None:
        self.min_score_threshold = min_score_threshold
        self.min_lead_margin = min_lead_margin
        self.confirmed_score_threshold = confirmed_score_threshold

    def score_markup(self, metrics: CycleMetrics) -> Tuple[float, List[str], List[str]]:
        """Score Stage 2 Markup evidence (0-100 pts)."""
        score = 0.0
        supporting = []
        contradicting = []

        if metrics.ma30 is None or metrics.price_to_ma30_ratio is None:
            return 0.0, [], ["Missing 30-week SMA"]

        # 1. Price above MA30 (+20) or penalty (-20 if below by > 5%)
        ratio = metrics.price_to_ma30_ratio
        if ratio > 1.0:
            score += 20.0
            supporting.append(f"Price is {(ratio - 1.0) * 100:.1f}% above 30w SMA (+20)")
        elif ratio < 0.95:
            score -= 20.0
            contradicting.append(f"Price is {(1.0 - ratio) * 100:.1f}% below 30w SMA (-20 penalty)")
        else:
            contradicting.append("Price is testing/hugging 30w SMA")

        # 2. MA30 slope is RISING (+25)
        if metrics.ma30_slope_category == SMASlopeCategory.RISING:
            score += 25.0
            supporting.append(f"30w SMA slope is RISING ({metrics.ma30_slope_norm:+.2f}%/wk) (+25)")
        elif metrics.ma30_slope_category == SMASlopeCategory.DECLINING:
            score -= 20.0
            contradicting.append(f"30w SMA slope is DECLINING ({metrics.ma30_slope_norm:+.2f}%/wk) (-20 penalty)")
        else:
            contradicting.append(f"30w SMA slope is FLATTENING ({metrics.ma30_slope_norm:+.2f}%/wk)")

        # 3. Structural Higher Highs and Higher Lows (+25)
        if metrics.higher_highs >= 1 and metrics.higher_lows >= 1:
            score += 25.0
            supporting.append(f"Ascending swing structure: HH={metrics.higher_highs}, HL={metrics.higher_lows} (+25)")
        elif metrics.lower_highs >= 1 and metrics.lower_lows >= 1:
            score -= 15.0
            contradicting.append(f"Descending swing structure: LH={metrics.lower_highs}, LL={metrics.lower_lows} (-15)")

        # 4. Relative Strength vs Benchmark rising (+15)
        if metrics.rs_slope is not None:
            if metrics.rs_slope > 0.05:
                score += 15.0
                supporting.append(f"Outperforming benchmark: RS slope is {metrics.rs_slope:+.2f}%/wk (+15)")
            elif metrics.rs_slope < -0.05:
                score -= 10.0
                contradicting.append(f"Underperforming benchmark: RS slope is {metrics.rs_slope:+.2f}%/wk (-10)")

        # 5. Wyckoff volume demand dominance (+15)
        if metrics.up_down_volume_ratio is not None:
            if metrics.up_down_volume_ratio > 1.15:
                score += 15.0
                supporting.append(f"Institutional demand volume: V_U/D = {metrics.up_down_volume_ratio:.2f} (+15)")
            elif metrics.up_down_volume_ratio < 0.85:
                score -= 10.0
                contradicting.append(f"Institutional supply volume: V_U/D = {metrics.up_down_volume_ratio:.2f} (-10)")
        else:
            contradicting.append("Missing/insufficient directional volume evidence")

        # 6. Overextension penalty (-15)
        if ratio > 1.45:
            score -= 15.0
            contradicting.append(f"Severely overextended > 45% above 30w SMA (-15 penalty)")

        final_score = max(0.0, min(100.0, score))
        return final_score, supporting, contradicting

    def score_markdown(self, metrics: CycleMetrics) -> Tuple[float, List[str], List[str]]:
        """Score Stage 4 Markdown evidence (0-100 pts)."""
        score = 0.0
        supporting = []
        contradicting = []

        if metrics.ma30 is None or metrics.price_to_ma30_ratio is None:
            return 0.0, [], ["Missing 30-week SMA"]

        # 1. Price below MA30 (+20) or penalty (-20 if above by > 5%)
        ratio = metrics.price_to_ma30_ratio
        if ratio < 1.0:
            score += 20.0
            supporting.append(f"Price is {(1.0 - ratio) * 100:.1f}% below 30w SMA (+20)")
        elif ratio > 1.05:
            score -= 20.0
            contradicting.append(f"Price is {(ratio - 1.0) * 100:.1f}% above 30w SMA (-20 penalty)")

        # 2. MA30 slope is DECLINING (+25)
        if metrics.ma30_slope_category == SMASlopeCategory.DECLINING:
            score += 25.0
            supporting.append(f"30w SMA slope is DECLINING ({metrics.ma30_slope_norm:+.2f}%/wk) (+25)")
        elif metrics.ma30_slope_category == SMASlopeCategory.RISING:
            score -= 20.0
            contradicting.append(f"30w SMA slope is RISING ({metrics.ma30_slope_norm:+.2f}%/wk) (-20 penalty)")
        else:
            contradicting.append(f"30w SMA slope is FLATTENING ({metrics.ma30_slope_norm:+.2f}%/wk)")

        # 3. Structural Lower Highs and Lower Lows (+25)
        if metrics.lower_highs >= 1 and metrics.lower_lows >= 1:
            score += 25.0
            supporting.append(f"Descending swing structure: LH={metrics.lower_highs}, LL={metrics.lower_lows} (+25)")
        elif metrics.higher_highs >= 1 and metrics.higher_lows >= 1:
            score -= 15.0
            contradicting.append(f"Ascending swing structure: HH={metrics.higher_highs}, HL={metrics.higher_lows} (-15)")

        # 4. Relative Strength vs Benchmark falling (+15)
        if metrics.rs_slope is not None:
            if metrics.rs_slope < -0.05:
                score += 15.0
                supporting.append(f"Severe relative weakness: RS slope is {metrics.rs_slope:+.2f}%/wk (+15)")
            elif metrics.rs_slope > 0.05:
                score -= 10.0
                contradicting.append(f"Benchmark outperformance: RS slope is {metrics.rs_slope:+.2f}%/wk (-10)")

        # 5. Wyckoff volume supply dominance (+15)
        if metrics.up_down_volume_ratio is not None:
            if metrics.up_down_volume_ratio < 0.85:
                score += 15.0
                supporting.append(f"Institutional supply volume: V_U/D = {metrics.up_down_volume_ratio:.2f} (+15)")
            elif metrics.up_down_volume_ratio > 1.15:
                score -= 10.0
                contradicting.append(f"Institutional demand volume: V_U/D = {metrics.up_down_volume_ratio:.2f} (-10)")
        else:
            contradicting.append("Missing/insufficient directional volume evidence")

        final_score = max(0.0, min(100.0, score))
        return final_score, supporting, contradicting

    def score_accumulation(self, metrics: CycleMetrics) -> Tuple[float, List[str], List[str]]:
        """Score Stage 1 Accumulation evidence (0-100 pts)."""
        score = 0.0
        supporting = []
        contradicting = []

        if metrics.ma30 is None or metrics.price_to_ma30_ratio is None:
            return 0.0, [], ["Missing 30-week SMA"]

        # 1. 30w SMA slope is FLATTENING (+30)
        if metrics.ma30_slope_category == SMASlopeCategory.FLATTENING:
            score += 30.0
            supporting.append(f"30w SMA is FLATTENING ({metrics.ma30_slope_norm:+.2f}%/wk) (+30)")
        else:
            contradicting.append(f"30w SMA is not flattening ({metrics.ma30_slope_category.value})")

        # 2. Price oscillating tightly around MA30 (|Close - MA30| <= 8%) (+25)
        ratio_diff = abs(metrics.price_to_ma30_ratio - 1.0)
        if ratio_diff <= 0.08:
            score += 25.0
            supporting.append(f"Price is tightly coiled near 30w SMA (distance {ratio_diff * 100:.1f}% <= 8%) (+25)")
        elif ratio_diff <= 0.15:
            score += 10.0
            supporting.append(f"Price is moderately close to 30w SMA (distance {ratio_diff * 100:.1f}%) (+10)")
        else:
            contradicting.append(f"Price is far from 30w SMA (distance {ratio_diff * 100:.1f}%)")

        # 3. Downside momentum stalled; no fresh lower lows (+15)
        if metrics.lower_lows == 0:
            score += 15.0
            supporting.append("Downside momentum halted: no fresh lower swing lows (+15)")
        else:
            contradicting.append(f"Ongoing lower lows detected (LL={metrics.lower_lows})")

        # 4. Selling dried up on pullbacks: V_U/D >= 1.0 (+15)
        if metrics.up_down_volume_ratio is not None:
            if metrics.up_down_volume_ratio >= 1.0:
                score += 15.0
                supporting.append(f"Selling volume dried up: V_U/D = {metrics.up_down_volume_ratio:.2f} >= 1.0 (+15)")
            else:
                contradicting.append(f"Selling volume remains elevated: V_U/D = {metrics.up_down_volume_ratio:.2f} < 1.0")
        else:
            contradicting.append("Missing/insufficient directional volume evidence")

        # 5. Relative strength stabilizing vs benchmark (+15)
        if metrics.rs_slope is not None and metrics.rs_slope >= -0.05:
            score += 15.0
            supporting.append(f"Relative strength stabilizing: RS slope {metrics.rs_slope:+.2f}%/wk (+15)")
        else:
            contradicting.append("Relative strength still deteriorating")

        final_score = max(0.0, min(100.0, score))
        return final_score, supporting, contradicting

    def score_distribution(self, metrics: CycleMetrics) -> Tuple[float, List[str], List[str]]:
        """Score Stage 3 Distribution evidence (0-100 pts)."""
        score = 0.0
        supporting = []
        contradicting = []

        if metrics.ma30 is None or metrics.price_to_ma30_ratio is None:
            return 0.0, [], ["Missing 30-week SMA"]

        # 1. Near 52-week highs following an advance (+20)
        if metrics.drawdown_from_52w_high is not None and metrics.drawdown_from_52w_high <= 0.15:
            score += 20.0
            supporting.append(f"Trading within {metrics.drawdown_from_52w_high * 100:.1f}% of highs (+20)")
        else:
            contradicting.append("Far below 52-week highs")

        # 2. 30w SMA slope is FLATTENING at top (+25)
        if metrics.ma30_slope_category == SMASlopeCategory.FLATTENING:
            score += 25.0
            supporting.append(f"30w SMA has stalled/flattened ({metrics.ma30_slope_norm:+.2f}%/wk) (+25)")
        elif metrics.ma30_slope_category == SMASlopeCategory.RISING:
            score -= 10.0
            contradicting.append("30w SMA still rising strongly")

        # 3. Heavy volume on weekly declines: V_U/D < 0.85 (+20)
        if metrics.up_down_volume_ratio is not None:
            if metrics.up_down_volume_ratio < 0.85:
                score += 20.0
                supporting.append(f"Heavy distribution volume on declines: V_U/D = {metrics.up_down_volume_ratio:.2f} (+20)")
            else:
                contradicting.append(f"Down-volume not showing aggressive distribution (V_U/D = {metrics.up_down_volume_ratio:.2f})")
        else:
            contradicting.append("Missing/insufficient directional volume evidence")

        # 4. Choppy/stalling price action near resistance (+15)
        if metrics.lower_highs >= 1:
            score += 15.0
            supporting.append(f"Failed rally attempts at highs (LH={metrics.lower_highs}) (+15)")

        # 5. Relative strength lagging while price stalls near highs (+20)
        if metrics.rs_slope is not None and metrics.rs_slope < 0.0:
            score += 20.0
            supporting.append(f"Negative RS divergence: RS slope {metrics.rs_slope:+.2f}%/wk (+20)")
        else:
            contradicting.append("No negative RS divergence detected")

        final_score = max(0.0, min(100.0, score))
        return final_score, supporting, contradicting

    def classify(
        self,
        metrics: CycleMetrics,
    ) -> Tuple[CyclePhase, float, bool, PhaseScores, List[str], List[str]]:
        """Classify weekly metrics into a cycle phase with strict confidence gating and confirmation rules.

        Returns:
            (phase, confidence, is_confirmed, phase_scores, supporting_evidence, contradicting_evidence)
        """
        # Tier 1: Insufficient history (< 30 weeks) -> UNKNOWN strictly enforced
        if metrics.data_sufficiency == DataSufficiency.INSUFFICIENT:
            zero_scores = PhaseScores(0.0, 0.0, 0.0, 0.0)
            return (
                CyclePhase.UNKNOWN,
                0.0,
                False,
                zero_scores,
                [],
                [f"Insufficient weekly history ({metrics.weekly_candles_count} < 30 weeks). Must not be classified as Accumulation."],
            )

        # Compute phase scores
        s_acc, sup_acc, con_acc = self.score_accumulation(metrics)
        s_mrk, sup_mrk, con_mrk = self.score_markup(metrics)
        s_dst, sup_dst, con_dst = self.score_distribution(metrics)
        s_mrd, sup_mrd, con_mrd = self.score_markdown(metrics)

        scores = PhaseScores(
            accumulation=s_acc,
            markup=s_mrk,
            distribution=s_dst,
            markdown=s_mrd,
        )

        ranked = sorted(
            [
                (CyclePhase.ACCUMULATION, s_acc, sup_acc, con_acc),
                (CyclePhase.MARKUP, s_mrk, sup_mrk, con_mrk),
                (CyclePhase.DISTRIBUTION, s_dst, sup_dst, con_dst),
                (CyclePhase.MARKDOWN, s_mrd, sup_mrd, con_mrd),
            ],
            key=lambda x: x[1],
            reverse=True,
        )

        top_phase, top_score, top_sup, top_con = ranked[0]
        runner_phase, runner_score, _, _ = ranked[1]

        # Phase Gating: score >= 60 and margin >= 15
        if top_score >= self.min_score_threshold and (top_score - runner_score) >= self.min_lead_margin:
            assigned_phase = top_phase
            supporting = top_sup
            contradicting = top_con
        else:
            assigned_phase = CyclePhase.TRANSITION
            supporting = [
                f"Conflicting phase evidence: Top={top_phase.value} ({top_score:.1f}), Runner={runner_phase.value} ({runner_score:.1f})"
            ]
            contradicting = [
                f"Did not meet score threshold (>={self.min_score_threshold}) with margin (>={self.min_lead_margin})"
            ]

        # Confidence calculation
        if metrics.data_sufficiency == DataSufficiency.LOW_CONFIDENCE:
            # Tier 2 (30-39 weeks): provisional classification, confidence capped at 0.50, is_confirmed = False
            confidence = min(top_score / 100.0, 0.50)
            is_confirmed = False
            contradicting.append(
                f"Immature weekly history ({metrics.weekly_candles_count} weeks). Confidence capped at 0.50; unconfirmed."
            )
        else:
            # Tier 3 (40+ weeks): full normal classification
            confidence = min(top_score / 100.0, 1.0)
            is_confirmed = False

            if assigned_phase == CyclePhase.MARKDOWN:
                # Strict Markdown Confirmation Criteria:
                # 1. Score >= 75
                # 2. At least 6 consecutive weeks below declining MA30
                # 3. Lower highs and lower lows
                # 4. Descending structure
                # 5. Volume and RS deterioration
                cond_score = top_score >= self.confirmed_score_threshold
                cond_consec = metrics.consecutive_weeks_below_declining_ma30 >= 6
                cond_swings = metrics.lower_highs >= 1 and metrics.lower_lows >= 1
                cond_volume = metrics.up_down_volume_ratio is not None and metrics.up_down_volume_ratio < 0.85
                cond_rs = metrics.rs_slope is None or metrics.rs_slope < 0.0

                if cond_score and cond_consec and cond_swings and cond_volume and cond_rs:
                    is_confirmed = True
                    supporting.append("Confirmed Markdown: >= 6 weeks below declining 30w SMA + structural breakdown verified")
                else:
                    is_confirmed = False
                    if not cond_consec:
                        contradicting.append(
                            f"Markdown unconfirmed: Only {metrics.consecutive_weeks_below_declining_ma30} consecutive weeks below declining 30w SMA (needs >= 6)"
                        )
                    if not cond_swings:
                        contradicting.append("Markdown unconfirmed: Missing lower swing highs/lows confirmation")
            elif assigned_phase in (CyclePhase.MARKUP, CyclePhase.ACCUMULATION, CyclePhase.DISTRIBUTION):
                is_confirmed = confidence >= (self.confirmed_score_threshold / 100.0)

        return assigned_phase, confidence, is_confirmed, scores, supporting, contradicting

