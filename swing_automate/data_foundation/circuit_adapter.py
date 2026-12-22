"""Phase 4 — Frozen M4/M5 Gate 10 Replay Adapter for Historical Circuit Bands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from swing_automate.data_foundation.models import (
    CircuitBandKind,
    CircuitBandRecord,
    MappingResolutionStatus,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import parse_source_date, validate_isin
from swing_automate.scoring_engine.circuit_filter import CircuitFilter
from swing_automate.scoring_engine.config import ScoringConfig
from swing_automate.scoring_engine.models import (
    CircuitBandContract,
    CircuitBandUnit,
    GateResult,
)

STRICT_FROZEN_M4 = "STRICT_FROZEN_M4"
MAPPED_NO_BAND_100PCT = "MAPPED_NO_BAND_100PCT"
_VALID_NO_BAND_POLICIES = {STRICT_FROZEN_M4, MAPPED_NO_BAND_100PCT}


@dataclass(frozen=True)
class Gate10AdapterResult:
    """Traceable evaluation of Gate 10 via frozen M4/M5 `CircuitFilter.evaluate`."""

    canonical_isin: Optional[str]
    symbol: str
    series: str
    eval_date: str
    gate_result: GateResult
    active_band_pct: Optional[float]
    diagnostic_code: str
    historical_band_kind: str
    contract: CircuitBandContract
    no_band_policy: str
    limitation_note: Optional[str] = None


class HistoricalCircuitGateAdapter:
    """
    Non-invasive historical adapter feeding `daily_circuit_bands` into frozen `CircuitFilter`.

    Strict design guarantees:
    - Does NOT modify frozen M4/M5 `CircuitFilter`, thresholds (`<= 5%` narrow fail,
      `>= 10%` wide pass), or scoring/risk behavior.
    - Enforces exact historical `eval_date` matching.
    - Missing records, unresolved identities, ambiguous identities, and conflicting/corrupted
      records fail closed under `enforce_circuit_replay=True`.

    Documented Unavoidable Frozen-Filter Limitation (`No Band`):
    - NSE `sec_list_{DDMMYYYY}.csv` designates F&O/uncapped securities with `'Band = No Band'`.
    - Frozen `CircuitFilter.evaluate` (`swing_automate/scoring_engine/circuit_filter.py`) accepts
      only numeric `circuit_band_pct > 0` or `upper/lower_circuit_limit` and returns
      `GateResult.FAILED ("CIRCUIT_STATUS_DATA_CONTRADICTION")` if `status="AVAILABLE_VALID"`
      and numeric band fields are `None`.
    - Accordingly:
      * `no_band_policy="STRICT_FROZEN_M4"` (default) preserves frozen `CircuitFilter` contract
        behavior verbatim (`circuit_band_pct=None, status="AVAILABLE_VALID"`).
      * `no_band_policy="MAPPED_NO_BAND_100PCT"` opt-in maps confirmed `EXPLICIT_NO_BAND`
        records (`is_no_band=True` — NEVER missing records) to `circuit_band_pct=100.0`
        (`PERCENTAGE_POINTS`) so uncapped `No Band` securities pass Gate 10 (>= 10%).
    """

    def __init__(
        self,
        repo: HistoricalFoundationRepository,
        *,
        no_band_policy: str = STRICT_FROZEN_M4,
    ) -> None:
        if no_band_policy not in _VALID_NO_BAND_POLICIES:
            raise ValueError(
                f"Unsupported no_band_policy={no_band_policy!r}; expected one of {sorted(_VALID_NO_BAND_POLICIES)}"
            )
        self.repo = repo
        self.no_band_policy = no_band_policy

    def build_contract_for_isin(
        self,
        canonical_isin: str,
        eval_date: date | str,
        *,
        series: str = "EQ",
        symbol_override: Optional[str] = None,
    ) -> tuple[CircuitBandContract, str, Optional[str]]:
        """
        Resolve historical `daily_circuit_bands` row for `(canonical_isin, series, eval_date)`
        and translate it into a frozen `CircuitBandContract`.

        Returns `(contract, historical_band_kind, limitation_note)`.
        """
        canon = validate_isin(canonical_isin)
        eval_dt = parse_source_date(eval_date, field_name="eval_date")
        clean_series = series.strip().upper()
        rec: Optional[CircuitBandRecord] = self.repo.get_circuit_band_record(
            canon, eval_dt.isoformat(), series=clean_series
        )

        sym_label = symbol_override or (rec.symbol_at_date if rec is not None else canon)
        if rec is None:
            return (
                CircuitBandContract(
                    symbol=sym_label,
                    trading_date=eval_dt,
                    status="UNAVAILABLE_OR_UNKNOWN",
                    source="NSE_SEC_LIST_HISTORICAL",
                    diagnostic_code="CIRCUIT_RECORD_MISSING_FAIL_CLOSED",
                ),
                CircuitBandKind.MISSING_CIRCUIT_DATA.value,
                None,
            )

        if rec.identity_resolution_status != MappingResolutionStatus.RESOLVED or not rec.canonical_isin:
            return (
                CircuitBandContract(
                    symbol=sym_label,
                    trading_date=eval_dt,
                    status="UNAVAILABLE_OR_UNKNOWN",
                    source="NSE_SEC_LIST_HISTORICAL",
                    diagnostic_code="CIRCUIT_IDENTITY_UNRESOLVED_OR_AMBIGUOUS",
                ),
                rec.band_kind.value,
                None,
            )

        if rec.band_kind == CircuitBandKind.AMBIGUOUS_IDENTITY:
            return (
                CircuitBandContract(
                    symbol=sym_label,
                    trading_date=eval_dt,
                    status="UNAVAILABLE_OR_UNKNOWN",
                    source="NSE_SEC_LIST_HISTORICAL",
                    diagnostic_code="CIRCUIT_AMBIGUOUS_IDENTITY",
                ),
                rec.band_kind.value,
                None,
            )

        if rec.band_kind == CircuitBandKind.CORRUPTED_SOURCE or rec.source_status in (
            "CORRUPTED",
            "CORRUPTED_LIMITS",
            "CONFLICTING_BAND_EVIDENCE",
        ):
            return (
                CircuitBandContract(
                    symbol=sym_label,
                    trading_date=eval_dt,
                    status="CORRUPTED_LIMITS",
                    source="NSE_SEC_LIST_HISTORICAL",
                    diagnostic_code=rec.source_status,
                ),
                rec.band_kind.value,
                None,
            )

        if rec.band_kind == CircuitBandKind.MISSING_CIRCUIT_DATA:
            return (
                CircuitBandContract(
                    symbol=sym_label,
                    trading_date=eval_dt,
                    status="UNAVAILABLE_OR_UNKNOWN",
                    source="NSE_SEC_LIST_HISTORICAL",
                    diagnostic_code=rec.source_status,
                ),
                rec.band_kind.value,
                None,
            )

        if rec.band_kind == CircuitBandKind.EXPLICIT_NO_BAND:
            if not rec.is_no_band or rec.band_pct is not None:
                return (
                    CircuitBandContract(
                        symbol=sym_label,
                        trading_date=eval_dt,
                        status="CORRUPTED_LIMITS",
                        source="NSE_SEC_LIST_HISTORICAL",
                        diagnostic_code="CIRCUIT_NO_BAND_INVARIANT_VIOLATED",
                    ),
                    CircuitBandKind.CORRUPTED_SOURCE.value,
                    None,
                )
            if self.no_band_policy == MAPPED_NO_BAND_100PCT:
                return (
                    CircuitBandContract(
                        symbol=sym_label,
                        trading_date=eval_dt,
                        circuit_band_pct=100.0,
                        circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
                        status="AVAILABLE_VALID",
                        source="NSE_SEC_LIST_HISTORICAL_NO_BAND",
                        diagnostic_code="CIRCUIT_EXPLICIT_NO_BAND_MAPPED_100PCT",
                    ),
                    CircuitBandKind.EXPLICIT_NO_BAND.value,
                    "Confirmed EXPLICIT_NO_BAND mapped to 100.0% under MAPPED_NO_BAND_100PCT policy.",
                )
            return (
                CircuitBandContract(
                    symbol=sym_label,
                    trading_date=eval_dt,
                    circuit_band_pct=None,
                    status="AVAILABLE_VALID",
                    source="NSE_SEC_LIST_HISTORICAL_NO_BAND",
                    diagnostic_code="CIRCUIT_EXPLICIT_NO_BAND",
                ),
                CircuitBandKind.EXPLICIT_NO_BAND.value,
                (
                    "Frozen M4 CircuitFilter lacks explicit No Band support and rejects "
                    "AVAILABLE_VALID with pct=None via CIRCUIT_STATUS_DATA_CONTRADICTION."
                ),
            )

        # FIXED_BAND
        return (
            CircuitBandContract(
                symbol=sym_label,
                trading_date=eval_dt,
                circuit_band_pct=rec.band_pct,
                circuit_band_pct_unit=CircuitBandUnit.PERCENTAGE_POINTS,
                upper_circuit_limit=rec.upper_limit,
                lower_circuit_limit=rec.lower_limit,
                status="AVAILABLE_VALID",
                source="NSE_SEC_LIST_HISTORICAL",
            ),
            CircuitBandKind.FIXED_BAND.value,
            None,
        )

    def evaluate_gate10_for_isin(
        self,
        canonical_isin: str,
        eval_date: date | str,
        *,
        series: str = "EQ",
        symbol_override: Optional[str] = None,
        enforce_circuit_replay: bool = True,
        scoring_config: Optional[ScoringConfig] = None,
    ) -> Gate10AdapterResult:
        """Evaluate Gate 10 using frozen `CircuitFilter.evaluate` on historical `eval_date`."""
        canon = validate_isin(canonical_isin)
        eval_dt = parse_source_date(eval_date, field_name="eval_date")
        clean_series = series.strip().upper()
        contract, band_kind, limitation = self.build_contract_for_isin(
            canon, eval_dt, series=clean_series, symbol_override=symbol_override
        )
        gate_res, active_band, diag = CircuitFilter.evaluate(
            contract=contract,
            eval_date=eval_dt,
            is_replay=True,
            enforce_circuit_replay=enforce_circuit_replay,
            config=scoring_config,
        )
        return Gate10AdapterResult(
            canonical_isin=canon,
            symbol=contract.symbol or canon,
            series=clean_series,
            eval_date=eval_dt.isoformat(),
            gate_result=gate_res,
            active_band_pct=active_band,
            diagnostic_code=diag,
            historical_band_kind=band_kind,
            contract=contract,
            no_band_policy=self.no_band_policy,
            limitation_note=limitation,
        )

    def evaluate_gate10_for_symbol(
        self,
        symbol: str,
        eval_date: date | str,
        *,
        series: str = "EQ",
        enforce_circuit_replay: bool = True,
        scoring_config: Optional[ScoringConfig] = None,
    ) -> Gate10AdapterResult:
        """
        Resolve `(symbol, series, eval_date)` via Phase 1 `IdentityResolver` and evaluate Gate 10.

        Unresolved or ambiguous historical symbols fail closed immediately.
        """
        clean_sym = symbol.strip().upper()
        clean_ser = series.strip().upper()
        eval_dt = parse_source_date(eval_date, field_name="eval_date")
        res = self.repo.identity.resolve_symbol(clean_sym, clean_ser, eval_dt.isoformat())

        if res.status != MappingResolutionStatus.RESOLVED or not res.canonical_isin:
            kind = (
                CircuitBandKind.AMBIGUOUS_IDENTITY.value
                if res.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW
                else "UNRESOLVED_IDENTITY"
            )
            contract = CircuitBandContract(
                symbol=clean_sym,
                trading_date=eval_dt,
                status="UNAVAILABLE_OR_UNKNOWN",
                source="NSE_SEC_LIST_HISTORICAL",
                diagnostic_code=f"SYMBOL_RESOLUTION_{res.status.value}",
            )
            gate_res, active_band, diag = CircuitFilter.evaluate(
                contract=contract,
                eval_date=eval_dt,
                is_replay=True,
                enforce_circuit_replay=enforce_circuit_replay,
                config=scoring_config,
            )
            return Gate10AdapterResult(
                canonical_isin=None,
                symbol=clean_sym,
                series=clean_ser,
                eval_date=eval_dt.isoformat(),
                gate_result=gate_res,
                active_band_pct=active_band,
                diagnostic_code=diag,
                historical_band_kind=kind,
                contract=contract,
                no_band_policy=self.no_band_policy,
            )

        return self.evaluate_gate10_for_isin(
            res.canonical_isin,
            eval_dt,
            series=clean_ser,
            symbol_override=clean_sym,
            enforce_circuit_replay=enforce_circuit_replay,
            scoring_config=scoring_config,
        )

