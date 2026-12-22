"""Phase 5B — Point-in-Time Constituent Readiness, Procurement Dependency & Exception Reporter."""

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
from swing_automate.data_foundation.pit_universe_builder import (
    PITUniverseBuilder,
    PITValidationResult,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository


@dataclass(frozen=True)
class Phase5PITReportResult:
    report_record: DatasetQualityReportRecord
    summary: Dict[str, Any]
    validation_results: Dict[str, PITValidationResult]
    checksum_failures: Tuple[str, ...]


class Phase5PITReporter:
    """
    Audits Workstream B PIT membership state, procurement dependencies, anchor verification,
    Jan-2022 baseline & event ledger readiness, and writes fail-closed quality reports.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo
        self.builder = PITUniverseBuilder(repo)

    def verify_pit_artifacts(self) -> Dict[str, Any]:
        with self.repo.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT artifact_id, source_name, logical_date
                  FROM raw_artifact_manifest
                 WHERE is_active = 1
                   AND source_name IN (
                       'NIFTY_CONSTITUENT_LIST_CSV',
                       'NIFTY_MONTHLY_WEIGHTAGE_PDF',
                       'NIFTY_PRESS_RELEASE_PDF',
                       'VENDOR_EOD_CONSTITUENTS',
                       'MANUAL_CIRCULAR_AUDIT'
                   )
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
        exceptions_output_path: Optional[Path] = None,
        verify_checksums: bool = True,
    ) -> Phase5PITReportResult:
        now_utc = datetime.now(timezone.utc).isoformat()
        report_id = f"p5b_qr_{uuid.uuid4().hex[:16]}"
        vendor_status = self.builder.inspect_procured_vendor_sources()
        checksum_summary = (
            self.verify_pit_artifacts()
            if verify_checksums
            else {"checked": 0, "verified_ok": 0, "failed": 0, "failures": []}
        )

        val_results: Dict[str, PITValidationResult] = {}
        for idx_name in ("NIFTY_50", "NIFTY_500"):
            val_results[idx_name] = self.builder.reconstruct_and_validate_pit(
                index_name=idx_name,
                start_date=coverage_start,
                end_date=coverage_end,
            )

        all_exceptions = self.repo.list_pit_exceptions()
        exc_dicts = [
            {
                "exception_id": e.exception_id,
                "index_name": e.index_name,
                "exception_date": e.exception_date,
                "exception_code": e.exception_code,
                "severity": e.severity,
                "symbol": e.symbol,
                "canonical_isin": e.canonical_isin,
                "expected_count": e.expected_count,
                "observed_count": e.observed_count,
                "details": e.details,
            }
            for e in all_exceptions
        ]

        both_complete = all(v.is_pit_complete for v in val_results.values())
        any_anchors = any(v.anchor_row_count > 0 for v in val_results.values())

        blocking_failures = [
            f"[{e['index_name']}] {e['exception_code']}: {e['details']}"
            for e in exc_dicts
            if e["severity"] == "BLOCKER"
        ]
        if checksum_summary["failed"] > 0:
            blocking_failures.append(f"PIT SHA-256 verification failures: {checksum_summary['failed']}")
        warnings = [
            f"[{e['index_name']}] {e['exception_code']}: {e['details']}"
            for e in exc_dicts
            if e["severity"] == "WARNING"
        ]

        if checksum_summary["failed"] > 0:
            overall_status = "FAIL"
            detail_status = "FAIL"
            score = 0.0
        elif both_complete:
            overall_status = "PASS"
            detail_status = "PASS"
            score = 100.0
        else:
            overall_status = "FAIL"
            detail_status = "PARTIAL" if (any_anchors or vendor_status.available) else "FAIL"
            score = 15.0 if any_anchors else 0.0

        summary: Dict[str, Any] = {
            "report_id": report_id,
            "dataset_name": "PHASE5_PIT_MEMBERSHIP",
            "generated_at_utc": now_utc,
            "coverage_window": {"start": coverage_start, "end": coverage_end},
            "pit_membership_complete": both_complete,
            "status": detail_status,
            "overall_status": overall_status,
            "quality_score": score,
            "procurement_status": {
                "vendor_dir": vendor_status.vendor_dir,
                "available": vendor_status.available,
                "status": vendor_status.status,
                "files": list(vendor_status.files),
                "notes": vendor_status.notes,
            },
            "indices": {
                idx_name: {
                    "status": res.status,
                    "is_pit_complete": res.is_pit_complete,
                    "expected_constituent_count": res.expected_constituent_count,
                    "anchor_row_count": res.anchor_row_count,
                    "jan2022_baseline_count": res.jan2022_baseline_count,
                    "verified_events_count": res.verified_events_count,
                    "intervals_reconstructed": res.intervals_reconstructed,
                    "trading_dates_evaluated": res.trading_dates_evaluated,
                    "trading_dates_matching_exact_count": res.trading_dates_matching_exact_count,
                    "anchor_parity_ok": res.anchor_parity_ok,
                    "blocker_exceptions_count": res.blocker_exceptions_count,
                    "warning_exceptions_count": res.warning_exceptions_count,
                    "merger_checks": res.merger_checks,
                }
                for idx_name, res in val_results.items()
            },
            "exceptions_count": len(exc_dicts),
            "checksum_verification": checksum_summary,
            "blocking_failures": blocking_failures,
            "warnings": warnings,
        }

        report_record = DatasetQualityReportRecord(
            report_id=report_id,
            validation_tier=(
                ValidationTier.TIER2_FULL_STRATEGY
                if both_complete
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

        if exceptions_output_path is not None:
            exceptions_output_path.parent.mkdir(parents=True, exist_ok=True)
            exceptions_output_path.write_text(
                json.dumps({"exceptions": exc_dicts}, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )

        if json_output_path is not None:
            json_output_path.parent.mkdir(parents=True, exist_ok=True)
            json_output_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        if markdown_output_path is not None:
            markdown_output_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_output_path.write_text(self._render_markdown(summary, exc_dicts), encoding="utf-8")

        return Phase5PITReportResult(
            report_record=report_record,
            summary=summary,
            validation_results=val_results,
            checksum_failures=tuple(checksum_summary["failures"]),
        )

    @staticmethod
    def _render_markdown(summary: Dict[str, Any], exceptions: List[Dict[str, Any]]) -> str:
        proc = summary["procurement_status"]
        lines = [
            "# Phase 5B — Point-in-Time Nifty 50 & Nifty 500 Constituent Readiness Report",
            "",
            f"- **Report ID:** `{summary['report_id']}`",
            f"- **Generated At (UTC):** `{summary['generated_at_utc']}`",
            f"- **Coverage Window:** `{summary['coverage_window']['start']}` .. `{summary['coverage_window']['end']}`",
            f"- **PIT Membership Complete:** `{summary['pit_membership_complete']}`",
            f"- **Overall Status:** **{summary['status']}** (Quality Score: `{summary['quality_score']}`)",
            "",
            "## Commercial EOD Procurement Inspection",
            "",
            f"- **Directory Inspected:** `{proc['vendor_dir']}`",
            f"- **Status:** `{proc['status']}` (`available={proc['available']}`)",
            f"- **Notes:** {proc['notes']}",
            "",
            "## Index PIT Validation Summary",
            "",
            "| Index | Status | Anchor Rows | Jan-2022 Baseline | Verified Events | Intervals | Dates Matching Exact Count | Anchor Parity | Blockers |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |",
        ]
        for idx_name in ("NIFTY_50", "NIFTY_500"):
            d = summary["indices"][idx_name]
            lines.append(
                f"| `{idx_name}` | `{d['status']}` | {d['anchor_row_count']}/{d['expected_constituent_count']} | "
                f"{d['jan2022_baseline_count']} | {d['verified_events_count']} | {d['intervals_reconstructed']} | "
                f"{d['trading_dates_matching_exact_count']}/{d['trading_dates_evaluated']} | {d['anchor_parity_ok']} | {d['blocker_exceptions_count']} |"
            )

        lines.extend(["", "## Historical Merger Watchlist Audit (`HDFC`, `IDFC`, `MINDTREE`)", ""])
        for sym, desc in sorted(summary["indices"]["NIFTY_500"]["merger_checks"].items()):
            lines.append(f"- **{sym}:** {desc}")

        lines.extend(["", f"## Blocking Exceptions ({len(exceptions)})", ""])
        for e in exceptions:
            lines.append(f"- `[{e['severity']}]` `{e['index_name']}` `{e['exception_code']}`: {e['details']}")

        chk = summary["checksum_verification"]
        lines.extend(
            [
                "",
                "## PIT Artifact SHA-256 Verification",
                "",
                f"- Checked: `{chk['checked']}`",
                f"- Verified OK: `{chk['verified_ok']}`",
                f"- Failed: `{chk['failed']}`",
                "",
            ]
        )
        return "\n".join(lines)
