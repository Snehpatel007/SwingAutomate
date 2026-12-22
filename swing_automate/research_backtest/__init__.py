"""Isolated read-only Historical Strategy Backtesting package (2024-2026)."""

from swing_automate.research_backtest.data_loader import (
    CircuitAuditMappingRecord,
    DEFAULT_HF_DB_PATH,
    HistoricalFoundationDataLoader,
    InMemoryCircuitRepoProxy,
    LoadedHistoricalBundle,
    PendingCAAssessmentRecord,
    SecurityEvaluationMeta,
)
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    CausalSignalScanner,
    HistoricalFoundationCalendar,
    Level1DailyRegime,
    STRATEGY_NAMES,
    SetupDetectionRecord,
    SignalScanResult,
)
from swing_automate.research_backtest.simulator import (
    EvaluatedTradeRecord,
    IsolatedStrategySimulator,
    StrategySimulationResult,
)
from swing_automate.research_backtest.config import (
    AdaptiveRiskConfig,
    AdaptiveRiskTierName,
    AdaptiveTargetConfig,
    BacktestVariant,
    ControlledRiskEnvelope,
    EarlierEntryConfig,
    ResearchImprovementConfig,
    RiskTierSpec,
    SetupQualityOverhaulConfig,
    TrailingStopConfig,
    TrailingStopMethod,
)
from swing_automate.research_backtest.adaptive_risk import (
    AdaptivePositionSizer,
    AdaptiveSizingDecision,
    AdaptiveTargetEngine,
    AdaptiveTargetPlan,
    ClosedTradeOutcome,
    RollingPerformanceSnapshot,
    RollingPerformanceTracker,
    TargetAdjustmentRecord,
)
from swing_automate.research_backtest.trailing_stop import (
    DynamicTrailingStopEngine,
    StopAdjustmentRecord,
    TrailingPositionState,
)
from swing_automate.research_backtest.kite_gtt import (
    BrokerGTTStatus,
    BrokerGTTView,
    GTTAuditEntry,
    GTTLocalSyncState,
    GTTSubmissionResponse,
    KiteGTTReconciler,
    LocalGTTPositionBinding,
    SimulatedBrokerGTTClient,
)
from swing_automate.research_backtest.comparative_reporting import (
    ComparativeResearchReporter,
)
from swing_automate.research_backtest.controlled_reporting import (
    ControlledRiskReporter,
)
from swing_automate.research_backtest.reporting import (
    ResearchBacktestReporter,
)
from swing_automate.research_backtest.chartink_quality import (
    ChartinkQualityEvaluator,
    ChartinkQualityResult,
    compute_chartink_indicators,
)
from swing_automate.research_backtest.v7_quality import (
    V7QualityEvaluator,
    V7QualityResult,
    compute_target_at_r_multiple,
    compute_v7_indicators,
)
from swing_automate.research_backtest.universe_cleanup import (
    CommonEquityUniverseEvaluator,
    MarketCapRecord,
    SecurityUniverseClassification,
    UniverseAuditSummary,
    UniverseCleanupConfig,
)
from swing_automate.research_backtest.v7_universe_cleanup_reporting import (
    V7UniverseCleanupReporter,
)
from swing_automate.research_backtest.v8_quality import (
    V8QualityConfig,
    V8QualityEvaluator,
    V8QualityResult,
    V8_APPROVED_CONDITION_LABELS,
    V8_REMOVED_V7_FILTERS,
    V8_SYSTEM_VERSION,
    build_v8_rule_audit_rows,
)
from swing_automate.research_backtest.v8_reporting import V8Reporter
from swing_automate.research_backtest.v9_regime import (
    CapTier,
    DailyIndexRegimeSnapshot,
    Index20DMARegimeConfig,
    TierIndexRegime,
    TierIndexRegimeTable,
    load_tier_index_series_from_vault,
    resolve_cap_tier,
)
from swing_automate.research_backtest.v9_quality import (
    V9QualityConfig,
    V9SizingConfig,
    V9_SYSTEM_VERSION,
    build_v9_rule_audit_rows,
    compute_uptrend_position_pct,
    evaluate_v9_uptrend_relaxed,
    is_m5_failure_only_g6_g7,
)
from swing_automate.research_backtest.v9_reporting import V9Reporter
from swing_automate.research_backtest.pit_mcap_provider import (
    PitAnnualMarketCapProvider,
    PitMarketCapRecord,
    PitYearlyUniverseSummary,
    V10_STRATEGIES,
    V10_SYSTEM_VERSION,
    resolve_sebi_cap_tier,
)
from swing_automate.research_backtest.v10_reporting import V10Reporter

