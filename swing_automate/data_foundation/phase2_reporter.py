"""Phase 2 — Raw OHLCV & Delivery Quality Reporter with Artifact Integrity Verification."""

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
class Phase2QualityResult:
    report_record: DatasetQualityReportRecord
    summary: Dict[str, Any]
    missing_confirmed_bhav_dates: Tuple[str, ...]
    missing_confirmed_delivery_dates: Tuple[str, ...]
    checksum_failures: Tuple[str, ...]


class Phase2QualityReporter:
    """
    Audits Phase 2 `raw_daily_ohlcv`, `raw_daily_delivery`, `daily_ingestion_coverage`,
    artifact SHA-256 checksums, quarantine rejections, and identity/missing-data exceptions.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def verify_all_active_artifacts(self, *, dataset_types: Optional[Tuple[str, ...]] = None) -> Dict[str, Any]:
        with self.repo.db.connect() as conn:
            if dataset_types:
                placeholders = ",".join("?" for _ in dataset_types)
                rows = conn.execute(
                    f"""
                    SELECT artifact_id, source_name, dataset_type, logical_date, ingestion_status
                      FROM raw_artifact_manifest
                     WHERE is_active = 1 AND dataset_type IN ({placeholders})
                     ORDER BY logical_date ASC, artifact_id ASC
                    """,
                    list(dataset_types),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT artifact_id, source_name, dataset_type, logical_date, ingestion_status
                      FROM raw_artifact_manifest
                     WHERE is_active = 1
                     ORDER BY logical_date ASC, artifact_id ASC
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
        verify_checksums: bool = True,
    ) -> Phase2QualityResult:
        now_utc = datetime.now(timezone.utc).isoformat()
        report_id = f"p2_qr_{uuid.uuid4().hex[:16]}"

        checksum_summary = (
            self.verify_all_active_artifacts()
            if verify_checksums
            else {"checked": 0, "verified_ok": 0, "failed": 0, "failures": []}
        )

        with self.repo.db.connect() as conn:
            ohlcv_total = int(conn.execute("SELECT COUNT(*) FROM raw_daily_ohlcv").fetchone()[0])
            ohlcv_dates = int(conn.execute("SELECT COUNT(DISTINCT trade_date) FROM raw_daily_ohlcv").fetchone()[0])
            ohlcv_isins = int(conn.execute("SELECT COUNT(DISTINCT canonical_isin) FROM raw_daily_ohlcv").fetchone()[0])
            ohlcv_min_max = conn.execute(
                "SELECT MIN(trade_date) AS mn, MAX(trade_date) AS mx FROM raw_daily_ohlcv"
            ).fetchone()

            deliv_total = int(conn.execute("SELECT COUNT(*) FROM raw_daily_delivery").fetchone()[0])
            deliv_dates = int(conn.execute("SELECT COUNT(DISTINCT trade_date) FROM raw_daily_delivery").fetchone()[0])
            deliv_isins = int(conn.execute("SELECT COUNT(DISTINCT canonical_isin) FROM raw_daily_delivery").fetchone()[0])
            deliv_min_max = conn.execute(
                "SELECT MIN(trade_date) AS mn, MAX(trade_date) AS mx FROM raw_daily_delivery"
            ).fetchone()

            ohlcv_by_year = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT SUBSTR(trade_date, 1, 4) AS yr,
                           COUNT(*) AS bar_rows,
                           COUNT(DISTINCT trade_date) AS trading_days,
                           COUNT(DISTINCT canonical_isin) AS distinct_isins,
                           SUM(CASE WHEN bar_classification = 'TRADED_PRESENT' THEN 1 ELSE 0 END) AS traded_present_bars,
                           SUM(CASE WHEN bar_classification = 'VERIFIED_ZERO_TRADE_OR_HALT' THEN 1 ELSE 0 END) AS zero_trade_bars
                      FROM raw_daily_ohlcv
                     GROUP BY yr
                     ORDER BY yr ASC
                    """
                ).fetchall()
            ]
            deliv_by_year = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT SUBSTR(trade_date, 1, 4) AS yr,
                           COUNT(*) AS deliv_rows,
                           COUNT(DISTINCT trade_date) AS trading_days,
                           COUNT(DISTINCT canonical_isin) AS distinct_isins,
                           SUM(CASE WHEN delivery_status = 'DELIVERY_AVAILABLE' THEN 1 ELSE 0 END) AS available_rows,
                           SUM(CASE WHEN delivery_status = 'NOT_APPLICABLE_T2T_DASH' THEN 1 ELSE 0 END) AS t2t_dash_rows,
                           SUM(CASE WHEN delivery_status = 'MISSING_DELIVERY_FIELDS' THEN 1 ELSE 0 END) AS missing_field_rows
                      FROM raw_daily_delivery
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
                           SUM(accepted_rows) AS sum_accepted_rows,
                           SUM(rejected_rows) AS sum_rejected_rows,
                           SUM(unresolved_identity_rows) AS sum_unresolved_identity_rows,
                           SUM(discovered_new_isins) AS sum_discovered_new_isins
                      FROM daily_ingestion_coverage
                     WHERE trade_date >= ? AND trade_date <= ?
                     GROUP BY dataset_family, expected_day_status, source_status
                     ORDER BY dataset_family ASC, expected_day_status ASC, source_status ASC
                    """,
                    (coverage_start, coverage_end),
                ).fetchall()
            ]

            missing_bhav_rows = conn.execute(
                """
                SELECT trade_date, expected_day_status, source_status, http_status, error_message
                  FROM daily_ingestion_coverage
                 WHERE dataset_family = 'CM_BHAVCOPY'
                   AND expected_day_status IN ('CONFIRMED_TRADING', 'EXCEPTIONAL_TRADING')
                   AND source_status != 'INGESTED'
                 ORDER BY trade_date ASC
                """
            ).fetchall()
            missing_deliv_rows = conn.execute(
                """
                SELECT trade_date, expected_day_status, source_status, http_status, error_message
                  FROM daily_ingestion_coverage
                 WHERE dataset_family = 'SEC_BHAVDATA_FULL'
                   AND expected_day_status IN ('CONFIRMED_TRADING', 'EXCEPTIONAL_TRADING')
                   AND source_status != 'INGESTED'
                 ORDER BY trade_date ASC
                """
            ).fetchall()

            quarantined_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT artifact_id, source_name, dataset_type, logical_date, http_status, notes
                      FROM raw_artifact_manifest
                     WHERE ingestion_status = 'QUARANTINED'
                     ORDER BY logical_date ASC, artifact_id ASC
                    """
                ).fetchall()
            ]

            exc_summary = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT exception_kind, resolution_status, COUNT(*) AS cnt
                      FROM identity_resolution_exceptions
                     GROUP BY exception_kind, resolution_status
                     ORDER BY exception_kind ASC, resolution_status ASC
                    """
                ).fetchall()
            ]

            sec_total = int(conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0])
            sym_hist_total = int(conn.execute("SELECT COUNT(*) FROM symbol_history").fetchone()[0])

            unconfirmed_resolved_via_bhav = [
                str(r["trade_date"])
                for r in conn.execute(
                    """
                    SELECT trade_date
                      FROM daily_ingestion_coverage
                     WHERE dataset_family = 'CM_BHAVCOPY'
                       AND expected_day_status = 'UNCONFIRMED_UNKNOWN'
                       AND source_status = 'INGESTED'
                     ORDER BY trade_date ASC
                    """
                ).fetchall()
            ]
            unconfirmed_404_dates = [
                str(r["trade_date"])
                for r in conn.execute(
                    """
                    SELECT trade_date
                      FROM daily_ingestion_coverage
                     WHERE dataset_family = 'CM_BHAVCOPY'
                       AND expected_day_status = 'UNCONFIRMED_UNKNOWN'
                       AND source_status = 'MISSING_SOURCE_404'
                     ORDER BY trade_date ASC
                    """
                ).fetchall()
            ]

            ohlcv_vs_deliv_date_gap = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT o.trade_date, o.ohlcv_cnt, COALESCE(d.deliv_cnt, 0) AS deliv_cnt
                      FROM (SELECT trade_date, COUNT(*) AS ohlcv_cnt FROM raw_daily_ohlcv GROUP BY trade_date) o
                      LEFT JOIN (SELECT trade_date, COUNT(*) AS deliv_cnt FROM raw_daily_delivery GROUP BY trade_date) d
                        ON o.trade_date = d.trade_date
                     WHERE COALESCE(d.deliv_cnt, 0) = 0
                     ORDER BY o.trade_date ASC
                    """
                ).fetchall()
            ]

        missing_bhav_dates = tuple(str(r["trade_date"]) for r in missing_bhav_rows)
        missing_deliv_dates = tuple(str(r["trade_date"]) for r in missing_deliv_rows)
        checksum_failures = tuple(checksum_summary["failures"])

        blocking_failures: List[str] = []
        warnings: List[str] = []
        if checksum_failures:
            blocking_failures.append(f"SHA-256 verification failed for {len(checksum_failures)} active artifacts")
        if ohlcv_total == 0:
            blocking_failures.append("raw_daily_ohlcv has 0 rows")
        if missing_bhav_dates:
            warnings.append(
                f"{len(missing_bhav_dates)} confirmed/exceptional calendar sessions missing CM_BHAVCOPY: {list(missing_bhav_dates[:10])}"
            )
        if missing_deliv_dates:
            warnings.append(
                f"{len(missing_deliv_dates)} confirmed/exceptional calendar sessions missing SEC_BHAVDATA_FULL: {list(missing_deliv_dates[:10])}"
            )

        overall_status = "PASS" if not blocking_failures else "FAIL"
        composite_score = 1.0 if not blocking_failures and not missing_bhav_dates else (0.95 if not blocking_failures else 0.0)

        summary: Dict[str, Any] = {
            "report_id": report_id,
            "generated_at_utc": now_utc,
            "coverage_start": coverage_start,
            "coverage_end": coverage_end,
            "overall_status": overall_status,
            "raw_daily_ohlcv": {
                "total_rows": ohlcv_total,
                "distinct_trade_dates": ohlcv_dates,
                "distinct_isins": ohlcv_isins,
                "min_trade_date": ohlcv_min_max["mn"] if ohlcv_min_max else None,
                "max_trade_date": ohlcv_min_max["mx"] if ohlcv_min_max else None,
                "by_year": ohlcv_by_year,
            },
            "raw_daily_delivery": {
                "total_rows": deliv_total,
                "distinct_trade_dates": deliv_dates,
                "distinct_isins": deliv_isins,
                "min_trade_date": deliv_min_max["mn"] if deliv_min_max else None,
                "max_trade_date": deliv_min_max["mx"] if deliv_min_max else None,
                "by_year": deliv_by_year,
                "ohlcv_dates_without_delivery": ohlcv_vs_deliv_date_gap,
            },
            "security_master_post_phase2": {
                "total_isins": sec_total,
                "symbol_history_intervals": sym_hist_total,
            },
            "daily_coverage_breakdown": cov_breakdown,
            "missing_confirmed_bhav_dates": list(missing_bhav_dates),
            "missing_confirmed_delivery_dates": list(missing_deliv_dates),
            "unconfirmed_weekdays_ingested_bhav": unconfirmed_resolved_via_bhav,
            "unconfirmed_weekdays_404_bhav": unconfirmed_404_dates,
            "quarantined_artifacts": quarantined_rows,
            "artifact_checksum_verification": checksum_summary,
            "identity_and_missing_exceptions": exc_summary,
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

        if json_output_path is not None:
            json_output_path.parent.mkdir(parents=True, exist_ok=True)
            json_output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        if markdown_output_path is not None:
            markdown_output_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_output_path.write_text(self._render_markdown(summary), encoding="utf-8")

        return Phase2QualityResult(
            report_record=report_rec,
            summary=summary,
            missing_confirmed_bhav_dates=missing_bhav_dates,
            missing_confirmed_delivery_dates=missing_deliv_dates,
            checksum_failures=checksum_failures,
        )

    @staticmethod
    def _render_markdown(s: Dict[str, Any]) -> str:
        lines: List[str] = [
            "# Phase 2 — Historical Raw OHLCV & Delivery Quality Report",
            "",
            f"- **Report ID:** `{s['report_id']}`",
            f"- **Generated At (UTC):** `{s['generated_at_utc']}`",
            f"- **Coverage Window:** `{s['coverage_start']}` .. `{s['coverage_end']}`",
            f"- **Overall Status:** **{s['overall_status']}**",
            f"- **SHA-256 Artifact Verification:** `{s['artifact_checksum_verification']['verified_ok']}` / `{s['artifact_checksum_verification']['checked']}` verified (`{s['artifact_checksum_verification']['failed']}` failed)",
            "",
            "## 1. Raw Daily OHLCV (`raw_daily_ohlcv`)",
            f"- Total immutable bars: **{s['raw_daily_ohlcv']['total_rows']:,}**",
            f"- Distinct trading dates: **{s['raw_daily_ohlcv']['distinct_trade_dates']}** (`{s['raw_daily_ohlcv']['min_trade_date']}` .. `{s['raw_daily_ohlcv']['max_trade_date']}`)",
            f"- Distinct canonical ISINs: **{s['raw_daily_ohlcv']['distinct_isins']:,}**",
            f"- Post-Phase 2 `security_master`: **{s['security_master_post_phase2']['total_isins']:,}** ISINs, **{s['security_master_post_phase2']['symbol_history_intervals']:,}** `symbol_history` intervals",
            "",
            "| Year | Trading Days | Total Bars | Distinct ISINs | `TRADED_PRESENT` | `VERIFIED_ZERO_TRADE_OR_HALT` |",
            "|---:|---:|---:|---:|---:|---:|",
        ]
        for row in s["raw_daily_ohlcv"]["by_year"]:
            lines.append(
                f"| {row['yr']} | {row['trading_days']} | {row['bar_rows']:,} | {row['distinct_isins']:,} | "
                f"{row['traded_present_bars']:,} | {row['zero_trade_bars']:,} |"
            )

        lines.extend(
            [
                "",
                "## 2. Raw Daily Delivery (`raw_daily_delivery` from `sec_bhavdata_full`)",
                f"- Total immutable delivery rows: **{s['raw_daily_delivery']['total_rows']:,}**",
                f"- Distinct dates: **{s['raw_daily_delivery']['distinct_trade_dates']}** (`{s['raw_daily_delivery']['min_trade_date']}` .. `{s['raw_daily_delivery']['max_trade_date']}`)",
                f"- Distinct canonical ISINs: **{s['raw_daily_delivery']['distinct_isins']:,}**",
                "",
                "| Year | Trading Days | Delivery Rows | `DELIVERY_AVAILABLE` | `NOT_APPLICABLE_T2T_DASH` | `MISSING_DELIVERY_FIELDS` |",
                "|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in s["raw_daily_delivery"]["by_year"]:
            lines.append(
                f"| {row['yr']} | {row['trading_days']} | {row['deliv_rows']:,} | "
                f"{row['available_rows']:,} | {row['t2t_dash_rows']:,} | {row['missing_field_rows']:,} |"
            )

        lines.extend(
            [
                "",
                "## 3. Daily Source Coverage Breakdown (`daily_ingestion_coverage`)",
                "",
                "| Dataset Family | Expected Calendar Status | Source Status | Days | Total Rows | Accepted | Rejected | Unresolved ID | New ISINs |",
                "|---|---|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in s["daily_coverage_breakdown"]:
            lines.append(
                f"| `{row['dataset_family']}` | `{row['expected_day_status']}` | `{row['source_status']}` | "
                f"{row['day_count']} | {row['sum_total_rows']:,} | {row['sum_accepted_rows']:,} | "
                f"{row['sum_rejected_rows']:,} | {row['sum_unresolved_identity_rows']:,} | {row['sum_discovered_new_isins']:,} |"
            )

        lines.extend(
            [
                "",
                "## 4. Quarantined Payloads & Stale-Date Rejections",
                f"- Quarantined count: **{len(s['quarantined_artifacts'])}**",
            ]
        )
        for q in s["quarantined_artifacts"]:
            lines.append(
                f"  - `{q['artifact_id']}` | `{q['source_name']}` | `{q['logical_date']}` | HTTP `{q['http_status']}` | {q['notes']}"
            )

        lines.extend(
            [
                "",
                "## 5. Missing Confirmed Sessions & Identity Exception Counts",
                f"- Confirmed/exceptional dates missing CM Bhavcopy: **{len(s['missing_confirmed_bhav_dates'])}** `{s['missing_confirmed_bhav_dates'][:15]}`",
                f"- Confirmed/exceptional dates missing `sec_bhavdata_full`: **{len(s['missing_confirmed_delivery_dates'])}** `{s['missing_confirmed_delivery_dates'][:15]}`",
                f"- Phase 1 `UNCONFIRMED_UNKNOWN` weekdays with Bhavcopy INGESTED: **{len(s['unconfirmed_weekdays_ingested_bhav'])}** `{s['unconfirmed_weekdays_ingested_bhav']}`",
                f"- Phase 1 `UNCONFIRMED_UNKNOWN` weekdays returning 404 (not fabricated): **{len(s['unconfirmed_weekdays_404_bhav'])}**",
                "",
                "| Exception Kind | Resolution Status | Count |",
                "|---|---|---:|",
            ]
        )
        for e in s["identity_and_missing_exceptions"]:
            lines.append(f"| `{e['exception_kind']}` | `{e['resolution_status']}` | {e['cnt']:,} |")
        return "\n".join(lines) + "\n"

