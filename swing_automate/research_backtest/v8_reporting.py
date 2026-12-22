"""Dedicated V8 Chartink-Faithful Reporter & Rule-Audit Generator.

Outputs all artifacts cleanly under `evaluations/v8_chartink_faithful/` with explicit
V8 version metadata and zero mutation of historical V6/V7 directories.
"""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import asdict
import json
from pathlib import Path
import statistics
from typing import Any, Dict, List, Optional

from swing_automate.research_backtest.config import ControlledRiskEnvelope
from swing_automate.research_backtest.controlled_reporting import (
    ControlledRiskReporter,
    _dedup_variant_breakouts,
)
from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle
from swing_automate.research_backtest.signal_scanner import STRATEGY_NAMES, SignalScanResult
from swing_automate.research_backtest.simulator import EvaluatedTradeRecord, StrategySimulationResult
from swing_automate.research_backtest.universe_cleanup import SecurityUniverseClassification, UniverseAuditSummary
from swing_automate.research_backtest.v8_quality import (
    V8QualityConfig,
    V8_APPROVED_CONDITION_LABELS,
    V8_REMOVED_V7_FILTERS,
    V8_SYSTEM_VERSION,
    build_v8_rule_audit_rows,
)


def _fmt(v: Optional[float], prec: int = 2, suffix: str = "") -> str:
    return "N/A" if v is None else f"{v:.{prec}f}{suffix}"


def _fmt_pf(pf: Any, n_closed: int) -> str:
    if n_closed == 0 or pf is None:
        return "N/A"
    if pf == float("inf"):
        return "INF"
    return f"{float(pf):.2f}"


