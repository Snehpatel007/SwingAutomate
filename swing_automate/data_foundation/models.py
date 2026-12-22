"""Domain contracts and enumerations for Historical Data Foundation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class SourceName(str, Enum):
    NSE_BHAVCOPY_LEGACY = "NSE_BHAVCOPY_LEGACY"
    NSE_BHAVCOPY_UDIFF = "NSE_BHAVCOPY_UDIFF"
    NSE_SEC_BHAVDATA_FULL = "NSE_SEC_BHAVDATA_FULL"
    NSE_CORPORATE_ACTIONS_API = "NSE_CORPORATE_ACTIONS_API"
    NSE_SEC_LIST = "NSE_SEC_LIST"
    NSE_EQ_BAND_CHANGES = "NSE_EQ_BAND_CHANGES"
    NSE_EQUITY_L = "NSE_EQUITY_L"
    NSE_SYMBOLCHANGE = "NSE_SYMBOLCHANGE"
    NSE_DELISTED = "NSE_DELISTED"
    NSE_HOLIDAY_MASTER = "NSE_HOLIDAY_MASTER"
    NSE_IND_CLOSE_ALL = "NSE_IND_CLOSE_ALL"
    NIFTY_INDICES_HISTORICAL_API = "NIFTY_INDICES_HISTORICAL_API"
    NIFTY_INDICES_TRI_API = "NIFTY_INDICES_TRI_API"
    NIFTY_CONSTITUENT_LIST_CSV = "NIFTY_CONSTITUENT_LIST_CSV"
    NIFTY_MONTHLY_WEIGHTAGE_PDF = "NIFTY_MONTHLY_WEIGHTAGE_PDF"
    NIFTY_PRESS_RELEASE_PDF = "NIFTY_PRESS_RELEASE_PDF"
    VENDOR_EOD_CONSTITUENTS = "VENDOR_EOD_CONSTITUENTS"
    MANUAL_CIRCULAR_AUDIT = "MANUAL_CIRCULAR_AUDIT"


class ArtifactIngestionStatus(str, Enum):
    STORED_RAW = "STORED_RAW"
    VALIDATED = "VALIDATED"
    INGESTED = "INGESTED"
    REJECTED_VALIDATION = "REJECTED_VALIDATION"
    QUARANTINED = "QUARANTINED"
    SUPERSEDED = "SUPERSEDED"


class MissingDataClassification(str, Enum):
    TRADED_PRESENT = "TRADED_PRESENT"
    EXCHANGE_HOLIDAY = "EXCHANGE_HOLIDAY"
    OUTSIDE_LISTING_SPAN = "OUTSIDE_LISTING_SPAN"
    VERIFIED_ZERO_TRADE_OR_HALT = "VERIFIED_ZERO_TRADE_OR_HALT"
    MISSING_EXCHANGE_SOURCE = "MISSING_EXCHANGE_SOURCE"
    UNEXPLAINED_MISSING = "UNEXPLAINED_MISSING"
    PENDING_VERIFICATION = "PENDING_VERIFICATION"


class SessionStatus(str, Enum):
    CONFIRMED_TRADING = "CONFIRMED_TRADING"
    CONFIRMED_HOLIDAY = "CONFIRMED_HOLIDAY"
    EXCEPTIONAL_TRADING = "EXCEPTIONAL_TRADING"
    UNCONFIRMED_UNKNOWN = "UNCONFIRMED_UNKNOWN"


class ISINStatus(str, Enum):
    ACTIVE = "ACTIVE"
    MIGRATED_SUPERSEDED = "MIGRATED_SUPERSEDED"
    MERGED_EXTINCT = "MERGED_EXTINCT"
    DELISTED_EXTINCT = "DELISTED_EXTINCT"


class MappingResolutionStatus(str, Enum):
    RESOLVED = "RESOLVED"
    AMBIGUOUS_MANUAL_REVIEW = "AMBIGUOUS_MANUAL_REVIEW"
    UNRESOLVED_PENDING_REVIEW = "UNRESOLVED_PENDING_REVIEW"


class CorporateActionType(str, Enum):
    SPLIT = "SPLIT"
    REVERSE_SPLIT = "REVERSE_SPLIT"
    BONUS = "BONUS"
    CASH_DIVIDEND = "CASH_DIVIDEND"
    EXTRAORDINARY_DIVIDEND = "EXTRAORDINARY_DIVIDEND"
    RIGHTS = "RIGHTS"
    DEMERGER = "DEMERGER"
    MERGER = "MERGER"
    CAPITAL_REDUCTION = "CAPITAL_REDUCTION"
    AGM_INFO = "AGM_INFO"
    OTHER = "OTHER"
    UNSUPPORTED_RESTRUCTURING = "UNSUPPORTED_RESTRUCTURING"


class CAReviewStatus(str, Enum):
    PARSED_AUTO = "PARSED_AUTO"
    VERIFIED_MANUAL = "VERIFIED_MANUAL"
    PENDING_MANUAL_REVIEW = "PENDING_MANUAL_REVIEW"
    REJECTED_DUPLICATE = "REJECTED_DUPLICATE"
    SUPERSEDED = "SUPERSEDED"


class CircuitBandKind(str, Enum):
    FIXED_BAND = "FIXED_BAND"
    EXPLICIT_NO_BAND = "EXPLICIT_NO_BAND"
    MISSING_CIRCUIT_DATA = "MISSING_CIRCUIT_DATA"
    AMBIGUOUS_IDENTITY = "AMBIGUOUS_IDENTITY"
    CORRUPTED_SOURCE = "CORRUPTED_SOURCE"


class CircuitEligibilityResult(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    RESTRICTED = "RESTRICTED"
    FAIL_NARROW_BAND = "FAIL_NARROW_BAND"
    FAIL_MISSING_DATA = "FAIL_MISSING_DATA"
    FAIL_AMBIGUOUS_IDENTITY = "FAIL_AMBIGUOUS_IDENTITY"
    FAIL_CORRUPTED = "FAIL_CORRUPTED"


class CheckpointStatus(str, Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ValidationTier(str, Enum):
    TIER0_SETUP = "TIER0_SETUP"
    TIER1_DEGRADED_CIRCUIT = "TIER1_DEGRADED_CIRCUIT"
    TIER2_FULL_STRATEGY = "TIER2_FULL_STRATEGY"
    TIER3_L1L2 = "TIER3_L1L2"


class DeliveryStatus(str, Enum):
    DELIVERY_AVAILABLE = "DELIVERY_AVAILABLE"
    NOT_APPLICABLE_T2T_DASH = "NOT_APPLICABLE_T2T_DASH"
    MISSING_DELIVERY_FIELDS = "MISSING_DELIVERY_FIELDS"


@dataclass(frozen=True)
class RawArtifactManifestRecord:
    """Immutable provenance record for a single stored raw exchange or vendor file."""

    artifact_id: str
    source_name: SourceName
    dataset_type: str
    logical_date: Optional[str]
    source_url: str
    local_relpath: str
    sha256: str
    file_size_bytes: int
    download_timestamp_utc: str
    ingestion_status: ArtifactIngestionStatus
    schema_version: str
    parser_version: str
    http_status: Optional[int] = None
    notes: Optional[str] = None
    is_active: bool = True
    superseded_artifact_id: Optional[str] = None


@dataclass(frozen=True)
class SecurityMasterRecord:
    """Canonical entity record keyed strictly by ISO-6166 ISIN."""

    canonical_isin: str
    current_symbol: str
    company_name: str
    primary_series: str
    source_artifact_id: str
    fin_instrm_id: Optional[str] = None
    isin_status: ISINStatus = ISINStatus.ACTIVE
    listing_date: Optional[str] = None
    delisting_date: Optional[str] = None
    delisting_reason: Optional[str] = None
    successor_isin: Optional[str] = None
    is_etf: bool = False
    first_seen_bhav_date: Optional[str] = None
    last_seen_bhav_date: Optional[str] = None


@dataclass(frozen=True)
class ISINLineageRecord:
    """
    Explicit effective-dated ISIN alias / migration / merger lineage record.

    Automatic ISIN-prefix matching is forbidden; all historical aliases (e.g.
    stale CA ISINs) must be backed by an explicit lineage row with effective bounds.
    """

    lineage_id: str
    old_isin: str
    canonical_isin: str
    lineage_type: str  # ISIN_ALIAS, ISIN_MIGRATION, MERGER_ABSORPTION, DEMERGER_SPINOFF
    effective_from: str  # Inclusive ISO YYYY-MM-DD
    source_artifact_id: str
    effective_to: Optional[str] = None  # Exclusive ISO YYYY-MM-DD; None = open-ended
    circular_ref: Optional[str] = None
    mapping_status: MappingResolutionStatus = MappingResolutionStatus.RESOLVED
    notes: Optional[str] = None


@dataclass(frozen=True)
class SymbolHistoryRecord:
    """Effective-dated half-open [effective_from, effective_to) symbol/series assignment."""

    history_id: str
    canonical_isin: str
    symbol: str
    series: str
    effective_from: str
    change_reason: str
    source_artifact_id: str
    effective_to: Optional[str] = None
    circular_ref: Optional[str] = None
    mapping_status: MappingResolutionStatus = MappingResolutionStatus.RESOLVED


@dataclass(frozen=True)
class IdentityResolution:
    """Deterministic output of effective-dated identity resolution."""

    status: MappingResolutionStatus
    canonical_isin: Optional[str] = None
    matched_isins: tuple[str, ...] = field(default_factory=tuple)
    matched_lineage_ids: tuple[str, ...] = field(default_factory=tuple)
    reason: str = ""


@dataclass(frozen=True)
class TradingCalendarRecord:
    """Explicit trading session or confirmed exchange holiday record."""

    session_date: str
    session_status: SessionStatus
    is_trading_day: bool
    is_confirmed: bool
    session_kind: str  # REGULAR, SPECIAL_DR, MUHURAT, HOLIDAY, UNKNOWN
    windows_json: str
    evidence_source: str  # e.g., NSE_HOLIDAY_MASTER_2026, BHAVCOPY_PRESENT, NSE_CIRCULAR_172_2025
    holiday_name: Optional[str] = None
    circular_ref: Optional[str] = None
    source_artifact_id: Optional[str] = None


@dataclass(frozen=True)
class ExchangeSpecialSessionRecord:
    """Exchange special trading sessions, CAS/PCAS/SPOS records, and verified halts."""

    session_id: str
    session_date: str
    event_type: str  # SPOS, PCAS, CAS, SUSPENSION_CIRCULAR, VERIFIED_ZERO_TRADE_EVIDENCE, DR_SESSION, MUHURAT_SESSION, BUDGET_SESSION
    canonical_isin: Optional[str] = None
    spos_category: Optional[str] = None
    pcas_batches_json: Optional[str] = None
    cas_eligible: bool = False
    cas_ref_price: Optional[float] = None
    cas_eq_price: Optional[float] = None
    halt_reason: Optional[str] = None
    circular_ref: Optional[str] = None
    artifact_id: Optional[str] = None


@dataclass(frozen=True)
class EntityLineageRecord:
    """Corporate entity lineage for symbol renames, mergers, demergers, and series transitions."""

    lineage_id: str
    parent_isin: str
    child_isin: str
    lineage_type: str  # SYMBOL_CHANGE, ISIN_MIGRATION, MERGER_ABSORPTION, DEMERGER_SPINOFF, SERIES_MIGRATION
    effective_date: str
    source_artifact_id: str
    old_symbol: Optional[str] = None
    new_symbol: Optional[str] = None
    ratio_parent_to_child: Optional[float] = None
    cost_allocation_pct: Optional[float] = None
    circular_ref: Optional[str] = None


@dataclass(frozen=True)
class IdentityExceptionRecord:
    """Audit exception for unresolved or ambiguous identity and calendar findings."""

    exception_id: str
    exception_kind: str
    source_name: str
    details_json: str
    created_at_utc: str
    logical_date: Optional[str] = None
    symbol: Optional[str] = None
    series: Optional[str] = None
    reported_isin: Optional[str] = None
    company_name: Optional[str] = None
    resolution_status: str = "UNRESOLVED"  # UNRESOLVED, AMBIGUOUS, RESOLVED_MANUAL, INFORMATIONAL
    resolved_isin: Optional[str] = None
    artifact_id: Optional[str] = None


@dataclass(frozen=True)
class RawDailyOHLCVRecord:
    """Immutable unadjusted raw exchange OHLCV + delivery record."""

    canonical_isin: str
    series: str
    trade_date: str
    symbol_at_date: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    turnover_inr: float
    artifact_id: str
    fin_instrm_id: Optional[str] = None
    prev_close: Optional[float] = None
    last_price: Optional[float] = None
    avg_price: Optional[float] = None
    total_trades: Optional[int] = None
    deliv_qty: Optional[int] = None
    deliv_per: Optional[float] = None
    bar_classification: MissingDataClassification = MissingDataClassification.TRADED_PRESENT
    is_raw_immutable: bool = True


@dataclass(frozen=True)
class RawDailyDeliveryRecord:
    """Immutable raw delivery metrics ingested separately from `sec_bhavdata_full`."""

    canonical_isin: str
    series: str
    trade_date: str
    symbol_at_date: str
    ttl_trd_qnty: int
    turnover_lacs: float
    artifact_id: str
    avg_price: Optional[float] = None
    no_of_trades: Optional[int] = None
    deliv_qty: Optional[int] = None
    deliv_per: Optional[float] = None
    delivery_status: DeliveryStatus = DeliveryStatus.DELIVERY_AVAILABLE
    is_raw_immutable: bool = True


@dataclass(frozen=True)
class DailyIngestionCoverageRecord:
    """Audit status per `(trade_date, dataset_family)` tracking coverage, rejections, and gaps."""

    trade_date: str
    dataset_family: str  # CM_BHAVCOPY, SEC_BHAVDATA_FULL
    expected_day_status: str
    source_status: str
    updated_at_utc: str
    http_status: Optional[int] = None
    artifact_id: Optional[str] = None
    total_rows: int = 0
    accepted_rows: int = 0
    rejected_rows: int = 0
    unresolved_identity_rows: int = 0
    discovered_new_isins: int = 0
    error_message: Optional[str] = None


@dataclass(frozen=True)
class BenchmarkDailyOHLCVRecord:
    """Daily benchmark price index OHLC plus Total Returns Index (TRI) & NTR values."""

    index_id: str
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    artifact_id: str
    volume: Optional[int] = None
    turnover_inr: Optional[float] = None
    pe: Optional[float] = None
    pb: Optional[float] = None
    div_yield: Optional[float] = None
    tri_close: Optional[float] = None
    ntr_close: Optional[float] = None


@dataclass(frozen=True)
class CorporateActionRecord:
    """Normalized corporate action event supporting multiple actions per (isin, ex_date)."""

    action_id: str
    canonical_isin: Optional[str]
    raw_isin_reported: str
    ex_date: str
    action_type: CorporateActionType
    symbol_at_ex: str
    series_at_ex: str
    purpose_raw: str
    artifact_id: str
    seq: int = 1
    revision_seq: int = 1
    is_active: bool = True
    superseded_by_action_id: Optional[str] = None
    cum_date: Optional[str] = None
    record_date: Optional[str] = None
    bc_start_date: Optional[str] = None
    bc_end_date: Optional[str] = None
    payout_date: Optional[str] = None
    ratio_num: float = 1.0
    ratio_den: float = 1.0
    multiplier_k: float = 1.0
    cash_dividend_inr: float = 0.0
    is_extraordinary_adj: bool = False
    parent_cost_alloc_pct: Optional[float] = None
    resulting_isin: Optional[str] = None
    review_status: CAReviewStatus = CAReviewStatus.PARSED_AUTO
    identity_resolution_status: MappingResolutionStatus = MappingResolutionStatus.RESOLVED
    circular_ref: Optional[str] = None


@dataclass(frozen=True)
class CircuitBandRecord:
    """
    Daily historical circuit band record explicitly distinguishing `EXPLICIT_NO_BAND`
    from `MISSING_CIRCUIT_DATA` and `AMBIGUOUS_IDENTITY`.
    """

    canonical_isin: Optional[str]
    trade_date: str
    series: str
    symbol_at_date: str
    band_kind: CircuitBandKind
    artifact_id: str
    band_pct: Optional[float] = None
    is_no_band: bool = False
    upper_limit: Optional[float] = None
    lower_limit: Optional[float] = None
    remarks: Optional[str] = None
    source_status: str = "AVAILABLE_VALID"
    identity_resolution_status: MappingResolutionStatus = MappingResolutionStatus.RESOLVED

    def evaluate_eligibility(
        self,
        *,
        narrow_band_threshold: float = 5.0,
        wide_band_threshold: float = 10.0,
    ) -> tuple[CircuitEligibilityResult, str]:
        """
        Evaluate gate eligibility strictly from explicit band_kind and identity state.

        Missing data and unresolved/ambiguous identities NEVER silently pass.
        """
        if self.identity_resolution_status != MappingResolutionStatus.RESOLVED or not self.canonical_isin:
            return CircuitEligibilityResult.FAIL_AMBIGUOUS_IDENTITY, "CIRCUIT_IDENTITY_UNRESOLVED_OR_AMBIGUOUS"

        if self.band_kind == CircuitBandKind.MISSING_CIRCUIT_DATA or self.source_status in (
            "MISSING_CIRCUIT_DATA",
            "SKIPPED_HISTORICAL_DATA_UNAVAILABLE",
            "SKIPPED_HISTORICAL_INCOMPLETE",
            "UNAVAILABLE_OR_UNKNOWN",
        ):
            return CircuitEligibilityResult.FAIL_MISSING_DATA, "CIRCUIT_DATA_MISSING_FAIL_CLOSED"

        if self.band_kind == CircuitBandKind.CORRUPTED_SOURCE or self.source_status in ("CORRUPTED", "CORRUPTED_LIMITS"):
            return CircuitEligibilityResult.FAIL_CORRUPTED, "CIRCUIT_SOURCE_CORRUPTED"

        if self.band_kind == CircuitBandKind.AMBIGUOUS_IDENTITY:
            return CircuitEligibilityResult.FAIL_AMBIGUOUS_IDENTITY, "CIRCUIT_AMBIGUOUS_IDENTITY"

        if self.band_kind == CircuitBandKind.EXPLICIT_NO_BAND:
            if not self.is_no_band or self.band_pct is not None:
                return CircuitEligibilityResult.FAIL_CORRUPTED, "CIRCUIT_NO_BAND_INVARIANT_VIOLATED"
            return CircuitEligibilityResult.ELIGIBLE, "CIRCUIT_EXPLICIT_NO_BAND_ELIGIBLE"

        if self.band_pct is None or self.band_pct <= 0.0:
            return CircuitEligibilityResult.FAIL_MISSING_DATA, "CIRCUIT_FIXED_BAND_PCT_MISSING"

        if self.band_pct <= narrow_band_threshold:
            return CircuitEligibilityResult.FAIL_NARROW_BAND, "CIRCUIT_BAND_TOO_NARROW"

        if self.band_pct < wide_band_threshold:
            return CircuitEligibilityResult.RESTRICTED, "CIRCUIT_BAND_INTERMEDIATE_RESTRICTED"

        return CircuitEligibilityResult.ELIGIBLE, "CIRCUIT_WIDE_BAND_ELIGIBLE"


@dataclass(frozen=True)
class IngestionCheckpointRecord:
    pipeline_name: str
    partition_key: str
    status: CheckpointStatus
    updated_at_utc: str
    last_completed_date: Optional[str] = None
    attempt_count: int = 0
    last_error: Optional[str] = None
    checkpoint_meta_json: str = "{}"


@dataclass(frozen=True)
class DatasetQualityReportRecord:
    report_id: str
    validation_tier: ValidationTier
    generated_at_utc: str
    coverage_start: str
    coverage_end: str
    overall_status: str  # PASS, FAIL, INIT_ONLY
    composite_score: float
    per_dataset_json: str
    blocking_failures_json: str
    warnings_json: str


class CAReconciliationMethod(str, Enum):
    EXACT_ISIN = "EXACT_ISIN"
    EXPLICIT_ISIN_LINEAGE = "EXPLICIT_ISIN_LINEAGE"
    SYMBOL_HISTORY_EX_DATE_CORROBORATED = "SYMBOL_HISTORY_EX_DATE_CORROBORATED"
    MANUAL_VERIFIED = "MANUAL_VERIFIED"
    AMBIGUOUS = "AMBIGUOUS"
    UNRESOLVED = "UNRESOLVED"


class DividendSettlementStatus(str, Enum):
    EX_ELIGIBLE_ACCRUED = "EX_ELIGIBLE_ACCRUED"
    RECORD_CONFIRMED = "RECORD_CONFIRMED"
    SETTLED_CASH = "SETTLED_CASH"
    PAYOUT_DATE_MISSING_PENDING = "PAYOUT_DATE_MISSING_PENDING"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"


@dataclass(frozen=True)
class CorporateActionSourceLedgerRecord:
    """Preserves raw source CA identity/dates separately from canonical normalized identity."""

    ledger_id: str
    action_id: str
    raw_record_sha256: str
    raw_isin_reported: str
    raw_symbol_reported: str
    raw_series_reported: str
    raw_comp_name: str
    raw_subject: str
    raw_ex_date: str
    reconciliation_method: CAReconciliationMethod
    knowable_date: str
    artifact_id: str
    created_at_utc: str
    raw_rec_date: Optional[str] = None
    raw_bc_start_date: Optional[str] = None
    raw_bc_end_date: Optional[str] = None
    raw_nd_start_date: Optional[str] = None
    raw_nd_end_date: Optional[str] = None
    raw_broadcast_date: Optional[str] = None
    raw_face_val: Optional[str] = None
    canonical_isin: Optional[str] = None
    resolved_symbol_at_ex: Optional[str] = None
    manual_review_reason: Optional[str] = None


@dataclass(frozen=True)
class CausalAdjustedBarRecord:
    """Point-in-time causally adjusted bar traceable to its raw OHLCV bar and CA actions."""

    canonical_isin: str
    series: str
    trade_date: str
    as_of_date: str
    symbol_at_date: str
    raw_open: float
    raw_high: float
    raw_low: float
    raw_close: float
    raw_volume: int
    raw_artifact_id: str
    cumulative_factor_k: float
    adj_open: float
    adj_high: float
    adj_low: float
    adj_close: float
    adj_volume: float
    applied_action_ids: tuple[str, ...] = field(default_factory=tuple)
    inspected_dividend_ids: tuple[str, ...] = field(default_factory=tuple)
    blocking_action_ids: tuple[str, ...] = field(default_factory=tuple)
    is_blocked: bool = False


@dataclass(frozen=True)
class CausalAdjustedSeriesResult:
    """Full causal adjusted series result for `(canonical_isin, series)` as of `as_of_date`."""

    canonical_isin: str
    series: str
    start_date: str
    end_date: str
    as_of_date: str
    status: str  # OK, BLOCKED_UNRESOLVED_CA, EMPTY
    bars: tuple[CausalAdjustedBarRecord, ...] = field(default_factory=tuple)
    blocking_action_ids: tuple[str, ...] = field(default_factory=tuple)
    blocking_reasons: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class DividendEntitlementRecord:
    """Explicit 3-stage cash dividend accounting ledger entry (ex, record, payout)."""

    entitlement_id: str
    account_id: str
    action_id: str
    canonical_isin: str
    symbol_at_ex: str
    ex_date: str
    cum_date_settled_shares: float
    ex_date_eligible: bool
    record_date_entitled_shares: float
    dividend_per_share_inr: float
    gross_cash_entitlement_inr: float
    settlement_status: DividendSettlementStatus
    created_at_utc: str
    cum_date: Optional[str] = None
    record_date: Optional[str] = None
    payout_date: Optional[str] = None
    settled_cash_inr: float = 0.0
    payout_settled_date: Optional[str] = None
    audit_notes: Optional[str] = None


@dataclass(frozen=True)
class EqBandChangeRecord:
    """Supporting daily band transition record from `eq_band_changes_{DDMMYYYY}.csv`."""

    change_id: str
    trade_date: str
    symbol: str
    series: str
    security_name: str
    band_from: str
    band_to: str
    reconciliation_status: str
    artifact_id: str
    canonical_isin: Optional[str] = None
    identity_resolution_status: MappingResolutionStatus = MappingResolutionStatus.RESOLVED
    remarks: Optional[str] = None


@dataclass(frozen=True)
class CircuitDailyCoverageRecord:
    """Audit coverage status per `(trade_date, dataset_family)` for `SEC_LIST` and `EQ_BAND_CHANGES`."""

    trade_date: str
    dataset_family: str  # SEC_LIST, EQ_BAND_CHANGES
    expected_day_status: str
    source_status: str
    updated_at_utc: str
    http_status: Optional[int] = None
    artifact_id: Optional[str] = None
    total_rows: int = 0
    fixed_band_rows: int = 0
    no_band_rows: int = 0
    unresolved_identity_rows: int = 0
    ambiguous_identity_rows: int = 0
    conflicting_rows: int = 0
    reconciled_band_changes: int = 0
    error_message: Optional[str] = None


@dataclass(frozen=True)
class BenchmarkReconciliationRecord:
    """Daily reconciliation status across Nifty Indices OHLC, TRI/NTR, `ind_close_all`, and calendar."""

    index_id: str
    trade_date: str
    calendar_status: str
    reconciliation_status: str
    updated_at_utc: str
    nifty_ohlc_present: bool = False
    tri_present: bool = False
    ntr_present: bool = False
    ind_close_all_present: bool = False
    equity_session_present: bool = False
    max_ohlc_abs_diff: Optional[float] = None
    notes: Optional[str] = None
    ohlc_artifact_id: Optional[str] = None
    tri_artifact_id: Optional[str] = None
    ind_close_artifact_id: Optional[str] = None


@dataclass(frozen=True)
class PITConstituentSnapshotRecord:
    """Official constituent snapshot row (current anchor, Jan 2022 baseline, circular, or vendor EOD)."""

    snapshot_id: str
    index_name: str
    snapshot_date: str
    snapshot_role: str  # CURRENT_ANCHOR | JAN_2022_BASELINE | VENDOR_EOD_SNAPSHOT | CIRCULAR_RECONSTITUTION_SNAPSHOT
    symbol: str
    company_name: str
    identity_status: str
    source_artifact_id: str
    created_at_utc: str
    series: Optional[str] = None
    industry: Optional[str] = None
    canonical_isin: Optional[str] = None
    reported_isin: Optional[str] = None
    weight_pct: Optional[float] = None


@dataclass(frozen=True)
class PITMembershipEventRecord:
    """Source-backed PIT index inclusion, exclusion, merger exit, or symbol continuity event."""

    event_id: str
    index_name: str
    effective_date: str
    event_type: str  # BASELINE_MEMBER | INCLUSION | EXCLUSION | MERGER_EXIT | SYMBOL_CHANGE
    symbol: str
    circular_ref: str
    verification_status: str  # VERIFIED_OFFICIAL | VERIFIED_MANUAL | PENDING_MANUAL_REVIEW | UNRESOLVED_PROCUREMENT_GAP
    created_at_utc: str
    canonical_isin: Optional[str] = None
    company_name: Optional[str] = None
    replacement_for_isin: Optional[str] = None
    source_artifact_id: Optional[str] = None
    notes: Optional[str] = None


@dataclass(frozen=True)
class PITIndexIntervalRecord:
    """Reconstructed point-in-time index membership interval stored in `pit_index_intervals`."""

    index_name: str
    canonical_isin: str
    symbol_at_entry: str
    entry_date: str
    verification_method: str
    circular_ref: str
    source_artifact_id: str
    exit_date: Optional[str] = None


@dataclass(frozen=True)
class PITMembershipExceptionRecord:
    """Explicitly persisted PIT procurement gap, transition mismatch, merger gap, or count discrepancy."""

    exception_id: str
    index_name: str
    exception_code: str
    severity: str  # BLOCKER | WARNING | INFO
    details: str
    created_at_utc: str
    exception_date: Optional[str] = None
    symbol: Optional[str] = None
    canonical_isin: Optional[str] = None
    expected_count: Optional[int] = None
    observed_count: Optional[int] = None
    source_artifact_id: Optional[str] = None