__all__ = [
    "DEFAULT_HF_DB_PATH",
    "HistoricalFoundationDataLoader",
    "LoadedHistoricalBundle",
    "SecurityEvaluationMeta",
    "PendingCAAssessmentRecord",
    "CircuitAuditMappingRecord",
    "InMemoryCircuitRepoProxy",
    "HistoricalFoundationCalendar",
    "CausalSignalScanner",
    "SetupDetectionRecord",
    "BreakoutSignalRecord",
    "Level1DailyRegime",
    "SignalScanResult",
    "STRATEGY_NAMES",
    "IsolatedStrategySimulator",
    "EvaluatedTradeRecord",
    "StrategySimulationResult",
    "ResearchBacktestReporter",
    "ComparativeResearchReporter",
    "ControlledRiskReporter",
    "BacktestVariant",
    "ControlledRiskEnvelope",
    "TrailingStopMethod",
    "AdaptiveRiskTierName",
    "EarlierEntryConfig",
    "AdaptiveRiskConfig",
    "RiskTierSpec",
    "AdaptiveTargetConfig",
    "TrailingStopConfig",
    "ResearchImprovementConfig",
    "ClosedTradeOutcome",
    "RollingPerformanceSnapshot",
    "RollingPerformanceTracker",
    "AdaptiveSizingDecision",
    "AdaptivePositionSizer",
    "AdaptiveTargetPlan",
    "AdaptiveTargetEngine",
    "TargetAdjustmentRecord",
    "DynamicTrailingStopEngine",
    "StopAdjustmentRecord",
    "TrailingPositionState",
    "BrokerGTTStatus",
    "BrokerGTTView",
    "GTTAuditEntry",
    "GTTLocalSyncState",
    "GTTSubmissionResponse",
    "KiteGTTReconciler",
    "LocalGTTPositionBinding",
    "SimulatedBrokerGTTClient",
    "ChartinkQualityEvaluator",
    "ChartinkQualityResult",
    "compute_chartink_indicators",
    "SetupQualityOverhaulConfig",
    "V7QualityEvaluator",
    "V7QualityResult",
    "compute_target_at_r_multiple",
    "compute_v7_indicators",
    "CommonEquityUniverseEvaluator",
    "MarketCapRecord",
    "SecurityUniverseClassification",
    "UniverseAuditSummary",
    "UniverseCleanupConfig",
    "V7UniverseCleanupReporter",
    "V8QualityConfig",
    "V8QualityEvaluator",
    "V8QualityResult",
    "V8_APPROVED_CONDITION_LABELS",
    "V8_REMOVED_V7_FILTERS",
    "V8_SYSTEM_VERSION",
    "build_v8_rule_audit_rows",
    "V8Reporter",
    "CapTier",
    "DailyIndexRegimeSnapshot",
    "Index20DMARegimeConfig",
    "TierIndexRegime",
    "TierIndexRegimeTable",
    "load_tier_index_series_from_vault",
    "resolve_cap_tier",
    "V9QualityConfig",
    "V9SizingConfig",
    "V9_SYSTEM_VERSION",
    "build_v9_rule_audit_rows",
    "compute_uptrend_position_pct",
    "evaluate_v9_uptrend_relaxed",
    "is_m5_failure_only_g6_g7",
    "V9Reporter",
    "PitAnnualMarketCapProvider",
    "PitMarketCapRecord",
    "PitYearlyUniverseSummary",
    "V10_STRATEGIES",
    "V10_SYSTEM_VERSION",
    "resolve_sebi_cap_tier",
    "V10Reporter",
]

