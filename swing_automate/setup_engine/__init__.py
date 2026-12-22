"""Milestone 3 & 4 Base Lifecycle Engine and Setup Detection Module.

Exports domain models, multi-archetype base detectors, cycle-aware base counters,
setup pattern detectors (VCP, Flag, IPO, Shelf), intraday monitoring, and SQLite
persistence repositories with look-ahead free point-in-time replay.
"""

from swing_automate.setup_engine.base_counter import (
    BaseCounter,
    BaseCounterConfig,
)
from swing_automate.setup_engine.base_detector import (
    BaseDetector,
    BaseDetectorConfig,
)
from swing_automate.setup_engine.breakout_detector import BreakoutDetector
from swing_automate.setup_engine.config import SetupEngineConfig
from swing_automate.setup_engine.flag_detector import FlagDetector
from swing_automate.setup_engine.intraday_monitor import (
    IntradayMonitor,
    ProvisionalBreakoutAlert,
)
from swing_automate.setup_engine.ipo_detector import IPODetector
from swing_automate.setup_engine.models import (
    BaseArchetype,
    BaseCountRecord,
    BaseFailureReason,
    BaseGeometry,
    BaseLifecycleState,
    BaseStageType,
    BaseState,
    BreakoutEventContract,
    LiveQuoteContract,
    ScannerMatch,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
    SetupQualityTier,
    VCPWave,
)
from swing_automate.setup_engine.repository import (
    BaseRepository,
    SetupRepository,
)
from swing_automate.setup_engine.setup_manager import SetupManager
from swing_automate.setup_engine.shelf_detector import ShelfDetector
from swing_automate.setup_engine.vcp_detector import VCPDetector

__all__ = [
    # Milestone 3
    "BaseArchetype",
    "BaseCountRecord",
    "BaseCounter",
    "BaseCounterConfig",
    "BaseDetector",
    "BaseDetectorConfig",
    "BaseFailureReason",
    "BaseGeometry",
    "BaseLifecycleState",
    "BaseRepository",
    "BaseStageType",
    "BaseState",
    # Milestone 4
    "BreakoutDetector",
    "BreakoutEventContract",
    "FlagDetector",
    "IPODetector",
    "IntradayMonitor",
    "LiveQuoteContract",
    "ProvisionalBreakoutAlert",
    "ScannerMatch",
    "SetupEngineConfig",
    "SetupLifecycleState",
    "SetupManager",
    "SetupPatternResult",
    "SetupPatternType",
    "SetupQualityTier",
    "SetupRepository",
    "ShelfDetector",
    "VCPDetector",
    "VCPWave",
]
