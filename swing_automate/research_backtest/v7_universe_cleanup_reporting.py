"""Reporting, metrics, stop-loss/runner attribution, and filter attrition for V7 Universe Cleanup + 2R."""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import asdict
import json
from pathlib import Path
import statistics
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.research_backtest.config import ControlledRiskEnvelope
from swing_automate.research_backtest.controlled_reporting import (
    ControlledRiskReporter,
    _dedup_variant_breakouts,
)
from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle
from swing_automate.research_backtest.signal_scanner import STRATEGY_NAMES, BreakoutSignalRecord, SignalScanResult
from swing_automate.research_backtest.simulator import EvaluatedTradeRecord, StrategySimulationResult
from swing_automate.research_backtest.universe_cleanup import SecurityUniverseClassification, UniverseAuditSummary


def _pct_ret_trade(t: EvaluatedTradeRecord) -> float:
    """Gross/net percentage return relative to deployed initial capital (`entry_price * initial_shares`)."""
    notional = float(t.entry_price) * float(t.initial_shares)
    if notional <= 0.0:
        return 0.0
    return (float(t.realized_net_pnl) / notional) * 100.0


def _initial_sl_pct(t: EvaluatedTradeRecord) -> float:
    if t.entry_price <= 0.0:
        return 0.0
    return ((float(t.entry_price) - float(t.initial_stop)) / float(t.entry_price)) * 100.0


def _fmt(v: Optional[float], prec: int = 2, suffix: str = "") -> str:
    if v is None:
        return "N/A"
    return f"{v:.{prec}f}{suffix}"


def _fmt_pf(pf: Any, n_closed: int) -> str:
    if n_closed == 0 or pf is None:
        return "N/A"
    if isinstance(pf, str):
        return pf
    if pf == float("inf"):
        return "INF"
    return f"{float(pf):.2f}"


