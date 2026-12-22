"""Phase 3 — NSE Corporate Actions Ingestion, Identity Reconciliation & Event Classification."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import re
import sqlite3
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
import uuid

import requests

from swing_automate.data_foundation.config import DEFAULT_HTTP_ACCEPT_ENCODING
from swing_automate.data_foundation.models import (
    ArtifactIngestionStatus,
    CAReconciliationMethod,
    CAReviewStatus,
    CorporateActionRecord,
    CorporateActionSourceLedgerRecord,
    CorporateActionType,
    IdentityExceptionRecord,
    MappingResolutionStatus,
    SourceName,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import (
    parse_source_date,
    validate_isin,
    validate_schema,
)

NSE_CA_ENDPOINT = "https://www.nseindia.com/api/corporates-corporateActions"

_FACE_VAL_RE = re.compile(
    r"from\s+(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?)\s*/?-?\s*(?:per\s+sh(?:are)?)?\s*to\s+(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_BONUS_RATIO_RE = re.compile(r"\bbonus\s*[-:]?\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_RIGHTS_RATIO_RE = re.compile(r"\brights?(?:\s+issue)?\s*[-:]?\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_DIV_WORD_RE = re.compile(r"(?:\bdivi?dend\b|meetingdividend)", re.IGNORECASE)
_DIV_RS_RE = re.compile(r"(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?)", re.IGNORECASE)

_EMPTY_DATE_TOKENS = {"", "-", "--", "NA", "N/A", "NULL", "NONE"}
_STOP_WORDS = {
    "LIMITED",
    "LTD",
    "INDIA",
    "PRIVATE",
    "PVT",
    "AND",
    "THE",
    "OF",
    "CO",
    "COMPANY",
    "CORP",
    "CORPORATION",
    "INC",
}


@dataclass(frozen=True)
class ParsedCorporateActionTerms:
    """Deterministic classification & quantitative parameters extracted from official CA text."""

    action_type: CorporateActionType
    ratio_num: float
    ratio_den: float
    multiplier_k: float
    cash_dividend_inr: float
    is_extraordinary_adj: bool
    review_status: CAReviewStatus
    manual_review_reason: Optional[str] = None


def _clean_opt_date(raw: Any, *, field_name: str) -> Optional[str]:
    if raw is None:
        return None
    text = str(raw).strip()
    if text.upper() in _EMPTY_DATE_TOKENS:
        return None
    return parse_source_date(text, field_name=field_name).isoformat()


def _normalize_name_tokens(name: str) -> Tuple[str, ...]:
    cleaned = re.sub(r"[^A-Z0-9\s]", " ", name.upper())
    tokens = [t for t in cleaned.split() if t and t not in _STOP_WORDS]
    return tuple(tokens)


def _are_company_names_compatible(
    *,
    ca_comp_name: str,
    sm_company_name: str,
    sm_current_symbol: str,
    ca_symbol: str,
) -> bool:
    """
    Corroborate CA `comp` against `security_master` without using any ISIN prefix matching.

    Pre-UDiFF Bhavcopies omit company names so extinct pre-2024 companies (e.g., `HDFC`)
    store `company_name == current_symbol`. In that case, acronym/symbol compatibility
    or exact symbol continuity is validated safely against `comp`.
    """
    ca_tokens = set(_normalize_name_tokens(ca_comp_name))
    sm_tokens = set(_normalize_name_tokens(sm_company_name))

    if sm_company_name.strip().upper() == sm_current_symbol.strip().upper():
        # Placeholder company_name from pre-UDiFF Bhavcopy: allow if symbol matches or acronym matches
        if ca_symbol.strip().upper() == sm_current_symbol.strip().upper():
            return True
        if not ca_tokens:
            return True
        initials = "".join(t[0] for t in _normalize_name_tokens(ca_comp_name) if t)
        return sm_current_symbol.strip().upper() in initials or sm_current_symbol.strip().upper() in ca_tokens

    if not ca_tokens or not sm_tokens:
        return ca_symbol.strip().upper() == sm_current_symbol.strip().upper()

    if ca_tokens & sm_tokens:
        return True

    # Prefix overlap for abbreviated forms like "FINANCE" vs "FIN", "TECHNOLOGIES" vs "TECH"
    for a in ca_tokens:
        for b in sm_tokens:
            if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
                return True
    return False


def classify_nse_ca_subject(subject: str, face_val: Optional[str] = None) -> ParsedCorporateActionTerms:
    """
    Classify NSE Corporate Actions `subject` text and derive verified adjustment factors.

    Strict invariants:
    - Split (`FV_old > FV_new > 0`): `k = FV_old / FV_new`.
    - Reverse Split / Consolidation (`0 < FV_old < FV_new`): `k = FV_old / FV_new < 1`.
    - Bonus `X:Y` (ordinary equity shares): `k = (X + Y) / Y`.
    - Cash Dividend (`CASH_DIVIDEND`): `k = 1.0` strictly; no OHLC or share adjustment.
    - NCRPS bonus arrangements, Demergers, Capital Reductions, Rights, Mergers,
      and unparseable events NEVER invent ratios and stay `PENDING_MANUAL_REVIEW`.
    """
    subj = (subject or "").strip()
    lower = subj.lower()
    if not subj:
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.OTHER,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason="Empty corporate-action subject",
        )

    # 1. Explicit restructuring / demerger / NCRPS arrangement / merger / capital reduction gates
    if "demerger" in lower or "spin off" in lower or "spin-off" in lower:
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.DEMERGER,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason="Demerger lacks machine-readable parent/child cost allocation ratio",
        )

    if "capital reduction" in lower or "reduction of capital" in lower:
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.CAPITAL_REDUCTION,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason="Capital reduction requires circular/NCLT terms manual verification",
        )

    if (
        "ncrps" in lower
        or "preference share" in lower
        or "scheme of arrangement" in lower
        or "amalgamation" in lower
        or "merger" in lower
    ):
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.UNSUPPORTED_RESTRUCTURING,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason="Restructuring / NCRPS scheme requires manual verification",
        )

    has_split_kw = "split" in lower or "sub-division" in lower or "sub division" in lower
    has_consol_kw = "consolidation" in lower or "reverse split" in lower
    has_bonus_kw = bool(re.search(r"\bbonus\b", lower))
    has_rights_kw = bool(re.search(r"\brights?\b", lower))
    has_div_kw = bool(_DIV_WORD_RE.search(lower))

    # Ambiguous compound text combining structural categories in a single string
    if (has_split_kw or has_consol_kw) and (has_bonus_kw or has_rights_kw or has_div_kw):
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.UNSUPPORTED_RESTRUCTURING,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason=f"Compound structural action requires manual decomposition: {subj!r}",
        )

    # 2. Reverse split / consolidation
    if has_consol_kw:
        m = _FACE_VAL_RE.search(subj)
        if m:
            fv_old = float(m.group(1))
            fv_new = float(m.group(2))
            if 0.0 < fv_old < fv_new:
                return ParsedCorporateActionTerms(
                    action_type=CorporateActionType.REVERSE_SPLIT,
                    ratio_num=fv_old,
                    ratio_den=fv_new,
                    multiplier_k=fv_old / fv_new,
                    cash_dividend_inr=0.0,
                    is_extraordinary_adj=False,
                    review_status=CAReviewStatus.PARSED_AUTO,
                )
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.REVERSE_SPLIT,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason=f"Unparseable or invalid consolidation face values: {subj!r}",
        )

    # 3. Forward stock split / sub-division
    if has_split_kw:
        m = _FACE_VAL_RE.search(subj)
        if m:
            fv_old = float(m.group(1))
            fv_new = float(m.group(2))
            if fv_old > fv_new > 0.0:
                return ParsedCorporateActionTerms(
                    action_type=CorporateActionType.SPLIT,
                    ratio_num=fv_old,
                    ratio_den=fv_new,
                    multiplier_k=fv_old / fv_new,
                    cash_dividend_inr=0.0,
                    is_extraordinary_adj=False,
                    review_status=CAReviewStatus.PARSED_AUTO,
                )
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.SPLIT,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason=f"Unparseable or invalid split face values: {subj!r}",
        )

    # 4. Bonus issue (X:Y -> (X + Y) / Y)
    if has_bonus_kw and not has_rights_kw and not has_div_kw:
        m = _BONUS_RATIO_RE.search(subj)
        if m:
            x = float(m.group(1))
            y = float(m.group(2))
            if x > 0.0 and y > 0.0:
                return ParsedCorporateActionTerms(
                    action_type=CorporateActionType.BONUS,
                    ratio_num=x,
                    ratio_den=y,
                    multiplier_k=(x + y) / y,
                    cash_dividend_inr=0.0,
                    is_extraordinary_adj=False,
                    review_status=CAReviewStatus.PARSED_AUTO,
                )
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.BONUS,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason=f"Unparseable bonus ratio: {subj!r}",
        )

    # 5. Rights issue (always requires verified cum-date price & subscription audit)
    if has_rights_kw:
        m = _RIGHTS_RATIO_RE.search(subj)
        r_num = float(m.group(1)) if m and float(m.group(1)) > 0 else 1.0
        r_den = float(m.group(2)) if m and float(m.group(2)) > 0 else 1.0
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.RIGHTS,
            ratio_num=r_num,
            ratio_den=r_den,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason="Rights issue TERP factor depends on cum-date close & subscription verification",
        )

    # 6. Composite REIT / InvIT distributions (mix of dividend / interest / return of capital)
    if "distribution" in lower or "return of capital" in lower or "principal payment" in lower:
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.OTHER,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason=f"Composite distribution / return of capital requires manual breakdown: {subj!r}",
        )

    # 7. Cash Dividend (supports ordinary, interim, special, combined AGM/Dividend + compound Dividend/Special Dividend)
    if has_div_kw:
        # Extract all rupee amounts across segments mentioning dividend
        segments = [seg.strip() for seg in re.split(r"[/&]", subj) if seg.strip()]
        div_amounts: List[float] = []
        for seg in segments:
            if _DIV_WORD_RE.search(seg.lower()):
                for num_str in _DIV_RS_RE.findall(seg):
                    val = float(num_str)
                    if val >= 0.0:
                        div_amounts.append(val)
        if div_amounts:
            total_div = round(sum(div_amounts), 6)
            return ParsedCorporateActionTerms(
                action_type=CorporateActionType.CASH_DIVIDEND,
                ratio_num=1.0,
                ratio_den=1.0,
                multiplier_k=1.0,
                cash_dividend_inr=total_div,
                is_extraordinary_adj=("special" in lower),
                review_status=CAReviewStatus.PARSED_AUTO,
            )
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.CASH_DIVIDEND,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=("special" in lower),
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason=f"Missing or non-rupee cash dividend amount (faceVal={face_val!r}): {subj!r}",
        )

    # 8. Buyback (price/share impact requires tender/open-market offer verification)
    if "buyback" in lower or "buy back" in lower or "buy-back" in lower:
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.OTHER,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
            manual_review_reason="Buyback event flagged for manual offer-type verification",
        )

    # 9. Pure informational events (AGM, EOGM, Book Closure, Interest Payment, Redemption)
    if (
        "annual general meeting" in lower
        or "agm" in lower
        or "extra" in lower
        or "egm" in lower
        or "book closure" in lower
        or "postal ballot" in lower
        or "board meeting" in lower
    ):
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.AGM_INFO,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PARSED_AUTO,
        )

    if "interest" in lower or "redemption" in lower or "nterest" in lower:
        return ParsedCorporateActionTerms(
            action_type=CorporateActionType.OTHER,
            ratio_num=1.0,
            ratio_den=1.0,
            multiplier_k=1.0,
            cash_dividend_inr=0.0,
            is_extraordinary_adj=False,
            review_status=CAReviewStatus.PARSED_AUTO,
        )

    return ParsedCorporateActionTerms(
        action_type=CorporateActionType.OTHER,
        ratio_num=1.0,
        ratio_den=1.0,
        multiplier_k=1.0,
        cash_dividend_inr=0.0,
        is_extraordinary_adj=False,
        review_status=CAReviewStatus.PENDING_MANUAL_REVIEW,
        manual_review_reason=f"Unclassified corporate-action subject: {subj!r}",
    )


@dataclass(frozen=True)
class ReconciledCAIdentity:
    canonical_isin: Optional[str]
    resolved_symbol_at_ex: Optional[str]
    identity_resolution_status: MappingResolutionStatus
    reconciliation_method: CAReconciliationMethod
    note: str


class CorporateActionReconciler:
    """
    Effective-dated corporate-action identity reconciliation without ISIN-prefix guessing.

    Reconciles reported `(isin, symbol, series, comp, ex_date)` using:
    1. Explicit `isin_lineage` / exact `security_master.canonical_isin` (`IdentityResolver.resolve_isin`)
       plus time-bounded `symbol_history` lookup to recover historical `resolved_symbol_at_ex`
       (handling retroactive symbol renames such as `LTI -> LTIM -> LTM`).
    2. Effective-dated `IdentityResolver.resolve_symbol(symbol, series, ex_date)` corroborated by
       company-name/symbol compatibility and Bhavcopy span (resolving stale ISINs such as
       `HDFCBANK INE040A01018 -> INE040A01034` and `HDFC INE001A01028 -> INE001A01036` without
       ever matching ISIN prefixes).
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def _lookup_symbol_at_ex(
        self,
        *,
        canonical_isin: str,
        series: str,
        ex_date_iso: str,
        conn: sqlite3.Connection,
    ) -> Optional[str]:
        row = conn.execute(
            """
            SELECT symbol FROM symbol_history
             WHERE canonical_isin = ?
               AND series = ?
               AND effective_from <= ?
               AND (effective_to IS NULL OR ? < effective_to)
             ORDER BY effective_from DESC
             LIMIT 1
            """,
            (canonical_isin, series, ex_date_iso, ex_date_iso),
        ).fetchone()
        if row is not None:
            return str(row["symbol"])
        fallback = conn.execute(
            """
            SELECT symbol FROM symbol_history
             WHERE canonical_isin = ?
               AND effective_from <= ?
               AND (effective_to IS NULL OR ? < effective_to)
             ORDER BY CASE WHEN series = 'EQ' THEN 0 ELSE 1 END, effective_from DESC
             LIMIT 1
            """,
            (canonical_isin, ex_date_iso, ex_date_iso),
        ).fetchone()
        return str(fallback["symbol"]) if fallback is not None else None

    def reconcile(
        self,
        *,
        raw_isin: str,
        raw_symbol: str,
        raw_series: str,
        comp_name: str,
        ex_date: date | str,
        conn: Optional[sqlite3.Connection] = None,
    ) -> ReconciledCAIdentity:
        ex_iso = parse_source_date(ex_date, field_name="ex_date").isoformat()
        clean_sym = raw_symbol.strip().upper()
        clean_ser = (raw_series or "EQ").strip().upper() or "EQ"

        try:
            clean_isin = validate_isin(raw_isin)
        except Exception as exc:
            return ReconciledCAIdentity(
                canonical_isin=None,
                resolved_symbol_at_ex=None,
                identity_resolution_status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
                reconciliation_method=CAReconciliationMethod.UNRESOLVED,
                note=f"Invalid raw ISIN {raw_isin!r}: {exc}",
            )

        def _run(active_conn: sqlite3.Connection) -> ReconciledCAIdentity:
            isin_res = self.repo.identity.resolve_isin(clean_isin, ex_iso, conn=active_conn)
            if isin_res.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW:
                return ReconciledCAIdentity(
                    canonical_isin=None,
                    resolved_symbol_at_ex=None,
                    identity_resolution_status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
                    reconciliation_method=CAReconciliationMethod.AMBIGUOUS,
                    note=isin_res.reason,
                )
            if isin_res.status == MappingResolutionStatus.RESOLVED and isin_res.canonical_isin:
                canon = isin_res.canonical_isin
                sym_at_ex = self._lookup_symbol_at_ex(
                    canonical_isin=canon,
                    series=clean_ser,
                    ex_date_iso=ex_iso,
                    conn=active_conn,
                )
                method = (
                    CAReconciliationMethod.EXPLICIT_ISIN_LINEAGE
                    if isin_res.matched_lineage_ids
                    else CAReconciliationMethod.EXACT_ISIN
                )
                return ReconciledCAIdentity(
                    canonical_isin=canon,
                    resolved_symbol_at_ex=sym_at_ex or clean_sym,
                    identity_resolution_status=MappingResolutionStatus.RESOLVED,
                    reconciliation_method=method,
                    note=isin_res.reason,
                )

            # Fallback: effective-dated symbol_history + company corroboration (NEVER prefix matching)
            sym_res = self.repo.identity.resolve_symbol(clean_sym, clean_ser, ex_iso, conn=active_conn)
            if sym_res.status == MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW:
                # Only try series-agnostic lookup if it yields a single unique ISIN
                sym_res_any = self.repo.identity.resolve_symbol(clean_sym, None, ex_iso, conn=active_conn)
                if sym_res_any.status != MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW:
                    sym_res = sym_res_any

            if sym_res.status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW:
                return ReconciledCAIdentity(
                    canonical_isin=None,
                    resolved_symbol_at_ex=None,
                    identity_resolution_status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
                    reconciliation_method=CAReconciliationMethod.AMBIGUOUS,
                    note=sym_res.reason,
                )

            if sym_res.status == MappingResolutionStatus.RESOLVED and sym_res.canonical_isin:
                cand = sym_res.canonical_isin
                sm = active_conn.execute(
                    "SELECT canonical_isin, current_symbol, company_name, first_seen_bhav_date, last_seen_bhav_date "
                    "FROM security_master WHERE canonical_isin = ?",
                    (cand,),
                ).fetchone()
                if sm is None:
                    return ReconciledCAIdentity(
                        canonical_isin=None,
                        resolved_symbol_at_ex=None,
                        identity_resolution_status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
                        reconciliation_method=CAReconciliationMethod.UNRESOLVED,
                        note=f"symbol_history target {cand} absent from security_master",
                    )
                if not _are_company_names_compatible(
                    ca_comp_name=comp_name,
                    sm_company_name=str(sm["company_name"]),
                    sm_current_symbol=str(sm["current_symbol"]),
                    ca_symbol=clean_sym,
                ):
                    return ReconciledCAIdentity(
                        canonical_isin=None,
                        resolved_symbol_at_ex=None,
                        identity_resolution_status=MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW,
                        reconciliation_method=CAReconciliationMethod.AMBIGUOUS,
                        note=(
                            f"Symbol {clean_sym} resolved to {cand} ({sm['company_name']!r}) on {ex_iso}, "
                            f"but company name {comp_name!r} failed compatibility check"
                        ),
                    )
                sym_at_ex = self._lookup_symbol_at_ex(
                    canonical_isin=cand,
                    series=clean_ser,
                    ex_date_iso=ex_iso,
                    conn=active_conn,
                )
                return ReconciledCAIdentity(
                    canonical_isin=cand,
                    resolved_symbol_at_ex=sym_at_ex or clean_sym,
                    identity_resolution_status=MappingResolutionStatus.RESOLVED,
                    reconciliation_method=CAReconciliationMethod.SYMBOL_HISTORY_EX_DATE_CORROBORATED,
                    note=(
                        f"Reconciled stale/alias reported ISIN {clean_isin} via effective-dated "
                        f"symbol_history({clean_sym},{clean_ser},{ex_iso}) -> {cand}"
                    ),
                )

            return ReconciledCAIdentity(
                canonical_isin=None,
                resolved_symbol_at_ex=None,
                identity_resolution_status=MappingResolutionStatus.UNRESOLVED_PENDING_REVIEW,
                reconciliation_method=CAReconciliationMethod.UNRESOLVED,
                note=f"Unresolved ISIN {clean_isin} and no active symbol_history for ({clean_sym},{clean_ser}) on {ex_iso}",
            )

        if conn is not None:
            return _run(conn)
        with self.repo.db.connect() as owned_conn:
            return _run(owned_conn)


