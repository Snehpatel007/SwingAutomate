"""Phase 5A — Historical Benchmark OHLC/TRI Coverage & Reconciliation Reporter."""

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
class Phase5BenchmarkReportResult:
    report_record: DatasetQualityReportRecord
    summary: Dict[str, Any]
    checksum_failures: Tuple[str, ...]


class Phase5BenchmarkReporter:
    """
    Audits `benchmark_daily_ohlcv`, `benchmark_reconciliation_log`, calendar alignment,
    TRI/NTR completeness, `ind_close_all` OHLC parity, and immutable vault SHA-256 checksums.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def verify_benchmark_artifacts(self) -> Dict[str, Any]:
        with self.repo.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT artifact_id, source_name, logical_date
                  FROM raw_artifact_manifest
                 WHERE is_active = 1
                   AND source_name IN ('NIFTY_INDICES_HISTORICAL_API', 'NIFTY_INDICES_TRI_API', 'NSE_IND_CLOSE_ALL')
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
        coverage_end: str = "2026-12-08",
        markdown_output_path: Optional[Path] = None,
        json_output_path: Optional[Path] = None,
        verify_checksums: bool = True,
    ) -> Phase5BenchmarkReportResult:
        now_utc = datetime.now(timezone.utc).isoformat()
        report_id = f"p5a_qr_{uuid.uuid4().hex[:16]}"
        checksum_summary = (
            self.verify_benchmark_artifacts()
            if verify_checksums
            else {"checked": 0, "verified_ok": 0, "failed": 0, "failures": []}
        )

        with self.repo.db.connect() as conn:
            confirmed_trading_days = int(
                conn.execute(
                    """
                    SELECT COUNT(*)
                      FROM trading_calendar
                     WHERE session_date BETWEEN ? AND ?
                       AND session_status IN ('CONFIRMED_TRADING', 'EXCEPTIONAL_TRADING')
                    """,
                    (coverage_start, coverage_end),
                ).fetchone()[0]
            )
            equity_sessions = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT trade_date) FROM raw_daily_ohlcv WHERE trade_date BETWEEN ? AND ?",
                    (coverage_start, coverage_end),
                ).fetchone()[0]
            )

            per_index: Dict[str, Any] = {}
            missing_any = 0
            inconsistent_any = 0

            for idx_id in ("NIFTY_50", "NIFTY_500"):
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt,
                           MIN(trade_date) AS min_dt,
                           MAX(trade_date) AS max_dt,
                           SUM(CASE WHEN tri_close IS NOT NULL THEN 1 ELSE 0 END) AS tri_cnt,
                           SUM(CASE WHEN ntr_close IS NOT NULL THEN 1 ELSE 0 END) AS ntr_cnt,
                           SUM(CASE WHEN volume IS NOT NULL THEN 1 ELSE 0 END) AS vol_cnt,
                           SUM(CASE WHEN turnover_inr IS NOT NULL THEN 1 ELSE 0 END) AS turnover_cnt,
                           SUM(CASE WHEN pe IS NOT NULL THEN 1 ELSE 0 END) AS pe_cnt,
                           SUM(CASE WHEN pb IS NOT NULL THEN 1 ELSE 0 END) AS pb_cnt,
                           SUM(CASE WHEN div_yield IS NOT NULL THEN 1 ELSE 0 END) AS div_cnt,
                           SUM(CASE WHEN open <= 0 OR high <= 0 OR low <= 0 OR close <= 0 OR high < low OR high < open OR high < close OR low > open OR low > close THEN 1 ELSE 0 END) AS bad_ohlc
                      FROM benchmark_daily_ohlcv
                     WHERE index_id = ?
                       AND trade_date BETWEEN ? AND ?
                    """,
                    (idx_id, coverage_start, coverage_end),
                ).fetchone()

                recon_rows = conn.execute(
                    """
                    SELECT reconciliation_status, COUNT(*) AS cnt, MAX(max_ohlc_abs_diff) AS peak_diff
                      FROM benchmark_reconciliation_log
                     WHERE index_id = ? AND trade_date BETWEEN ? AND ?
                     GROUP BY reconciliation_status
                     ORDER BY cnt DESC
                    """,
                    (idx_id, coverage_start, coverage_end),
                ).fetchall()
                recon_breakdown = {str(r["reconciliation_status"]): int(r["cnt"]) for r in recon_rows}
                peak_diff = max(
                    [float(r["peak_diff"]) for r in recon_rows if r["peak_diff"] is not None],
                    default=None,
                )
                missing_cnt = recon_breakdown.get("MISSING_BENCHMARK_BAR", 0)
                missing_tri = recon_breakdown.get("MISSING_TRI", 0)
                ohlc_mismatch = recon_breakdown.get("OHLC_MISMATCH", 0)
                hol_conflict = recon_breakdown.get("CALENDAR_HOLIDAY_CONFLICT", 0)
                bad_ohlc = int(row["bad_ohlc"] or 0)

                missing_any += missing_cnt + missing_tri
                inconsistent_any += ohlc_mismatch + hol_conflict + bad_ohlc

                missing_dates = [
                    str(r[0])
                    for r in conn.execute(
                        """
                        SELECT trade_date
                          FROM benchmark_reconciliation_log
                         WHERE index_id = ? AND trade_date BETWEEN ? AND ?
                           AND reconciliation_status IN ('MISSING_BENCHMARK_BAR', 'MISSING_TRI', 'OHLC_MISMATCH', 'CALENDAR_HOLIDAY_CONFLICT')
                         ORDER BY trade_date ASC
                        """,
                        (idx_id, coverage_start, coverage_end),
                    ).fetchall()
                ]

                bar_cnt = int(row["cnt"] or 0)
                tri_cnt = int(row["tri_cnt"] or 0)
                ntr_cnt = int(row["ntr_cnt"] or 0)
                cov_pct = round(100.0 * bar_cnt / confirmed_trading_days, 2) if confirmed_trading_days > 0 else 0.0
                per_index[idx_id] = {
                    "rows": bar_cnt,
                    "min_date": row["min_dt"],
                    "max_date": row["max_dt"],
                    "coverage_vs_confirmed_trading_pct": cov_pct,
                    "tri_rows": tri_cnt,
                    "ntr_rows": ntr_cnt,
                    "volume_rows": int(row["vol_cnt"] or 0),
                    "turnover_rows": int(row["turnover_cnt"] or 0),
                    "pe_rows": int(row["pe_cnt"] or 0),
                    "pb_rows": int(row["pb_cnt"] or 0),
                    "div_yield_rows": int(row["div_cnt"] or 0),
                    "bad_ohlc_geometry": bad_ohlc,
                    "max_ohlc_abs_diff_vs_ind_close_all": peak_diff,
                    "reconciliation_breakdown": recon_breakdown,
                    "anomalous_or_missing_dates": missing_dates,
                }

        all_complete = (
            confirmed_trading_days > 0
            and per_index["NIFTY_50"]["rows"] >= confirmed_trading_days
            and per_index["NIFTY_500"]["rows"] >= confirmed_trading_days
            and (equity_sessions == 0 or per_index["NIFTY_50"]["rows"] >= equity_sessions)
            and (equity_sessions == 0 or per_index["NIFTY_500"]["rows"] >= equity_sessions)
            and per_index["NIFTY_50"]["tri_rows"] == per_index["NIFTY_50"]["rows"]
            and per_index["NIFTY_500"]["tri_rows"] == per_index["NIFTY_500"]["rows"]
            and missing_any == 0
            and inconsistent_any == 0
            and checksum_summary["failed"] == 0
        )
        blocking_failures: List[str] = []
        warnings: List[str] = []
        if checksum_summary["failed"] > 0:
            blocking_failures.append(f"SHA-256 failures: {checksum_summary['failed']}")
        if inconsistent_any > 0:
            blocking_failures.append(f"Inconsistent benchmark rows/OHLC mismatches: {inconsistent_any}")
        if missing_any > 0:
            blocking_failures.append(f"Missing confirmed benchmark/TRI sessions: {missing_any}")

        if checksum_summary["failed"] > 0 or inconsistent_any > 0:
            overall_status = "FAIL"
            detail_status = "FAIL"
            score = 0.0
        elif all_complete:
            overall_status = "PASS"
            detail_status = "PASS"
            score = 100.0
        else:
            overall_status = "FAIL"
            detail_status = "PARTIAL" if (per_index["NIFTY_50"]["rows"] > 0 or per_index["NIFTY_500"]["rows"] > 0) else "FAIL"
            total_got = per_index["NIFTY_50"]["rows"] + per_index["NIFTY_500"]["rows"]
            total_exp = max(1, 2 * confirmed_trading_days)
            score = round(100.0 * min(total_got, total_exp) / total_exp, 2)

        summary: Dict[str, Any] = {
            "report_id": report_id,
            "dataset_name": "PHASE5_BENCHMARKS",
            "generated_at_utc": now_utc,
            "coverage_window": {"start": coverage_start, "end": coverage_end},
            "status": detail_status,
            "overall_status": overall_status,
            "quality_score": score,
            "confirmed_trading_days": confirmed_trading_days,
            "equity_ohlcv_distinct_dates": equity_sessions,
            "indices": per_index,
            "checksum_verification": checksum_summary,
            "blocking_failures": blocking_failures,
            "warnings": warnings,
        }

        report_record = DatasetQualityReportRecord(
            report_id=report_id,
            validation_tier=(
                ValidationTier.TIER2_FULL_STRATEGY
                if all_complete
                else ValidationTier.TIER0_SETUP
            ),
            generated_at_utc=now_utc,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            overall_status=overall_status,
            composite_score=score,
            per_dataset_json=json.dumps(summary, sort_keys=True),
            blocking_failures_json=json.dumps(blocking_failures),
            warnings_json=json.dumps(warnings),
        )
        self.repo.insert_quality_report(report_record)

        if json_output_path is not None:
            json_output_path.parent.mkdir(parents=True, exist_ok=True)
            json_output_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        if markdown_output_path is not None:
            markdown_output_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_output_path.write_text(self._render_markdown(summary), encoding="utf-8")

        return Phase5BenchmarkReportResult(
            report_record=report_record,
            summary=summary,
            checksum_failures=tuple(checksum_summary["failures"]),
        )

    @staticmethod
    def _render_markdown(summary: Dict[str, Any]) -> str:
        lines = [
            "# Phase 5A — Historical Benchmark OHLC & TRI/NTR Ingestion Report",
            "",
            f"- **Report ID:** `{summary['report_id']}`",
            f"- **Generated At (UTC):** `{summary['generated_at_utc']}`",
            f"- **Coverage Window:** `{summary['coverage_window']['start']}` .. `{summary['coverage_window']['end']}`",
            f"- **Confirmed Trading Days (Calendar):** `{summary['confirmed_trading_days']}`",
            f"- **Phase 2 Equity OHLCV Distinct Dates:** `{summary['equity_ohlcv_distinct_dates']}`",
            f"- **Overall Status:** **{summary['status']}** (Quality Score: `{summary['quality_score']}`)",
            "",
            "## Index Coverage & TRI/NTR Completeness",
            "",
            "| Index ID | Rows | Date Span | Coverage % | TRI Rows | NTR Rows | `ind_close_all` Enriched (Turnover) | Max OHLC Diff vs `ind_close_all` | Bad OHLC Geometry |",
            "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for idx_id in ("NIFTY_50", "NIFTY_500"):
            info = summary["indices"][idx_id]
            peak = (
                f"{info['max_ohlc_abs_diff_vs_ind_close_all']:.4f}"
                if info["max_ohlc_abs_diff_vs_ind_close_all"] is not None
                else "N/A"
            )
            span = f"{info['min_date']}..{info['max_date']}" if info["min_date"] else "NONE"
            lines.append(
                f"| `{idx_id}` | {info['rows']} | `{span}` | {info['coverage_vs_confirmed_trading_pct']:.2f}% | "
                f"{info['tri_rows']} | {info['ntr_rows']} | {info['turnover_rows']} | {peak} | {info['bad_ohlc_geometry']} |"
            )

        lines.extend(["", "## Reconciliation Breakdown", ""])
        for idx_id in ("NIFTY_50", "NIFTY_500"):
            lines.append(f"### `{idx_id}`")
            for k, v in sorted(summary["indices"][idx_id]["reconciliation_breakdown"].items()):
                lines.append(f"- `{k}`: `{v}`")
            anom = summary["indices"][idx_id]["anomalous_or_missing_dates"]
            lines.append(f"- Anomalous/Missing Dates: `{len(anom)}` ({anom[:10]})")
            lines.append("")

        chk = summary["checksum_verification"]
        lines.extend(
            [
                "## Artifact SHA-256 Verification",
                "",
                f"- Checked: `{chk['checked']}`",
                f"- Verified OK: `{chk['verified_ok']}`",
                f"- Failed: `{chk['failed']}`",
                "",
            ]
        )
        return "\n".join(lines)
