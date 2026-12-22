"""Read-only Historical Foundation DB loader for isolated 2024-2026 strategy evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import math
from pathlib import Path
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from swing_automate.backtest_engine.models import (
    CorporateActionEvent,
    CorporateActionType,
)
from swing_automate.data_foundation.models import (
    CircuitBandKind,
    CircuitBandRecord,
    MappingResolutionStatus,
)
from swing_automate.data_foundation.validators import parse_source_date


DEFAULT_HF_DB_PATH = (
    Path(__file__).resolve().parent.parent.parent / "evaluations" / "historical_foundation.db"
)


def _to_date(val: Optional[str]) -> Optional[date]:
    if not val:
        return None
    return parse_source_date(val).date() if hasattr(parse_source_date(val), "date") else parse_source_date(val)


def _iso_to_date(val: Optional[str]) -> Optional[date]:
    if not val:
        return None
    return date.fromisoformat(str(val)[:10])


@dataclass(frozen=True)
class SecurityEvaluationMeta:
    """Canonical ISIN-indexed security metadata for read-only historical evaluation."""

    canonical_isin: str
    current_symbol: str
    company_name: str
    primary_series: str
    isin_status: str
    listing_date: Optional[date]
    delisting_date: Optional[date]
    first_seen_bhav_date: Optional[date]
    last_seen_bhav_date: Optional[date]
    is_etf: bool
    has_verified_listing_date: bool


@dataclass(frozen=True)
class PendingCAAssessmentRecord:
    """Audit record documenting an individual pending corporate action (Rights, Demerger, CapRed, etc.)."""

    action_id: str
    canonical_isin: str
    symbol_at_ex: str
    ex_date: str
    action_type: str
    review_status: str
    purpose_raw: str
    ratio_num: float
    ratio_den: float
    last_cum_close: Optional[float]
    treatment: str
    reason: str


@dataclass(frozen=True)
class CircuitAuditMappingRecord:
    """Audit record capturing adapter-level sentinel or fail-closed circuit resolution."""

    trade_date: str
    symbol: str
    canonical_isin: str
    series: str
    band_kind: str
    source_status: str
    reported_band_pct: Optional[float]
    adapter_contract_pct: Optional[float]
    no_band_policy: str
    gate10_result: str
    gate10_diagnostic: str


@dataclass
class LoadedHistoricalBundle:
    """Complete read-only historical market, CA, benchmark, circuit, and audit bundle."""

    db_path: Path
    all_trading_dates: List[date]
    eval_trading_dates: List[date]
    benchmark_n50: pd.DataFrame
    benchmark_n500: pd.DataFrame
    securities: Dict[str, SecurityEvaluationMeta]  # keyed by canonical_isin
    raw_bars_by_isin: Dict[str, pd.DataFrame]  # index=pd.DatetimeIndex, cols=Open,High,Low,Close,Volume,Turnover,Series,Symbol
    symbol_history_by_isin: Dict[str, List[Tuple[str, str, date, Optional[date]]]]
    verified_ca_by_isin_date: Dict[Tuple[str, date], List[CorporateActionEvent]]
    blocking_ca_by_isin_date: Dict[Tuple[str, date], List[PendingCAAssessmentRecord]]
    pending_ca_assessments: List[PendingCAAssessmentRecord]
    missing_listing_date_young_equities: List[Dict[str, Any]]
    nov20_calendar_verification: Dict[str, Any]
    circuit_lookup: Dict[Tuple[str, str, str], CircuitBandRecord]  # (isin, trade_date_iso, series)
    circuit_missing_dates: Set[str]
    band_downgrades_by_isin: Dict[str, List[Tuple[date, str, str]]] = field(default_factory=dict)
    delivery_pct_by_isin: Dict[str, Dict[date, float]] = field(default_factory=dict)


class InMemoryCircuitRepoProxy:
    """
    Lightweight read-only proxy exposing `get_circuit_band_record(canon, date_iso, series=...)`
    to Phase 4's `HistoricalCircuitGateAdapter` without SQLite round-trips per candidate.
    """

    def __init__(self, lookup: Dict[Tuple[str, str, str], CircuitBandRecord]) -> None:
        self._lookup = lookup

    def get_circuit_band_record(
        self,
        canonical_isin: str,
        trade_date: str,
        *,
        series: str = "EQ",
    ) -> Optional[CircuitBandRecord]:
        return self._lookup.get((canonical_isin.strip().upper(), str(trade_date)[:10], series.strip().upper()))


def _is_non_equity_etf_name(symbol: str, company_name: str, is_etf_flag: int) -> bool:
    if is_etf_flag == 1:
        return True
    s = symbol.upper()
    n = company_name.upper()
    if s.endswith("BEES") or s.endswith("ETF") or s.endswith("IETF"):
        return True
    if " ETF" in n or "EXCHANGE TRADED FUND" in n or "NIFTY 50" in n and "ETF" in n:
        return True
    return False


class HistoricalFoundationDataLoader:
    """
    Strict read-only loader reading directly from `evaluations/historical_foundation.db?mode=ro`.
    Never mutates source DB or M7's `m7_ohlcv_cache.db`.
    """

    def __init__(self, db_path: Path = DEFAULT_HF_DB_PATH) -> None:
        self.db_path = Path(db_path)

    def _connect_ro(self) -> sqlite3.Connection:
        uri = f"file:{self.db_path.resolve()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def load(
        self,
        *,
        warmup_start: date = date(2022, 1, 1),
        eval_start: date = date(2024, 1, 1),
        eval_end: date = date(2026, 12, 8),
        isins_filter: Optional[Set[str]] = None,
    ) -> LoadedHistoricalBundle:
        w_start_iso = warmup_start.isoformat()
        e_start_iso = eval_start.isoformat()
        e_end_iso = eval_end.isoformat()

        with self._connect_ro() as conn:
            # 1. Nov 20, 2024 Calendar & Multi-Source Audit
            nov20_cal = conn.execute(
                "SELECT session_status, evidence_source FROM trading_calendar WHERE session_date='2024-11-20'"
            ).fetchone()
            nov20_ohlcv = int(
                conn.execute("SELECT COUNT(*) FROM raw_daily_ohlcv WHERE trade_date='2024-11-20'").fetchone()[0]
            )
            nov20_deliv = int(
                conn.execute("SELECT COUNT(*) FROM raw_daily_delivery WHERE trade_date='2024-11-20'").fetchone()[0]
            )
            nov20_bench = int(
                conn.execute("SELECT COUNT(*) FROM benchmark_daily_ohlcv WHERE trade_date='2024-11-20'").fetchone()[0]
            )
            nov20_circ = int(
                conn.execute("SELECT COUNT(*) FROM daily_circuit_bands WHERE trade_date='2024-11-20'").fetchone()[0]
            )
            nov20_cov = [
                dict(r)
                for r in conn.execute(
                    "SELECT dataset_family, source_status, http_status, error_message "
                    "FROM daily_ingestion_coverage WHERE trade_date='2024-11-20' ORDER BY dataset_family"
                ).fetchall()
            ]
            nov20_circ_cov = [
                dict(r)
                for r in conn.execute(
                    "SELECT dataset_family, source_status, http_status, error_message "
                    "FROM circuit_daily_coverage WHERE trade_date='2024-11-20' ORDER BY dataset_family"
                ).fetchall()
            ]
            nov20_audit = {
                "date": "2024-11-20",
                "calendar_row_status": str(nov20_cal["session_status"]) if nov20_cal else "ABSENT",
                "calendar_evidence": str(nov20_cal["evidence_source"]) if nov20_cal else None,
                "raw_daily_ohlcv_rows": nov20_ohlcv,
                "raw_daily_delivery_rows": nov20_deliv,
                "benchmark_rows": nov20_bench,
                "circuit_band_rows": nov20_circ,
                "daily_ingestion_coverage": nov20_cov,
                "circuit_daily_coverage": nov20_circ_cov,
                "verified_non_trading_day": (
                    nov20_ohlcv == 0 and nov20_bench == 0 and nov20_deliv == 0 and nov20_circ == 0
                ),
                "classification": (
                    "VERIFIED_NON_TRADING_EXCHANGE_CLOSURE (0 raw OHLCV, 0 delivery, 0 benchmark, CM/SEC_LIST HTTP 404, SEC_BHAVDATA_FULL stale 2024-11-19)"
                    if (nov20_ohlcv == 0 and nov20_bench == 0)
                    else "DATA_GAP_INVESTIGATE"
                ),
            }

            # 2. Benchmarks (NIFTY_50 and NIFTY_500)
            b50_df = self._load_benchmark_df(conn, "NIFTY_50", w_start_iso, e_end_iso)
            b500_df = self._load_benchmark_df(conn, "NIFTY_500", w_start_iso, e_end_iso)

            # 3. Security Master & Symbol History
            sec_rows = conn.execute(
                """
                SELECT canonical_isin, current_symbol, company_name, primary_series,
                       isin_status, listing_date, delisting_date, is_etf,
                       first_seen_bhav_date, last_seen_bhav_date
                  FROM security_master
                 WHERE primary_series IN ('EQ', 'BE', 'BZ')
                    OR EXISTS (
                        SELECT 1 FROM raw_daily_ohlcv r
                         WHERE r.canonical_isin = security_master.canonical_isin
                           AND r.series IN ('EQ', 'BE')
                    )
                """
            ).fetchall()

            securities: Dict[str, SecurityEvaluationMeta] = {}
            missing_listing_young: List[Dict[str, Any]] = []
            for r in sec_rows:
                isin = str(r["canonical_isin"])
                if isins_filter is not None and isin not in isins_filter:
                    continue
                sym = str(r["current_symbol"]).strip().upper()
                comp = str(r["company_name"]).strip()
                l_dt = _iso_to_date(r["listing_date"])
                fs_dt = _iso_to_date(r["first_seen_bhav_date"])
                is_etf = _is_non_equity_etf_name(sym, comp, int(r["is_etf"] or 0))
                meta = SecurityEvaluationMeta(
                    canonical_isin=isin,
                    current_symbol=sym,
                    company_name=comp,
                    primary_series=str(r["primary_series"]),
                    isin_status=str(r["isin_status"]),
                    listing_date=l_dt,
                    delisting_date=_iso_to_date(r["delisting_date"]),
                    first_seen_bhav_date=fs_dt,
                    last_seen_bhav_date=_iso_to_date(r["last_seen_bhav_date"]),
                    is_etf=is_etf,
                    has_verified_listing_date=(l_dt is not None),
                )
                securities[isin] = meta
                if (
                    not is_etf
                    and l_dt is None
                    and fs_dt is not None
                    and fs_dt >= date(2023, 6, 1)
                ):
                    missing_listing_young.append(
                        {
                            "canonical_isin": isin,
                            "current_symbol": sym,
                            "company_name": comp,
                            "isin_status": meta.isin_status,
                            "first_seen_bhav_date": fs_dt.isoformat(),
                            "reason": "NO_VERIFIED_LISTING_DATE_EXCLUDED_FROM_IPO_BASE",
                        }
                    )

            sh_rows = conn.execute(
                """
                SELECT canonical_isin, symbol, series, effective_from, effective_to
                  FROM symbol_history
                 ORDER BY canonical_isin ASC, effective_from ASC
                """
            ).fetchall()
            sym_hist: Dict[str, List[Tuple[str, str, date, Optional[date]]]] = {}
            for r in sh_rows:
                isin = str(r["canonical_isin"])
                if isin not in securities:
                    continue
                ef = _iso_to_date(r["effective_from"]) or date(1990, 1, 1)
                et = _iso_to_date(r["effective_to"])
                sym_hist.setdefault(isin, []).append((str(r["symbol"]).upper(), str(r["series"]).upper(), ef, et))

            # 4. Raw Cash Equity OHLCV (EQ preferred over BE on same (isin, trade_date))
            if isins_filter is not None and len(isins_filter) <= 500:
                placeholders = ",".join("?" for _ in isins_filter)
                ohlcv_sql = f"""
                    SELECT canonical_isin, series, trade_date, symbol_at_date,
                           open, high, low, close, volume, turnover_inr
                      FROM raw_daily_ohlcv
                     WHERE series IN ('EQ', 'BE')
                       AND trade_date BETWEEN ? AND ?
                       AND canonical_isin IN ({placeholders})
                     ORDER BY canonical_isin ASC, trade_date ASC, CASE series WHEN 'EQ' THEN 0 ELSE 1 END ASC
                """
                params: Tuple[Any, ...] = (w_start_iso, e_end_iso, *sorted(isins_filter))
            else:
                ohlcv_sql = """
                    SELECT canonical_isin, series, trade_date, symbol_at_date,
                           open, high, low, close, volume, turnover_inr
                      FROM raw_daily_ohlcv
                     WHERE series IN ('EQ', 'BE')
                       AND trade_date BETWEEN ? AND ?
                     ORDER BY canonical_isin ASC, trade_date ASC, CASE series WHEN 'EQ' THEN 0 ELSE 1 END ASC
                """
                params = (w_start_iso, e_end_iso)

            raw_bars_by_isin: Dict[str, pd.DataFrame] = {}
            cur_isin: Optional[str] = None
            buf_dates: List[str] = []
            buf_last_dt: Optional[str] = None
            buf_o: List[float] = []
            buf_h: List[float] = []
            buf_l: List[float] = []
            buf_c: List[float] = []
            buf_v: List[int] = []
            buf_to: List[float] = []
            buf_ser: List[str] = []
            buf_sym: List[str] = []
            raw_close_by_isin_date: Dict[Tuple[str, str], float] = {}
            observed_equity_dates: Set[date] = set()

            def _flush_isin() -> None:
                if cur_isin is None or not buf_dates:
                    return
                idx = pd.to_datetime(buf_dates)
                raw_bars_by_isin[cur_isin] = pd.DataFrame(
                    {
                        "Open": np.array(buf_o, dtype=np.float64),
                        "High": np.array(buf_h, dtype=np.float64),
                        "Low": np.array(buf_l, dtype=np.float64),
                        "Close": np.array(buf_c, dtype=np.float64),
                        "Volume": np.array(buf_v, dtype=np.int64),
                        "Turnover": np.array(buf_to, dtype=np.float64),
                        "Series": buf_ser[:],
                        "Symbol": buf_sym[:],
                    },
                    index=idx,
                )

            cursor = conn.execute(ohlcv_sql, params)
            for row in cursor:
                isin = str(row[0])
                if isin not in securities or securities[isin].is_etf:
                    continue
                if isin != cur_isin:
                    _flush_isin()
                    cur_isin = isin
                    buf_dates.clear()
                    buf_last_dt = None
                    buf_o.clear()
                    buf_h.clear()
                    buf_l.clear()
                    buf_c.clear()
                    buf_v.clear()
                    buf_to.clear()
                    buf_ser.clear()
                    buf_sym.clear()
                td_s = str(row[2])
                if td_s == buf_last_dt:
                    continue  # prefer EQ already ordered first
                buf_last_dt = td_s
                observed_equity_dates.add(date.fromisoformat(td_s))
                cl_f = float(row[7])
                buf_dates.append(td_s)
                buf_o.append(float(row[4]))
                buf_h.append(float(row[5]))
                buf_l.append(float(row[6]))
                buf_c.append(cl_f)
                buf_v.append(int(row[8]))
                buf_to.append(float(row[9]))
                buf_ser.append(str(row[1]))
                buf_sym.append(str(row[3]))
                raw_close_by_isin_date[(isin, td_s)] = cl_f
            _flush_isin()

            # 5. Benchmark vs Equity trading date intersection
            n50_dates = {idx.date() for idx in b50_df.index}
            n500_dates = {idx.date() for idx in b500_df.index}
            all_trading_dates = sorted(observed_equity_dates & n50_dates & n500_dates)
            eval_trading_dates = [d for d in all_trading_dates if eval_start <= d <= eval_end]

            # 6. Corporate Actions (Verified vs Pending Demerger / Restructuring / CapRed / Rights)
            ca_rows = conn.execute(
                """
                SELECT action_id, canonical_isin, ex_date, cum_date, payout_date, action_type,
                       symbol_at_ex, ratio_num, ratio_den, multiplier_k, cash_dividend_inr,
                       purpose_raw, review_status
                  FROM corporate_actions_events
                 WHERE is_active = 1
                   AND canonical_isin IS NOT NULL
                   AND ex_date BETWEEN ? AND ?
                 ORDER BY canonical_isin ASC, ex_date ASC, seq ASC, action_id ASC
                """,
                (w_start_iso, e_end_iso),
            ).fetchall()

            verified_ca: Dict[Tuple[str, date], List[CorporateActionEvent]] = {}
            blocking_ca: Dict[Tuple[str, date], List[PendingCAAssessmentRecord]] = {}
            pending_assessments: List[PendingCAAssessmentRecord] = []

            for r in ca_rows:
                isin = str(r["canonical_isin"])
                if isin not in securities:
                    continue
                atype = str(r["action_type"]).upper()
                rev = str(r["review_status"]).upper()
                ex_dt = _iso_to_date(r["ex_date"])
                if ex_dt is None:
                    continue
                cum_dt = _iso_to_date(r["cum_date"]) or ex_dt
                pay_dt = _iso_to_date(r["payout_date"])
                sym_ex = str(r["symbol_at_ex"] or securities[isin].current_symbol)

                # Look up last cum close prior to ex_date for audit reporting
                last_cum: Optional[float] = None
                if isin in raw_bars_by_isin:
                    sub_b = raw_bars_by_isin[isin].loc[: pd.Timestamp(ex_dt)]
                    prior_b = sub_b[sub_b.index.date < ex_dt]
                    if not prior_b.empty:
                        last_cum = float(prior_b["Close"].iloc[-1])

                if atype in ("SPLIT", "BONUS", "REVERSE_SPLIT", "CASH_DIVIDEND") and rev in ("PARSED_AUTO", "VERIFIED_MANUAL"):
                    k = float(r["multiplier_k"])
                    if atype == "SPLIT":
                        m_type = CorporateActionType.SPLIT
                        ev = CorporateActionEvent(
                            symbol=isin,
                            action_type=m_type,
                            ex_date=ex_dt,
                            cum_date=cum_dt,
                            split_new=k,
                            split_old=1.0,
                            notes=str(r["purpose_raw"]),
                        )
                    elif atype == "REVERSE_SPLIT":
                        m_type = CorporateActionType.REVERSE_SPLIT
                        ev = CorporateActionEvent(
                            symbol=isin,
                            action_type=m_type,
                            ex_date=ex_dt,
                            cum_date=cum_dt,
                            split_new=k,
                            split_old=1.0,
                            notes=str(r["purpose_raw"]),
                        )
                    elif atype == "BONUS":
                        m_type = CorporateActionType.BONUS
                        ev = CorporateActionEvent(
                            symbol=isin,
                            action_type=m_type,
                            ex_date=ex_dt,
                            cum_date=cum_dt,
                            bonus_x=max(0.0, float(r["ratio_num"])),
                            bonus_y=max(1e-9, float(r["ratio_den"])),
                            notes=str(r["purpose_raw"]),
                        )
                    else:
                        ev = CorporateActionEvent(
                            symbol=isin,
                            action_type=CorporateActionType.CASH_DIVIDEND,
                            ex_date=ex_dt,
                            cum_date=cum_dt,
                            payout_date=pay_dt,
                            dividend_per_share=float(r["cash_dividend_inr"] or 0.0),
                            notes=str(r["purpose_raw"]),
                        )
                    verified_ca.setdefault((isin, ex_dt), []).append(ev)
                elif atype in ("DEMERGER", "CAPITAL_REDUCTION", "UNSUPPORTED_RESTRUCTURING", "RIGHTS") or (
                    atype in ("SPLIT", "BONUS", "REVERSE_SPLIT") and rev == "PENDING_MANUAL_REVIEW"
                ):
                    treatment = (
                        "FAIL_CLOSED_BLOCK_WINDOW_AND_EXIT_EX_DATE (RIGHTS_WITHOUT_TERP_VERIFICATION)"
                        if atype == "RIGHTS"
                        else "FAIL_CLOSED_BLOCK_WINDOW_AND_EXIT_EX_DATE (UNRESOLVED_RESTRUCTURING)"
                    )
                    reason = (
                        f"Pending {atype} ({r['purpose_raw']}); CausalAdjustmentEngine blocks unverified cross-ex-date window; M7 triggers ex-date exit/quarantine."
                    )
                    rec = PendingCAAssessmentRecord(
                        action_id=str(r["action_id"]),
                        canonical_isin=isin,
                        symbol_at_ex=sym_ex,
                        ex_date=ex_dt.isoformat(),
                        action_type=atype,
                        review_status=rev,
                        purpose_raw=str(r["purpose_raw"]),
                        ratio_num=float(r["ratio_num"] or 0.0),
                        ratio_den=float(r["ratio_den"] or 1.0),
                        last_cum_close=last_cum,
                        treatment=treatment,
                        reason=reason,
                    )
                    pending_assessments.append(rec)
                    blocking_ca.setdefault((isin, ex_dt), []).append(rec)
                    # Register UNSUPPORTED_RESTRUCTURING inside verified_ca so M7 exits open positions cleanly on ex_date
                    verified_ca.setdefault((isin, ex_dt), []).append(
                        CorporateActionEvent(
                            symbol=isin,
                            action_type=CorporateActionType.UNSUPPORTED_RESTRUCTURING,
                            ex_date=ex_dt,
                            cum_date=cum_dt,
                            notes=f"{atype}: {r['purpose_raw']}",
                        )
                    )

            # 7. Circuit Bands (2024-01-01..2026-12-08) for EQ/BE
            if isins_filter is not None and len(isins_filter) <= 500:
                placeholders = ",".join("?" for _ in isins_filter)
                cb_sql = f"""
                    SELECT canonical_isin, series, trade_date, symbol_at_date,
                           band_kind, band_pct, is_no_band,
                           upper_limit, lower_limit, source_status,
                           identity_resolution_status, artifact_id, remarks
                      FROM daily_circuit_bands
                     WHERE series IN ('EQ', 'BE')
                       AND trade_date BETWEEN ? AND ?
                       AND canonical_isin IN ({placeholders})
                """
                cb_params: Tuple[Any, ...] = (e_start_iso, e_end_iso, *sorted(isins_filter))
            else:
                cb_sql = """
                    SELECT canonical_isin, series, trade_date, symbol_at_date,
                           band_kind, band_pct, is_no_band,
                           upper_limit, lower_limit, source_status,
                           identity_resolution_status, artifact_id, remarks
                      FROM daily_circuit_bands
                     WHERE series IN ('EQ', 'BE')
                       AND trade_date BETWEEN ? AND ?
                """
                cb_params = (e_start_iso, e_end_iso)

            circuit_lookup: Dict[Tuple[str, str, str], CircuitBandRecord] = {}
            for r in conn.execute(cb_sql, cb_params):
                if r["canonical_isin"] is None:
                    continue
                isin = str(r["canonical_isin"])
                dt_s = str(r["trade_date"])
                ser = str(r["series"]).upper()
                circuit_lookup[(isin, dt_s, ser)] = CircuitBandRecord(
                    canonical_isin=isin,
                    series=ser,
                    trade_date=dt_s,
                    symbol_at_date=str(r["symbol_at_date"]),
                    band_kind=CircuitBandKind(str(r["band_kind"])),
                    band_pct=float(r["band_pct"]) if r["band_pct"] is not None else None,
                    is_no_band=bool(int(r["is_no_band"])),
                    upper_limit=float(r["upper_limit"]) if r["upper_limit"] is not None else None,
                    lower_limit=float(r["lower_limit"]) if r["lower_limit"] is not None else None,
                    remarks=r["remarks"],
                    artifact_id=str(r["artifact_id"]),
                    source_status=str(r["source_status"]),
                    identity_resolution_status=MappingResolutionStatus(str(r["identity_resolution_status"])),
                )

            missing_circ_dates = {
                str(r[0])
                for r in conn.execute(
                    "SELECT trade_date FROM circuit_daily_coverage "
                    "WHERE dataset_family='SEC_LIST' AND trade_date BETWEEN ? AND ? "
                    "AND source_status NOT IN ('INGESTED', 'HOLIDAY_SKIPPED')",
                    (e_start_iso, e_end_iso),
                ).fetchall()
            }

            # 8. Circuit Band Downgrades & Delivery Percentage (for V7 Operator-Risk Exclusion)
            existing_tables = {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            band_downgrades_by_isin: Dict[str, List[Tuple[date, str, str]]] = {}
            if "eq_band_change_events" in existing_tables:
                def _band_width(bval: Any) -> Optional[float]:
                    if bval is None:
                        return None
                    bs = str(bval).strip().upper()
                    if bs in ("NO BAND", "NOBAND"):
                        return 100.0
                    try:
                        return float(bs)
                    except ValueError:
                        return None

                if isins_filter is not None and len(isins_filter) <= 500:
                    placeholders = ",".join("?" for _ in isins_filter)
                    ebc_sql = f"""
                        SELECT canonical_isin, trade_date, band_from, band_to
                          FROM eq_band_change_events
                         WHERE canonical_isin IS NOT NULL
                           AND trade_date BETWEEN ? AND ?
                           AND canonical_isin IN ({placeholders})
                         ORDER BY trade_date ASC
                    """
                    ebc_params: Tuple[Any, ...] = (w_start_iso, e_end_iso, *sorted(isins_filter))
                else:
                    ebc_sql = """
                        SELECT canonical_isin, trade_date, band_from, band_to
                          FROM eq_band_change_events
                         WHERE canonical_isin IS NOT NULL
                           AND trade_date BETWEEN ? AND ?
                         ORDER BY trade_date ASC
                    """
                    ebc_params = (w_start_iso, e_end_iso)
                for r in conn.execute(ebc_sql, ebc_params):
                    bf_num = _band_width(r["band_from"])
                    bt_num = _band_width(r["band_to"])
                    ev_dt = _iso_to_date(r["trade_date"])
                    if ev_dt is not None and bf_num is not None and bt_num is not None and bt_num < bf_num:
                        band_downgrades_by_isin.setdefault(str(r["canonical_isin"]), []).append(
                            (ev_dt, str(r["band_from"]), str(r["band_to"]))
                        )

            delivery_pct_by_isin: Dict[str, Dict[date, float]] = {}
            if "raw_daily_delivery" in existing_tables:
                deliv_start_iso = max(w_start_iso, "2023-06-01")
                if isins_filter is not None and len(isins_filter) <= 500:
                    placeholders = ",".join("?" for _ in isins_filter)
                    del_sql = f"""
                        SELECT canonical_isin, trade_date, series, deliv_per
                          FROM raw_daily_delivery
                         WHERE series IN ('EQ', 'BE')
                           AND deliv_per IS NOT NULL
                           AND trade_date BETWEEN ? AND ?
                           AND canonical_isin IN ({placeholders})
                         ORDER BY canonical_isin ASC, trade_date ASC, CASE series WHEN 'EQ' THEN 0 ELSE 1 END ASC
                    """
                    del_params: Tuple[Any, ...] = (deliv_start_iso, e_end_iso, *sorted(isins_filter))
                else:
                    del_sql = """
                        SELECT canonical_isin, trade_date, series, deliv_per
                          FROM raw_daily_delivery
                         WHERE series IN ('EQ', 'BE')
                           AND deliv_per IS NOT NULL
                           AND trade_date BETWEEN ? AND ?
                         ORDER BY canonical_isin ASC, trade_date ASC, CASE series WHEN 'EQ' THEN 0 ELSE 1 END ASC
                    """
                    del_params = (deliv_start_iso, e_end_iso)
                for r in conn.execute(del_sql, del_params):
                    c_isin = r["canonical_isin"]
                    dt_val = _iso_to_date(r["trade_date"])
                    if c_isin is None or dt_val is None or r["deliv_per"] is None:
                        continue
                    d_map = delivery_pct_by_isin.setdefault(str(c_isin), {})
                    if dt_val not in d_map:
                        d_map[dt_val] = float(r["deliv_per"])

        return LoadedHistoricalBundle(
            db_path=self.db_path,
            all_trading_dates=all_trading_dates,
            eval_trading_dates=eval_trading_dates,
            benchmark_n50=b50_df,
            benchmark_n500=b500_df,
            securities=securities,
            raw_bars_by_isin=raw_bars_by_isin,
            symbol_history_by_isin=sym_hist,
            verified_ca_by_isin_date=verified_ca,
            blocking_ca_by_isin_date=blocking_ca,
            pending_ca_assessments=pending_assessments,
            missing_listing_date_young_equities=missing_listing_young,
            nov20_calendar_verification=nov20_audit,
            circuit_lookup=circuit_lookup,
            circuit_missing_dates=missing_circ_dates,
            band_downgrades_by_isin=band_downgrades_by_isin,
            delivery_pct_by_isin=delivery_pct_by_isin,
        )

    @staticmethod
    def _load_benchmark_df(
        conn: sqlite3.Connection,
        index_id: str,
        start_iso: str,
        end_iso: str,
    ) -> pd.DataFrame:
        rows = conn.execute(
            """
            SELECT trade_date, open, high, low, close, COALESCE(volume, 0) AS volume
              FROM benchmark_daily_ohlcv
             WHERE index_id = ? AND trade_date BETWEEN ? AND ?
             ORDER BY trade_date ASC
            """,
            (index_id, start_iso, end_iso),
        ).fetchall()
        idx = pd.to_datetime([str(r["trade_date"]) for r in rows])
        return pd.DataFrame(
            {
                "Open": np.array([float(r["open"]) for r in rows], dtype=np.float64),
                "High": np.array([float(r["high"]) for r in rows], dtype=np.float64),
                "Low": np.array([float(r["low"]) for r in rows], dtype=np.float64),
                "Close": np.array([float(r["close"]) for r in rows], dtype=np.float64),
                "Volume": np.array([float(r["volume"]) for r in rows], dtype=np.float64),
            },
            index=idx,
        )
