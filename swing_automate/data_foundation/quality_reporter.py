"""Phase 1: Identity & Calendar Quality Reporter with Explicit Exception Audit."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
import uuid

from swing_automate.data_foundation.models import (
    DatasetQualityReportRecord,
    IdentityExceptionRecord,
    ValidationTier,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository


@dataclass(frozen=True)
class Phase1QualityResult:
    report_record: DatasetQualityReportRecord
    summary: Dict[str, Any]
    unresolved_identity_exceptions: List[IdentityExceptionRecord]
    unresolved_calendar_dates: List[str]


class Phase1QualityReporter:
    """
    Audits `historical_foundation.db` Phase 1 coverage (Security Master, Symbol History,
    Lineage, Trading Calendar, Special Sessions, and Unresolved Exceptions) and writes
    persistent reports cleanly without fabricating missing records.
    """

    DEFAULT_SPOTCHECK_SYMBOLS: Tuple[str, ...] = (
        "HDFC",
        "HDFCBANK",
        "IDFC",
        "IDFCFIRSTB",
        "MINDTREE",
        "LTI",
        "LTIM",
        "LTM",
    )

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def generate_report(
        self,
        *,
        coverage_start: str = "2022-01-01",
        coverage_end: str = "2026-12-31",
        spotcheck_isins: Optional[Sequence[str]] = None,
        markdown_output_path: Optional[Path] = None,
        json_output_path: Optional[Path] = None,
    ) -> Phase1QualityResult:
        now_utc = datetime.now(timezone.utc).isoformat()
        report_id = f"p1_qr_{uuid.uuid4().hex[:16]}"

        with self.repo.db.connect() as conn:
            manifest_rows = conn.execute(
                "SELECT source_name, ingestion_status, COUNT(*) AS cnt FROM raw_artifact_manifest GROUP BY source_name, ingestion_status"
            ).fetchall()
            sec_status_rows = conn.execute(
                "SELECT isin_status, COUNT(*) AS cnt FROM security_master GROUP BY isin_status"
            ).fetchall()
            sec_total = int(conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0])
            sec_with_listing = int(
                conn.execute("SELECT COUNT(*) FROM security_master WHERE listing_date IS NOT NULL").fetchone()[0]
            )
            sec_with_fin_id = int(
                conn.execute("SELECT COUNT(*) FROM security_master WHERE fin_instrm_id IS NOT NULL").fetchone()[0]
            )
            sym_hist_total = int(conn.execute("SELECT COUNT(*) FROM symbol_history").fetchone()[0])
            entity_lineage_total = int(conn.execute("SELECT COUNT(*) FROM entity_lineage").fetchone()[0])
            isin_lineage_total = int(conn.execute("SELECT COUNT(*) FROM isin_lineage").fetchone()[0])

            cal_rows = conn.execute(
                """
                SELECT SUBSTR(session_date, 1, 4) AS yr, session_status, COUNT(*) AS cnt
                  FROM trading_calendar
                 WHERE session_date >= ? AND session_date <= ?
                 GROUP BY yr, session_status
                 ORDER BY yr ASC, session_status ASC
                """,
                (coverage_start, coverage_end),
            ).fetchall()
            cal_unconfirmed_rows = conn.execute(
                """
                SELECT session_date FROM trading_calendar
                 WHERE session_date >= ? AND session_date <= ?
                   AND session_status = 'UNCONFIRMED_UNKNOWN'
                 ORDER BY session_date ASC
                """,
                (coverage_start, coverage_end),
            ).fetchall()
            special_sess_rows = conn.execute(
                "SELECT event_type, COUNT(*) AS cnt FROM exchange_special_sessions GROUP BY event_type"
            ).fetchall()

            exc_counts = conn.execute(
                """
                SELECT exception_kind, resolution_status, COUNT(*) AS cnt
                  FROM identity_resolution_exceptions
                 GROUP BY exception_kind, resolution_status
                 ORDER BY exception_kind ASC, resolution_status ASC
                """
            ).fetchall()

            # Check overlapping active symbol_history claims across distinct ISINs
            overlap_rows = conn.execute(
                """
                SELECT a.symbol, a.series, a.canonical_isin AS isin_a, b.canonical_isin AS isin_b,
                       a.effective_from AS from_a, a.effective_to AS to_a,
                       b.effective_from AS from_b, b.effective_to AS to_b
                  FROM symbol_history a
                  JOIN symbol_history b
                    ON a.symbol = b.symbol
                   AND a.series = b.series
                   AND a.canonical_isin < b.canonical_isin
                   AND a.effective_from < COALESCE(b.effective_to, '9999-12-31')
                   AND b.effective_from < COALESCE(a.effective_to, '9999-12-31')
                 LIMIT 50
                """
            ).fetchall()

            spot_isins = list(
                spotcheck_isins
                or [
                    "INE001A01036",  # HDFC
                    "INE040A01034",  # HDFCBANK
                    "INE043D01016",  # IDFC
                    "INE092T01019",  # IDFCFIRSTB
                    "INE018I01017",  # MINDTREE
                    "INE214T01019",  # LTI / LTIM / LTM
                ]
            )
            spot_details: List[Dict[str, Any]] = []
            for isin in spot_isins:
                sm = conn.execute(
                    "SELECT * FROM security_master WHERE canonical_isin = ?", (isin,)
                ).fetchone()
                sh = conn.execute(
                    "SELECT symbol, series, effective_from, effective_to, change_reason, circular_ref "
                    "FROM symbol_history WHERE canonical_isin = ? ORDER BY effective_from ASC, series ASC",
                    (isin,),
                ).fetchall()
                spot_details.append({
                    "canonical_isin": isin,
                    "security_master": dict(sm) if sm else None,
                    "symbol_history": [dict(x) for x in sh],
                })

        all_exceptions = self.repo.list_identity_exceptions()
        unresolved_identity = [
            e
            for e in all_exceptions
            if e.resolution_status in ("UNRESOLVED", "AMBIGUOUS")
            and not e.exception_kind.startswith("CALENDAR_")
        ]
        unresolved_cal_dates = [str(r["session_date"]) for r in cal_unconfirmed_rows]

        cal_by_year: Dict[str, Dict[str, int]] = {}
        for r in cal_rows:
            yr = str(r["yr"])
            cal_by_year.setdefault(yr, {})[str(r["session_status"])] = int(r["cnt"])

        blocking_failures: List[str] = []
        warnings: List[str] = []
        if sec_total == 0:
            blocking_failures.append("security_master has 0 records")
        if unresolved_cal_dates:
            warnings.append(
                f"{len(unresolved_cal_dates)} weekdays in [{coverage_start}, {coverage_end}] remain "
                "UNCONFIRMED_UNKNOWN awaiting official 2022-2023/election holiday circulars or full Bhavcopy scan"
            )
        if unresolved_identity:
            warnings.append(
                f"{len(unresolved_identity)} identity exceptions remain UNRESOLVED or AMBIGUOUS "
                "(preserved transparently without fabrication)"
            )
        if overlap_rows:
            blocking_failures.append(
                f"{len(overlap_rows)} overlapping distinct-ISIN (symbol, series) intervals detected in symbol_history"
            )

        # Compute transparent readiness score cleanly reflecting actual populated completeness
        total_cal_days = sum(sum(v.values()) for v in cal_by_year.values())
        confirmed_cal_days = total_cal_days - len(unresolved_cal_dates)
        cal_pct = (100.0 * confirmed_cal_days / total_cal_days) if total_cal_days else 0.0
        overall_status = "FAIL" if blocking_failures else "PASS"

        summary: Dict[str, Any] = {
            "report_id": report_id,
            "generated_at_utc": now_utc,
            "coverage_window": {"start": coverage_start, "end": coverage_end},
            "raw_artifacts": [
                {"source_name": str(r["source_name"]), "status": str(r["ingestion_status"]), "count": int(r["cnt"])}
                for r in manifest_rows
            ],
            "security_master": {
                "total": sec_total,
                "by_status": {str(r["isin_status"]): int(r["cnt"]) for r in sec_status_rows},
                "with_listing_date": sec_with_listing,
                "with_fin_instrm_id": sec_with_fin_id,
                "symbol_history_intervals": sym_hist_total,
                "entity_lineage_rows": entity_lineage_total,
                "isin_lineage_rows": isin_lineage_total,
                "overlapping_symbol_series_conflicts": len(overlap_rows),
            },
            "trading_calendar": {
                "total_days": total_cal_days,
                "confirmed_days": confirmed_cal_days,
                "unconfirmed_unknown_weekdays": len(unresolved_cal_dates),
                "confirmed_pct": round(cal_pct, 2),
                "by_year": cal_by_year,
                "special_sessions": {str(r["event_type"]): int(r["cnt"]) for r in special_sess_rows},
            },
            "exceptions_summary": [
                {
                    "exception_kind": str(r["exception_kind"]),
                    "resolution_status": str(r["resolution_status"]),
                    "count": int(r["cnt"]),
                }
                for r in exc_counts
            ],
            "spotcheck_lifecycle_entities": spot_details,
            "unresolved_calendar_dates": unresolved_cal_dates,
            "sample_unresolved_identity_exceptions": [
                {
                    "exception_kind": e.exception_kind,
                    "source_name": e.source_name,
                    "logical_date": e.logical_date,
                    "symbol": e.symbol,
                    "series": e.series,
                    "reported_isin": e.reported_isin,
                    "company_name": e.company_name,
                    "resolution_status": e.resolution_status,
                    "details": json.loads(e.details_json),
                }
                for e in unresolved_identity[:100]
            ],
        }

        report_record = DatasetQualityReportRecord(
            report_id=report_id,
            validation_tier=ValidationTier.TIER0_SETUP,
            generated_at_utc=now_utc,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            overall_status=overall_status,
            composite_score=round(cal_pct, 2),
            per_dataset_json=json.dumps({
                "security_master": summary["security_master"],
                "trading_calendar": summary["trading_calendar"],
                "exceptions_summary": summary["exceptions_summary"],
            }),
            blocking_failures_json=json.dumps(blocking_failures),
            warnings_json=json.dumps(warnings),
        )
        self.repo.insert_quality_report(report_record)

        if json_output_path is not None:
            json_output_path.parent.mkdir(parents=True, exist_ok=True)
            json_output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

        if markdown_output_path is not None:
            markdown_output_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_output_path.write_text(
                self._render_markdown(summary, blocking_failures, warnings, unresolved_identity, unresolved_cal_dates),
                encoding="utf-8",
            )

        return Phase1QualityResult(
            report_record=report_record,
            summary=summary,
            unresolved_identity_exceptions=unresolved_identity,
            unresolved_calendar_dates=unresolved_cal_dates,
        )

    @staticmethod
    def _render_markdown(
        summary: Dict[str, Any],
        blocking_failures: Sequence[str],
        warnings: Sequence[str],
        unresolved_identity: Sequence[IdentityExceptionRecord],
        unresolved_cal_dates: Sequence[str],
    ) -> str:
        sm = summary["security_master"]
        tc = summary["trading_calendar"]
        lines: List[str] = [
            "# Historical Data Foundation — Phase 1 Identity & Calendar Quality Report",
            "",
            f"- **Report ID:** `{summary['report_id']}`",
            f"- **Generated (UTC):** `{summary['generated_at_utc']}`",
            f"- **Coverage Window:** `{summary['coverage_window']['start']}` to `{summary['coverage_window']['end']}`",
            f"- **Overall Integrity Status:** `{'FAIL' if blocking_failures else 'PASS'}`",
            f"- **Calendar Confirmation Coverage:** `{tc['confirmed_days']}/{tc['total_days']}` days (`{tc['confirmed_pct']}%`)",
            "",
        ]
        if blocking_failures:
            lines.append("## Blocking Failures")
            for b in blocking_failures:
                lines.append(f"- {b}")
            lines.append("")
        if warnings:
            lines.append("## Explicit Gaps & Warnings (Honest Reporting)")
            for w in warnings:
                lines.append(f"- {w}")
            lines.append("")

        lines.extend([
            "## Security Master & Identity Lineage Summary",
            "",
            "| Metric | Count |",
            "| :--- | ---: |",
            f"| Canonical ISINs (`security_master`) | {sm['total']} |",
            f"| With `EQUITY_L` `listing_date` | {sm['with_listing_date']} |",
            f"| With UDiFF `fin_instrm_id` | {sm['with_fin_instrm_id']} |",
            f"| Effective-dated `symbol_history` intervals | {sm['symbol_history_intervals']} |",
            f"| Corporate `entity_lineage` events | {sm['entity_lineage_rows']} |",
            f"| Overlapping `(symbol, series)` conflicts | {sm['overlapping_symbol_series_conflicts']} |",
            "",
            "### Lifecycle Spot-Checks (`HDFC`, `HDFCBANK`, `IDFC`, `IDFCFIRSTB`, `MINDTREE`, `LTI/LTIM/LTM`)",
            "",
            "| ISIN | Current Symbol | Status | First Bhav | Last Bhav | Delisting/Merger Date | Symbol History Intervals |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ])

        for item in summary["spotcheck_lifecycle_entities"]:
            rec = item["security_master"]
            if rec is None:
                lines.append(f"| `{item['canonical_isin']}` | *MISSING* | — | — | — | — | — |")
                continue
            hist_str = "; ".join(
                f"{h['symbol']}({h['series']}) [{h['effective_from']}, {h['effective_to'] or 'open'})"
                for h in item["symbol_history"]
            )
            lines.append(
                f"| `{rec['canonical_isin']}` | `{rec['current_symbol']}` | `{rec['isin_status']}` | "
                f"`{rec['first_seen_bhav_date'] or '—'}` | `{rec['last_seen_bhav_date'] or '—'}` | "
                f"`{rec['delisting_date'] or '—'}` | {hist_str or '—'} |"
            )

        lines.extend([
            "",
            "## 2022–2026 Trading Calendar Coverage by Year",
            "",
            "| Year | `CONFIRMED_TRADING` | `EXCEPTIONAL_TRADING` | `CONFIRMED_HOLIDAY` | `UNCONFIRMED_UNKNOWN` |",
            "| :--- | ---: | ---: | ---: | ---: |",
        ])
        for yr, counts in sorted(tc["by_year"].items()):
            lines.append(
                f"| {yr} | {counts.get('CONFIRMED_TRADING', 0)} | {counts.get('EXCEPTIONAL_TRADING', 0)} | "
                f"{counts.get('CONFIRMED_HOLIDAY', 0)} | {counts.get('UNCONFIRMED_UNKNOWN', 0)} |"
            )

        lines.extend(["", "## Exception Register Summary", "", "| Exception Kind | Status | Count |", "| :--- | :--- | ---: |"])
        for ex in summary["exceptions_summary"]:
            lines.append(f"| `{ex['exception_kind']}` | `{ex['resolution_status']}` | {ex['count']} |")

        lines.extend(["", f"### Unconfirmed Calendar Weekdays ({len(unresolved_cal_dates)})", ""])
        if unresolved_cal_dates:
            lines.append(", ".join(f"`{d}`" for d in unresolved_cal_dates))
        else:
            lines.append("None.")

        lines.extend(["", f"### Unresolved / Ambiguous Identity Exceptions (Showing up to 50 of {len(unresolved_identity)})", ""])
        if unresolved_identity:
            lines.extend([
                "| Kind | Status | Source | Logical Date | Symbol / ISIN | Reason / Details |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ])
            for e in unresolved_identity[:50]:
                ident = f"`{e.symbol or ''}` / `{e.reported_isin or ''}`"
                lines.append(
                    f"| `{e.exception_kind}` | `{e.resolution_status}` | `{e.source_name}` | "
                    f"`{e.logical_date or '—'}` | {ident} | `{e.details_json[:160]}` |"
                )
        else:
            lines.append("None.")

        return "\n".join(lines) + "\n"