class V8Reporter(ControlledRiskReporter):
    """Generates isolated V8 audit, performance, trade-level, attrition, and V8-vs-V6-vs-V7 reports."""

    def __init__(
        self,
        *,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        v8_results: Dict[str, StrategySimulationResult],
        comparison_results: Dict[str, Dict[str, StrategySimulationResult]],
        controlled_envelope: ControlledRiskEnvelope,
        output_root: Path,
        universe_classifications: Dict[str, SecurityUniverseClassification],
        universe_audit: UniverseAuditSummary,
        v8_quality_config: V8QualityConfig = V8QualityConfig(),
        hf_db_path: Optional[Path] = None,
    ) -> None:
        super().__init__(
            bundle=bundle,
            scan_result=scan_result,
            variant_results=comparison_results,
            trailing_comparison_results={"V8_CHARTINK_FAITHFUL_2.0R_S_NET_BE_EMA20": v8_results},
            controlled_envelope=controlled_envelope,
            output_root=output_root,
            hf_db_path=hf_db_path,
        )
        self.v8_results = v8_results
        self.universe_classifications = universe_classifications
        self.universe_audit = universe_audit
        self.v8_quality_config = v8_quality_config

    @classmethod
    def write_pre_backtest_rule_audit(cls, out_dir: Path) -> Dict[str, Path]:
        """Generate Section 9 mandatory rule-level audit CSV and Markdown BEFORE running backtests."""
        out_dir.mkdir(parents=True, exist_ok=True)
        rows = build_v8_rule_audit_rows()
        csv_p = out_dir / "v8_rule_audit.csv"
        md_p = out_dir / "v8_rule_audit.md"
        with open(csv_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Strategy", "Rule", "Source", "Applied?", "Threshold / Formula", "Classification"])
            for r in rows:
                w.writerow([r["Strategy"], r["Rule"], r["Source"], r["Applied"], r["Threshold_Formula"], r["Classification"]])

        lines: List[str] = [
            f"# V8 Mandatory Pre-Backtest Rule Audit (`system_version = {V8_SYSTEM_VERSION}`)",
            "",
            "Confirms exact Chartink scanner rules, the approved Section 2 additional checks ONLY, "
            "removal of all Section 3 V7 filters (including operator sub-rules per explicit user clarification), "
            "preserved frozen M1-M7 architecture constraints, and unified +2.0R -> S_net_be -> EMA20 runner exit.",
            "",
        ]
        for strat in STRATEGY_NAMES:
            lines.extend(
                [
                    f"## Strategy: `{strat}`",
                    "| Rule | Source | Applied? | Threshold / Formula | Classification |",
                    "| --- | --- | --- | --- | --- |",
                ]
            )
            for r in rows:
                if r["Strategy"] == strat:
                    lines.append(
                        f"| {r['Rule']} | {r['Source']} | {r['Applied']} | {r['Threshold_Formula']} | {r['Classification']} |"
                    )
            lines.append("")
        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"v8_rule_audit_csv": csv_p, "v8_rule_audit_md": md_p}

    def generate_all(self) -> Dict[str, Path]:
        out = super().generate_all()
        out.update(self.write_pre_backtest_rule_audit(self.output_root))
        out.update(self._write_v8_version_and_universe_audit())
        out.update(self._write_v8_trade_details())
        out.update(self._write_v8_performance_and_exit_stats())
        out.update(self._write_v8_attrition_and_rejections())
        out["v8_final_report_md"] = self._write_v8_master_report(out)
        return out

    def _write_v8_version_and_universe_audit(self) -> Dict[str, Path]:
        cfg_json = self.output_root / "v8_config_snapshot.json"
        univ_csv = self.output_root / "v8_universe_cleanup_audit.csv"
        univ_json = self.output_root / "v8_universe_cleanup_summary.json"

        violations: List[Dict[str, Any]] = []
        for strat in STRATEGY_NAMES:
            for t in self.v8_results[strat].trades:
                uc = self.universe_classifications.get(t.canonical_isin)
                if uc is None or not uc.passed_full_universe:
                    violations.append(
                        {
                            "strategy": strat,
                            "symbol": t.symbol,
                            "isin": t.canonical_isin,
                            "category": uc.exclusion_category if uc else "UNKNOWN",
                        }
                    )

        cfg_payload = {
            "system_version": V8_SYSTEM_VERSION,
            "entry_anchor": "ORIGINAL_M4_M5_ACTIONABLE_PIVOT_ONLY (no max(pivot, MAX10H) / no 1.01*MAX10H override)",
            "chartink_scanners": {
                "VCP": "ULTIMATE_SETUPS_COMMON + VCP_GOD",
                "POLE_AND_FLAG": "ULTIMATE_SETUPS_COMMON",
                "FLAT_BASE_SHELF": "ULTIMATE_SETUPS_COMMON",
                "CONVENTIONAL_CONSOLIDATION": "ULTIMATE_SETUPS_COMMON",
                "IPO_BASE": "IPO_BASE_GOD_STANDALONE (never stacked with Ultimate Common)",
            },
            "approved_additional_checks": asdict(self.v8_quality_config),
            "removed_v7_filters": list(V8_REMOVED_V7_FILTERS),
            "exit_strategy": {
                "method": "COST_STOP_S_NET_BE_AND_EMA20_RUNNER",
                "initial_stop": "FROZEN_M4_STRUCTURAL_STOP",
                "partial_booking": "50% at fee-inclusive +2.0R net",
                "post_partial_stop": "Fee-inclusive net breakeven S_net_be (NOT trailing)",
                "runner_exit": "EOD Close < EMA20 -> next session Open",
                "trailing_stops_permitted": False,
                "second_target_permitted": False,
            },
            "portfolio_constraints": asdict(self.controlled_envelope),
            "universe_snapshot_date": self.universe_audit.snapshot_date,
            "market_cap_ceiling_cr": self.universe_audit.max_market_cap_cr,
        }
        cfg_json.write_text(json.dumps(cfg_payload, indent=2), encoding="utf-8")

        with open(univ_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Canonical ISIN", "DB Symbol", "Snapshot Symbol", "Company Name",
                    "DB Primary Series", "DB is_etf Flag", "ISIN Status", "Snapshot Series",
                    "Current Market Cap (INR Cr)", "Passed V8 Universe", "Exclusion Category",
                    "Exclusion Reason", "Inconsistencies",
                ]
            )
            for isin in sorted(self.universe_classifications.keys()):
                c = self.universe_classifications[isin]
                w.writerow(
                    [
                        c.canonical_isin, c.db_symbol, c.snapshot_symbol, c.company_name,
                        c.db_primary_series, c.db_is_etf_flag, c.isin_status, c.snapshot_series or "",
                        f"{c.market_cap_cr:.2f}" if c.market_cap_cr is not None else "",
                        c.passed_full_universe, c.exclusion_category, c.exclusion_reason or "",
                        ";".join(c.inconsistencies),
                    ]
                )

        ua_dict = asdict(self.universe_audit)
        ua_dict["system_version"] = V8_SYSTEM_VERSION
        ua_dict["executed_universe_violations_in_v8"] = violations
        univ_json.write_text(json.dumps(ua_dict, indent=2), encoding="utf-8")
        return {
            "v8_config_snapshot_json": cfg_json,
            "v8_universe_cleanup_audit_csv": univ_csv,
            "v8_universe_cleanup_summary_json": univ_json,
        }

    def _write_v8_trade_details(self) -> Dict[str, Path]:
        trades_csv = self.output_root / f"v8_trades_detailed_{self._eval_suffix()}.csv"
        rows: List[List[Any]] = []
        for strat in STRATEGY_NAMES:
            sres = self.v8_results[strat]
            sig_by_id = {b.signal_id: b for b in sres.linked_breakouts}
            for t in sres.trades:
                sig = sig_by_id.get(t.signal_id)
                uc = self.universe_classifications.get(t.canonical_isin)
                sl_pct = ((t.entry_price - t.initial_stop) / t.entry_price * 100.0) if t.entry_price > 0 else 0.0
                ci_groups = ",".join(sig.chartink_passed_groups) if (sig and sig.chartink_passed_groups) else (
                    "IPO_BASE_GOD_ONLY" if strat == "IPO_BASE" else ""
                )
                v8_meta = (
                    f"Version={V8_SYSTEM_VERSION} | Chartink=True({ci_groups}) | "
                    f"V8_Addl=True(ATR5/14={sig.v7_atr5_to_atr14},R5={sig.v7_range_5d_pct}%,R10={sig.v7_range_10d_pct}%,"
                    f"MinRet15={sig.v7_min_ret_15d_pct}%,MaxRng15={sig.v7_max_bar_rng_15d_pct}%,"
                    f"MaxUW={sig.v7_max_upper_wick_10d_pct}%,RejC={sig.v7_rejection_candle_count_10d}) | "
                    f"MCapCr={uc.market_cap_cr if uc else 'N/A'} | "
                    f"RemovedV7_DiagOnly(SL%={sl_pct:.2f}%,Prox%={sig.v7_breakout_proximity_pct},"
                    f"CB_45d={len(sig.v7_circuit_downgrades_45d)},WhipsawFlips={sig.v7_whipsaw_flips_60d},"
                    f"AvgDeliv20d={sig.v7_avg_delivery_20d_pct})"
                ) if sig else f"Version={V8_SYSTEM_VERSION}"
                entry_reason = f"{t.signal_mode}|Pivot={t.pivot_price}|Trig={t.trigger_price}|Chartink+{strat}"
                exit_reason = t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END"
                exit_px = t.exit_price_weighted if t.exit_price_weighted is not None else t.final_exit_price
                rows.append(
                    [
                        V8_SYSTEM_VERSION,
                        strat,
                        t.trade_id,
                        t.symbol,
                        t.canonical_isin,
                        t.entry_date.isoformat(),
                        f"{t.entry_price:.4f}",
                        t.initial_shares,
                        f"{t.initial_stop:.4f}",
                        f"{sl_pct:.2f}",
                        entry_reason,
                        exit_reason,
                        f"{exit_px:.4f}" if exit_px is not None else "",
                        t.partial_target_hit_date.isoformat() if t.partial_target_hit_date else "",
                        f"{t.partial_exit_price:.4f}" if t.partial_exit_price is not None else "",
                        t.partial_qty_booked,
                        f"{t.partial_realized_pnl:.2f}",
                        f"{t.s_net_be_price:.2f}" if t.s_net_be_price is not None else "",
                        f"{t.stop_after_partial:.2f}" if t.stop_after_partial is not None else "",
                        t.final_exit_date.isoformat() if t.final_exit_date else "OPEN_END",
                        f"{t.final_exit_price:.4f}" if t.final_exit_price is not None else "",
                        t.final_exit_qty,
                        f"{t.realized_net_pnl:.2f}",
                        f"{t.r_multiple:.4f}",
                        t.hold_days,
                        f"{t.total_fees:.2f}",
                        v8_meta,
                    ]
                )
        with open(trades_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "System Version", "Strategy", "Trade ID", "Symbol", "ISIN", "Entry Date",
                    "Entry Price", "Quantity", "Initial Stop", "Initial SL (%)", "Entry Reason",
                    "Exit Reason", "Exit Price", "Partial +2R Date", "Partial Exit Price",
                    "Partial Qty", "Partial Net P&L", "S_net_be Stop", "Post-Partial Stop",
                    "Final Exit Date", "Final Exit Price", "Final Exit Qty", "Realized Net P&L (INR)",
                    "R Result", "Hold Days", "Total Fees (INR)", "Applied Rule Metadata",
                ]
            )
            w.writerows(rows)
        return {"v8_trades_detailed_csv": trades_csv}

    def _write_v8_performance_and_exit_stats(self) -> Dict[str, Path]:
        perf_csv = self.output_root / "v8_strategy_performance.csv"
        yr_csv = self.output_root / "v8_yearly_performance.csv"
        cmp_csv = self.output_root / "v8_vs_v6_v7_comparison.csv"
        exit_csv = self.output_root / "v8_exit_statistics.csv"

        perf_rows: List[List[Any]] = []
        yr_rows: List[List[Any]] = []
        cmp_rows: List[List[Any]] = []
        exit_rows: List[List[Any]] = []

        def _collect_variant_row(v_lbl: str, smap: Dict[str, StrategySimulationResult], scope: str, trades: List[EvaluatedTradeRecord], mdd: float, cagr: float, util: float) -> List[Any]:
            closed = [t for t in trades if t.is_closed]
            wins = [t for t in closed if t.realized_net_pnl > 0.0]
            losses = [t for t in closed if t.realized_net_pnl < 0.0]
            wr = (len(wins) / float(len(closed)) * 100.0) if closed else None
            net_pnl = sum(t.realized_net_pnl for t in closed)
            gp = sum(t.realized_net_pnl for t in wins)
            gl = abs(sum(t.realized_net_pnl for t in losses))
            pf = (gp / gl) if gl > 1e-9 else (float("inf") if gp > 0 else None)
            avg_r = statistics.mean([t.r_multiple for t in closed]) if closed else None
            avg_hold = statistics.mean([float(t.hold_days) for t in closed]) if closed else None
            sl_gt8 = sum(
                1 for t in trades if t.entry_price > 0 and ((t.entry_price - t.initial_stop) / t.entry_price * 100.0) > 8.0
            )
            avg_sl = statistics.mean(
                [((t.entry_price - t.initial_stop) / t.entry_price * 100.0) for t in trades if t.entry_price > 0]
            ) if trades else None
            part_hits = sum(1 for t in trades if t.partial_qty_booked > 0)
            ema_exits = sum(1 for t in closed if t.final_exit_reason == "EMA20_RUNNER_EXIT")
            be_exits = sum(1 for t in closed if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH"))
            init_exits = sum(1 for t in closed if t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT"))
            return [
                v_lbl, scope, len(trades), len(closed), _fmt(wr, 2), f"{net_pnl:.2f}",
                _fmt_pf(pf, len(closed)), f"{mdd:.2f}", _fmt(avg_r, 4), _fmt(avg_hold, 1),
                f"{cagr:.2f}", f"{util:.2f}", _fmt(avg_sl, 2), sl_gt8, part_hits, ema_exits, be_exits, init_exits,
            ]

        # V8 strategy & overall rows
        all_v8_trades: List[EvaluatedTradeRecord] = []
        v8_mdds: List[float] = []
        v8_utils: List[float] = []
        for strat in STRATEGY_NAMES:
            sr = self.v8_results[strat]
            all_v8_trades.extend(sr.trades)
            v8_mdds.append(sr.overall_summary.max_drawdown_pct)
            v8_utils.append(sr.overall_summary.avg_capital_utilization_pct)
            perf_rows.append(
                _collect_variant_row(
                    V8_SYSTEM_VERSION, self.v8_results, strat, sr.trades,
                    sr.overall_summary.max_drawdown_pct, sr.overall_summary.cagr_pct,
                    sr.overall_summary.avg_capital_utilization_pct,
                )
            )
            closed_s = [t for t in sr.trades if t.is_closed]
            reasons_c = Counter(t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END" for t in sr.trades)
            exit_rows.append(
                [
                    strat, len(sr.trades), len(closed_s),
                    sum(1 for t in sr.trades if t.partial_qty_booked > 0),
                    sum(1 for t in closed_s if t.final_exit_reason == "EMA20_RUNNER_EXIT"),
                    sum(1 for t in closed_s if t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT")),
                    sum(1 for t in closed_s if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH")),
                    sum(1 for t in sr.trades if not t.is_closed),
                    json.dumps(dict(reasons_c)),
                ]
            )
            for yr in sorted(sr.yearly_summaries.keys()):
                ys = sr.yearly_summaries.get(yr)
                if ys is None:
                    continue
                tr_yr = [
                    t for t in sr.trades
                    if (t.is_closed and t.exit_date and str(t.exit_date.year) == yr)
                    or (not t.is_closed and str(t.entry_date.year) == yr)
                ]
                yr_rows.append(
                    [yr] + _collect_variant_row(
                        V8_SYSTEM_VERSION, self.v8_results, strat, tr_yr,
                        ys.max_drawdown_pct, ys.cagr_pct, ys.avg_capital_utilization_pct,
                    )
                )

        comb_init = 500_000.0 * len(STRATEGY_NAMES)
        comb_term = sum(self.v8_results[s].overall_summary.terminal_equity for s in STRATEGY_NAMES)
        comb_cagr = (((comb_term / comb_init) ** (252.0 / max(1, len(self.v8_results["VCP"].equity_curve)))) - 1.0) * 100.0
        perf_rows.append(
            _collect_variant_row(
                V8_SYSTEM_VERSION, self.v8_results, "ALL_5_STRATEGIES_COMBINED",
                all_v8_trades, max(v8_mdds) if v8_mdds else 0.0, comb_cagr,
                statistics.mean(v8_utils) if v8_utils else 0.0,
            )
        )
        all_reasons = Counter(t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END" for t in all_v8_trades)
        closed_all = [t for t in all_v8_trades if t.is_closed]
        exit_rows.append(
            [
                "ALL_5_STRATEGIES_COMBINED", len(all_v8_trades), len(closed_all),
                sum(1 for t in all_v8_trades if t.partial_qty_booked > 0),
                sum(1 for t in closed_all if t.final_exit_reason == "EMA20_RUNNER_EXIT"),
                sum(1 for t in closed_all if t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT")),
                sum(1 for t in closed_all if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH")),
                sum(1 for t in all_v8_trades if not t.is_closed),
                json.dumps(dict(all_reasons)),
            ]
        )

        for v_lbl, smap in self.variant_results.items():
            v_tr: List[EvaluatedTradeRecord] = []
            v_mdds: List[float] = []
            v_utils: List[float] = []
            for strat in STRATEGY_NAMES:
                sr = smap[strat]
                v_tr.extend(sr.trades)
                v_mdds.append(sr.overall_summary.max_drawdown_pct)
                v_utils.append(sr.overall_summary.avg_capital_utilization_pct)
                cmp_rows.append(
                    _collect_variant_row(
                        v_lbl, smap, strat, sr.trades,
                        sr.overall_summary.max_drawdown_pct, sr.overall_summary.cagr_pct,
                        sr.overall_summary.avg_capital_utilization_pct,
                    )
                )
            cterm = sum(smap[s].overall_summary.terminal_equity for s in STRATEGY_NAMES)
            ccagr = (((cterm / comb_init) ** (252.0 / max(1, len(smap["VCP"].equity_curve)))) - 1.0) * 100.0
            cmp_rows.append(
                _collect_variant_row(
                    v_lbl, smap, "ALL_5_STRATEGIES_COMBINED", v_tr,
                    max(v_mdds) if v_mdds else 0.0, ccagr,
                    statistics.mean(v_utils) if v_utils else 0.0,
                )
            )

        perf_hdr = [
            "Variant", "Scope", "Executed Trades", "Closed Trades", "Win Rate (%)", "Net P&L (INR)",
            "Profit Factor", "Max DD (%)", "Avg R / Expectancy", "Avg Hold Days", "CAGR (%)",
            "Cap Util (%)", "Avg Initial SL (%)", "Trades With SL > 8%", "Partial +2R Hits",
            "EMA20 Runner Exits", "Breakeven Stop Exits", "Initial Stop Exits",
        ]
        for p, hdr, rlist in (
            (perf_csv, perf_hdr, perf_rows),
            (yr_csv, ["Year"] + perf_hdr, yr_rows),
            (cmp_csv, perf_hdr, cmp_rows),
            (
                exit_csv,
                [
                    "Strategy", "Executed Trades", "Closed Trades", "Partial +2R Hits",
                    "EMA20 Runner Exits", "Initial Stop Exits", "Breakeven Stop Exits",
                    "Open at Period End", "Exit Reason Breakdown",
                ],
                exit_rows,
            ),
        ):
            with open(p, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(hdr)
                w.writerows(rlist)

        return {
            "v8_strategy_performance_csv": perf_csv,
            "v8_yearly_performance_csv": yr_csv,
            "v8_vs_v6_v7_comparison_csv": cmp_csv,
            "v8_exit_statistics_csv": exit_csv,
        }

    def _write_v8_attrition_and_rejections(self) -> Dict[str, Path]:
        attr_csv = self.output_root / "v8_attrition_funnel.csv"
        rej_csv = self.output_root / "v8_rejected_candidates_audit.csv"
        attr_rows: List[List[Any]] = []
        rej_rows: List[List[Any]] = []

        for strat in STRATEGY_NAMES:
            sr = self.v8_results[strat]
            sigs = _dedup_variant_breakouts(sr)
            exec_keys = {(t.canonical_isin, t.breakout_date) for t in sr.trades}

            n_raw = len(sigs)
            s_univ = [b for b in sigs if b.universe_passed]
            s_ci = [b for b in s_univ if b.chartink_passed]
            s_v8 = [b for b in s_ci if b.v8_passed]
            s_m5 = [b for b in s_v8 if b.adapted_candidate is not None and b.signal_status == "BUY_ELIGIBLE"]
            s_slot_blk = [b for b in s_m5 if b.trade_execution_status == "SKIPPED_M6_MAX_POSITIONS_REACHED"]
            s_exec = [b for b in s_m5 if (b.canonical_isin, b.breakout_date) in exec_keys]

            # Independent Additional Check failures among Chartink+Universe passers (Section 10 requirement)
            ci_atr = sum(1 for b in s_ci if "V8_ATR5_NOT_LT_ATR14" in b.v8_failed_conditions)
            ci_r5 = sum(1 for b in s_ci if "V8_RANGE5_GT_8PCT" in b.v8_failed_conditions)
            ci_r10 = sum(1 for b in s_ci if "V8_RANGE10_GT_11_5PCT" in b.v8_failed_conditions)
            ci_w_single = sum(1 for b in s_ci if "V8_UPPER_WICK_SINGLE_GT_4PCT" in b.v8_failed_conditions)
            ci_w_rep = sum(1 for b in s_ci if "V8_UPPER_WICK_REPEATED_4PLUS" in b.v8_failed_conditions)
            ci_as_ret = sum(1 for b in s_ci if "V8_ANTISHOCK_DROP_LT_NEG5_5PCT" in b.v8_failed_conditions)
            ci_as_rng = sum(1 for b in s_ci if "V8_ANTISHOCK_BAR_RNG_GT_12PCT" in b.v8_failed_conditions)

            attr_rows.append(
                [
                    strat, n_raw, len(s_univ), n_raw - len(s_univ), len(s_ci), len(s_univ) - len(s_ci),
                    len(s_v8), len(s_ci) - len(s_v8), len(s_m5), len(s_v8) - len(s_m5),
                    len(s_slot_blk), len(s_exec), len(s_m5) - len(s_exec) - len(s_slot_blk),
                    ci_atr, ci_r5, ci_r10, ci_w_single, ci_w_rep, ci_as_ret, ci_as_rng,
                ]
            )

            for b in sigs:
                if (b.canonical_isin, b.breakout_date) in exec_keys:
                    continue
                uc = self.universe_classifications.get(b.canonical_isin)
                reasons: List[str] = []
                if not b.universe_passed and b.universe_exclusion_reason:
                    reasons.append(f"UNIVERSE:{b.universe_exclusion_reason}")
                if not b.chartink_passed:
                    reasons.extend([f"CHARTINK:{c}" for c in b.chartink_failed_conditions])
                if not b.v8_passed:
                    reasons.extend([f"V8_ADDL:{c}" for c in b.v8_failed_conditions])
                if b.failed_gates:
                    reasons.extend([f"M5:{g}" for g in b.failed_gates])
                if b.trade_execution_status.startswith("SKIPPED_") or b.trade_execution_status.startswith("UNFILLED_"):
                    reasons.append(f"EXEC:{b.trade_execution_status}")
                rej_rows.append(
                    [
                        strat, b.symbol, b.canonical_isin, b.base_id, b.breakout_date.isoformat(),
                        b.signal_decision_date.isoformat() if b.signal_decision_date else "",
                        b.signal_mode,
                        f"{uc.market_cap_cr:.2f}" if (uc and uc.market_cap_cr is not None) else "",
                        uc.exclusion_category if uc else "", b.signal_status,
                        b.trade_execution_status, ";".join(reasons),
                    ]
                )

        with open(attr_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy", "Raw Deduped Signals", "Pass Universe", "Rej Universe",
                    "Pass Chartink Scanner", "Rej Chartink Scanner",
                    "Pass V8 Approved Additional Checks", "Scanner-Pass Rej by V8 Additional Checks",
                    "Pass M5 Architecture Gates (BUY_ELIGIBLE)", "Scanner+V8 Pass Rej by M5 Architecture",
                    "Blocked by M6 max_positions=2", "Final V8 Executed Trades",
                    "Other Execution/Chase Skips",
                    "CI-Pass Fail ATR5<ATR14", "CI-Pass Fail Range5<=8%", "CI-Pass Fail Range10<=11.5%",
                    "CI-Pass Fail Single Upper Wick>4%", "CI-Pass Fail >=4 Upper Wicks",
                    "CI-Pass Fail 15d Return<-5.5%", "CI-Pass Fail 15d Bar Range>12%",
                ]
            )
            w.writerows(attr_rows)

        with open(rej_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy", "Symbol", "ISIN", "Base ID", "Breakout Date", "Decision Date",
                    "Signal Mode", "Market Cap (INR Cr)", "Universe Category", "Signal Status",
                    "Execution Status", "All Rejection Reasons",
                ]
            )
            w.writerows(rej_rows)

        return {"v8_attrition_funnel_csv": attr_csv, "v8_rejected_candidates_csv": rej_csv}

    def _write_v8_master_report(self, paths: Dict[str, Path]) -> Path:
        s_dt, e_dt = self._eval_window_bounds()
        yr_span = f"{s_dt.year}–{e_dt.year}"
        md_p = self.output_root / "v8_chartink_faithful_report.md"
        ua = self.universe_audit
        lines: List[str] = [
            f"# V8 Chartink-Faithful Backtest System Report (`{yr_span}`, `version = {V8_SYSTEM_VERSION}`)",
            "",
            "## 1. V8 System Identity & Rule Scope",
            f"- **System Version:** `{V8_SYSTEM_VERSION}` (isolated configuration, runner, evaluator, and report directory; zero mutation of historical V6/V7 outputs).",
            "- **Entry Anchor:** Original M4/M5 actionable pivot pre-breakout stop-limit (`+1%` trigger, `<= +2%` chase) + confirmed EOD fallback (V7 consolidation-high anchor override `max(pivot, MAX10H)` **REMOVED**).",
            "- **Approved Additional Checks ONLY (`D-1` causal):** `ATR5/ATR14 <= 1.00`, `Range5 <= 8.00%`, `Range10 <= 11.50%`, `Upper-Wick Single <= 4% & Repeated < 4`, `Anti-Shock 15d return >= -5.5% & bar range <= 12%`.",
            "- **Removed V7 Restrictions (Confirmed Inactive):** Initial SL <= 8% setup/fill rejection, Breakout proximity <= 4.5%, and all three V7 operator sub-rules (45d circuit-band downgrade, 60d chronic whipsaw, 20d <42% delivery combo).",
            f"- **Universe Filter (Retrospective Snapshot `{ua.snapshot_date}`):** NSE individual `INE*` common equities `<= ₹{ua.max_market_cap_cr:,.0f} Cr` (`{ua.securities_remaining}` / `{ua.total_securities_before_filter}` securities eligible; excludes `INF*`, `IN9*`, ETFs, MFs, DVRs, and missing MCap; zero lower MCap floors).",
            "- **Unified Exit Strategy (Mandatory for ALL V8 Strategies):** Frozen M4 structural stop -> `50%` partial at fee-inclusive `+2.0R` net -> remaining stop moves to fee-inclusive `S_net_be` -> `Close < EMA20` runner exit at next Open (zero trailing stops, zero 2nd target).",
            "",
            "## 2. V8 vs V6 vs V7 Historical Comparison (`ALL_5_STRATEGIES_COMBINED`)",
            "| Variant | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Avg R | Max DD (%) | CAGR (%) | Cap Util (%) | Avg SL (%) | SL > 8% Trades | Partial +2R Hits | EMA20 Exits |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        with open(paths["v8_vs_v6_v7_comparison_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if r["Scope"] == "ALL_5_STRATEGIES_COMBINED":
                    lines.append(
                        f"| `{r['Variant']}` | {r['Executed Trades']} ({r['Closed Trades']}) | {r['Win Rate (%)']} | "
                        f"₹{float(r['Net P&L (INR)']):,.2f} | {r['Profit Factor']} | {r['Avg R / Expectancy']} | "
                        f"{r['Max DD (%)']} | {r['CAGR (%)']} | {r['Cap Util (%)']} | {r['Avg Initial SL (%)']} | "
                        f"{r['Trades With SL > 8%']} | {r['Partial +2R Hits']} | {r['EMA20 Runner Exits']} |"
                    )

        lines.extend(
            [
                "",
                f"## 3. V8 Strategy-Wise Performance (`{yr_span}`)",
                "| Strategy | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Avg R | Max DD (%) | Avg Hold (d) | Cap Util (%) | Avg SL (%) | Trades SL>8% |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["v8_strategy_performance_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| `{r['Scope']}` | {r['Executed Trades']} ({r['Closed Trades']}) | {r['Win Rate (%)']} | "
                    f"₹{float(r['Net P&L (INR)']):,.2f} | {r['Profit Factor']} | {r['Avg R / Expectancy']} | "
                    f"{r['Max DD (%)']} | {r['Avg Hold Days']} | {r['Cap Util (%)']} | {r['Avg Initial SL (%)']} | {r['Trades With SL > 8%']} |"
                )

        lines.extend(
            [
                "",
                "## 4. V8 Scanner & Additional Check Attrition Funnel",
                "| Strategy | Raw Deduped | Pass Universe | Pass Chartink | Scanner-Pass Rej by V8 Addl | Pass V8 Addl | M5 Rej (Arch) | M6 Slot Blocked | Final Executed |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["v8_attrition_funnel_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| `{r['Strategy']}` | {r['Raw Deduped Signals']} | {r['Pass Universe']} | {r['Pass Chartink Scanner']} | "
                    f"{r['Scanner-Pass Rej by V8 Additional Checks']} | {r['Pass V8 Approved Additional Checks']} | "
                    f"{r['Scanner+V8 Pass Rej by M5 Architecture']} | {r['Blocked by M6 max_positions=2']} | {r['Final V8 Executed Trades']} |"
                )

        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return md_p