class V7UniverseCleanupReporter(ControlledRiskReporter):
    """Generates full controlled CSVs plus Section 3.3, 9, 10, and 11 experiment reports."""

    def __init__(
        self,
        *,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        variant_results: Dict[str, Dict[str, StrategySimulationResult]],
        trailing_comparison_results: Dict[str, Dict[str, StrategySimulationResult]],
        controlled_envelope: ControlledRiskEnvelope,
        output_root: Path,
        universe_classifications: Dict[str, SecurityUniverseClassification],
        universe_audit: UniverseAuditSummary,
    ) -> None:
        super().__init__(
            bundle=bundle,
            scan_result=scan_result,
            variant_results=variant_results,
            trailing_comparison_results=trailing_comparison_results,
            controlled_envelope=controlled_envelope,
            output_root=output_root,
        )
        self.universe_classifications = universe_classifications
        self.universe_audit = universe_audit

    def generate_all(self) -> Dict[str, Path]:
        out = super().generate_all()
        out.update(self._write_universe_audit())
        out.update(self._write_detailed_metrics_and_attribution())
        out.update(self._write_filter_attrition_and_rejections())
        out["experiment_report_md"] = self._write_experiment_report_md(out)
        return out

    def _write_universe_audit(self) -> Dict[str, Path]:
        audit_csv = self.output_root / "universe_cleanup_audit.csv"
        audit_json = self.output_root / "universe_cleanup_summary.json"
        rows: List[List[Any]] = []
        for isin in sorted(self.universe_classifications.keys()):
            c = self.universe_classifications[isin]
            rows.append(
                [
                    c.canonical_isin,
                    c.db_symbol,
                    c.snapshot_symbol,
                    c.company_name,
                    c.db_primary_series,
                    c.db_is_etf_flag,
                    c.isin_status,
                    c.snapshot_series or "",
                    c.snapshot_category or "",
                    f"{c.market_cap_cr:.2f}" if c.market_cap_cr is not None else "",
                    c.passed_etf_dvr_cleanup,
                    c.passed_full_universe,
                    c.exclusion_category,
                    c.exclusion_reason or "",
                    ";".join(c.inconsistencies),
                ]
            )
        with open(audit_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Canonical ISIN",
                    "DB Symbol",
                    "Snapshot Symbol",
                    "Company Name",
                    "DB Primary Series",
                    "DB is_etf Flag",
                    "ISIN Status",
                    "Snapshot Series",
                    "Snapshot Category",
                    "Current Market Cap (INR Cr)",
                    "Passed ETF/DVR Cleanup",
                    "Passed Full Universe (<=70k Cr)",
                    "Exclusion Category",
                    "Exclusion Reason",
                    "Inconsistencies",
                ]
            )
            w.writerows(rows)

        # Verify 0 excluded instruments executed in V7_UNIVERSE_CLEANUP_2R
        target_map = self.variant_results.get("V7_UNIVERSE_CLEANUP_2_0R", {})
        executed_violations: List[Dict[str, Any]] = []
        for strat in STRATEGY_NAMES:
            sres = target_map.get(strat)
            if not sres:
                continue
            for t in sres.trades:
                uc = self.universe_classifications.get(t.canonical_isin)
                if uc is None or not uc.passed_full_universe:
                    executed_violations.append(
                        {
                            "strategy": strat,
                            "symbol": t.symbol,
                            "isin": t.canonical_isin,
                            "exclusion_category": uc.exclusion_category if uc else "MISSING_CLASSIFICATION",
                        }
                    )

        summary_payload = asdict(self.universe_audit)
        summary_payload["executed_universe_violations_in_primary_variant"] = executed_violations
        audit_json.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")
        return {"universe_cleanup_audit_csv": audit_csv, "universe_cleanup_summary_json": audit_json}

    @staticmethod
    def _compute_trade_block_metrics(
        trades: List[EvaluatedTradeRecord],
        signals_count: int,
        mdd_pct: Optional[float],
        cagr_pct: Optional[float],
        avg_util_pct: Optional[float],
    ) -> Dict[str, Any]:
        closed = [t for t in trades if t.is_closed]
        wins = [t for t in closed if t.realized_net_pnl > 0.0]
        losses = [t for t in closed if t.realized_net_pnl < 0.0]
        breakevens = [t for t in closed if abs(t.realized_net_pnl) <= 1e-9]
        n_cl = len(closed)

        win_rate = (len(wins) / float(n_cl) * 100.0) if n_cl > 0 else None
        loss_rate = (len(losses) / float(n_cl) * 100.0) if n_cl > 0 else None
        be_rate = (len(breakevens) / float(n_cl) * 100.0) if n_cl > 0 else None
        total_net_pnl = round(sum(t.realized_net_pnl for t in closed), 2)
        rets = [_pct_ret_trade(t) for t in closed]
        r_vals = [float(t.r_multiple) for t in closed]
        holds = [float(t.hold_days) for t in closed]
        gp = sum(t.realized_net_pnl for t in wins)
        gl = abs(sum(t.realized_net_pnl for t in losses))
        pf = (gp / gl) if gl > 1e-9 else (float("inf") if gp > 0.0 else None)

        sl_vals = [_initial_sl_pct(t) for t in trades]
        buckets = Counter()
        for sv in sl_vals:
            if sv <= 4.0:
                buckets["<=4.0%"] += 1
            elif sv <= 5.0:
                buckets["(4.0%,5.0%]"] += 1
            elif sv <= 6.0:
                buckets["(5.0%,6.0%]"] += 1
            elif sv <= 7.0:
                buckets["(6.0%,7.0%]"] += 1
            elif sv <= 8.0 + 1e-9:
                buckets["(7.0%,8.0%]"] += 1
            else:
                buckets[">8.0%"] += 1

        pre_part_stops = [
            t
            for t in closed
            if t.partial_qty_booked == 0
            and t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT")
        ]
        partial_trades = [t for t in trades if t.partial_qty_booked > 0]
        no_partial_trades = [t for t in trades if t.partial_qty_booked == 0]
        days_to_partial = [
            float((t.partial_target_hit_date - t.entry_date).days)
            for t in partial_trades
            if t.partial_target_hit_date is not None
        ]
        runner_holds = [
            float((t.final_exit_date - t.partial_target_hit_date).days)
            for t in partial_trades
            if t.partial_target_hit_date is not None and t.final_exit_date is not None
        ]
        runner_reasons: Counter = Counter()
        runners_closed = 0
        runners_at_cost = 0
        runners_below_cost = 0
        runner_cost_stop_total = 0
        for t in partial_trades:
            r_reason = t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END"
            runner_reasons[r_reason] += 1
            rem_tranches = [tc for tc in t.tranches if "PARTIAL" not in tc.exit_reason]
            if t.is_closed and rem_tranches:
                runners_closed += 1
                rem_pnl = sum(tc.net_pnl for tc in rem_tranches)
                if t.final_exit_reason in (
                    "COST_PRICE_STOP_HIT",
                    "GAP_THROUGH_COST_STOP",
                    "COST_PRICE_STOP_CLOSE_BREACH",
                ):
                    runner_cost_stop_total += 1
                    if rem_pnl >= -0.01:
                        runners_at_cost += 1
                    else:
                        runners_below_cost += 1

        return {
            "total_trades": len(trades),
            "closed_trades": n_cl,
            "open_trades": len(trades) - n_cl,
            "total_signals": signals_count,
            "win_rate_pct": win_rate,
            "loss_rate_pct": loss_rate,
            "breakeven_rate_pct": be_rate,
            "total_net_pnl": total_net_pnl,
            "avg_net_return_pct": statistics.mean(rets) if rets else None,
            "median_net_return_pct": statistics.median(rets) if rets else None,
            "avg_r_multiple": statistics.mean(r_vals) if r_vals else None,
            "median_r_multiple": statistics.median(r_vals) if r_vals else None,
            "profit_factor": pf,
            "max_drawdown_pct": mdd_pct,
            "avg_hold_days": statistics.mean(holds) if holds else None,
            "median_hold_days": statistics.median(holds) if holds else None,
            "cagr_pct": cagr_pct,
            "avg_capital_util_pct": avg_util_pct,
            "avg_sl_pct": statistics.mean(sl_vals) if sl_vals else None,
            "median_sl_pct": statistics.median(sl_vals) if sl_vals else None,
            "min_sl_pct": min(sl_vals) if sl_vals else None,
            "max_sl_pct": max(sl_vals) if sl_vals else None,
            "sl_buckets": dict(buckets),
            "pre_partial_stop_count": len(pre_part_stops),
            "pre_partial_avg_loss_inr": (
                statistics.mean([t.realized_net_pnl for t in pre_part_stops]) if pre_part_stops else None
            ),
            "partial_hit_count": len(partial_trades),
            "partial_hit_pct": (len(partial_trades) / float(len(trades)) * 100.0) if trades else None,
            "avg_days_to_partial": statistics.mean(days_to_partial) if days_to_partial else None,
            "avg_partial_net_pnl": (
                statistics.mean([t.partial_realized_pnl for t in partial_trades]) if partial_trades else None
            ),
            "avg_runner_hold_days": statistics.mean(runner_holds) if runner_holds else None,
            "runner_reasons": dict(runner_reasons),
            "runners_closed": runners_closed,
            "runner_cost_stop_total": runner_cost_stop_total,
            "runners_at_cost_pct": (
                (runners_at_cost / float(runners_closed) * 100.0) if runners_closed > 0 else None
            ),
            "runners_below_cost_pct": (
                (runners_below_cost / float(runners_closed) * 100.0) if runners_closed > 0 else None
            ),
            "no_partial_count": len(no_partial_trades),
        }

    def _write_detailed_metrics_and_attribution(self) -> Dict[str, Path]:
        overall_csv = self.output_root / "overall_metrics_detailed.csv"
        strat_csv = self.output_root / "strategy_breakdown_v7_universe_cleanup.csv"
        yearly_csv = self.output_root / "yearly_breakdown_v7_universe_cleanup.csv"
        sl_csv = self.output_root / "stop_loss_distribution.csv"
        partial_csv = self.output_root / "partial_and_runner_analysis.csv"
        partial_trades_csv = self.output_root / "partial_and_runner_trade_audit.csv"

        headers_m = [
            "Variant", "Scope", "Total Signals", "Executed Trades", "Closed Trades",
            "Win Rate (%)", "Loss Rate (%)", "Breakeven Rate (%)", "Total Net P&L (INR)",
            "Avg Trade Return (%)", "Median Trade Return (%)", "Avg R", "Median R",
            "Profit Factor", "Max Drawdown (%)", "Avg Hold Days", "Median Hold Days",
            "CAGR (%)", "Capital Utilization (%)", "Avg Initial SL (%)", "Median Initial SL (%)",
            "Min Initial SL (%)", "Max Initial SL (%)", "Pre-Partial Stop Avg Loss (INR)",
            "Partial Hits", "Partial Hit Rate (%)", "Avg Days to Partial", "Avg Partial P&L (INR)",
            "Avg Runner Hold Days", "Runners Exiting At Cost (%)", "Runners Exiting Below Cost (%)",
            "Trades Without Partial",
        ]

        overall_rows: List[List[Any]] = []
        strat_rows: List[List[Any]] = []
        yearly_rows: List[List[Any]] = []
        sl_rows: List[List[Any]] = []
        partial_rows: List[List[Any]] = []
        partial_trade_rows: List[List[Any]] = []

        def _row_from_m(v_lbl: str, scope: str, m: Dict[str, Any]) -> List[Any]:
            return [
                v_lbl,
                scope,
                m["total_signals"],
                m["total_trades"],
                m["closed_trades"],
                _fmt(m["win_rate_pct"], 2),
                _fmt(m["loss_rate_pct"], 2),
                _fmt(m["breakeven_rate_pct"], 2),
                f"{m['total_net_pnl']:.2f}",
                _fmt(m["avg_net_return_pct"], 2),
                _fmt(m["median_net_return_pct"], 2),
                _fmt(m["avg_r_multiple"], 4),
                _fmt(m["median_r_multiple"], 4),
                _fmt_pf(m["profit_factor"], m["closed_trades"]),
                _fmt(m["max_drawdown_pct"], 2),
                _fmt(m["avg_hold_days"], 1),
                _fmt(m["median_hold_days"], 1),
                _fmt(m["cagr_pct"], 2),
                _fmt(m["avg_capital_util_pct"], 2),
                _fmt(m["avg_sl_pct"], 2),
                _fmt(m["median_sl_pct"], 2),
                _fmt(m["min_sl_pct"], 2),
                _fmt(m["max_sl_pct"], 2),
                _fmt(m["pre_partial_avg_loss_inr"], 2),
                m["partial_hit_count"],
                _fmt(m["partial_hit_pct"], 2),
                _fmt(m["avg_days_to_partial"], 1),
                _fmt(m["avg_partial_net_pnl"], 2),
                _fmt(m["avg_runner_hold_days"], 1),
                _fmt(m["runners_at_cost_pct"], 2),
                _fmt(m["runners_below_cost_pct"], 2),
                m["no_partial_count"],
            ]

        for v_lbl, smap in self.variant_results.items():
            all_tr: List[EvaluatedTradeRecord] = []
            all_sigs = 0
            mdds: List[float] = []
            utils: List[float] = []
            for strat in STRATEGY_NAMES:
                sres = smap[strat]
                dedup_sigs = _dedup_variant_breakouts(sres)
                n_sigs = len(dedup_sigs)
                all_sigs += n_sigs
                all_tr.extend(sres.trades)
                mdds.append(sres.overall_summary.max_drawdown_pct)
                utils.append(sres.overall_summary.avg_capital_utilization_pct)
                sm_m = self._compute_trade_block_metrics(
                    sres.trades,
                    n_sigs,
                    sres.overall_summary.max_drawdown_pct,
                    sres.overall_summary.cagr_pct,
                    sres.overall_summary.avg_capital_utilization_pct,
                )
                row_m = _row_from_m(v_lbl, strat, sm_m)
                overall_rows.append(row_m)
                if v_lbl == "V7_UNIVERSE_CLEANUP_2_0R":
                    strat_rows.append(row_m)
                sl_rows.append(
                    [
                        v_lbl,
                        strat,
                        sm_m["total_trades"],
                        _fmt(sm_m["avg_sl_pct"], 2),
                        _fmt(sm_m["median_sl_pct"], 2),
                        _fmt(sm_m["min_sl_pct"], 2),
                        _fmt(sm_m["max_sl_pct"], 2),
                        sm_m["sl_buckets"].get("<=4.0%", 0),
                        sm_m["sl_buckets"].get("(4.0%,5.0%]", 0),
                        sm_m["sl_buckets"].get("(5.0%,6.0%]", 0),
                        sm_m["sl_buckets"].get("(6.0%,7.0%]", 0),
                        sm_m["sl_buckets"].get("(7.0%,8.0%]", 0),
                        sm_m["pre_partial_stop_count"],
                        _fmt(sm_m["pre_partial_avg_loss_inr"], 2),
                    ]
                )
                partial_rows.append(
                    [
                        v_lbl,
                        strat,
                        sm_m["total_trades"],
                        sm_m["partial_hit_count"],
                        _fmt(sm_m["partial_hit_pct"], 2),
                        _fmt(sm_m["avg_days_to_partial"], 1),
                        _fmt(sm_m["avg_partial_net_pnl"], 2),
                        _fmt(sm_m["avg_runner_hold_days"], 1),
                        _fmt(sm_m["runners_at_cost_pct"], 2),
                        _fmt(sm_m["runners_below_cost_pct"], 2),
                        sm_m["no_partial_count"],
                        json.dumps(sm_m["runner_reasons"]),
                    ]
                )

            # Combined 5-strategy aggregate view (equal weighted sum of isolated 5L portfolios = 25L total)
            comb_init = 500_000.0 * len(STRATEGY_NAMES)
            comb_term = sum(smap[s].overall_summary.terminal_equity for s in STRATEGY_NAMES)
            comb_cagr = (((comb_term / comb_init) ** (252.0 / max(1, len(smap["VCP"].equity_curve)))) - 1.0) * 100.0
            agg_m = self._compute_trade_block_metrics(
                all_tr,
                all_sigs,
                max(mdds) if mdds else 0.0,
                comb_cagr,
                statistics.mean(utils) if utils else 0.0,
            )
            agg_row = _row_from_m(v_lbl, "ALL_5_STRATEGIES_COMBINED", agg_row_m := agg_m)
            overall_rows.append(agg_row)
            if v_lbl == "V7_UNIVERSE_CLEANUP_2_0R":
                strat_rows.append(agg_row)
            sl_rows.append(
                [
                    v_lbl,
                    "ALL_5_STRATEGIES_COMBINED",
                    agg_row_m["total_trades"],
                    _fmt(agg_row_m["avg_sl_pct"], 2),
                    _fmt(agg_row_m["median_sl_pct"], 2),
                    _fmt(agg_row_m["min_sl_pct"], 2),
                    _fmt(agg_row_m["max_sl_pct"], 2),
                    agg_row_m["sl_buckets"].get("<=4.0%", 0),
                    agg_row_m["sl_buckets"].get("(4.0%,5.0%]", 0),
                    agg_row_m["sl_buckets"].get("(5.0%,6.0%]", 0),
                    agg_row_m["sl_buckets"].get("(6.0%,7.0%]", 0),
                    agg_row_m["sl_buckets"].get("(7.0%,8.0%]", 0),
                    agg_row_m["pre_partial_stop_count"],
                    _fmt(agg_row_m["pre_partial_avg_loss_inr"], 2),
                ]
            )
            partial_rows.append(
                [
                    v_lbl,
                    "ALL_5_STRATEGIES_COMBINED",
                    agg_row_m["total_trades"],
                    agg_row_m["partial_hit_count"],
                    _fmt(agg_row_m["partial_hit_pct"], 2),
                    _fmt(agg_row_m["avg_days_to_partial"], 1),
                    _fmt(agg_row_m["avg_partial_net_pnl"], 2),
                    _fmt(agg_row_m["avg_runner_hold_days"], 1),
                    _fmt(agg_row_m["runners_at_cost_pct"], 2),
                    _fmt(agg_row_m["runners_below_cost_pct"], 2),
                    agg_row_m["no_partial_count"],
                    json.dumps(agg_row_m["runner_reasons"]),
                ]
            )

            # Year-wise breakdown across strategies & combined
            for yr in ("2024", "2025", "2026"):
                yr_tr_all: List[EvaluatedTradeRecord] = []
                yr_sigs_all = 0
                yr_mdds: List[float] = []
                yr_utils: List[float] = []
                for strat in STRATEGY_NAMES:
                    sres = smap[strat]
                    ys = sres.yearly_summaries.get(yr)
                    if ys is None:
                        continue
                    dedup_sigs = [
                        b for b in _dedup_variant_breakouts(sres) if str(b.year) == yr
                    ]
                    tr_yr = [
                        t
                        for t in sres.trades
                        if (t.is_closed and t.exit_date is not None and str(t.exit_date.year) == yr)
                        or (not t.is_closed and str(t.entry_date.year) == yr)
                    ]
                    yr_tr_all.extend(tr_yr)
                    yr_sigs_all += len(dedup_sigs)
                    yr_mdds.append(ys.max_drawdown_pct)
                    yr_utils.append(ys.avg_capital_utilization_pct)
                    ym = self._compute_trade_block_metrics(
                        tr_yr, len(dedup_sigs), ys.max_drawdown_pct, ys.cagr_pct, ys.avg_capital_utilization_pct
                    )
                    if v_lbl == "V7_UNIVERSE_CLEANUP_2_0R":
                        yearly_rows.append([yr] + _row_from_m(v_lbl, strat, ym))
                comb_yr_m = self._compute_trade_block_metrics(
                    yr_tr_all,
                    yr_sigs_all,
                    max(yr_mdds) if yr_mdds else 0.0,
                    None,
                    statistics.mean(yr_utils) if yr_utils else 0.0,
                )
                yearly_rows.append([yr] + _row_from_m(v_lbl, "ALL_5_STRATEGIES_COMBINED", comb_yr_m))

            # Trade-level runner & SL audit
            for strat in STRATEGY_NAMES:
                for t in smap[strat].trades:
                    rem_tc = [tc for tc in t.tranches if "PARTIAL" not in tc.exit_reason]
                    rem_pnl = sum(tc.net_pnl for tc in rem_tc)
                    partial_trade_rows.append(
                        [
                            v_lbl,
                            strat,
                            t.trade_id,
                            t.symbol,
                            t.canonical_isin,
                            t.entry_date.isoformat(),
                            f"{t.entry_price:.4f}",
                            f"{t.initial_stop:.4f}",
                            f"{_initial_sl_pct(t):.2f}",
                            f"{t.initial_target_price:.2f}" if t.initial_target_price is not None else "",
                            t.partial_target_hit_date.isoformat() if t.partial_target_hit_date else "",
                            f"{t.partial_exit_price:.4f}" if t.partial_exit_price is not None else "",
                            t.partial_qty_booked,
                            f"{t.partial_realized_pnl:.2f}",
                            f"{t.s_net_be_price:.2f}" if t.s_net_be_price is not None else "",
                            f"{t.stop_after_partial:.2f}" if t.stop_after_partial is not None else "",
                            t.final_exit_date.isoformat() if t.final_exit_date else "OPEN_END",
                            f"{t.final_exit_price:.4f}" if t.final_exit_price is not None else "",
                            sum(tc.shares for tc in rem_tc),
                            f"{rem_pnl:.2f}",
                            t.final_exit_reason or "OPEN_AT_PERIOD_END",
                            f"{t.realized_net_pnl:.2f}",
                            f"{t.r_multiple:.4f}",
                            t.hold_days,
                        ]
                    )

        for p, hdr, rlist in (
            (overall_csv, headers_m, overall_rows),
            (strat_csv, headers_m, strat_rows),
            (yearly_csv, ["Year"] + headers_m, yearly_rows),
            (
                sl_csv,
                [
                    "Variant", "Strategy", "Executed Trades", "Avg SL (%)", "Median SL (%)",
                    "Min SL (%)", "Max SL (%)", "<=4.0%", "(4.0%,5.0%]", "(5.0%,6.0%]",
                    "(6.0%,7.0%]", "(7.0%,8.0%]", "Pre-Partial Stop Count", "Pre-Partial Stop Avg Loss (INR)",
                ],
                sl_rows,
            ),
            (
                partial_csv,
                [
                    "Variant", "Strategy", "Executed Trades", "Partial Hits", "Partial Hit (%)",
                    "Avg Days to Partial", "Avg Partial P&L (INR)", "Avg Runner Hold Days",
                    "Runners Exiting At Cost (%)", "Runners Exiting Below Cost (%)",
                    "Trades Without Partial", "Runner Exit Reason Breakdown",
                ],
                partial_rows,
            ),
            (
                partial_trades_csv,
                [
                    "Variant", "Strategy", "Trade ID", "Symbol", "ISIN", "Entry Date", "Entry Price",
                    "Initial Stop", "Initial SL (%)", "Target Price", "Partial Hit Date", "Partial Exit Price",
                    "Partial Qty", "Partial Net P&L", "S_net_be", "Cost Stop After Partial",
                    "Final Exit Date", "Final Exit Price", "Runner Qty", "Runner Net P&L",
                    "Runner Exit Reason", "Total Net P&L", "R Multiple", "Hold Days",
                ],
                partial_trade_rows,
            ),
        ):
            with open(p, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(hdr)
                w.writerows(rlist)

        return {
            "overall_metrics_detailed_csv": overall_csv,
            "strategy_breakdown_csv": strat_csv,
            "yearly_breakdown_csv": yearly_csv,
            "stop_loss_distribution_csv": sl_csv,
            "partial_and_runner_analysis_csv": partial_csv,
            "partial_and_runner_trade_audit_csv": partial_trades_csv,
        }

    def _write_filter_attrition_and_rejections(self) -> Dict[str, Path]:
        attr_csv = self.output_root / "filter_attrition_sequential_and_independent.csv"
        rej_csv = self.output_root / "rejected_candidates_audit.csv"
        target_map = self.variant_results.get("V7_UNIVERSE_CLEANUP_2_0R", {})

        attr_rows: List[List[Any]] = []
        rej_rows: List[List[Any]] = []

        for strat in STRATEGY_NAMES:
            sres = target_map.get(strat)
            if not sres:
                continue
            sigs = _dedup_variant_breakouts(sres)
            exec_keys = {(t.canonical_isin, t.breakout_date) for t in sres.trades}

            # Evaluate BOTH raw M5 BUY_ELIGIBLE + ALL deduped signals consistently!
            # Wait: notice signals before Universe filter might have originally been M5 BUY_ELIGIBLE (set before UNIVERSE_REJECTED)
            # We detect raw M5 eligibility cleanly from adapted_candidate is not None (since adapted_candidate is built iff M5 BUY_ELIGIBLE!)
            m5_raw_pool = [b for b in sigs if b.adapted_candidate is not None]

            def _has(b: BreakoutSignalRecord, code: str) -> bool:
                return code in b.v7_failed_conditions

            # Sequential funnel starting from BOTH "All Deduped Raw Breakout Candidates" AND "Raw M5 BUY_ELIGIBLE Candidates"
            for pool_name, pool in (
                ("ALL_DEDUPED_BREAKOUT_CANDIDATES", sigs),
                ("RAW_M5_BUY_ELIGIBLE_CANDIDATES", m5_raw_pool),
            ):
                s0 = list(pool)
                s1 = [b for b in s0 if b.universe_passed]
                s2 = [b for b in s1 if b.chartink_passed]
                s3 = [b for b in s2 if not (_has(b, "V7_RANGE5_GT_8PCT") or _has(b, "V7_RANGE10_GT_11_5PCT"))]
                s4 = [b for b in s3 if not _has(b, "V7_ATR5_GT_ATR14")]
                s5 = [b for b in s4 if not (_has(b, "V7_ANTISHOCK_DROP_LT_NEG5_5PCT") or _has(b, "V7_ANTISHOCK_BAR_RNG_GT_12PCT"))]
                s6 = [b for b in s5 if not (_has(b, "V7_UPPER_WICK_SINGLE_GT_4PCT") or _has(b, "V7_UPPER_WICK_REPEATED_4PLUS"))]
                s7 = [b for b in s6 if not _has(b, "V7_BREAKOUT_PROXIMITY_GT_4_5PCT")]
                s8 = [b for b in s7 if not _has(b, "V7_INITIAL_SL_GT_8PCT")]
                s9 = [b for b in s8 if not _has(b, "V7_OP_CIRCUIT_DOWNGRADE")]
                s10 = [b for b in s9 if b.v7_passed]
                s11 = [b for b in s10 if b.signal_status == "BUY_ELIGIBLE" and b.adapted_candidate is not None]
                s12 = [b for b in s11 if b.trade_execution_status == "SKIPPED_M6_MAX_POSITIONS_REACHED"]
                s13 = [b for b in s11 if (b.canonical_isin, b.breakout_date) in exec_keys or b.trade_execution_status in ("CLOSED_TRADE", "OPEN_AT_PERIOD_END")]

                # Independent rejection counts across this pool
                ind_univ = sum(1 for b in s0 if not b.universe_passed)
                ind_ci = sum(1 for b in s0 if not b.chartink_passed)
                ind_rng = sum(1 for b in s0 if _has(b, "V7_RANGE5_GT_8PCT") or _has(b, "V7_RANGE10_GT_11_5PCT"))
                ind_atr = sum(1 for b in s0 if _has(b, "V7_ATR5_GT_ATR14"))
                ind_ash = sum(1 for b in s0 if _has(b, "V7_ANTISHOCK_DROP_LT_NEG5_5PCT") or _has(b, "V7_ANTISHOCK_BAR_RNG_GT_12PCT"))
                ind_wck = sum(1 for b in s0 if _has(b, "V7_UPPER_WICK_SINGLE_GT_4PCT") or _has(b, "V7_UPPER_WICK_REPEATED_4PLUS"))
                ind_prx = sum(1 for b in s0 if _has(b, "V7_BREAKOUT_PROXIMITY_GT_4_5PCT"))
                ind_sl = sum(1 for b in s0 if _has(b, "V7_INITIAL_SL_GT_8PCT"))
                ind_cir = sum(1 for b in s0 if _has(b, "V7_OP_CIRCUIT_DOWNGRADE"))
                ind_rem = sum(1 for b in s0 if _has(b, "V7_OP_CHRONIC_WHIPSAW") or _has(b, "V7_OP_LOW_DELIVERY_COMBO") or _has(b, "V7_INVALID_EVAL_POS"))

                stages = [
                    ("Raw candidates", len(s0), 0, 0),
                    ("Candidates passing universe filters", len(s1), len(s0) - len(s1), ind_univ),
                    ("Candidates passing Chartink filters", len(s2), len(s1) - len(s2), ind_ci),
                    ("Candidates passing range contraction (5d & 10d)", len(s3), len(s2) - len(s3), ind_rng),
                    ("Candidates passing ATR contraction", len(s4), len(s3) - len(s4), ind_atr),
                    ("Candidates passing anti-shock", len(s5), len(s4) - len(s5), ind_ash),
                    ("Candidates passing upper-wick checks", len(s6), len(s5) - len(s6), ind_wck),
                    ("Candidates passing breakout proximity", len(s7), len(s6) - len(s7), ind_prx),
                    ("Candidates passing initial SL <= 8%", len(s8), len(s7) - len(s8), ind_sl),
                    ("Candidates passing circuit-band checks", len(s9), len(s8) - len(s9), ind_cir),
                    ("Candidates passing remaining V7 quality checks", len(s10), len(s9) - len(s10), ind_rem),
                    ("Candidates eligible for portfolio selection", len(s11), len(s10) - len(s11), 0),
                    ("Candidates blocked by M6 slot availability", len(s12), len(s12), len(s12)),
                    ("Final executed trades", len(s13), len(s11) - len(s13) - len(s12), 0),
                ]
                for step_i, (st_lbl, rem_c, seq_rej, ind_rej) in enumerate(stages, start=1):
                    attr_rows.append([pool_name, strat, step_i, st_lbl, rem_c, seq_rej, ind_rej])

            for b in sigs:
                if (b.canonical_isin, b.breakout_date) in exec_keys:
                    continue
                uc = self.universe_classifications.get(b.canonical_isin)
                reasons: List[str] = []
                if not b.universe_passed and b.universe_exclusion_reason:
                    reasons.append(f"UNIVERSE:{b.universe_exclusion_reason}")
                if not b.chartink_passed:
                    reasons.extend([f"CHARTINK:{c}" for c in b.chartink_failed_conditions])
                if not b.v7_passed:
                    reasons.extend([f"V7:{c}" for c in b.v7_failed_conditions])
                if b.failed_gates:
                    reasons.extend([f"M5:{g}" for g in b.failed_gates])
                if b.trade_execution_status.startswith("SKIPPED_") or b.trade_execution_status.startswith("UNFILLED_"):
                    reasons.append(f"EXEC:{b.trade_execution_status}")
                rej_rows.append(
                    [
                        strat,
                        b.symbol,
                        b.canonical_isin,
                        b.base_id,
                        b.breakout_date.isoformat(),
                        b.signal_decision_date.isoformat() if b.signal_decision_date else "",
                        b.signal_mode,
                        f"{uc.market_cap_cr:.2f}" if (uc and uc.market_cap_cr is not None) else "",
                        uc.exclusion_category if uc else "",
                        b.signal_status,
                        b.trade_execution_status,
                        ";".join(reasons),
                    ]
                )

        with open(attr_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Candidate Pool",
                    "Strategy",
                    "Step",
                    "Stage",
                    "Candidates Remaining",
                    "Sequential Rejected at Stage",
                    "Independent Fails (Pool-Wide)",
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

        return {"filter_attrition_csv": attr_csv, "rejected_candidates_audit_csv": rej_csv}

    def _write_experiment_report_md(self, paths: Dict[str, Path]) -> Path:
        md_p = self.output_root / "v7_universe_cleanup_experiment_report.md"
        ua = self.universe_audit
        lines: List[str] = [
            "# V7 Universe Cleanup + 2.0R Partial Profit Reversion Experiment (`2024–2026`)",
            "",
            "## 1. Universe Cleanup Audit (`snapshot_date = " + ua.snapshot_date + "`)",
            f"- **Total Securities Before Filtering (`security_master` EQ/BE/BZ scope):** `{ua.total_securities_before_filter}`",
            f"- **Removed — ETFs:** `{ua.removed_etf_count}`",
            f"- **Removed — Mutual Funds / Non-Equities (`INF*` / non-`INE*`):** `{ua.removed_mf_non_equity_count}`",
            f"- **Removed — DVR / Non-Standard Equity (`IN9*`):** `{ua.removed_dvr_non_standard_count}`",
            f"- **Removed — Non-Common-Equity Snapshot Series:** `{ua.removed_non_eq_series_count}`",
            f"- **Removed — Missing Market Cap:** `{ua.removed_missing_mcap_count}`",
            f"- **Removed — Market Cap > ₹{ua.max_market_cap_cr:,.0f} Cr:** `{ua.removed_mcap_above_ceiling_count}`",
            f"- **Securities Remaining (Eligible Individual Common Equities <= ₹70,000 Cr):** `{ua.securities_remaining}`",
            f"- **Classification Inconsistencies Found:** `{json.dumps(ua.inconsistency_counts)}`",
            "",
        ]
        for d_line in ua.disclosures:
            lines.append(f"- {d_line}")

        lines.extend(
            [
                "",
                "## 2. Ablation Attribution Comparison (`ALL_5_STRATEGIES_COMBINED`)",
                "| Variant | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Max DD (%) | Avg Initial SL (%) | Partial Hits (%) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["overall_metrics_detailed_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if r["Scope"] == "ALL_5_STRATEGIES_COMBINED":
                    lines.append(
                        f"| `{r['Variant']}` | {r['Executed Trades']} ({r['Closed Trades']}) | "
                        f"{r['Win Rate (%)']} | ₹{float(r['Total Net P&L (INR)']):,.2f} | "
                        f"{r['Profit Factor']} | {r['Max Drawdown (%)']} | {r['Avg Initial SL (%)']}% | {r['Partial Hit Rate (%)']}% |"
                    )

        lines.extend(
            [
                "",
                "## 3. Strategy Breakdown (`V7_UNIVERSE_CLEANUP_2_0R`)",
                "| Strategy | Signals | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Avg R | Profit Factor | MDD (%) | Avg SL (%) | Partial Hits (%) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["strategy_breakdown_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| `{r['Strategy'] if 'Strategy' in r else r['Scope']}` | {r['Total Signals']} | "
                    f"{r['Executed Trades']} ({r['Closed Trades']}) | {r['Win Rate (%)']} | "
                    f"₹{float(r['Total Net P&L (INR)']):,.2f} | {r['Avg R']} | {r['Profit Factor']} | "
                    f"{r['Max Drawdown (%)']} | {r['Avg Initial SL (%)']}% | {r['Partial Hit Rate (%)']}% |"
                )

        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return md_p