@dataclass(frozen=True)
class CAIngestResult:
    artifact_id: str
    logical_date: str
    was_duplicate: bool
    total_source_rows: int
    inserted_events: int
    skipped_unchanged_events: int
    revised_superseded_events: int
    duplicate_within_source_rejected: int
    unresolved_identity_events: int
    ambiguous_identity_events: int
    pending_manual_review_events: int


class NseCorporateActionsHttpFetcher:
    """HTTP client for NSE Corporate Actions JSON API enforcing `Accept-Encoding: gzip, deflate`."""

    def __init__(
        self,
        *,
        request_delay_seconds: float = 0.5,
        timeout_seconds: float = 30.0,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.request_delay_seconds = max(0.0, float(request_delay_seconds))
        self.timeout_seconds = float(timeout_seconds)
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": DEFAULT_HTTP_ACCEPT_ENCODING,
            }
        )
        self._warmed_up = False

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def _warmup_session(self) -> None:
        if self._warmed_up:
            return
        self._session.get("https://www.nseindia.com", timeout=self.timeout_seconds)
        time.sleep(self.request_delay_seconds)
        self._session.get(
            "https://www.nseindia.com/companies-listing/corporate-filings-actions",
            timeout=self.timeout_seconds,
        )
        time.sleep(self.request_delay_seconds)
        self._warmed_up = True

    def fetch_range(
        self,
        from_date: date | str,
        to_date: date | str,
        *,
        index: str = "equities",
    ) -> Tuple[str, int, bytes]:
        """Download NSE Corporate Actions JSON slice for `[from_date, to_date]` (`DD-MM-YYYY`)."""
        f_dt = parse_source_date(from_date, field_name="from_date")
        t_dt = parse_source_date(to_date, field_name="to_date")
        if t_dt < f_dt:
            raise ValueError(f"to_date {t_dt} precedes from_date {f_dt}")
        self._warmup_session()
        url = (
            f"{NSE_CA_ENDPOINT}?index={index}"
            f"&from_date={f_dt.strftime('%d-%m-%Y')}&to_date={t_dt.strftime('%d-%m-%Y')}"
        )
        resp = self._session.get(
            url,
            headers={"Referer": "https://www.nseindia.com/companies-listing/corporate-filings-actions"},
            timeout=self.timeout_seconds,
        )
        resp.raise_for_status()
        time.sleep(self.request_delay_seconds)
        return url, resp.status_code, resp.content


