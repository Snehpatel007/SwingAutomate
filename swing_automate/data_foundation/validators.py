"""Data contracts and strict validation rules for Historical Data Foundation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import math
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, TypeVar

from swing_automate.data_foundation.exceptions import (
    DuplicateKeyError,
    ISINValidationError,
    ImmutabilityViolationError,
    SchemaValidationError,
    SourceDateValidationError,
)
from swing_automate.data_foundation.models import (
    CAReviewStatus,
    CircuitBandKind,
    CircuitBandRecord,
    CorporateActionRecord,
    CorporateActionType,
    DeliveryStatus,
    DividendEntitlementRecord,
    DividendSettlementStatus,
    MappingResolutionStatus,
    MissingDataClassification,
    RawDailyDeliveryRecord,
    RawDailyOHLCVRecord,
    SessionStatus,
    SourceName,
)

T = TypeVar("T")

_ISIN_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

_SUPPORTED_DATE_FORMATS: Tuple[str, ...] = (
    "%Y-%m-%d",
    "%d-%b-%Y",
    "%d-%B-%Y",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d %b %Y",
    "%d %B %Y",
)


@dataclass(frozen=True)
class SchemaContract:
    """Versioned expected column contract for an external data source."""

    source_name: SourceName
    schema_version: str
    required_columns: Tuple[str, ...]
    strip_column_whitespace: bool = True
    drop_trailing_empty_columns: bool = False
    column_aliases: Mapping[str, str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.column_aliases is None:
            object.__setattr__(self, "column_aliases", {})


# Contracts directly derived from verified Phase 0B downloaded CSV / JSON payloads.
SOURCE_SCHEMA_CONTRACTS: Dict[Tuple[SourceName, str], SchemaContract] = {
    (SourceName.NSE_BHAVCOPY_LEGACY, "pre_udiff_v1"): SchemaContract(
        source_name=SourceName.NSE_BHAVCOPY_LEGACY,
        schema_version="pre_udiff_v1",
        required_columns=(
            "SYMBOL",
            "SERIES",
            "OPEN",
            "HIGH",
            "LOW",
            "CLOSE",
            "LAST",
            "PREVCLOSE",
            "TOTTRDQTY",
            "TOTTRDVAL",
            "TIMESTAMP",
            "TOTALTRADES",
            "ISIN",
        ),
        drop_trailing_empty_columns=True,
    ),
    (SourceName.NSE_BHAVCOPY_UDIFF, "udiff_v1"): SchemaContract(
        source_name=SourceName.NSE_BHAVCOPY_UDIFF,
        schema_version="udiff_v1",
        required_columns=(
            "TradDt",
            "BizDt",
            "Sgmt",
            "Src",
            "FinInstrmTp",
            "FinInstrmId",
            "ISIN",
            "TckrSymb",
            "SctySrs",
            "OpnPric",
            "HghPric",
            "LwPric",
            "ClsPric",
            "LastPric",
            "PrvsClsgPric",
            "TtlTradgVol",
            "TtlTrfVal",
            "TtlNbOfTxsExctd",
        ),
    ),
    (SourceName.NSE_SEC_BHAVDATA_FULL, "sec_bhavdata_full_v1"): SchemaContract(
        source_name=SourceName.NSE_SEC_BHAVDATA_FULL,
        schema_version="sec_bhavdata_full_v1",
        required_columns=(
            "SYMBOL",
            "SERIES",
            "DATE1",
            "PREV_CLOSE",
            "OPEN_PRICE",
            "HIGH_PRICE",
            "LOW_PRICE",
            "LAST_PRICE",
            "CLOSE_PRICE",
            "AVG_PRICE",
            "TTL_TRD_QNTY",
            "TURNOVER_LACS",
            "NO_OF_TRADES",
            "DELIV_QTY",
            "DELIV_PER",
        ),
    ),
    (SourceName.NSE_SEC_LIST, "sec_list_v1"): SchemaContract(
        source_name=SourceName.NSE_SEC_LIST,
        schema_version="sec_list_v1",
        required_columns=("Symbol", "Series", "Security Name", "Band", "Remarks"),
    ),
    (SourceName.NSE_EQ_BAND_CHANGES, "eq_band_changes_v1"): SchemaContract(
        source_name=SourceName.NSE_EQ_BAND_CHANGES,
        schema_version="eq_band_changes_v1",
        required_columns=("Sr. No", "Symbol", "Series", "Security Name", "From", "To"),
        column_aliases={
            "Sr. No.": "Sr. No",
            "Security": "Security Name",
        },
    ),
    (SourceName.NSE_EQUITY_L, "equity_l_v1"): SchemaContract(
        source_name=SourceName.NSE_EQUITY_L,
        schema_version="equity_l_v1",
        required_columns=(
            "SYMBOL",
            "NAME OF COMPANY",
            "SERIES",
            "DATE OF LISTING",
            "PAID UP VALUE",
            "MARKET LOT",
            "ISIN NUMBER",
            "FACE VALUE",
        ),
        strip_column_whitespace=True,
    ),
    (SourceName.NSE_SYMBOLCHANGE, "symbolchange_v1"): SchemaContract(
        source_name=SourceName.NSE_SYMBOLCHANGE,
        schema_version="symbolchange_v1",
        required_columns=("NAME OF THE COMPANY", "OLD SYMBOL", "NEW SYMBOL", "EFFECTIVE DATE"),
    ),
    (SourceName.NSE_DELISTED, "delisted_v1"): SchemaContract(
        source_name=SourceName.NSE_DELISTED,
        schema_version="delisted_v1",
        required_columns=("Symbol", "Company", "Delisted Date", "Type of Delisting"),
        drop_trailing_empty_columns=True,
    ),
    (SourceName.NSE_IND_CLOSE_ALL, "ind_close_all_v1"): SchemaContract(
        source_name=SourceName.NSE_IND_CLOSE_ALL,
        schema_version="ind_close_all_v1",
        required_columns=(
            "Index Name",
            "Index Date",
            "Open Index Value",
            "High Index Value",
            "Low Index Value",
            "Closing Index Value",
            "Volume",
            "Turnover (Rs. Cr.)",
        ),
    ),
    (SourceName.NIFTY_CONSTITUENT_LIST_CSV, "nifty_constituents_v1"): SchemaContract(
        source_name=SourceName.NIFTY_CONSTITUENT_LIST_CSV,
        schema_version="nifty_constituents_v1",
        required_columns=("Company Name", "Industry", "Symbol", "Series", "ISIN Code"),
    ),
    (SourceName.NSE_CORPORATE_ACTIONS_API, "nse_ca_json_v1"): SchemaContract(
        source_name=SourceName.NSE_CORPORATE_ACTIONS_API,
        schema_version="nse_ca_json_v1",
        required_columns=(
            "bcEndDate",
            "bcStartDate",
            "caBroadcastDate",
            "comp",
            "exDate",
            "faceVal",
            "ind",
            "isin",
            "ndEndDate",
            "ndStartDate",
            "recDate",
            "series",
            "subject",
            "symbol",
        ),
    ),
}


def validate_isin(isin: str) -> str:
    """
    Validate strict ISO-6166 12-character ISIN syntax and Luhn check digit.

    Returns normalized uppercase ISIN or raises ISINValidationError.
    """
    if not isinstance(isin, str):
        raise ISINValidationError(f"ISIN must be a string, got {type(isin).__name__}")
    normalized = isin.strip().upper()
    if not _ISIN_PATTERN.match(normalized):
        raise ISINValidationError(f"Invalid ISIN format {isin!r}: expected ISO-6166 12-char alphanumeric + check digit")

    digits = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in normalized)
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    if total % 10 != 0:
        raise ISINValidationError(f"ISIN failed ISO-6166 Luhn check digit: {normalized!r}")
    return normalized


def parse_source_date(raw_value: object, *, field_name: str = "source_date") -> date:
    """Parse supported exchange date string or date object into `datetime.date`."""
    if isinstance(raw_value, datetime):
        return raw_value.date()
    if isinstance(raw_value, date):
        return raw_value
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise SourceDateValidationError(f"Empty or invalid {field_name}: {raw_value!r}")

    text = raw_value.strip()
    for fmt in _SUPPORTED_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise SourceDateValidationError(f"Unrecognized date format for {field_name}: {raw_value!r}")


def validate_source_date(
    raw_value: object,
    expected_logical_date: date | str,
    *,
    field_name: str = "source_date",
) -> date:
    """
    Verify that internal payload date matches expected logical date.

    Prevents stale files served under another date's filename (e.g. Phase 0B
    `sec_bhavdata_full_26012022.csv` returning `DATE1=25-Jan-2022`).
    """
    actual = parse_source_date(raw_value, field_name=field_name)
    expected = parse_source_date(expected_logical_date, field_name="expected_logical_date")
    if actual != expected:
        raise SourceDateValidationError(
            f"Source date mismatch for {field_name}: payload={actual.isoformat()} != "
            f"expected={expected.isoformat()}"
        )
    return actual


def validate_schema(
    source_name: SourceName | str,
    observed_fields: Sequence[str],
    *,
    schema_version: str,
) -> List[str]:
    """
    Validate columns/keys against versioned schema contract and return normalized headers.

    Raises SchemaValidationError if schema_version is unregistered or required columns are absent.
    """
    src_enum = source_name if isinstance(source_name, SourceName) else SourceName(source_name)
    key = (src_enum, schema_version.strip())
    if key not in SOURCE_SCHEMA_CONTRACTS:
        raise SchemaValidationError(
            f"Unknown schema version {schema_version!r} for source {src_enum.value}"
        )

    contract = SOURCE_SCHEMA_CONTRACTS[key]
    normalized: List[str] = []
    for col in observed_fields:
        c = col.strip() if contract.strip_column_whitespace else col
        if contract.drop_trailing_empty_columns and c == "":
            continue
        c = contract.column_aliases.get(c, c)
        normalized.append(c)

    if len(set(normalized)) != len(normalized):
        raise SchemaValidationError(
            f"Duplicate column names detected after normalization for {src_enum.value} ({schema_version})"
        )

    missing = [req for req in contract.required_columns if req not in normalized]
    if missing:
        raise SchemaValidationError(
            f"Missing required columns for {src_enum.value} ({schema_version}): {missing}"
        )
    return normalized


def validate_no_duplicate_keys(
    records: Iterable[T],
    key_fn: Callable[[T], Tuple[Any, ...]],
    *,
    context: str,
) -> None:
    """Verify no duplicate primary/business keys exist in a parsed batch."""
    seen = set()
    for item in records:
        key = key_fn(item)
        if key in seen:
            raise DuplicateKeyError(f"Duplicate key detected in {context}: {key!r}")
        seen.add(key)


def validate_raw_ohlcv_record(record: RawDailyOHLCVRecord) -> None:
    """Validate immutable raw OHLCV bar integrity and date/ISIN invariants."""
    validate_isin(record.canonical_isin)
    parse_source_date(record.trade_date, field_name="trade_date")

    if not record.is_raw_immutable:
        raise ImmutabilityViolationError(
            f"RawDailyOHLCVRecord must have is_raw_immutable=True ({record.canonical_isin} {record.trade_date})"
        )
    if not record.series.strip() or not record.symbol_at_date.strip():
        raise SchemaValidationError("series and symbol_at_date must be non-empty")

    prices = (record.open, record.high, record.low, record.close)
    if any(not isinstance(p, (int, float)) or isinstance(p, bool) or not math.isfinite(p) for p in prices):
        raise SchemaValidationError(f"Non-finite OHLC price in {record.canonical_isin} {record.trade_date}")

    if record.bar_classification == MissingDataClassification.TRADED_PRESENT:
        if any(p <= 0.0 for p in prices):
            raise SchemaValidationError(
                f"TRADED_PRESENT bar requires strictly positive OHLC prices: {record.canonical_isin} {record.trade_date}"
            )
    elif any(p < 0.0 for p in prices):
        raise SchemaValidationError(
            f"Negative OHLC price forbidden: {record.canonical_isin} {record.trade_date}"
        )

    if record.high < max(record.open, record.close) or record.low > min(record.open, record.close) or record.low > record.high:
        raise SchemaValidationError(
            f"Inconsistent OHLC geometry for {record.canonical_isin} {record.trade_date}: "
            f"O={record.open} H={record.high} L={record.low} C={record.close}"
        )

    if record.volume < 0 or record.turnover_inr < 0.0 or not math.isfinite(record.turnover_inr):
        raise SchemaValidationError(f"Invalid volume or turnover for {record.canonical_isin} {record.trade_date}")

    if record.prev_close is not None and (not math.isfinite(record.prev_close) or record.prev_close < 0.0):
        raise SchemaValidationError(f"Invalid prev_close for {record.canonical_isin} {record.trade_date}")
    if record.last_price is not None and (not math.isfinite(record.last_price) or record.last_price < 0.0):
        raise SchemaValidationError(f"Invalid last_price for {record.canonical_isin} {record.trade_date}")


def validate_raw_delivery_record(record: RawDailyDeliveryRecord) -> None:
    """Validate immutable separate raw delivery row from `sec_bhavdata_full`."""
    validate_isin(record.canonical_isin)
    parse_source_date(record.trade_date, field_name="trade_date")

    if not record.is_raw_immutable:
        raise ImmutabilityViolationError(
            f"RawDailyDeliveryRecord must have is_raw_immutable=True ({record.canonical_isin} {record.trade_date})"
        )
    if not record.series.strip() or not record.symbol_at_date.strip():
        raise SchemaValidationError("series and symbol_at_date must be non-empty")

    if record.ttl_trd_qnty < 0 or record.turnover_lacs < 0.0 or not math.isfinite(record.turnover_lacs):
        raise SchemaValidationError(f"Invalid trade qty/turnover_lacs for {record.canonical_isin} {record.trade_date}")
    if record.avg_price is not None and (not math.isfinite(record.avg_price) or record.avg_price < 0.0):
        raise SchemaValidationError(f"Invalid avg_price for {record.canonical_isin} {record.trade_date}")
    if record.no_of_trades is not None and record.no_of_trades < 0:
        raise SchemaValidationError(f"Negative no_of_trades for {record.canonical_isin} {record.trade_date}")

    if record.delivery_status == DeliveryStatus.DELIVERY_AVAILABLE:
        if record.deliv_qty is None or record.deliv_qty < 0:
            raise SchemaValidationError(f"DELIVERY_AVAILABLE requires deliv_qty >= 0 ({record.canonical_isin})")
        if record.deliv_per is None or not math.isfinite(record.deliv_per) or not (0.0 <= record.deliv_per <= 100.0):
            raise SchemaValidationError(f"DELIVERY_AVAILABLE requires 0 <= deliv_per <= 100 ({record.canonical_isin})")


def validate_missing_data_classification(
    classification: MissingDataClassification,
    *,
    evidence_source: Optional[str] = None,
    session_status: Optional[SessionStatus] = None,
) -> None:
    """
    Prevent silent fabrication of holidays or zero-trade sessions without evidence.
    """
    if classification == MissingDataClassification.EXCHANGE_HOLIDAY:
        if session_status is not None and session_status != SessionStatus.CONFIRMED_HOLIDAY:
            raise SourceDateValidationError(
                f"Cannot classify bar as EXCHANGE_HOLIDAY when session_status={session_status.value}"
            )
        if not evidence_source or not evidence_source.strip():
            raise SourceDateValidationError("EXCHANGE_HOLIDAY classification requires explicit evidence_source")

    if classification == MissingDataClassification.VERIFIED_ZERO_TRADE_OR_HALT:
        if not evidence_source or not evidence_source.strip():
            raise SourceDateValidationError(
                "VERIFIED_ZERO_TRADE_OR_HALT requires corroborating Bhavcopy vol=0 or halt circular evidence"
            )


def validate_circuit_band_record(record: CircuitBandRecord) -> None:
    """Enforce strict separation of EXPLICIT_NO_BAND vs MISSING_CIRCUIT_DATA vs FIXED_BAND."""
    parse_source_date(record.trade_date, field_name="trade_date")

    if record.canonical_isin is not None:
        validate_isin(record.canonical_isin)

    if record.band_kind == CircuitBandKind.EXPLICIT_NO_BAND:
        if not record.is_no_band or record.band_pct is not None:
            raise SchemaValidationError("EXPLICIT_NO_BAND requires is_no_band=True and band_pct=None")
    elif record.band_kind == CircuitBandKind.FIXED_BAND:
        if record.is_no_band or record.band_pct is None or not math.isfinite(record.band_pct) or record.band_pct <= 0.0 or record.band_pct > 100.0:
            raise SchemaValidationError(f"FIXED_BAND requires is_no_band=False and 0 < band_pct <= 100, got {record.band_pct}")
    elif record.band_kind in (
        CircuitBandKind.MISSING_CIRCUIT_DATA,
        CircuitBandKind.AMBIGUOUS_IDENTITY,
        CircuitBandKind.CORRUPTED_SOURCE,
    ):
        if record.is_no_band:
            raise SchemaValidationError(f"{record.band_kind.value} must never set is_no_band=True")

    if record.upper_limit is not None and (not math.isfinite(record.upper_limit) or record.upper_limit <= 0.0):
        raise SchemaValidationError(f"upper_limit must be finite and > 0, got {record.upper_limit}")
    if record.lower_limit is not None and (not math.isfinite(record.lower_limit) or record.lower_limit <= 0.0):
        raise SchemaValidationError(f"lower_limit must be finite and > 0, got {record.lower_limit}")
    if (
        record.upper_limit is not None
        and record.lower_limit is not None
        and record.upper_limit <= record.lower_limit
    ):
        raise SchemaValidationError(
            f"Inverted circuit limits: upper_limit ({record.upper_limit}) <= lower_limit ({record.lower_limit})"
        )


def validate_corporate_action_record(record: CorporateActionRecord) -> None:
    """Validate CA multipliers, cash dividend isolation, and mandatory manual review gates."""
    parse_source_date(record.ex_date, field_name="ex_date")
    if record.canonical_isin is not None:
        validate_isin(record.canonical_isin)

    if not math.isfinite(record.ratio_num) or record.ratio_num <= 0.0:
        raise SchemaValidationError(f"Corporate action ratio_num must be > 0, got {record.ratio_num}")
    if not math.isfinite(record.ratio_den) or record.ratio_den <= 0.0:
        raise SchemaValidationError(f"Corporate action ratio_den must be > 0, got {record.ratio_den}")
    if not math.isfinite(record.multiplier_k) or record.multiplier_k <= 0.0:
        raise SchemaValidationError(f"Corporate action multiplier_k must be > 0, got {record.multiplier_k}")
    if not math.isfinite(record.cash_dividend_inr) or record.cash_dividend_inr < 0.0:
        raise SchemaValidationError(f"cash_dividend_inr must be >= 0, got {record.cash_dividend_inr}")

    if record.action_type == CorporateActionType.CASH_DIVIDEND and record.multiplier_k != 1.0:
        raise SchemaValidationError("Ordinary CASH_DIVIDEND must preserve multiplier_k == 1.0")

    if record.identity_resolution_status != MappingResolutionStatus.RESOLVED:
        if record.canonical_isin is not None:
            raise SchemaValidationError("Non-RESOLVED CA identity must keep canonical_isin=None")
        if record.review_status not in (
            CAReviewStatus.PENDING_MANUAL_REVIEW,
            CAReviewStatus.SUPERSEDED,
            CAReviewStatus.REJECTED_DUPLICATE,
        ):
            raise SchemaValidationError(
                "Ambiguous or unresolved CA identity must remain PENDING_MANUAL_REVIEW (or SUPERSEDED/REJECTED_DUPLICATE)"
            )

    if record.review_status in (CAReviewStatus.SUPERSEDED, CAReviewStatus.REJECTED_DUPLICATE) and record.is_active:
        raise SchemaValidationError(f"CA record with review_status={record.review_status.value} must set is_active=False")

    if record.action_type in (CorporateActionType.DEMERGER, CorporateActionType.UNSUPPORTED_RESTRUCTURING):
        if record.parent_cost_alloc_pct is None and record.review_status == CAReviewStatus.PARSED_AUTO:
            raise SchemaValidationError(
                "Unresolved demerger/restructuring without verified cost allocation must remain PENDING_MANUAL_REVIEW"
            )


def validate_dividend_entitlement_record(record: DividendEntitlementRecord) -> None:
    """Validate 3-stage cash dividend accounting invariants (ex-date, record-date, payout)."""
    validate_isin(record.canonical_isin)
    parse_source_date(record.ex_date, field_name="ex_date")
    if record.cum_date is not None:
        parse_source_date(record.cum_date, field_name="cum_date")
    if record.record_date is not None:
        parse_source_date(record.record_date, field_name="record_date")
    if record.payout_date is not None:
        parse_source_date(record.payout_date, field_name="payout_date")

    if record.cum_date_settled_shares < 0.0 or not math.isfinite(record.cum_date_settled_shares):
        raise SchemaValidationError(f"Invalid cum_date_settled_shares: {record.cum_date_settled_shares}")
    if record.record_date_entitled_shares < 0.0 or not math.isfinite(record.record_date_entitled_shares):
        raise SchemaValidationError(f"Invalid record_date_entitled_shares: {record.record_date_entitled_shares}")
    if record.dividend_per_share_inr < 0.0 or not math.isfinite(record.dividend_per_share_inr):
        raise SchemaValidationError(f"Invalid dividend_per_share_inr: {record.dividend_per_share_inr}")
    if record.gross_cash_entitlement_inr < 0.0 or not math.isfinite(record.gross_cash_entitlement_inr):
        raise SchemaValidationError(f"Invalid gross_cash_entitlement_inr: {record.gross_cash_entitlement_inr}")
    if record.settled_cash_inr < 0.0 or not math.isfinite(record.settled_cash_inr):
        raise SchemaValidationError(f"Invalid settled_cash_inr: {record.settled_cash_inr}")
    if not record.ex_date_eligible and (record.record_date_entitled_shares > 0.0 or record.gross_cash_entitlement_inr > 0.0):
        raise SchemaValidationError("Non-ex-date-eligible record cannot carry positive record entitlement or cash")
    if record.settlement_status != DividendSettlementStatus.SETTLED_CASH and record.settled_cash_inr > 0.0:
        raise SchemaValidationError(
            f"Non-settled dividend status {record.settlement_status.value} must keep settled_cash_inr == 0.0"
        )
