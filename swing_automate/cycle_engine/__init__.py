"""Cycle Lifecycle Engine (Milestone 2).

Provides Weinstein Stage and Wyckoff Accumulation/Distribution cycle classification,
OLS linear regression 30-week SMA slope indicators, 3-tier data sufficiency gating,
point-in-time SQLite persistence, and breakout cycle-reset integration contracts.
"""

from swing_automate.cycle_engine.classifier import CycleClassifier
from swing_automate.cycle_engine.indicators import (
    analyze_swings,
    calculate_ma30,
    calculate_ma_slope_ols,
    calculate_relative_strength_slope,
    calculate_up_down_volume_ratio,
    compute_all_metrics,
    count_consecutive_below_declining_ma,
)
from swing_automate.cycle_engine.lifecycle import CycleLifecycleManager
from swing_automate.cycle_engine.models import (
    CycleMetrics,
    CyclePhase,
    CycleResetStatus,
    CycleState,
    DataSufficiency,
    PhaseScores,
    SMASlopeCategory,
)
from swing_automate.cycle_engine.repository import CycleRepository

__all__ = [
    "CyclePhase",
    "SMASlopeCategory",
    "DataSufficiency",
    "CycleResetStatus",
    "CycleMetrics",
    "PhaseScores",
    "CycleState",
    "calculate_ma30",
    "calculate_ma_slope_ols",
    "calculate_relative_strength_slope",
    "calculate_up_down_volume_ratio",
    "analyze_swings",
    "count_consecutive_below_declining_ma",
    "compute_all_metrics",
    "CycleClassifier",
    "CycleRepository",
    "CycleLifecycleManager",
]