class CorporateActionsIngestor:
    """
    Idempotent Phase 3 Corporate Actions ingestor with immutable artifact storage,
    reconciliation ledger, multi-event sequencing, and explicit revision/supersession tracking.
    """

    PARSER_VERSION = "phase3_ca_v1"

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo
        self.reconciler = CorporateActionReconciler(repo)

    @staticmethod
    def _terms_signature(rec: CorporateActionRecord) -> Tuple[Any, ...]:
        return (
            rec.canonical_isin,
            rec.raw_isin_reported,
            rec.ex_date,
            rec.action_type.value,
            rec.seq,
            rec.symbol_at_ex,
            rec.series_at_ex,
            rec.cum_date,
            rec.record_date,
            rec.bc_start_date,
            rec.bc_end_date,
            rec.payout_date,
            round(rec.ratio_num, 8),
            round(rec.ratio_den, 8),
            round(rec.multiplier_k, 8),
            round(rec.cash_dividend_inr, 6),
            rec.is_extraordinary_adj,
            rec.parent_cost_alloc_pct,
            rec.resulting_isin,
            rec.purpose_raw,
            rec.review_status.value,
            rec.identity_resolution_status.value,
        )

    def _previous_trading_day(self, ex_iso: str, conn: sqlite3.Connection) -> Optional[str]:
        row = conn.execute(
            """
            SELECT session_date FROM trading_calendar
             WHERE session_date < ?
               AND is_trading_day = 1
               AND session_status IN ('CONFIRMED_TRADING', 'EXCEPTIONAL_TRADING')
             ORDER BY session_date DESC
             LIMIT 1
            """,
            (ex_iso,),
        ).fetchone()
        return str(row["session_date"]) if row is not None else None

    def ingest_corporate_actions_bytes(
        self,
        raw_bytes: bytes,
        *,
        logical_date: date | str,
        filename: str,
        source_url: str,
        http_status: int = 200,
    ) -> CAIngestResult:
        """
        Validate, vault, classify, reconcile, and persist NSE Corporate Actions JSON payload.

        Handles duplicate downloads, multiple events per `(isin, ex_date)`, and explicit
        revision/supersession when updated official payloads modify an active event's terms.
        """
        logical_iso = parse_source_date(logical_date, field_name="logical_date").isoformat()
        now_utc = datetime.now(timezone.utc).isoformat()

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(payload, list):
                raise ValueError(f"Expected JSON list from NSE CA API, got {type(payload).__name__}")
            if payload:
                validate_schema(
                    SourceName.NSE_CORPORATE_ACTIONS_API,
                    list(payload[0].keys()),
                    schema_version="nse_ca_json_v1",
                )
        except Exception as exc:
            self.repo.vault.quarantine_artifact(
                source_name=SourceName.NSE_CORPORATE_ACTIONS_API,
                dataset_type="corporate_actions_json",
                logical_date=logical_iso,
                filename=filename,
                raw_bytes=raw_bytes,
                source_url=source_url,
                schema_version="nse_ca_json_v1",
                parser_version=self.PARSER_VERSION,
                rejection_reason=f"CORRUPT_OR_INVALID_CA_JSON: {exc}",
                http_status=http_status,
            )
            raise

        existed_before = self.repo.vault.find_by_sha256(hashlib.sha256(raw_bytes).hexdigest()) if hasattr(self.repo.vault, "find_by_sha256") else None
        manifest = self.repo.vault.store_raw_artifact(
            source_name=SourceName.NSE_CORPORATE_ACTIONS_API,
            dataset_type="corporate_actions_json",
            logical_date=logical_iso,
            filename=filename,
            raw_bytes=raw_bytes,
            source_url=source_url,
            schema_version="nse_ca_json_v1",
            parser_version=self.PARSER_VERSION,
            http_status=http_status,
            on_duplicate="return_existing",
        )
        # Idempotent short-circuit if same exact artifact was already marked INGESTED
        if manifest.ingestion_status == ArtifactIngestionStatus.INGESTED:
            return CAIngestResult(
                artifact_id=manifest.artifact_id,
                logical_date=logical_iso,
                was_duplicate=True,
                total_source_rows=len(payload),
                inserted_events=0,
                skipped_unchanged_events=len(payload),
                revised_superseded_events=0,
                duplicate_within_source_rejected=0,
                unresolved_identity_events=0,
                ambiguous_identity_events=0,
                pending_manual_review_events=0,
            )

        # Deterministic sort preserves stable seq numbering across runs
        def _sort_key(item: Mapping[str, Any]) -> Tuple[str, str, str, str, str]:
            return (
                str(item.get("isin") or "").strip().upper(),
                str(item.get("exDate") or "").strip(),
                str(item.get("subject") or "").strip(),
                str(item.get("recDate") or "").strip(),
                str(item.get("symbol") or "").strip().upper(),
            )

        sorted_rows = sorted(payload, key=_sort_key)

        inserted = 0
        skipped_unchanged = 0
        revised_superseded = 0
        dup_within_rejected = 0
        unresolved_id = 0
        ambig_id = 0
        pending_review = 0

        # Track seen `(raw_isin, ex_date_iso, action_type)` within this payload for seq assignment
        seq_counter: Dict[Tuple[str, str, str], int] = {}
        seen_exact_hashes_in_payload: Dict[Tuple[str, str, str], set[str]] = {}

        with self.repo.db.connect() as conn:
            for item in sorted_rows:
                raw_isin_in = str(item.get("isin") or "").strip().upper()
                raw_sym_in = str(item.get("symbol") or "").strip().upper()
                raw_ser_in = str(item.get("series") or "").strip().upper() or "EQ"
                raw_comp = str(item.get("comp") or "").strip()
                raw_subj = str(item.get("subject") or "").strip()
                raw_ex_str = str(item.get("exDate") or "").strip()
                raw_rec_str = item.get("recDate")
                raw_bc_s_str = item.get("bcStartDate")
                raw_bc_e_str = item.get("bcEndDate")
                raw_nd_s_str = item.get("ndStartDate")
                raw_nd_e_str = item.get("ndEndDate")
                raw_bcast_str = item.get("caBroadcastDate")
                raw_fv_str = None if item.get("faceVal") is None else str(item.get("faceVal")).strip()

                ex_iso = _clean_opt_date(raw_ex_str, field_name="exDate")
                if ex_iso is None:
                    # Skip malformed event without exDate by logging exception safely
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=f"exc_ca_noex_{uuid.uuid4().hex[:16]}",
                            exception_kind="CA_MISSING_EX_DATE",
                            source_name=SourceName.NSE_CORPORATE_ACTIONS_API.value,
                            logical_date=logical_iso,
                            symbol=raw_sym_in or None,
                            series=raw_ser_in,
                            reported_isin=raw_isin_in or None,
                            company_name=raw_comp or None,
                            details_json=json.dumps({"raw": item}),
                            resolution_status="UNRESOLVED",
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    continue

                rec_iso = _clean_opt_date(raw_rec_str, field_name="recDate")
                bc_s_iso = _clean_opt_date(raw_bc_s_str, field_name="bcStartDate")
                bc_e_iso = _clean_opt_date(raw_bc_e_str, field_name="bcEndDate")
                bcast_iso = _clean_opt_date(raw_bcast_str, field_name="caBroadcastDate")
                knowable_iso = bcast_iso if (bcast_iso is not None and bcast_iso <= ex_iso) else ex_iso
                cum_iso = self._previous_trading_day(ex_iso, conn)

                parsed = classify_nse_ca_subject(raw_subj, face_val=raw_fv_str)
                reconciled = self.reconciler.reconcile(
                    raw_isin=raw_isin_in,
                    raw_symbol=raw_sym_in,
                    raw_series=raw_ser_in,
                    comp_name=raw_comp,
                    ex_date=ex_iso,
                    conn=conn,
                )

                canonical_isin = reconciled.canonical_isin
                id_status = reconciled.identity_resolution_status
                review_status = parsed.review_status
                manual_reason = parsed.manual_review_reason

                if id_status != MappingResolutionStatus.RESOLVED or canonical_isin is None:
                    canonical_isin = None
                    review_status = CAReviewStatus.PENDING_MANUAL_REVIEW
                    manual_reason = (
                        f"{reconciled.note}"
                        + (f" | {manual_reason}" if manual_reason else "")
                    )
                    if id_status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW:
                        ambig_id += 1
                    else:
                        unresolved_id += 1

                    # Record explicit audit exception without prefix guessing or inventing identity
                    exc_kind = (
                        "CA_AMBIGUOUS_IDENTITY"
                        if id_status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW
                        else "CA_UNRESOLVED_IDENTITY"
                    )
                    exc_hash = hashlib.sha256(
                        f"{exc_kind}|{raw_isin_in}|{raw_sym_in}|{ex_iso}|{raw_subj}".encode("utf-8")
                    ).hexdigest()[:24]
                    self.repo.record_identity_exception(
                        IdentityExceptionRecord(
                            exception_id=f"exc_{exc_hash}",
                            exception_kind=exc_kind,
                            source_name=SourceName.NSE_CORPORATE_ACTIONS_API.value,
                            logical_date=ex_iso,
                            symbol=raw_sym_in or None,
                            series=raw_ser_in,
                            reported_isin=raw_isin_in or None,
                            company_name=raw_comp or None,
                            details_json=json.dumps(
                                {
                                    "reconciliation_note": reconciled.note,
                                    "subject": raw_subj,
                                    "action_type": parsed.action_type.value,
                                }
                            ),
                            resolution_status=(
                                "AMBIGUOUS"
                                if id_status == MappingResolutionStatus.AMBIGUOUS_MANUAL_REVIEW
                                else "UNRESOLVED"
                            ),
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )

                seq_key = (raw_isin_in, ex_iso, parsed.action_type.value)
                seq_num = seq_counter.get(seq_key, 0) + 1
                seq_counter[seq_key] = seq_num

                raw_canon_json = json.dumps(item, sort_keys=True, ensure_ascii=True)
                rec_sha = hashlib.sha256(raw_canon_json.encode("utf-8")).hexdigest()

                # Detect identical duplicate emitted inside the exact same NSE payload slice
                seen_hashes = seen_exact_hashes_in_payload.setdefault(seq_key, set())
                is_dup_within_payload = rec_sha in seen_hashes
                seen_hashes.add(rec_sha)

                is_active = True
                if is_dup_within_payload:
                    review_status = CAReviewStatus.REJECTED_DUPLICATE
                    is_active = False
                    manual_reason = "Identical duplicate entry in same NSE CA payload"
                    dup_within_rejected += 1

                if review_status == CAReviewStatus.PENDING_MANUAL_REVIEW:
                    pending_review += 1

                sym_at_ex = reconciled.resolved_symbol_at_ex or raw_sym_in

                # Check if active row already exists for `(raw_isin_reported, ex_date, action_type, seq)`
                existing_active = conn.execute(
                    """
                    SELECT * FROM corporate_actions_events
                     WHERE raw_isin_reported = ?
                       AND ex_date = ?
                       AND action_type = ?
                       AND seq = ?
                       AND is_active = 1
                     LIMIT 1
                    """,
                    (raw_isin_in, ex_iso, parsed.action_type.value, seq_num),
                ).fetchone()

                if existing_active is not None:
                    # Build candidate rev+1 if terms changed, else skip idempotently
                    old_id = str(existing_active["action_id"])
                    old_rev = int(existing_active["revision_seq"])
                    old_rec = CorporateActionRecord(
                        action_id=old_id,
                        canonical_isin=existing_active["canonical_isin"],
                        raw_isin_reported=str(existing_active["raw_isin_reported"]),
                        ex_date=str(existing_active["ex_date"]),
                        action_type=CorporateActionType(str(existing_active["action_type"])),
                        seq=int(existing_active["seq"]),
                        revision_seq=old_rev,
                        is_active=bool(int(existing_active["is_active"])),
                        superseded_by_action_id=existing_active["superseded_by_action_id"],
                        symbol_at_ex=str(existing_active["symbol_at_ex"]),
                        series_at_ex=str(existing_active["series_at_ex"]),
                        cum_date=existing_active["cum_date"],
                        record_date=existing_active["record_date"],
                        bc_start_date=existing_active["bc_start_date"],
                        bc_end_date=existing_active["bc_end_date"],
                        payout_date=existing_active["payout_date"],
                        ratio_num=float(existing_active["ratio_num"]),
                        ratio_den=float(existing_active["ratio_den"]),
                        multiplier_k=float(existing_active["multiplier_k"]),
                        cash_dividend_inr=float(existing_active["cash_dividend_inr"]),
                        is_extraordinary_adj=bool(int(existing_active["is_extraordinary_adj"])),
                        parent_cost_alloc_pct=(
                            float(existing_active["parent_cost_alloc_pct"])
                            if existing_active["parent_cost_alloc_pct"] is not None
                            else None
                        ),
                        resulting_isin=existing_active["resulting_isin"],
                        purpose_raw=str(existing_active["purpose_raw"]),
                        review_status=CAReviewStatus(str(existing_active["review_status"])),
                        identity_resolution_status=MappingResolutionStatus(
                            str(existing_active["identity_resolution_status"])
                        ),
                        circular_ref=existing_active["circular_ref"],
                        artifact_id=str(existing_active["artifact_id"]),
                    )
                    new_action_id = f"ca_{hashlib.sha256(f'{raw_isin_in}|{ex_iso}|{parsed.action_type.value}|{seq_num}|{old_rev + 1}'.encode('utf-8')).hexdigest()[:24]}"
                    candidate = CorporateActionRecord(
                        action_id=new_action_id,
                        canonical_isin=canonical_isin,
                        raw_isin_reported=raw_isin_in,
                        ex_date=ex_iso,
                        action_type=parsed.action_type,
                        seq=seq_num,
                        revision_seq=old_rev + 1,
                        is_active=True,
                        symbol_at_ex=sym_at_ex,
                        series_at_ex=raw_ser_in,
                        cum_date=cum_iso,
                        record_date=rec_iso,
                        bc_start_date=bc_s_iso,
                        bc_end_date=bc_e_iso,
                        payout_date=None,
                        ratio_num=parsed.ratio_num,
                        ratio_den=parsed.ratio_den,
                        multiplier_k=parsed.multiplier_k,
                        cash_dividend_inr=parsed.cash_dividend_inr,
                        is_extraordinary_adj=parsed.is_extraordinary_adj,
                        review_status=review_status,
                        identity_resolution_status=id_status,
                        purpose_raw=raw_subj,
                        artifact_id=manifest.artifact_id,
                    )
                    # Do not overwrite manually verified adjustments during bulk auto re-ingest
                    if old_rec.review_status == CAReviewStatus.VERIFIED_MANUAL:
                        skipped_unchanged += 1
                        continue
                    if self._terms_signature(old_rec) == self._terms_signature(candidate):
                        skipped_unchanged += 1
                        continue

                    self.repo.revise_corporate_action(old_id, candidate)
                    self.repo.insert_ca_source_ledger(
                        CorporateActionSourceLedgerRecord(
                            ledger_id=f"cal_{new_action_id[3:]}",
                            action_id=new_action_id,
                            raw_record_sha256=rec_sha,
                            raw_isin_reported=raw_isin_in,
                            raw_symbol_reported=raw_sym_in,
                            raw_series_reported=raw_ser_in,
                            raw_comp_name=raw_comp,
                            raw_subject=raw_subj,
                            raw_ex_date=ex_iso,
                            raw_rec_date=rec_iso,
                            raw_bc_start_date=bc_s_iso,
                            raw_bc_end_date=bc_e_iso,
                            raw_nd_start_date=_clean_opt_date(raw_nd_s_str, field_name="ndStartDate"),
                            raw_nd_end_date=_clean_opt_date(raw_nd_e_str, field_name="ndEndDate"),
                            raw_broadcast_date=bcast_iso,
                            raw_face_val=raw_fv_str,
                            canonical_isin=canonical_isin,
                            resolved_symbol_at_ex=sym_at_ex if canonical_isin else None,
                            reconciliation_method=reconciled.reconciliation_method,
                            knowable_date=knowable_iso,
                            manual_review_reason=manual_reason,
                            artifact_id=manifest.artifact_id,
                            created_at_utc=now_utc,
                        )
                    )
                    revised_superseded += 1
                    continue

                # Determine next revision_seq if inactive rows exist for exact key
                max_rev_row = conn.execute(
                    """
                    SELECT COALESCE(MAX(revision_seq), 0) AS mx
                      FROM corporate_actions_events
                     WHERE raw_isin_reported = ?
                       AND ex_date = ?
                       AND action_type = ?
                       AND seq = ?
                    """,
                    (raw_isin_in, ex_iso, parsed.action_type.value, seq_num),
                ).fetchone()
                rev_seq = int(max_rev_row["mx"]) + 1 if max_rev_row is not None else 1

                if is_dup_within_payload:
                    dup_exists = conn.execute(
                        "SELECT 1 FROM corporate_action_source_ledger WHERE raw_record_sha256 = ? AND action_id IN "
                        "(SELECT action_id FROM corporate_actions_events WHERE raw_isin_reported=? AND ex_date=? AND action_type=? AND seq=?)",
                        (rec_sha, raw_isin_in, ex_iso, parsed.action_type.value, seq_num),
                    ).fetchone()
                    if dup_exists is not None:
                        skipped_unchanged += 1
                        continue

                action_id = f"ca_{hashlib.sha256(f'{raw_isin_in}|{ex_iso}|{parsed.action_type.value}|{seq_num}|{rev_seq}'.encode('utf-8')).hexdigest()[:24]}"
                record = CorporateActionRecord(
                    action_id=action_id,
                    canonical_isin=canonical_isin,
                    raw_isin_reported=raw_isin_in,
                    ex_date=ex_iso,
                    action_type=parsed.action_type,
                    seq=seq_num,
                    revision_seq=rev_seq,
                    is_active=is_active,
                    symbol_at_ex=sym_at_ex,
                    series_at_ex=raw_ser_in,
                    cum_date=cum_iso,
                    record_date=rec_iso,
                    bc_start_date=bc_s_iso,
                    bc_end_date=bc_e_iso,
                    payout_date=None,
                    ratio_num=parsed.ratio_num,
                    ratio_den=parsed.ratio_den,
                    multiplier_k=parsed.multiplier_k,
                    cash_dividend_inr=parsed.cash_dividend_inr,
                    is_extraordinary_adj=parsed.is_extraordinary_adj,
                    review_status=review_status,
                    identity_resolution_status=id_status,
                    purpose_raw=raw_subj,
                    artifact_id=manifest.artifact_id,
                )
                self.repo.insert_corporate_action(record)
                self.repo.insert_ca_source_ledger(
                    CorporateActionSourceLedgerRecord(
                        ledger_id=f"cal_{action_id[3:]}",
                        action_id=action_id,
                        raw_record_sha256=rec_sha,
                        raw_isin_reported=raw_isin_in,
                        raw_symbol_reported=raw_sym_in,
                        raw_series_reported=raw_ser_in,
                        raw_comp_name=raw_comp,
                        raw_subject=raw_subj,
                        raw_ex_date=ex_iso,
                        raw_rec_date=rec_iso,
                        raw_bc_start_date=bc_s_iso,
                        raw_bc_end_date=bc_e_iso,
                        raw_nd_start_date=_clean_opt_date(raw_nd_s_str, field_name="ndStartDate"),
                        raw_nd_end_date=_clean_opt_date(raw_nd_e_str, field_name="ndEndDate"),
                        raw_broadcast_date=bcast_iso,
                        raw_face_val=raw_fv_str,
                        canonical_isin=canonical_isin,
                        resolved_symbol_at_ex=sym_at_ex if canonical_isin else None,
                        reconciliation_method=reconciled.reconciliation_method,
                        knowable_date=knowable_iso,
                        manual_review_reason=manual_reason,
                        artifact_id=manifest.artifact_id,
                        created_at_utc=now_utc,
                    )
                )
                inserted += 1

        self.repo.vault.update_ingestion_status(
            manifest.artifact_id,
            ArtifactIngestionStatus.INGESTED,
            notes=(
                f"CA ingested: inserted={inserted}, unchanged={skipped_unchanged}, "
                f"revised={revised_superseded}, pending={pending_review}"
            ),
        )
        return CAIngestResult(
            artifact_id=manifest.artifact_id,
            logical_date=logical_iso,
            was_duplicate=False,
            total_source_rows=len(payload),
            inserted_events=inserted,
            skipped_unchanged_events=skipped_unchanged,
            revised_superseded_events=revised_superseded,
            duplicate_within_source_rejected=dup_within_rejected,
            unresolved_identity_events=unresolved_id,
            ambiguous_identity_events=ambig_id,
            pending_manual_review_events=pending_review,
        )

