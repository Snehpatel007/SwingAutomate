"""Domain models for Milestone 2 Cycle Lifecycle Engine.

Defines enums and structured data classes for market cycle phases,
SMA slope categories, 3-tier data sufficiency, and cycle lifecycle states.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any, Dict, List, Optional


class CyclePhase(str, Enum):
    """Weinstein / Wyckoff market cycle stages."""

    ACCUMULATION = "ACCUMULATION"  # Stage 1: Basing / absorption
    MARKUP = "MARKUP"  # Stage 2: Advancing / uptrend
    DISTRIBUTION = "DISTRIBUTION"  # Stage 3: Topping / institutional selling
    MARKDOWN = "MARKDOWN"  # Stage 4: Declining / downtrend
    TRANSITION = "TRANSITION"  # Indecisive / conflicting evidence
    UNKNOWN = "UNKNOWN"  # Insufficient history (< 30 weeks)


class SMASlopeCategory(str, Enum):
    """Categorized slope of the 30-week SMA from OLS linear regression."""

    RISING = "RISING"  # > +0.20% / week
    FLATTENING = "FLATTENING"  # [-0.20%, +0.20%] / week
    DECLINING = "DECLINING"  # < -0.20% / week
    UNKNOWN = "UNKNOWN"  # Insufficient data to compute slope


class DataSufficiency(str, Enum):
    """3-Tier weekly history data sufficiency model."""

    INSUFFICIENT = "INSUFFICIENT"  # < 30 weeks: strictly UNKNOWN (conf = 0.0)
    LOW_CONFIDENCE = "LOW_CONFIDENCE"  # 30-39 weeks: provisional (conf <= 0.50, is_confirmed = False)
    SUFFICIENT = "SUFFICIENT"  # 40+ weeks: mature history for normal classification


class CycleResetStatus(str, Enum):
    """Status tracking whether a new cycle is active or awaiting breakout confirmation."""

    ACTIVE = "ACTIVE"
    PENDING_CYCLE_RESET = "PENDING_CYCLE_RESET"


@dataclass(frozen=True)
class CycleMetrics:
    """Quantitative weekly indicators computed for cycle classification."""

    as_of_date: date
    close_price: float
    weekly_candles_count: int
    data_sufficiency: DataSufficiency
    ma30: Optional[float] = None
    ma30_slope_norm: Optional[float] = None  # Normalized slope (% / week) via OLS linear regression
    ma30_slope_category: SMASlopeCategory = SMASlopeCategory.UNKNOWN
    price_to_ma30_ratio: Optional[float] = None  # close / ma30
    rs_slope: Optional[float] = None  # Relative strength slope vs benchmark (% / week)
    up_down_volume_ratio: Optional[float] = None  # Wyckoff 12-week up/down volume ratio
    swing_structure: str = "NEUTRAL"  # ASCENDING, DESCENDING, NEUTRAL, or INSUFFICIENT
    higher_highs: int = 0
    higher_lows: int = 0
    lower_highs: int = 0
    lower_lows: int = 0
    consecutive_weeks_below_declining_ma30: int = 0
    drawdown_from_52w_high: Optional[float] = None  # Fraction (e.g. 0.15 = 15% drawdown)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "as_of_date": self.as_of_date.isoformat(),
            "close_price": self.close_price,
            "weekly_candles_count": self.weekly_candles_count,
            "data_sufficiency": self.data_sufficiency.value,
            "ma30": self.ma30,
            "ma30_slope_norm": self.ma30_slope_norm,
            "ma30_slope_category": self.ma30_slope_category.value,
            "price_to_ma30_ratio": self.price_to_ma30_ratio,
            "rs_slope": self.rs_slope,
            "up_down_volume_ratio": self.up_down_volume_ratio,
            "swing_structure": self.swing_structure,
            "higher_highs": self.higher_highs,
            "higher_lows": self.higher_lows,
            "lower_highs": self.lower_highs,
            "lower_lows": self.lower_lows,
            "consecutive_weeks_below_declining_ma30": self.consecutive_weeks_below_declining_ma30,
            "drawdown_from_52w_high": self.drawdown_from_52w_high,
        }


@dataclass(frozen=True)
class PhaseScores:
    """Deterministic scores (0-100) across the four primary market phases."""

    accumulation: float
    markup: float
    distribution: float
    markdown: float

    def to_dict(self) -> Dict[str, float]:
        return {
            "accumulation": self.accumulation,
            "markup": self.markup,
            "distribution": self.distribution,
            "markdown": self.markdown,
        }


@dataclass
class CycleState:
    """Current cycle lifecycle state for a specific stock."""

    symbol: str
    as_of_date: date
    phase: CyclePhase
    confidence: float  # Normalized 0.0 - 1.0
    is_confirmed: bool
    data_sufficiency: DataSufficiency
    reset_status: CycleResetStatus = CycleResetStatus.ACTIVE
    transition_date: Optional[date] = None
    cycle_origin_date: Optional[date] = None
    cycle_origin_price: Optional[float] = None
    cycle_number: int = 1
    reset_event_id: Optional[str] = None
    supporting_evidence: List[str] = field(default_factory=list)
    contradicting_evidence: List[str] = field(default_factory=list)
    metrics: Optional[CycleMetrics] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "as_of_date": self.as_of_date.isoformat(),
            "phase": self.phase.value,
            "confidence": round(self.confidence, 4),
            "is_confirmed": self.is_confirmed,
            "data_sufficiency": self.data_sufficiency.value,
            "reset_status": self.reset_status.value,
            "transition_date": self.transition_date.isoformat() if self.transition_date else None,
            "cycle_origin_date": self.cycle_origin_date.isoformat() if self.cycle_origin_date else None,
            "cycle_origin_price": self.cycle_origin_price,
            "cycle_number": self.cycle_number,
            "reset_event_id": self.reset_event_id,
            "supporting_evidence": self.supporting_evidence,
            "contradicting_evidence": self.contradicting_evidence,
            "metrics": self.metrics.to_dict() if self.metrics else None,
        }

