"""Common-equity universe cleanup and retrospective market-cap ceiling evaluator.

Strict isolated research-layer filter enforcing Section 3 rules without mutating frozen M1-M7:
- Individual NSE-listed common equities only (no ETFs, mutual funds, DVRs, REITs/InvITs, SMEs).
- Explicit ISIN prefix safeguards excluding `INF*` and `IN9*` regardless of incomplete `security_master.is_etf`.
- Universal current market-capitalization ceiling <= ₹70,000 crore using an explicit immutable snapshot
  (`PR181226.zip` / `mcap18122026.csv` + `etf18122026.csv` + `EQUITY_L_latest.csv`), excluding securities
  with missing market capitalization and NEVER substituting face value / paid-up value.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple


DEFAULT_PR_SNAPSHOT_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "evaluations"
    / "historical_vault"
    / "nse_security_master"
    / "pr_snapshot"
    / "2026-12-18"
)
DEFAULT_MCAP_CSV = DEFAULT_PR_SNAPSHOT_DIR / "mcap18122026.csv"
DEFAULT_ETF_CSV = DEFAULT_PR_SNAPSHOT_DIR / "etf18122026.csv"
DEFAULT_EQUITY_L_CSV = DEFAULT_PR_SNAPSHOT_DIR / "EQUITY_L_latest.csv"
SNAPSHOT_DATE_DEFAULT = "2026-12-18"


@dataclass(frozen=True)
class UniverseCleanupConfig:
    """Configuration for common-equity classification and current market-cap ceiling."""

    max_market_cap_cr: float = 70_000.0
    exclude_missing_market_cap: bool = True
    allowed_snapshot_series: Tuple[str, ...] = ("EQ", "BE", "BZ")
    excluded_isin_prefixes: Tuple[str, ...] = ("INF", "IN9")
    snapshot_date: str = SNAPSHOT_DATE_DEFAULT
    mcap_csv_path: Path = DEFAULT_MCAP_CSV
    etf_csv_path: Path = DEFAULT_ETF_CSV
    equity_l_csv_path: Path = DEFAULT_EQUITY_L_CSV


@dataclass(frozen=True)
class MarketCapRecord:
    """Normalized row from NSE official `mcap{DDMMYYYY}.csv`."""

    trade_date: str
    symbol: str
    series: str
    security_name: str
    category: str
    market_cap_inr: float
    market_cap_cr: float


@dataclass(frozen=True)
class SecurityUniverseClassification:
    """Audit classification outcome for one canonical ISIN."""

    canonical_isin: str
    db_symbol: str
    snapshot_symbol: str
    company_name: str
    db_primary_series: str
    db_is_etf_flag: int
    isin_status: str
    snapshot_series: Optional[str]
    snapshot_category: Optional[str]
    market_cap_cr: Optional[float]
    passed_etf_dvr_cleanup: bool
    etf_dvr_exclusion_reason: Optional[str]
    passed_full_universe: bool
    exclusion_category: str  # ELIGIBLE | ETF | MF_NON_EQUITY | DVR_NON_STANDARD | NON_EQ_SERIES | MISSING_MCAP | MCAP_GT_CEILING
    exclusion_reason: Optional[str]
    inconsistencies: Tuple[str, ...] = ()


@dataclass(frozen=True)
class UniverseAuditSummary:
    """Aggregated counts matching Section 3.3 Universe Audit specification."""

    snapshot_date: str
    max_market_cap_cr: float
    total_securities_before_filter: int
    removed_etf_count: int
    removed_mf_non_equity_count: int
    removed_dvr_non_standard_count: int
    removed_non_eq_series_count: int
    removed_missing_mcap_count: int
    removed_mcap_above_ceiling_count: int
    securities_remaining: int
    inconsistency_counts: Dict[str, int]
    disclosures: Tuple[str, ...] = ()


def _is_etf_token(symbol: str, company_name: str) -> bool:
    s = symbol.strip().upper()
    n = company_name.strip().upper()
    if s.endswith("BEES") or s.endswith("ETF") or s.endswith("IETF"):
        return True
    if " ETF" in n or "EXCHANGE TRADED FUND" in n or ("NIFTY" in n and "ETF" in n) or "GOLD" in n and "ETF" in n:
        return True
    return False


class CommonEquityUniverseEvaluator:
    """
    Deterministic classifier and audit builder for NSE individual common equities <= ₹70,000 Cr.
    Zero hardcoded symbol blacklists; relies strictly on ISIN prefixes, exchange metadata, and
    the immutable NSE daily Market Cap & ETF snapshot files.
    """

    def __init__(
        self,
        *,
        config: UniverseCleanupConfig = UniverseCleanupConfig(),
        mcap_by_symbol: Optional[Dict[str, MarketCapRecord]] = None,
        etf_symbols: Optional[Set[str]] = None,
        latest_symbol_by_isin: Optional[Dict[str, str]] = None,
        market_cap_by_isin_override: Optional[Dict[str, float]] = None,
    ) -> None:
        self.config = config
        self._mcap_by_symbol = (
            dict(mcap_by_symbol)
            if mcap_by_symbol is not None
            else self._load_mcap_csv(config.mcap_csv_path)
        )
        self._etf_symbols = (
            set(etf_symbols)
            if etf_symbols is not None
            else self._load_etf_csv(config.etf_csv_path)
        )
        self._latest_symbol_by_isin = (
            dict(latest_symbol_by_isin)
            if latest_symbol_by_isin is not None
            else self._load_equity_l_latest(config.equity_l_csv_path)
        )
        self._mcap_by_isin_override = (
            {k.strip().upper(): float(v) for k, v in market_cap_by_isin_override.items()}
            if market_cap_by_isin_override is not None
            else {}
        )
        self._cache: Dict[str, SecurityUniverseClassification] = {}

    @staticmethod
    def _load_mcap_csv(path: Path) -> Dict[str, MarketCapRecord]:
        out: Dict[str, MarketCapRecord] = {}
        if not path.is_file():
            return out
        with open(path, "r", encoding="latin1", newline="") as fh:
            for raw in csv.DictReader(fh):
                row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
                # Skip exchange footer aggregate rows ("Listed", "Permitted", "Total") with blank Series/Category
                series = row.get("Series", "").upper()
                category = row.get("Category", "")
                sym = row.get("Symbol", "").upper()
                if not sym or not series or not category:
                    continue
                mc_raw = row.get("Market Cap(Rs.)", "")
                if not mc_raw:
                    continue
                try:
                    mc_inr = float(mc_raw)
                except ValueError:
                    continue
                if mc_inr <= 0.0:
                    continue
                out[sym] = MarketCapRecord(
                    trade_date=row.get("Trade Date", ""),
                    symbol=sym,
                    series=series,
                    security_name=row.get("Security Name", ""),
                    category=category,
                    market_cap_inr=mc_inr,
                    market_cap_cr=mc_inr / 1e7,
                )
        return out

    @staticmethod
    def _load_etf_csv(path: Path) -> Set[str]:
        out: Set[str] = set()
        if not path.is_file():
            return out
        with open(path, "r", encoding="latin1", newline="") as fh:
            for raw in csv.DictReader(fh):
                sym = (raw.get("SYMBOL") or raw.get("Symbol") or "").strip().upper()
                if sym:
                    out.add(sym)
        return out

    @staticmethod
    def _load_equity_l_latest(path: Path) -> Dict[str, str]:
        out: Dict[str, str] = {}
        if not path.is_file():
            return out
        with open(path, "r", encoding="latin1", newline="") as fh:
            for raw in csv.DictReader(fh):
                row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
                isin = row.get("ISIN NUMBER", "").upper()
                sym = row.get("SYMBOL", "").upper()
                if isin and sym:
                    out[isin] = sym
        return out

    def classify_security(
        self,
        *,
        canonical_isin: str,
        db_symbol: str,
        company_name: str,
        primary_series: str = "EQ",
        isin_status: str = "ACTIVE",
        is_etf_flag: int = 0,
    ) -> SecurityUniverseClassification:
        """Classify a single security deterministically using objective security metadata and snapshot."""
        isin_u = canonical_isin.strip().upper()
        sym_u = db_symbol.strip().upper()
        comp = company_name.strip()
        p_ser = primary_series.strip().upper()
        snap_sym = self._latest_symbol_by_isin.get(isin_u, sym_u)
        mr = self._mcap_by_symbol.get(snap_sym) or self._mcap_by_symbol.get(sym_u)
        mcap_cr = (
            self._mcap_by_isin_override[isin_u]
            if isin_u in self._mcap_by_isin_override
            else (mr.market_cap_cr if mr is not None else None)
        )

        inconsistencies: List[str] = []
        if snap_sym != sym_u and isin_u in self._latest_symbol_by_isin:
            inconsistencies.append(f"SYMBOL_RENAMED_DB_{sym_u}_TO_LATEST_{snap_sym}")
        if isin_u.startswith("INF") and int(is_etf_flag) == 0:
            inconsistencies.append("INF_ISIN_NOT_FLAGGED_IS_ETF_IN_DB")
        if isin_u.startswith("IN9") and int(is_etf_flag) == 0:
            inconsistencies.append("IN9_DVR_IN_SECURITY_MASTER_WITH_IS_ETF_0")
        if (snap_sym in self._etf_symbols or sym_u in self._etf_symbols) and int(is_etf_flag) == 0:
            inconsistencies.append("EXCHANGE_ETF_NOT_FLAGGED_IS_ETF_IN_DB")

        # 1. Explicit prefix and ETF / DVR / Mutual Fund / Non-equity instrument checks
        if isin_u.startswith("INF"):
            is_etf_inst = (
                int(is_etf_flag) == 1
                or snap_sym in self._etf_symbols
                or sym_u in self._etf_symbols
                or _is_etf_token(sym_u, comp)
                or _is_etf_token(snap_sym, comp)
            )
            cat = "ETF" if is_etf_inst else "MF_NON_EQUITY"
            reas = "EXCL_ETF_INF_ISIN" if is_etf_inst else "EXCL_MF_OR_NON_EQUITY_INF_ISIN"
            rec = SecurityUniverseClassification(
                canonical_isin=isin_u,
                db_symbol=sym_u,
                snapshot_symbol=snap_sym,
                company_name=comp,
                db_primary_series=p_ser,
                db_is_etf_flag=int(is_etf_flag),
                isin_status=isin_status,
                snapshot_series=mr.series if mr else None,
                snapshot_category=mr.category if mr else None,
                market_cap_cr=mcap_cr,
                passed_etf_dvr_cleanup=False,
                etf_dvr_exclusion_reason=reas,
                passed_full_universe=False,
                exclusion_category=cat,
                exclusion_reason=reas,
                inconsistencies=tuple(inconsistencies),
            )
            self._cache[isin_u] = rec
            return rec

        if isin_u.startswith("IN9"):
            reas = "EXCL_DVR_NON_STANDARD_IN9_ISIN"
            rec = SecurityUniverseClassification(
                canonical_isin=isin_u,
                db_symbol=sym_u,
                snapshot_symbol=snap_sym,
                company_name=comp,
                db_primary_series=p_ser,
                db_is_etf_flag=int(is_etf_flag),
                isin_status=isin_status,
                snapshot_series=mr.series if mr else None,
                snapshot_category=mr.category if mr else None,
                market_cap_cr=mcap_cr,
                passed_etf_dvr_cleanup=False,
                etf_dvr_exclusion_reason=reas,
                passed_full_universe=False,
                exclusion_category="DVR_NON_STANDARD",
                exclusion_reason=reas,
                inconsistencies=tuple(inconsistencies),
            )
            self._cache[isin_u] = rec
            return rec

        if (
            int(is_etf_flag) == 1
            or snap_sym in self._etf_symbols
            or sym_u in self._etf_symbols
            or _is_etf_token(sym_u, comp)
        ):
            reas = "EXCL_ETF_METADATA_OR_EXCHANGE_LIST"
            rec = SecurityUniverseClassification(
                canonical_isin=isin_u,
                db_symbol=sym_u,
                snapshot_symbol=snap_sym,
                company_name=comp,
                db_primary_series=p_ser,
                db_is_etf_flag=int(is_etf_flag),
                isin_status=isin_status,
                snapshot_series=mr.series if mr else None,
                snapshot_category=mr.category if mr else None,
                market_cap_cr=mcap_cr,
                passed_etf_dvr_cleanup=False,
                etf_dvr_exclusion_reason=reas,
                passed_full_universe=False,
                exclusion_category="ETF",
                exclusion_reason=reas,
                inconsistencies=tuple(inconsistencies),
            )
            self._cache[isin_u] = rec
            return rec

        if mr is not None and mr.series not in self.config.allowed_snapshot_series:
            reas = f"EXCL_NON_COMMON_EQUITY_SERIES:{mr.series}"
            rec = SecurityUniverseClassification(
                canonical_isin=isin_u,
                db_symbol=sym_u,
                snapshot_symbol=snap_sym,
                company_name=comp,
                db_primary_series=p_ser,
                db_is_etf_flag=int(is_etf_flag),
                isin_status=isin_status,
                snapshot_series=mr.series,
                snapshot_category=mr.category,
                market_cap_cr=mcap_cr,
                passed_etf_dvr_cleanup=False,
                etf_dvr_exclusion_reason=reas,
                passed_full_universe=False,
                exclusion_category="NON_EQ_SERIES",
                exclusion_reason=reas,
                inconsistencies=tuple(inconsistencies),
            )
            self._cache[isin_u] = rec
            return rec

        # Guardrail against non-INE ISINs (except any unexpected ordinary NSE code)
        if not isin_u.startswith("INE"):
            reas = f"EXCL_NON_INE_ISIN_PREFIX:{isin_u[:3]}"
            rec = SecurityUniverseClassification(
                canonical_isin=isin_u,
                db_symbol=sym_u,
                snapshot_symbol=snap_sym,
                company_name=comp,
                db_primary_series=p_ser,
                db_is_etf_flag=int(is_etf_flag),
                isin_status=isin_status,
                snapshot_series=mr.series if mr else None,
                snapshot_category=mr.category if mr else None,
                market_cap_cr=mcap_cr,
                passed_etf_dvr_cleanup=False,
                etf_dvr_exclusion_reason=reas,
                passed_full_universe=False,
                exclusion_category="MF_NON_EQUITY",
                exclusion_reason=reas,
                inconsistencies=tuple(inconsistencies),
            )
            self._cache[isin_u] = rec
            return rec

        # 2. Passed common-equity / ETF / DVR cleanup; now evaluate Market Cap
        if mcap_cr is None or mcap_cr <= 0.0:
            if self.config.exclude_missing_market_cap:
                reas = "EXCL_MISSING_MARKET_CAP"
                rec = SecurityUniverseClassification(
                    canonical_isin=isin_u,
                    db_symbol=sym_u,
                    snapshot_symbol=snap_sym,
                    company_name=comp,
                    db_primary_series=p_ser,
                    db_is_etf_flag=int(is_etf_flag),
                    isin_status=isin_status,
                    snapshot_series=mr.series if mr else None,
                    snapshot_category=mr.category if mr else None,
                    market_cap_cr=None,
                    passed_etf_dvr_cleanup=True,
                    etf_dvr_exclusion_reason=None,
                    passed_full_universe=False,
                    exclusion_category="MISSING_MCAP",
                    exclusion_reason=reas,
                    inconsistencies=tuple(inconsistencies),
                )
                self._cache[isin_u] = rec
                return rec

        if mcap_cr is not None and mcap_cr > self.config.max_market_cap_cr:
            reas = f"EXCL_MCAP_GT_{int(self.config.max_market_cap_cr)}CR"
            rec = SecurityUniverseClassification(
                canonical_isin=isin_u,
                db_symbol=sym_u,
                snapshot_symbol=snap_sym,
                company_name=comp,
                db_primary_series=p_ser,
                db_is_etf_flag=int(is_etf_flag),
                isin_status=isin_status,
                snapshot_series=mr.series if mr else None,
                snapshot_category=mr.category if mr else None,
                market_cap_cr=round(mcap_cr, 2),
                passed_etf_dvr_cleanup=True,
                etf_dvr_exclusion_reason=None,
                passed_full_universe=False,
                exclusion_category="MCAP_GT_CEILING",
                exclusion_reason=reas,
                inconsistencies=tuple(inconsistencies),
            )
            self._cache[isin_u] = rec
            return rec

        rec = SecurityUniverseClassification(
            canonical_isin=isin_u,
            db_symbol=sym_u,
            snapshot_symbol=snap_sym,
            company_name=comp,
            db_primary_series=p_ser,
            db_is_etf_flag=int(is_etf_flag),
            isin_status=isin_status,
            snapshot_series=mr.series if mr else p_ser,
            snapshot_category=mr.category if mr else None,
            market_cap_cr=round(mcap_cr, 2) if mcap_cr is not None else None,
            passed_etf_dvr_cleanup=True,
            etf_dvr_exclusion_reason=None,
            passed_full_universe=True,
            exclusion_category="ELIGIBLE",
            exclusion_reason=None,
            inconsistencies=tuple(inconsistencies),
        )
        self._cache[isin_u] = rec
        return rec

    def check_isin(self, canonical_isin: str, *, mode: str = "FULL_COMMON_EQUITY_70K") -> Tuple[bool, Optional[str]]:
        """Check whether an already-classified ISIN passes the requested universe cleanup mode."""
        isin_u = canonical_isin.strip().upper()
        if mode == "NONE":
            return True, None
        rec = self._cache.get(isin_u)
        if rec is None:
            if isin_u.startswith("INF"):
                return False, "EXCL_MF_OR_NON_EQUITY_INF_ISIN"
            if isin_u.startswith("IN9"):
                return False, "EXCL_DVR_NON_STANDARD_IN9_ISIN"
            if mode == "ETF_DVR_ONLY":
                return True, None
            return (False, "EXCL_MISSING_MARKET_CAP") if self.config.exclude_missing_market_cap else (True, None)
        if mode == "ETF_DVR_ONLY":
            return rec.passed_etf_dvr_cleanup, rec.etf_dvr_exclusion_reason
        return rec.passed_full_universe, rec.exclusion_reason

    def evaluate_all(self, securities: Iterable[Any]) -> Tuple[Dict[str, SecurityUniverseClassification], UniverseAuditSummary]:
        """Classify all securities in `LoadedHistoricalBundle.securities` and return audit summary."""
        out: Dict[str, SecurityUniverseClassification] = {}
        inc_counts: Dict[str, int] = {}
        c_etf = c_mf = c_dvr = c_ser = c_miss = c_gt = c_rem = 0
        for meta in securities:
            # Handle either SecurityEvaluationMeta or dict row
            if isinstance(meta, dict):
                rec = self.classify_security(
                    canonical_isin=meta["canonical_isin"],
                    db_symbol=meta.get("current_symbol", ""),
                    company_name=meta.get("company_name", ""),
                    primary_series=meta.get("primary_series", "EQ"),
                    isin_status=meta.get("isin_status", "ACTIVE"),
                    is_etf_flag=int(meta.get("is_etf_raw", 1 if meta.get("is_etf") else 0)),
                )
            else:
                rec = self.classify_security(
                    canonical_isin=meta.canonical_isin,
                    db_symbol=meta.current_symbol,
                    company_name=meta.company_name,
                    primary_series=meta.primary_series,
                    isin_status=meta.isin_status,
                    is_etf_flag=1 if meta.is_etf else 0,
                )
            out[rec.canonical_isin] = rec
            for inc in rec.inconsistencies:
                inc_key = inc.split("_DB_")[0] if inc.startswith("SYMBOL_RENAMED_") else inc
                inc_counts[inc_key] = inc_counts.get(inc_key, 0) + 1
            if rec.exclusion_category == "ETF":
                c_etf += 1
            elif rec.exclusion_category == "MF_NON_EQUITY":
                c_mf += 1
            elif rec.exclusion_category == "DVR_NON_STANDARD":
                c_dvr += 1
            elif rec.exclusion_category == "NON_EQ_SERIES":
                c_ser += 1
            elif rec.exclusion_category == "MISSING_MCAP":
                c_miss += 1
            elif rec.exclusion_category == "MCAP_GT_CEILING":
                c_gt += 1
            else:
                c_rem += 1

        summary = UniverseAuditSummary(
            snapshot_date=self.config.snapshot_date,
            max_market_cap_cr=self.config.max_market_cap_cr,
            total_securities_before_filter=len(out),
            removed_etf_count=c_etf,
            removed_mf_non_equity_count=c_mf,
            removed_dvr_non_standard_count=c_dvr,
            removed_non_eq_series_count=c_ser,
            removed_missing_mcap_count=c_miss,
            removed_mcap_above_ceiling_count=c_gt,
            securities_remaining=c_rem,
            inconsistency_counts=dict(sorted(inc_counts.items())),
            disclosures=(
                f"Snapshot Source: Official NSE PR181226.zip (mcap18122026.csv, etf18122026.csv) + EQUITY_L_latest.csv, snapshot_date={self.config.snapshot_date}.",
                "Intentional Lookahead & Survivorship Bias Disclosure: Current market capitalization from 2026-12-18 is applied retrospectively across 2024-01-01..2026-12-08; merged/delisted securities absent from the 2026-12-18 snapshot are excluded under missing-MCap exclusion.",
                "No Paid-Up/Face Value Substitution: Nominal face/paid-up values were never substituted for Market Cap(Rs.).",
                "Prefix Safeguards: INF* and IN9* ISINs are excluded independently of incomplete security_master.is_etf flags.",
            ),
        )
        return out, summary
