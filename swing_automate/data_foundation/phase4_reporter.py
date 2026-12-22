"""Phase 4 — Historical Circuit Band Coverage, Exception & Reconciliation Reporter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import uuid

from swing_automate.data_foundation.models import (
    DatasetQualityReportRecord,
    ValidationTier,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository


@dataclass(frozen=True)
class Phase4QualityResult:
    report_record: DatasetQualityReportRecord
    summary: Dict[str, Any]
    missing_confirmed_sec_list_dates: Tuple[str, ...]
    checksum_failures: Tuple[str, ...]


class Phase4QualityReporter:
    """
    Audits `daily_circuit_bands`, `eq_band_change_events`, `circuit_daily_coverage`,
    identity/conflicting exceptions, core equity OHLCV bar coverage, and vault SHA-256 integrity.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def verify_circuit_artifacts(self) -> Dict[str, Any]:
        with self.repo.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT artifact_id, source_name, logical_date
                  FROM raw_artifact_manifest
                 WHERE is_active = 1
                   AND source_name IN ('NSE_SEC_LIST', 'NSE_EQ_BAND_CHANGES')
                 ORDER BY logical_date ASC, source_name ASC, artifact_id ASC
                """
            ).fetchall()

        verified = 0
        failures: List[str] = []
        for row in rows:
            art_id = str(row["artifact_id"])
            try:
                self.repo.vault.verify_artifact(art_id)
                verified += 1
            except Exception as exc:
                failures.append(f"{art_id} ({row['source_name']} {row['logical_date']}): {exc}")
        return {
            "checked": len(rows),
            "verified_ok": verified,
            "failed": len(failures),
            "failures": failures,
        }

    def generate_report(
        self,
        *,
        coverage_start: str = "2022-01-01",
        coverage_end: str = "2026-12-31",
        markdown_output_path: Optional[Path] = None,
        json_output_path: Optional[Path] = None,
        exceptions_output_path: Optional[Path] = None,
        verify_checksums: bool = True,
    ) -> Phase4QualityResult:
        now_utc = datetime.now(timezone.utc).isoformat()
        report_id = f"p4_qr_{uuid.uuid4().hex[:16]}"
        checksum_summary = (
            self.verify_circuit_artifacts()
            if verify_checksums
            else {"checked": 0, "verified_ok": 0, "failed": 0, "failures": []}
        )

        with self.repo.db.connect() as conn:
            cb_total = int(conn.execute("SELECT COUNT(*) FROM daily_circuit_bands").fetchone()[0])
            cb_dates = int(conn.execute("SELECT COUNT(DISTINCT trade_date) FROM daily_circuit_bands").fetchone()[0])
            cb_isins = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT canonical_isin) FROM daily_circuit_bands WHERE canonical_isin IS NOT NULL"
                ).fetchone()[0]
            )
            cb_min_max = conn.execute(
                "SELECT MIN(trade_date) AS mn, MAX(trade_date) AS mx FROM daily_circuit_bands"
            ).fetchone()

            band_dist = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT band_kind, band_pct, is_no_band, source_status, COUNT(*) AS cnt
                      FROM daily_circuit_bands
                     GROUP BY band_kind, band_pct, is_no_band, source_status
                     ORDER BY cnt DESC, band_kind ASC, band_pct ASC
                    """
                ).fetchall()
            ]
            by_year = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT SUBSTR(trade_date, 1, 4) AS yr,
                           COUNT(DISTINCT trade_date) AS dates,
                           COUNT(*) AS total_rows,
                           SUM(CASE WHEN band_kind = 'FIXED_BAND' THEN 1 ELSE 0 END) AS fixed_band_rows,
                           SUM(CASE WHEN band_kind = 'EXPLICIT_NO_BAND' THEN 1 ELSE 0 END) AS no_band_rows,
                           SUM(CASE WHEN identity_resolution_status != 'RESOLVED' THEN 1 ELSE 0 END) AS unresolved_or_ambig,
                           SUM(CASE WHEN band_kind = 'CORRUPTED_SOURCE' THEN 1 ELSE 0 END) AS corrupted_or_conflict
                      FROM daily_circuit_bands
                     GROUP BY yr
                     ORDER BY yr ASC
                    """
                ).fetchall()
            ]
            cov_breakdown = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT dataset_family, expected_day_status, source_status, COUNT(*) AS day_count,
                           SUM(total_rows) AS sum_total_rows,
                           SUM(fixed_band_rows) AS sum_fixed,
                           SUM(no_band_rows) AS sum_no_band,
                           SUM(unresolved_identity_rows) AS sum_unresolved,
                           SUM(ambiguous_identity_rows) AS sum_ambiguous,
                           SUM(conflicting_rows) AS sum_conflicting,
                           SUM(reconciled_band_changes) AS sum_reconciled
                      FROM circuit_daily_coverage
                     WHERE trade_date >= ? AND trade_date <= ?
                     GROUP BY dataset_family, expected_day_status, source_status
                     ORDER BY dataset_family ASC, expected_day_status ASC, source_status ASC
                    """,
                    (coverage_start, coverage_end),
                ).fetchall()
            ]

            missing_confirmed_sec = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT trade_date, expected_day_status, source_status, http_status, error_message
                      FROM circuit_daily_coverage
                     WHERE dataset_family = 'SEC_LIST'
                       AND expected_day_status IN ('CONFIRMED_TRADING', 'EXCEPTIONAL_TRADING')
                       AND source_status != 'INGESTED'
                     ORDER BY trade_date ASC
                    """
                ).fetchall()
            ]

            eq_changes_recon = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT reconciliation_status, COUNT(*) AS cnt
                      FROM eq_band_change_events
                     GROUP BY reconciliation_status
                     ORDER BY cnt DESC
                    """
                ).fetchall()
            ]

            # Core equity (EQ/BE/SM/BZ) Bhavcopy bars paired against daily_circuit_bands
            ohlcv_core_parity = conn.execute(
                """
                SELECT COUNT(*) AS core_bars,
                       SUM(CASE WHEN cb.band_id IS NOT NULL THEN 1 ELSE 0 END) AS matched_circuit_bars
                  FROM raw_daily_ohlcv o
                  LEFT JOIN daily_circuit_bands cb
                    ON cb.canonical_isin = o.canonical_isin
                   AND cb.trade_date = o.trade_date
                   AND cb.series = o.series
                 WHERE o.series IN ('EQ', 'BE', 'SM', 'BZ')
                """
            ).fetchone()

            circuit_exceptions_summary = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT exception_kind, resolution_status, COUNT(*) AS cnt
                      FROM identity_resolution_exceptions
                     WHERE exception_kind LIKE 'CIRCUIT_%' OR exception_kind = 'MISSING_CIRCUIT_SESSION_SOURCE'
                     GROUP BY exception_kind, resolution_status
                     ORDER BY exception_kind ASC, resolution_status ASC
                    """
                ).fetchall()
            ]

            unresolved_sample_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT exception_kind, logical_date, symbol, series, reported_isin, resolution_status, details_json
                      FROM identity_resolution_exceptions
                     WHERE exception_kind LIKE 'CIRCUIT_%' OR exception_kind = 'MISSING_CIRCUIT_SESSION_SOURCE'
                     ORDER BY logical_date ASC, symbol ASC
                     LIMIT 500
                    """
                ).fetchall()
            ]

            spot_checks: Dict[str, List[Dict[str, Any]]] = {}
            for sym_label, isin in (
                ("HDFCBANK", "INE040A01034"),
                ("HDFC", "INE001A01036"),
                ("IDFC", "INE043D01016"),
                ("MINDTREE", "INE018I01017"),
                ("LTI->LTIM->LTM", "INE214T01019"),
                ("VERTOZ", "INE188Y01015"),
            ):
                rows_s = conn.execute(
                    """
                    SELECT trade_date, symbol_at_date, series, band_kind, band_pct, is_no_band, source_status
                      FROM daily_circuit_bands
                     WHERE canonical_isin = ?
                     ORDER BY trade_date ASC
                    """,
                    (isin,),
                ).fetchall()
                distinct_combos: List[Dict[str, Any]] = []
                prev_sig = None
                for rs in rows_s:
                    sig = (rs["symbol_at_date"], rs["series"], rs["band_kind"], rs["band_pct"])
                    if sig != prev_sig:
                        distinct_combos.append(dict(rs))
                        prev_sig = sig
                spot_checks[sym_label] = {
                    "total_days": len(rows_s),
                    "transitions": distinct_combos[:20],
                }  # type: ignore[assignment]

        missing_dates = tuple(str(r["trade_date"]) for r in missing_confirmed_sec)
        checksum_failures = tuple(checksum_summary["failures"])

        core_total = int(ohlcv_core_parity["core_bars"] or 0) if ohlcv_core_parity else 0
        core_matched = int(ohlcv_core_parity["matched_circuit_bars"] or 0) if ohlcv_core_parity else 0
        core_cov_pct = (100.0 * core_matched / core_total) if core_total > 0 else 0.0

        blocking_failures: List[str] = []
        warnings: List[str] = []
        if checksum_failures:
            blocking_failures.append(f"Circuit SHA-256 verification failed for {len(checksum_failures)} artifacts")
        if cb_total == 0:
            blocking_failures.append("daily_circuit_bands has 0 rows")
        if missing_dates:
            warnings.append(f"{len(missing_dates)} confirmed trading sessions missing SEC_LIST: {list(missing_dates[:15])}")

        overall_status = "PASS" if not blocking_failures else "FAIL"
        composite_score = 100.0 if not blocking_failures and not missing_dates else (98.0 if not blocking_failures else 0.0)

        summary: Dict[str, Any] = {
            "report_id": report_id,
            "generated_at_utc": now_utc,
            "coverage_start": coverage_start,
            "coverage_end": coverage_end,
            "overall_status": overall_status,
            "daily_circuit_bands": {
                "total_rows": cb_total,
                "distinct_dates": cb_dates,
                "distinct_canonical_isins": cb_isins,
                "min_date": cb_min_max["mn"] if cb_min_max else None,
                "max_date": cb_min_max["mx"] if cb_min_max else None,
                "by_year": by_year,
                "band_distribution": band_dist,
            },
            "core_equity_ohlcv_circuit_parity": {
                "core_equity_ohlcv_bars": core_total,
                "matched_circuit_bars": core_matched,
                "coverage_pct": round(core_cov_pct, 4),
            },
            "circuit_daily_coverage_breakdown": cov_breakdown,
            "eq_band_changes_reconciliation": eq_changes_recon,
            "missing_confirmed_sec_list_dates": list(missing_dates),
            "circuit_exceptions_summary": circuit_exceptions_summary,
            "spot_checks": spot_checks,
            "artifact_checksum_verification": checksum_summary,
            "adapter_limitations": [
                (
                    "Frozen M4/M5 CircuitFilter.evaluate requires numeric circuit_band_pct > 0 or limits "
                    "for status='AVAILABLE_VALID'; it has no native EXPLICIT_NO_BAND branch. Under "
                    "no_band_policy='STRICT_FROZEN_M4', NSE 'No Band' rows emit circuit_band_pct=None "
                    "and fail with CIRCUIT_STATUS_DATA_CONTRADICTION; under 'MAPPED_NO_BAND_100PCT', "
                    "confirmed EXPLICIT_NO_BAND rows map to 100.0% without mutating M4/M5 source."
                )
            ],
            "blocking_failures": blocking_failures,
            "warnings": warnings,
        }

        report_rec = DatasetQualityReportRecord(
            report_id=report_id,
            validation_tier=ValidationTier.TIER0_SETUP,
            generated_at_utc=now_utc,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            overall_status=overall_status,
            composite_score=composite_score,
            per_dataset_json=json.dumps(summary),
            blocking_failures_json=json.dumps(blocking_failures),
            warnings_json=json.dumps(warnings),
        )
        self.repo.insert_quality_report(report_rec)

        if exceptions_output_path is not None:
            exceptions_output_path.parent.mkdir(parents=True, exist_ok=True)
            exceptions_output_path.write_text(
                json.dumps(
                    {
                        "report_id": report_id,
                        "generated_at_utc": now_utc,
                        "summary": circuit_exceptions_summary,
                        "sample_items": unresolved_sample_rows,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        if json_output_path is not None:
            json_output_path.parent.mkdir(parents=True, exist_ok=True)
            json_output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        if markdown_output_path is not None:
            markdown_output_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_output_path.write_text(self._render_markdown(summary), encoding="utf-8")

        return Phase4QualityResult(
            report_record=report_rec,
            summary=summary,
            missing_confirmed_sec_list_dates=missing_dates,
            checksum_failures=checksum_failures,
        )

    @staticmethod
    def _render_markdown(s: Dict[str, Any]) -> str:
        cb = s["daily_circuit_bands"]
        par = s["core_equity_ohlcv_circuit_parity"]
        lines: List[str] = [
            "# Phase 4 — Historical Circuit Band Ingestion & M4 Gate 10 Replay Report",
            "",
            f"- **Report ID:** `{s['report_id']}`",
            f"- **Generated At (UTC):** `{s['generated_at_utc']}`",
            f"- **Coverage Window:** `{s['coverage_start']}` .. `{s['coverage_end']}`",
            f"- **Overall Status:** **{s['overall_status']}**",
            f"- **Vault SHA-256 Verification:** `{s['artifact_checksum_verification']['verified_ok']}` / `{s['artifact_checksum_verification']['checked']}` verified (`{s['artifact_checksum_verification']['failed']}` failed)",
            "",
            "## 1. Historical Circuit Band Ledger (`daily_circuit_bands`)",
            f"- Total circuit rows: **{cb['total_rows']:,}**",
            f"- Distinct trading dates: **{cb['distinct_dates']}** (`{cb['min_date']}` .. `{cb['max_date']}`)",
            f"- Distinct resolved canonical ISINs: **{cb['distinct_canonical_isins']:,}**",
            f"- Core equity OHLCV (`EQ`/`BE`/`SM`/`BZ`) circuit match rate: **{par['matched_circuit_bars']:,}** / **{par['core_equity_ohlcv_bars']:,}** (**{par['coverage_pct']:.2f}%**)",
            f"- Missing confirmed trading dates for `SEC_LIST`: **{len(s['missing_confirmed_sec_list_dates'])}** `{s['missing_confirmed_sec_list_dates'][:20]}`",
            "",
            "| Year | Dates | Total Rows | `FIXED_BAND` | `EXPLICIT_NO_BAND` | Unresolved/Ambiguous ID | Conflicting/Corrupted |",
            "|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in cb["by_year"]:
            lines.append(
                f"| {r['yr']} | {r['dates']} | {r['total_rows']:,} | {r['fixed_band_rows']:,} | "
                f"{r['no_band_rows']:,} | {r['unresolved_or_ambig']:,} | {r['corrupted_or_conflict']:,} |"
            )

        lines.extend(
            [
                "",
                "## 2. Daily Coverage Breakdown (`circuit_daily_coverage`)",
                "",
                "| Dataset Family | Expected Day Status | Source Status | Days | Total Rows | Fixed Band | No Band | Unresolved ID | Conflicting | Reconciled Changes |",
                "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for r in s["circuit_daily_coverage_breakdown"]:
            lines.append(
                f"| `{r['dataset_family']}` | `{r['expected_day_status']}` | `{r['source_status']}` | "
                f"{r['day_count']} | {r['sum_total_rows']:,} | {r['sum_fixed']:,} | {r['sum_no_band']:,} | "
                f"{r['sum_unresolved']:,} | {r['sum_conflicting']:,} | {r['sum_reconciled']:,} |"
            )

        lines.extend(
            [
                "",
                "## 3. `eq_band_changes` Reconciliation & Circuit Exceptions",
                "",
                "| Reconciliation Status | Count |",
                "|---|---:|",
            ]
        )
        for r in s["eq_band_changes_reconciliation"]:
            lines.append(f"| `{r['reconciliation_status']}` | {r['cnt']:,} |")

        lines.extend(["", "| Exception Kind | Resolution Status | Count |", "|---|---|---:|"])
        for r in s["circuit_exceptions_summary"]:
            lines.append(f"| `{r['exception_kind']}` | `{r['resolution_status']}` | {r['cnt']:,} |")

        lines.extend(["", "## 4. Historical Identity & Band Transition Spot Checks"])
        for label, info in s["spot_checks"].items():
            lines.append(f"\n### {label} (`{info['total_days']}` daily rows)")
            lines.append("| First Date of State | Symbol@Date | Series | Band Kind | Band % | No Band |")
            lines.append("|---|---|---|---|---:|---|")
            for tr in info["transitions"][:10]:
                lines.append(
                    f"| `{tr['trade_date']}` | `{tr['symbol_at_date']}` | `{tr['series']}` | "
                    f"`{tr['band_kind']}` | {tr['band_pct'] if tr['band_pct'] is not None else 'None'} | {bool(tr['is_no_band'])} |"
                )

        lines.extend(["", "## 5. Frozen M4/M5 Gate 10 Adapter Limitations"])
        for lim in s["adapter_limitations"]:
            lines.append(f"- {lim}")
        return "\n".join(lines) + "\n"

