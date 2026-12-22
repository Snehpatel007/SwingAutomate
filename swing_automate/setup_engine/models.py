"""Domain models for Milestone 3 Base Lifecycle Engine & Base Counting.

Defines enums and structured data classes for base archetypes, lifecycle states,
failure reasons, base geometry, base states, and current-cycle base count records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class BaseLifecycleState(str, Enum):
    """Lifecycle states of a price consolidation base."""

    FORMING = "FORMING"  # Base is actively developing / coiling
    BREAKOUT_PENDING = "BREAKOUT_PENDING"  # Base criteria met; coiled near pivot awaiting trigger
    CONFIRMED_BREAKOUT = "CONFIRMED_BREAKOUT"  # Validated EOD breakout with volume expansion
    FAILED = "FAILED"  # Support breakdown (< Low * 0.98) or post-breakout collapse (< Pivot * 0.93)
    INVALIDATED = "INVALIDATED"  # Flawed base: duration > 120d, depth > 45%, loose > 35%, or creep breach


class BaseArchetype(str, Enum):
    """Institutional base consolidation archetypes."""

    FLAT_BASE = "FLAT_BASE"  # 15+ days, 3-15% depth
    CONVENTIONAL_CORRECTION = "CONVENTIONAL_CORRECTION"  # 20+ days, 15-35% depth (Cup & Handle, Double Bottom)
    HIGH_TIGHT_FLAG = "HIGH_TIGHT_FLAG"  # 10-25 days, 5-18% depth, after >= 50% runup in <= 8 weeks
    DEEP_CONSTRUCTIVE = "DEEP_CONSTRUCTIVE"  # 35-45% depth with benchmark correction or tight handle
    LOOSE_AND_WIDE = "LOOSE_AND_WIDE"  # 35-45% depth without qualifying allowance (non-constructive)
    INSUFFICIENT_DEPTH = "INSUFFICIENT_DEPTH"  # Depth < 3.0%, noise / insufficient structure


class BaseFailureReason(str, Enum):
    """Root cause of base failure or invalidation."""

    NONE = "NONE"
    SUPPORT_BREAKDOWN = "SUPPORT_BREAKDOWN"  # Close < Low_base * 0.98 prior to breakout
    POST_BREAKOUT_COLLAPSE = "POST_BREAKOUT_COLLAPSE"  # Close < Pivot * 0.93 within 10 sessions post-breakout
    TIMEOUT_EXPIRED = "TIMEOUT_EXPIRED"  # Duration exceeded 120 trading sessions
    EXCESSIVE_DEPTH = "EXCESSIVE_DEPTH"  # Depth exceeded 45.0%
    LOOSE_AND_WIDE_REJECTION = "LOOSE_AND_WIDE_REJECTION"  # Depth > 35.0% without qualifying allowance
    BOUNDARY_EXPANSION = "BOUNDARY_EXPANSION"  # Advance > 3% above original anchor without breakout criteria


class BaseStageType(str, Enum):
    """Categorized stage classification for base counting."""

    STAGE_1 = "STAGE_1"
    STAGE_2 = "STAGE_2"
    STAGE_3 = "STAGE_3"
    STAGE_4_PLUS = "STAGE_4_PLUS"
    BASE_ON_BASE = "BASE_ON_BASE"
    STAGED_EXTENSION = "STAGED_EXTENSION"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class BaseGeometry:
    """Geometric and quantitative properties of a consolidation base."""

    base_id: str  # Stable anchor ID: {symbol}_{t_high.isoformat()}
    symbol: str
    start_date: date  # Anchor date (t_high)
    original_anchor_high: float  # High_orig: strictly immutable reference for creep check
    base_high: float  # Highest high observed so far, ceiling <= 1.03 * High_orig
    base_low: float  # Floor / support boundary
    depth_pct: float  # (base_high - base_low) / base_high * 100
    length_days: int  # Trading sessions elapsed since start_date
    pivot_price: float  # Actionable entry trigger level
    pivot_date: Optional[date] = None  # Date pivot was formed
    archetype: BaseArchetype = BaseArchetype.CONVENTIONAL_CORRECTION
    volume_dryup_ratio: Optional[float] = None  # SMA5(vol) / SMA20(vol)
    prior_advance_pct: float = 0.0  # Advance from prior pivot or 52w low
    is_deep_allowed: bool = False
    deep_allowance_reason: Optional[str] = None
    handle_pivot: Optional[float] = None  # Internal handle swing level if present
    contractions_count: int = 1  # Number of internal contraction waves
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "base_id": self.base_id,
            "symbol": self.symbol,
            "start_date": self.start_date.isoformat(),
            "original_anchor_high": round(self.original_anchor_high, 4),
            "base_high": round(self.base_high, 4),
            "base_low": round(self.base_low, 4),
            "depth_pct": round(self.depth_pct, 4),
            "length_days": self.length_days,
            "pivot_price": round(self.pivot_price, 4),
            "pivot_date": self.pivot_date.isoformat() if self.pivot_date else None,
            "archetype": self.archetype.value,
            "volume_dryup_ratio": round(self.volume_dryup_ratio, 4) if self.volume_dryup_ratio is not None else None,
            "prior_advance_pct": round(self.prior_advance_pct, 4),
            "is_deep_allowed": self.is_deep_allowed,
            "deep_allowance_reason": self.deep_allowance_reason,
            "handle_pivot": round(self.handle_pivot, 4) if self.handle_pivot is not None else None,
            "contractions_count": self.contractions_count,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> BaseGeometry:
        return cls(
            base_id=data["base_id"],
            symbol=data["symbol"],
            start_date=date.fromisoformat(data["start_date"]),
            original_anchor_high=float(data.get("original_anchor_high", data["base_high"])),
            base_high=float(data["base_high"]),
            base_low=float(data["base_low"]),
            depth_pct=float(data["depth_pct"]),
            length_days=int(data["length_days"]),
            pivot_price=float(data["pivot_price"]),
            pivot_date=date.fromisoformat(data["pivot_date"]) if data.get("pivot_date") else None,
            archetype=BaseArchetype(data.get("archetype", BaseArchetype.CONVENTIONAL_CORRECTION.value)),
            volume_dryup_ratio=float(data["volume_dryup_ratio"]) if data.get("volume_dryup_ratio") is not None else None,
            prior_advance_pct=float(data.get("prior_advance_pct", 0.0)),
            is_deep_allowed=bool(data.get("is_deep_allowed", False)),
            deep_allowance_reason=data.get("deep_allowance_reason"),
            handle_pivot=float(data["handle_pivot"]) if data.get("handle_pivot") is not None else None,
            contractions_count=int(data.get("contractions_count", 1)),
            notes=data.get("notes"),
        )


@dataclass
class BaseState:
    """Complete lifecycle evaluation of a base for a symbol on a specific date."""

    symbol: str
    as_of_date: date
    base_id: str
    geometry: BaseGeometry
    lifecycle_state: BaseLifecycleState
    base_stage: int
    is_base_on_base: bool = False
    near_escalation: bool = False
    cycle_number: int = 1
    failure_reason: BaseFailureReason = BaseFailureReason.NONE
    breakout_date: Optional[date] = None
    breakout_price: Optional[float] = None
    breakout_volume_ratio: Optional[float] = None
    reset_event_id: Optional[str] = None
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "as_of_date": self.as_of_date.isoformat(),
            "base_id": self.base_id,
            "geometry": self.geometry.to_dict(),
            "lifecycle_state": self.lifecycle_state.value,
            "base_stage": self.base_stage,
            "is_base_on_base": self.is_base_on_base,
            "near_escalation": self.near_escalation,
            "cycle_number": self.cycle_number,
            "failure_reason": self.failure_reason.value,
            "breakout_date": self.breakout_date.isoformat() if self.breakout_date else None,
            "breakout_price": round(self.breakout_price, 4) if self.breakout_price is not None else None,
            "breakout_volume_ratio": round(self.breakout_volume_ratio, 4) if self.breakout_volume_ratio is not None else None,
            "reset_event_id": self.reset_event_id,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> BaseState:
        return cls(
            symbol=data["symbol"],
            as_of_date=date.fromisoformat(data["as_of_date"]),
            base_id=data["base_id"],
            geometry=BaseGeometry.from_dict(data["geometry"]),
            lifecycle_state=BaseLifecycleState(data["lifecycle_state"]),
            base_stage=int(data["base_stage"]),
            is_base_on_base=bool(data.get("is_base_on_base", False)),
            near_escalation=bool(data.get("near_escalation", False)),
            cycle_number=int(data.get("cycle_number", 1)),
            failure_reason=BaseFailureReason(data.get("failure_reason", BaseFailureReason.NONE.value)),
            breakout_date=date.fromisoformat(data["breakout_date"]) if data.get("breakout_date") else None,
            breakout_price=float(data["breakout_price"]) if data.get("breakout_price") is not None else None,
            breakout_volume_ratio=float(data["breakout_volume_ratio"]) if data.get("breakout_volume_ratio") is not None else None,
            reset_event_id=data.get("reset_event_id"),
            notes=data.get("notes"),
        )


@dataclass
class BaseCountRecord:
    """Persistent tracker for current-cycle base count progression."""

    symbol: str
    cycle_number: int
    current_base_stage: int
    last_pivot_price: float
    last_breakout_date: Optional[date] = None
    is_base_on_base: bool = False
    near_escalation: bool = False
    total_bases_confirmed: int = 0
    last_reset_event_id: Optional[str] = None
    updated_at: date = field(default_factory=date.today)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "cycle_number": self.cycle_number,
            "current_base_stage": self.current_base_stage,
            "last_pivot_price": round(self.last_pivot_price, 4),
            "last_breakout_date": self.last_breakout_date.isoformat() if self.last_breakout_date else None,
            "is_base_on_base": self.is_base_on_base,
            "near_escalation": self.near_escalation,
            "total_bases_confirmed": self.total_bases_confirmed,
            "last_reset_event_id": self.last_reset_event_id,
            "updated_at": self.updated_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> BaseCountRecord:
        return cls(
            symbol=data["symbol"],
            cycle_number=int(data["cycle_number"]),
            current_base_stage=int(data["current_base_stage"]),
            last_pivot_price=float(data["last_pivot_price"]),
            last_breakout_date=date.fromisoformat(data["last_breakout_date"]) if data.get("last_breakout_date") else None,
            is_base_on_base=bool(data.get("is_base_on_base", False)),
            near_escalation=bool(data.get("near_escalation", False)),
            total_bases_confirmed=int(data.get("total_bases_confirmed", 0)),
            last_reset_event_id=data.get("last_reset_event_id"),
            updated_at=date.fromisoformat(data["updated_at"]) if data.get("updated_at") else date.today(),
        )


# =====================================================================
# Milestone 4: Setup Pattern Models, Lifecycle States, and Contracts
# =====================================================================


class SetupPatternType(str, Enum):
    """Institutional setup pattern archetypes."""

    VCP = "VCP"
    POLE_AND_FLAG = "POLE_AND_FLAG"
    IPO_BASE = "IPO_BASE"
    FLAT_BASE_SHELF = "FLAT_BASE_SHELF"
    CONVENTIONAL_CONSOLIDATION = "CONVENTIONAL_CONSOLIDATION"
    NONE = "NONE"


class SetupLifecycleState(str, Enum):
    """Lifecycle states of a detected setup pattern."""

    FORMING = "FORMING"
    NEAR_TRIGGER = "NEAR_TRIGGER"
    TRIGGERED = "TRIGGERED"  # In-memory provisional intraday state only
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


class SetupQualityTier(str, Enum):
    """Rule-based qualitative classification of structural setup strength."""

    EXEMPLARY = "EXEMPLARY"    # Optimal metrics, elite volume dry-up, strong RS
    ACCEPTABLE = "ACCEPTABLE"  # Meets all mandatory structural criteria
    MARGINAL = "MARGINAL"      # Near threshold boundaries or missing RS
    DISQUALIFIED = "DISQUALIFIED"  # Fails mandatory structural criteria


@dataclass(frozen=True)
class VCPWave:
    """Represents a single contraction wave inside a VCP."""

    wave_number: int  # 1, 2, 3, 4
    start_date: date  # Swing high date
    trough_date: date  # Swing low date
    peak_price: float
    trough_price: float
    depth_pct: float
    length_days: int
    avg_volume: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "wave_number": self.wave_number,
            "start_date": self.start_date.isoformat(),
            "trough_date": self.trough_date.isoformat(),
            "peak_price": round(self.peak_price, 4),
            "trough_price": round(self.trough_price, 4),
            "depth_pct": round(self.depth_pct, 4),
            "length_days": self.length_days,
            "avg_volume": round(self.avg_volume, 2) if self.avg_volume is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> VCPWave:
        return cls(
            wave_number=int(data["wave_number"]),
            start_date=date.fromisoformat(data["start_date"]),
            trough_date=date.fromisoformat(data["trough_date"]),
            peak_price=float(data["peak_price"]),
            trough_price=float(data["trough_price"]),
            depth_pct=float(data["depth_pct"]),
            length_days=int(data["length_days"]),
            avg_volume=float(data["avg_volume"]) if data.get("avg_volume") is not None else None,
        )


@dataclass(frozen=True)
class ScannerMatch:
    """Represents candidate detection evidence from a scanner."""

    scanner_id: str
    detection_date: date
    tags: List[str] = field(default_factory=list)
    is_stale: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scanner_id": self.scanner_id,
            "detection_date": self.detection_date.isoformat(),
            "tags": list(self.tags),
            "is_stale": self.is_stale,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ScannerMatch:
        return cls(
            scanner_id=data["scanner_id"],
            detection_date=date.fromisoformat(data["detection_date"]),
            tags=list(data.get("tags", [])),
            is_stale=bool(data.get("is_stale", False)),
        )


@dataclass(frozen=True)
class BreakoutEventContract:
    """Standardized event delivered from Milestone 4 to Milestone 3 upon macro base breakout."""

    symbol: str
    breakout_date: date
    breakout_price: float
    breakout_volume_ratio: float
    base_id: str
    setup_id: str
    macro_pivot_price: float
    baseline_volume_window: int  # 10 for young IPOs; 20 for mature stocks
    eod_finality_verified: bool
    event_id: str  # Deterministic: BREAKOUT_{symbol}_{base_id}_{breakout_date.isoformat()}


@dataclass(frozen=True)
class LiveQuoteContract:
    """Live-price and volume input contract for intraday monitoring."""

    symbol: str
    timestamp: datetime
    ltp: float
    open_price: float
    day_high: float
    day_low: float
    day_volume: int
    vwap: Optional[float] = None


@dataclass
class SetupPatternResult:
    """Standardized output contract for Milestone 4 Setup Detection."""

    # 1. Identity & Classification
    setup_id: str  # Stable: SETUP_{symbol}_{base_id}
    symbol: str
    archetype: SetupPatternType
    lifecycle_state: SetupLifecycleState
    quality_tier: SetupQualityTier
    is_valid: bool
    cycle_number: int
    base_id: str
    as_of_date: date
    pivot_price: float
    breakout_date: Optional[date] = None
    previous_archetype: Optional[SetupPatternType] = None
    structural_invalidation_price: float = 0.0
    trade_stop_reference: float = 0.0
    cheat_pivot_price: Optional[float] = None
    is_early_cheat: bool = False

    # 4. Structural Metrics
    depth_pct: float = 0.0
    length_days: int = 0
    contractions_count: int = 1
    wave_depths: List[float] = field(default_factory=list)
    flag_slope_norm: Optional[float] = None
    pole_advance_pct: Optional[float] = None
    secondary_archetype: Optional[SetupPatternType] = None

    # 5. Volume & Relative Strength Evidence
    volume_dryup_ratio: Optional[float] = None
    breakout_volume_mult: Optional[float] = None
    accumulation_days_count: int = 0
    rs_slope_norm: Optional[float] = None
    benchmark_relative_strength: str = "UNKNOWN"

    # 6. Diagnostics, Traceability & Scanners
    scanner_matches: List[ScannerMatch] = field(default_factory=list)
    supporting_factors: List[str] = field(default_factory=list)
    disqualifying_factors: List[str] = field(default_factory=list)
    missing_data_warnings: List[str] = field(default_factory=list)
    secondary_metrics_json: Dict[str, Any] = field(default_factory=dict)
    archetype_evolution: List[str] = field(default_factory=list)
    eval_timestamp: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "setup_id": self.setup_id,
            "symbol": self.symbol,
            "archetype": self.archetype.value,
            "lifecycle_state": self.lifecycle_state.value,
            "quality_tier": self.quality_tier.value,
            "is_valid": self.is_valid,
            "previous_archetype": self.previous_archetype.value if self.previous_archetype else None,
            "cycle_number": self.cycle_number,
            "base_id": self.base_id,
            "as_of_date": self.as_of_date.isoformat(),
            "pivot_price": round(self.pivot_price, 4),
            "breakout_date": self.breakout_date.isoformat() if self.breakout_date else None,
            "structural_invalidation_price": round(self.structural_invalidation_price, 4),
            "trade_stop_reference": round(self.trade_stop_reference, 4),
            "cheat_pivot_price": round(self.cheat_pivot_price, 4) if self.cheat_pivot_price is not None else None,
            "is_early_cheat": self.is_early_cheat,
            "depth_pct": round(self.depth_pct, 4),
            "length_days": self.length_days,
            "contractions_count": self.contractions_count,
            "wave_depths": [round(d, 4) for d in self.wave_depths],
            "flag_slope_norm": round(self.flag_slope_norm, 4) if self.flag_slope_norm is not None else None,
            "pole_advance_pct": round(self.pole_advance_pct, 4) if self.pole_advance_pct is not None else None,
            "secondary_archetype": self.secondary_archetype.value if self.secondary_archetype else None,
            "volume_dryup_ratio": round(self.volume_dryup_ratio, 4) if self.volume_dryup_ratio is not None else None,
            "breakout_volume_mult": round(self.breakout_volume_mult, 4) if self.breakout_volume_mult is not None else None,
            "accumulation_days_count": self.accumulation_days_count,
            "rs_slope_norm": round(self.rs_slope_norm, 4) if self.rs_slope_norm is not None else None,
            "benchmark_relative_strength": self.benchmark_relative_strength,
            "scanner_matches": [m.to_dict() for m in self.scanner_matches],
            "supporting_factors": self.supporting_factors,
            "disqualifying_factors": self.disqualifying_factors,
            "missing_data_warnings": self.missing_data_warnings,
            "secondary_metrics_json": self.secondary_metrics_json,
            "archetype_evolution": self.archetype_evolution,
            "eval_timestamp": self.eval_timestamp.isoformat() if self.eval_timestamp else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> SetupPatternResult:
        return cls(
            setup_id=data["setup_id"],
            symbol=data["symbol"],
            archetype=SetupPatternType(data["archetype"]),
            lifecycle_state=SetupLifecycleState(data["lifecycle_state"]),
            quality_tier=SetupQualityTier(data["quality_tier"]),
            is_valid=bool(data["is_valid"]),
            previous_archetype=SetupPatternType(data["previous_archetype"]) if data.get("previous_archetype") else None,
            cycle_number=int(data["cycle_number"]),
            base_id=data["base_id"],
            as_of_date=date.fromisoformat(data["as_of_date"]),
            pivot_price=float(data["pivot_price"]),
            breakout_date=date.fromisoformat(data["breakout_date"]) if data.get("breakout_date") else None,
            structural_invalidation_price=float(data.get("structural_invalidation_price", 0.0)),
            trade_stop_reference=float(data.get("trade_stop_reference", 0.0)),
            cheat_pivot_price=float(data["cheat_pivot_price"]) if data.get("cheat_pivot_price") is not None else None,
            is_early_cheat=bool(data.get("is_early_cheat", False)),
            depth_pct=float(data.get("depth_pct", 0.0)),
            length_days=int(data.get("length_days", 0)),
            contractions_count=int(data.get("contractions_count", 1)),
            wave_depths=[float(d) for d in data.get("wave_depths", [])],
            flag_slope_norm=float(data["flag_slope_norm"]) if data.get("flag_slope_norm") is not None else None,
            pole_advance_pct=float(data["pole_advance_pct"]) if data.get("pole_advance_pct") is not None else None,
            secondary_archetype=SetupPatternType(data["secondary_archetype"]) if data.get("secondary_archetype") else None,
            volume_dryup_ratio=float(data["volume_dryup_ratio"]) if data.get("volume_dryup_ratio") is not None else None,
            breakout_volume_mult=float(data["breakout_volume_mult"]) if data.get("breakout_volume_mult") is not None else None,
            accumulation_days_count=int(data.get("accumulation_days_count", 0)),
            rs_slope_norm=float(data["rs_slope_norm"]) if data.get("rs_slope_norm") is not None else None,
            benchmark_relative_strength=data.get("benchmark_relative_strength", "UNKNOWN"),
            scanner_matches=[ScannerMatch.from_dict(m) for m in data.get("scanner_matches", [])],
            supporting_factors=list(data.get("supporting_factors", [])),
            disqualifying_factors=list(data.get("disqualifying_factors", [])),
            missing_data_warnings=list(data.get("missing_data_warnings", [])),
            secondary_metrics_json=dict(data.get("secondary_metrics_json", {})),
            archetype_evolution=list(data.get("archetype_evolution", [])),
            eval_timestamp=datetime.fromisoformat(data["eval_timestamp"]) if data.get("eval_timestamp") else None,
        )

