"""Phase 3 — Corporate Actions Reconciliation, Adjustment Audit & Manual Review Reporter."""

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
class Phase3QualityResult:
    report_record: DatasetQualityReportRecord
    summary: Dict[str, Any]
    manual_review_queue: List[Dict[str, Any]]
    checksum_failures: Tuple[str, ...]


class Phase3QualityReporter:
    """
    Audits Phase 3 Corporate Actions ingestion, identity reconciliation (`raw` vs `canonical`),
    event classification, manual review queue, and empirical adjustment-factor parity against
    `raw_daily_ohlcv` cum-date/ex-date transitions.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def verify_ca_artifacts(self) -> Dict[str, Any]:
        with self.repo.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT artifact_id, source_name, logical_date
                  FROM raw_artifact_manifest
                 WHERE is_active = 1 AND source_name = 'NSE_CORPORATE_ACTIONS_API'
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
                failures.append(f"{art_id} ({row['logical_date']}): {exc}")
        return {
            "checked": len(rows),
            "verified_ok": verified,
            "failed": len(failures),
            "failures": failures,
        }

    def _audit_price_adjustments_vs_ohlcv(self) -> Dict[str, Any]:
        """Cross-check resolved active split/bonus/reverse-split dates against raw Bhavcopy overnight drops."""
        with self.repo.db.connect() as conn:
            grouped = conn.execute(
                """
                SELECT canonical_isin,
                       ex_date,
                       MAX(symbol_at_ex) AS symbol_at_ex,
                       COUNT(*) AS event_count,
                       GROUP_CONCAT(action_type || '(' || ROUND(multiplier_k, 4) || ')', ' + ') AS actions_desc
                  FROM corporate_actions_events
                 WHERE is_active = 1
                   AND canonical_isin IS NOT NULL
                   AND review_status IN ('PARSED_AUTO', 'VERIFIED_MANUAL')
                   AND action_type IN ('SPLIT', 'REVERSE_SPLIT', 'BONUS')
                 GROUP BY canonical_isin, ex_date
                 ORDER BY ex_date ASC, canonical_isin ASC
                """
            ).fetchall()

            checked = 0
            matched_within_20pct = 0
            outliers: List[Dict[str, Any]] = []
            samples: List[Dict[str, Any]] = []

            for g in grouped:
                canon = str(g["canonical_isin"])
                ex_dt = str(g["ex_date"])
                # Multiply individual event multipliers exactly
                ev_rows = conn.execute(
                    """
                    SELECT multiplier_k FROM corporate_actions_events
                     WHERE canonical_isin = ? AND ex_date = ? AND is_active = 1
                       AND review_status IN ('PARSED_AUTO', 'VERIFIED_MANUAL')
                       AND action_type IN ('SPLIT', 'REVERSE_SPLIT', 'BONUS')
                    """,
                    (canon, ex_dt),
                ).fetchall()
                k_total = 1.0
                for er in ev_rows:
                    k_total *= float(er["multiplier_k"])

                cum_bar = conn.execute(
                    """
                    SELECT trade_date, close FROM raw_daily_ohlcv
                     WHERE canonical_isin = ? AND series IN ('EQ', 'BE', 'SM', 'BZ') AND trade_date < ?
                     ORDER BY trade_date DESC LIMIT 1
                    """,
                    (canon, ex_dt),
                ).fetchone()
                ex_bar = conn.execute(
                    """
                    SELECT trade_date, open, close FROM raw_daily_ohlcv
                     WHERE canonical_isin = ? AND series IN ('EQ', 'BE', 'SM', 'BZ') AND trade_date = ?
                     ORDER BY CASE WHEN series = 'EQ' THEN 0 ELSE 1 END LIMIT 1
                    """,
                    (canon, ex_dt),
                ).fetchone()

                if cum_bar is None or ex_bar is None or float(ex_bar["open"]) <= 0.0:
                    continue

                checked += 1
                cum_close = float(cum_bar["close"])
                ex_open = float(ex_bar["open"])
                predicted_ex = cum_close / k_total
                rel_ratio = ex_open / predicted_ex if predicted_ex > 0 else 0.0
                is_close = 0.80 <= rel_ratio <= 1.25
                if is_close:
                    matched_within_20pct += 1
                entry = {
                    "canonical_isin": canon,
                    "symbol_at_ex": str(g["symbol_at_ex"]),
                    "ex_date": ex_dt,
                    "k_total": round(k_total, 6),
                    "actions_desc": str(g["actions_desc"]),
                    "cum_close": cum_close,
                    "predicted_ex_open": round(predicted_ex, 4),
                    "actual_ex_open": ex_open,
                    "actual_vs_predicted_ratio": round(rel_ratio, 4),
                }
                if len(samples) < 15:
                    samples.append(entry)
                if not is_close:
                    outliers.append(entry)

        return {
            "total_resolved_ex_dates": len(grouped),
            "ohlcv_paired_checked": checked,
            "matched_within_tolerance": matched_within_20pct,
            "outlier_count": len(outliers),
            "outliers": outliers[:50],
            "samples": samples,
        }

    def generate_report(
        self,
        *,
        coverage_start: str = "2022-01-01",
        coverage_end: str = "2026-12-31",
        markdown_output_path: Optional[Path] = None,
        json_output_path: Optional[Path] = None,
        manual_review_output_path: Optional[Path] = None,
        verify_checksums: bool = True,
    ) -> Phase3QualityResult:
        now_utc = datetime.now(timezone.utc).isoformat()
        report_id = f"p3_qr_{uuid.uuid4().hex[:16]}"
        checksum_summary = (
            self.verify_ca_artifacts()
            if verify_checksums
            else {"checked": 0, "verified_ok": 0, "failed": 0, "failures": []}
        )

        with self.repo.db.connect() as conn:
            total_events = int(conn.execute("SELECT COUNT(*) FROM corporate_actions_events").fetchone()[0])
            active_events = int(
                conn.execute("SELECT COUNT(*) FROM corporate_actions_events WHERE is_active = 1").fetchone()[0]
            )
            superseded_events = int(
                conn.execute("SELECT COUNT(*) FROM corporate_actions_events WHERE is_active = 0").fetchone()[0]
            )
            ledger_rows = int(conn.execute("SELECT COUNT(*) FROM corporate_action_source_ledger").fetchone()[0])

            by_type_status = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT action_type, review_status, COUNT(*) AS cnt
                      FROM corporate_actions_events
                     GROUP BY action_type, review_status
                     ORDER BY action_type ASC, review_status ASC
                    """
                ).fetchall()
            ]
            by_recon_method = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT l.reconciliation_method, e.identity_resolution_status, COUNT(*) AS cnt
                      FROM corporate_action_source_ledger l
                      JOIN corporate_actions_events e ON e.action_id = l.action_id
                     WHERE e.is_active = 1
                     GROUP BY l.reconciliation_method, e.identity_resolution_status
                     ORDER BY cnt DESC, l.reconciliation_method ASC
                    """
                ).fetchall()
            ]
            multi_event_pairs = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM (
                        SELECT raw_isin_reported, ex_date
                          FROM corporate_actions_events
                         WHERE is_active = 1
                         GROUP BY raw_isin_reported, ex_date
                        HAVING COUNT(*) > 1
                    )
                    """
                ).fetchone()[0]
            )
            same_day_split_bonus = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT canonical_isin, ex_date, MAX(symbol_at_ex) AS symbol_at_ex,
                           GROUP_CONCAT(action_type || ':' || ROUND(multiplier_k, 4), ' + ') AS combo
                      FROM corporate_actions_events
                     WHERE is_active = 1
                       AND action_type IN ('SPLIT', 'REVERSE_SPLIT', 'BONUS')
                     GROUP BY COALESCE(canonical_isin, raw_isin_reported), ex_date
                    HAVING COUNT(*) > 1
                     ORDER BY ex_date ASC
                    """
                ).fetchall()
            ]

            manual_queue_rows = conn.execute(
                """
                SELECT e.action_id,
                       e.canonical_isin,
                       e.raw_isin_reported,
                       COALESCE(l.raw_symbol_reported, e.symbol_at_ex) AS raw_symbol_reported,
                       e.symbol_at_ex,
                       e.series_at_ex,
                       e.ex_date,
                       e.action_type,
                       e.purpose_raw,
                       e.identity_resolution_status,
                       l.reconciliation_method,
                       l.manual_review_reason,
                       l.raw_comp_name
                  FROM corporate_actions_events e
                  LEFT JOIN corporate_action_source_ledger l ON l.action_id = e.action_id
                 WHERE e.is_active = 1
                   AND e.review_status = 'PENDING_MANUAL_REVIEW'
                 ORDER BY e.ex_date ASC, e.action_type ASC, e.symbol_at_ex ASC, e.action_id ASC
                """
            ).fetchall()

            spot_checks: Dict[str, List[Dict[str, Any]]] = {}
            for key_label, query, param in (
                (
                    "HDFCBANK (INE040A01034, stale INE040A01018)",
                    "SELECT e.action_id, e.canonical_isin, e.raw_isin_reported, COALESCE(l.raw_symbol_reported, e.symbol_at_ex) AS raw_symbol, "
                    "e.symbol_at_ex, e.ex_date, e.action_type, e.multiplier_k, e.cash_dividend_inr, e.review_status, l.reconciliation_method "
                    "FROM corporate_actions_events e LEFT JOIN corporate_action_source_ledger l ON l.action_id = e.action_id "
                    "WHERE e.canonical_isin = ? AND e.is_active = 1 ORDER BY e.ex_date ASC",
                    "INE040A01034",
                ),
                (
                    "HDFC (INE001A01036, stale INE001A01028)",
                    "SELECT e.action_id, e.canonical_isin, e.raw_isin_reported, COALESCE(l.raw_symbol_reported, e.symbol_at_ex) AS raw_symbol, "
                    "e.symbol_at_ex, e.ex_date, e.action_type, e.multiplier_k, e.cash_dividend_inr, e.review_status, l.reconciliation_method "
                    "FROM corporate_actions_events e LEFT JOIN corporate_action_source_ledger l ON l.action_id = e.action_id "
                    "WHERE e.canonical_isin = ? AND e.is_active = 1 ORDER BY e.ex_date ASC",
                    "INE001A01036",
                ),
                (
                    "LTI->LTIM->LTM (INE214T01019)",
                    "SELECT e.action_id, e.canonical_isin, e.raw_isin_reported, COALESCE(l.raw_symbol_reported, e.symbol_at_ex) AS raw_symbol, "
                    "e.symbol_at_ex, e.ex_date, e.action_type, e.multiplier_k, e.cash_dividend_inr, e.review_status, l.reconciliation_method "
                    "FROM corporate_actions_events e LEFT JOIN corporate_action_source_ledger l ON l.action_id = e.action_id "
                    "WHERE e.canonical_isin = ? AND e.is_active = 1 ORDER BY e.ex_date ASC",
                    "INE214T01019",
                ),
                (
                    "VERTOZ (Split+Bonus & Consolidation)",
                    "SELECT e.action_id, e.canonical_isin, e.raw_isin_reported, COALESCE(l.raw_symbol_reported, e.symbol_at_ex) AS raw_symbol, "
                    "e.symbol_at_ex, e.ex_date, e.action_type, e.multiplier_k, e.cash_dividend_inr, e.review_status, l.reconciliation_method "
                    "FROM corporate_actions_events e LEFT JOIN corporate_action_source_ledger l ON l.action_id = e.action_id "
                    "WHERE e.symbol_at_ex = ? AND e.is_active = 1 ORDER BY e.ex_date ASC",
                    "VERTOZ",
                ),
            ):
                spot_checks[key_label] = [dict(r) for r in conn.execute(query, (param,)).fetchall()]

        manual_queue = [dict(r) for r in manual_queue_rows]
        queue_by_series_type: Dict[str, int] = {}
        affected_canonical_securities = sorted(
            {str(r["canonical_isin"]) for r in manual_queue if r["canonical_isin"] is not None}
        )
        unresolved_non_gs = [
            r for r in manual_queue if str(r["series_at_ex"]).upper() not in {"GS", "SG"}
        ]
        for r in manual_queue:
            k = f"{r['action_type']} ({r['series_at_ex']})"
            queue_by_series_type[k] = queue_by_series_type.get(k, 0) + 1

        ohlcv_audit = self._audit_price_adjustments_vs_ohlcv()
        checksum_failures = tuple(checksum_summary["failures"])

        blocking_failures: List[str] = []
        warnings: List[str] = []
        if checksum_failures:
            blocking_failures.append(f"CA SHA-256 verification failed for {len(checksum_failures)} artifacts")
        if active_events == 0:
            blocking_failures.append("corporate_actions_events has 0 active rows")
        if manual_queue:
            warnings.append(
                f"{len(manual_queue)} active CA events remain PENDING_MANUAL_REVIEW "
                f"(affecting {len(affected_canonical_securities)} canonical securities; unresolved demergers block causal price adjustments)."
            )

        overall_status = "PASS" if not blocking_failures else "FAIL"
        composite_score = 100.0 if not blocking_failures else 0.0

        summary: Dict[str, Any] = {
            "report_id": report_id,
            "generated_at_utc": now_utc,
            "coverage_start": coverage_start,
            "coverage_end": coverage_end,
            "overall_status": overall_status,
            "totals": {
                "total_events": total_events,
                "active_events": active_events,
                "superseded_or_inactive_events": superseded_events,
                "source_ledger_rows": ledger_rows,
                "multi_event_isin_exdate_pairs": multi_event_pairs,
                "same_day_split_bonus_pairs": len(same_day_split_bonus),
                "pending_manual_review_total": len(manual_queue),
                "pending_manual_review_non_gsec": len(unresolved_non_gs),
                "affected_canonical_securities_in_review_queue": len(affected_canonical_securities),
            },
            "by_action_type_and_review_status": by_type_status,
            "by_reconciliation_method": by_recon_method,
            "same_day_split_bonus_pairs": same_day_split_bonus,
            "adjustment_factor_vs_raw_ohlcv_audit": ohlcv_audit,
            "spot_checks": spot_checks,
            "manual_review_breakdown_by_type_series": dict(sorted(queue_by_series_type.items())),
            "affected_canonical_isins_manual_review": affected_canonical_securities,
            "artifact_checksum_verification": checksum_summary,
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

        if manual_review_output_path is not None:
            manual_review_output_path.parent.mkdir(parents=True, exist_ok=True)
            manual_review_output_path.write_text(
                json.dumps(
                    {
                        "report_id": report_id,
                        "generated_at_utc": now_utc,
                        "total_pending": len(manual_queue),
                        "affected_canonical_isins": affected_canonical_securities,
                        "items": manual_queue,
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
            markdown_output_path.write_text(self._render_markdown(summary, manual_queue), encoding="utf-8")

        return Phase3QualityResult(
            report_record=report_rec,
            summary=summary,
            manual_review_queue=manual_queue,
            checksum_failures=checksum_failures,
        )

    @staticmethod
    def _render_markdown(s: Dict[str, Any], manual_queue: List[Dict[str, Any]]) -> str:
        t = s["totals"]
        audit = s["adjustment_factor_vs_raw_ohlcv_audit"]
        lines: List[str] = [
            "# Phase 3 — Corporate Actions Ingestion, Reconciliation & Adjustment Audit Report",
            "",
            f"- **Report ID:** `{s['report_id']}`",
            f"- **Generated At (UTC):** `{s['generated_at_utc']}`",
            f"- **Coverage Window:** `{s['coverage_start']}` .. `{s['coverage_end']}`",
            f"- **Overall Status:** **{s['overall_status']}**",
            f"- **CA Vault SHA-256 Verification:** `{s['artifact_checksum_verification']['verified_ok']}` / `{s['artifact_checksum_verification']['checked']}` verified (`{s['artifact_checksum_verification']['failed']}` failed)",
            "",
            "## 1. Ingestion & Normalized Event Ledger Totals",
            f"- Total CA rows persisted (`corporate_actions_events`): **{t['total_events']:,}** (active: **{t['active_events']:,}**, superseded/inactive: **{t['superseded_or_inactive_events']:,}**)",
            f"- Source provenance ledger rows (`corporate_action_source_ledger`): **{t['source_ledger_rows']:,}**",
            f"- Same `(raw_isin_reported, ex_date)` multi-event pairs: **{t['multi_event_isin_exdate_pairs']:,}**",
            f"- Same-day structural split+bonus pairs: **{t['same_day_split_bonus_pairs']}**",
            f"- Active events in `PENDING_MANUAL_REVIEW`: **{t['pending_manual_review_total']:,}** (non-GSec: **{t['pending_manual_review_non_gsec']:,}**, affecting **{t['affected_canonical_securities_in_review_queue']}** canonical securities)",
            "",
            "## 2. Classification & Review Status Breakdown",
            "",
            "| Action Type | Review Status | Count |",
            "|---|---|---:|",
        ]
        for row in s["by_action_type_and_review_status"]:
            lines.append(f"| `{row['action_type']}` | `{row['review_status']}` | {row['cnt']:,} |")

        lines.extend(
            [
                "",
                "## 3. Effective-Dated Identity Reconciliation Breakdown (`active` events)",
                "",
                "| Reconciliation Method | Identity Status | Count |",
                "|---|---|---:|",
            ]
        )
        for row in s["by_reconciliation_method"]:
            lines.append(
                f"| `{row['reconciliation_method']}` | `{row['identity_resolution_status']}` | {row['cnt']:,} |"
            )

        lines.extend(
            [
                "",
                "## 4. Empirical Adjustment-Factor Audit vs `raw_daily_ohlcv` Cum->Ex Transitions",
                f"- Total resolved split/bonus/reverse-split `(canonical_isin, ex_date)` pairs: **{audit['total_resolved_ex_dates']}**",
                f"- Paired with raw Bhavcopy cum-close & ex-open: **{audit['ohlcv_paired_checked']}**",
                f"- Ex-date open within ±20–25% of `cum_close / K_total`: **{audit['matched_within_tolerance']}** / **{audit['ohlcv_paired_checked']}**",
                f"- Outliers outside tolerance: **{audit['outlier_count']}**",
                "",
                "| Symbol | Ex-Date | `K_total` | Actions | Cum Close | Predicted Ex Open | Actual Ex Open | Ratio |",
                "|---|---|---:|---|---:|---:|---:|---:|",
            ]
        )
        for sample in audit["samples"][:12]:
            lines.append(
                f"| `{sample['symbol_at_ex']}` | `{sample['ex_date']}` | {sample['k_total']:.4f} | "
                f"`{sample['actions_desc']}` | {sample['cum_close']:.2f} | {sample['predicted_ex_open']:.2f} | "
                f"{sample['actual_ex_open']:.2f} | {sample['actual_vs_predicted_ratio']:.4f} |"
            )

        lines.extend(["", "## 5. Key Identity Spot-Check Verification"])
        for label, rows in s["spot_checks"].items():
            lines.append(f"\n### {label} (`{len(rows)}` active events)")
            lines.append("| Ex-Date | Raw ISIN | Canonical ISIN | Raw Symbol -> Symbol@Ex | Method | Type | k / Div Rs | Review |")
            lines.append("|---|---|---|---|---|---|---:|---|")
            for r in rows[:10]:
                metric = (
                    f"Rs {r['cash_dividend_inr']:.2f}"
                    if r["action_type"] == "CASH_DIVIDEND"
                    else f"k={r['multiplier_k']:.4f}"
                )
                lines.append(
                    f"| `{r['ex_date']}` | `{r['raw_isin_reported']}` | `{r['canonical_isin']}` | "
                    f"`{r['raw_symbol']}` -> `{r['symbol_at_ex']}` | `{r['reconciliation_method']}` | "
                    f"`{r['action_type']}` | {metric} | `{r['review_status']}` |"
                )

        lines.extend(
            [
                "",
                "## 6. Manual Review Queue Summary (Unresolved Events & Affected Securities)",
                f"- Total `PENDING_MANUAL_REVIEW` events exported to `phase3_manual_review_queue.json`: **{len(manual_queue):,}**",
                "",
                "| Category / Series | Count |",
                "|---|---:|",
            ]
        )
        for cat, cnt in s["manual_review_breakdown_by_type_series"].items():
            lines.append(f"| `{cat}` | {cnt:,} |")

        demergers_restruct = [
            q
            for q in manual_queue
            if q["action_type"] in ("DEMERGER", "CAPITAL_REDUCTION", "UNSUPPORTED_RESTRUCTURING")
        ]
        if demergers_restruct:
            lines.extend(
                [
                    "",
                    "### Unresolved Structural Events Blocking Affected Adjusted Series (`DEMERGER` / `CAPITAL_REDUCTION` / `UNSUPPORTED_RESTRUCTURING`)",
                    "",
                    "| Ex-Date | Symbol | Canonical ISIN | Type | Raw Subject |",
                    "|---|---|---|---|---|",
                ]
            )
            for q in demergers_restruct[:50]:
                lines.append(
                    f"| `{q['ex_date']}` | `{q['symbol_at_ex']}` | `{q['canonical_isin']}` | "
                    f"`{q['action_type']}` | `{q['purpose_raw']}` |"
                )
        return "\n".join(lines) + "\n"

