"""Dedicated V9 Index-Regime & Capital-Aware Reporter.

Outputs all V9 artifacts in an isolated directory (e.g.
``evaluations/v9_regime_capital_aware_2021_2026/``) while preserving all frozen
M1-M7 modules, historical databases, and V6/V7/V8 evaluation directories.
"""

from __future__ import annotations

from collections import Counter, defaultdict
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
from swing_automate.research_backtest.signal_scanner import STRATEGY_NAMES, SignalScanResult
from swing_automate.research_backtest.simulator import (
    EvaluatedTradeRecord,
    StrategySimulationResult,
)
from swing_automate.research_backtest.universe_cleanup import (
    SecurityUniverseClassification,
    UniverseAuditSummary,
)
from swing_automate.research_backtest.v9_quality import (
    V9QualityConfig,
    V9SizingConfig,
    V9_SYSTEM_VERSION,
    build_v9_rule_audit_rows,
)
from swing_automate.research_backtest.v9_regime import (
    CapTier,
    Index20DMARegimeConfig,
    TierIndexRegime,
    TierIndexRegimeTable,
    resolve_cap_tier,
)

INDEX_KEY_DISPLAY: Dict[str, str] = {
    "CNX_SMALLCAP": "NIFTY SMALLCAP 100",
    "CNX_MIDCAP": "NIFTY MIDCAP 100",
    "NIFTY_500": "Nifty 500",
}


def _fmt(v: Optional[float], prec: int = 2, suffix: str = "") -> str:
    return "N/A" if v is None else f"{v:.{prec}f}{suffix}"


def _fmt_pf(pf: Any, n_closed: int) -> str:
    if n_closed == 0 or pf is None:
        return "N/A"
    if pf == float("inf"):
        return "INF"
    return f"{float(pf):.2f}"


def _parse_v9_trade_tags(trade: EvaluatedTradeRecord) -> Dict[str, str]:
    parsed: Dict[str, str] = {}
    for tg in trade.execution_tags:
        if "=" in tg and tg.startswith("V9_"):
            k, v = tg.split("=", 1)
            parsed[k] = v
    return parsed


class V9Reporter(ControlledRiskReporter):
    """Generates V9 rule audit, performance, trade details, regime breakdown, and V8/V6/V7 comparison."""

    def __init__(
        self,
        *,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        v9_results: Dict[str, StrategySimulationResult],
        comparison_results: Dict[str, Dict[str, StrategySimulationResult]],
        controlled_envelope: ControlledRiskEnvelope,
        output_root: Path,
        universe_classifications: Dict[str, SecurityUniverseClassification],
        universe_audit: UniverseAuditSummary,
        tier_regime_table: Optional[TierIndexRegimeTable] = None,
        regime_config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
        v9_quality_config: V9QualityConfig = V9QualityConfig(),
        v9_sizing_config: V9SizingConfig = V9SizingConfig(),
        hf_db_path: Optional[Path] = None,
    ) -> None:
        super().__init__(
            bundle=bundle,
            scan_result=scan_result,
            variant_results=comparison_results,
            trailing_comparison_results={V9_SYSTEM_VERSION: v9_results},
            controlled_envelope=controlled_envelope,
            output_root=output_root,
            hf_db_path=hf_db_path,
        )
        self.v9_results = v9_results
        self.universe_classifications = universe_classifications
        self.universe_audit = universe_audit
        self.tier_regime_table = tier_regime_table
        self.regime_config = regime_config
        self.v9_quality_config = v9_quality_config
        self.v9_sizing_config = v9_sizing_config

    @classmethod
    def write_pre_backtest_rule_audit(
        cls,
        out_dir: Path,
        *,
        regime_config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
        v9_quality_config: V9QualityConfig = V9QualityConfig(),
        v9_sizing_config: V9SizingConfig = V9SizingConfig(),
    ) -> Dict[str, Path]:
        """Write V9 rule audit CSV and Markdown before running the simulation."""
        out_dir.mkdir(parents=True, exist_ok=True)
        rows = build_v9_rule_audit_rows(
            reg_cfg=regime_config,
            q_cfg=v9_quality_config,
            s_cfg=v9_sizing_config,
        )
        csv_p = out_dir / "v9_rule_audit.csv"
        md_p = out_dir / "v9_rule_audit.md"
        with open(csv_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Component", "Condition", "Value"])
            for r in rows:
                w.writerow([r["Component"], r["Condition"], r["Value"]])

        lines = [
            f"# V9 Index-Regime & Capital-Aware Rule Audit (`system_version = {V9_SYSTEM_VERSION}`)",
            "",
            "| Component | Condition | Value |",
            "| --- | --- | --- |",
        ]
        for r in rows:
            lines.append(f"| {r['Component']} | {r['Condition']} | {r['Value']} |")
        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"v9_rule_audit_csv": csv_p, "v9_rule_audit_md": md_p}

    def generate_all(self) -> Dict[str, Path]:
        out = super().generate_all()
        out.update(
            self.write_pre_backtest_rule_audit(
                self.output_root,
                regime_config=self.regime_config,
                v9_quality_config=self.v9_quality_config,
                v9_sizing_config=self.v9_sizing_config,
            )
        )
        out.update(self._write_v9_version_and_universe_audit())
        out.update(self._write_v9_trade_details())
        out.update(self._write_v9_performance_and_exit_stats())
        out.update(self._write_v9_attrition_and_rejections())
        out.update(self._write_v9_regime_and_timeline())
        out["v9_final_report_md"] = self._write_v9_master_report(out)
        return out

    def _write_v9_version_and_universe_audit(self) -> Dict[str, Path]:
        cfg_json = self.output_root / "v9_config_snapshot.json"
        univ_csv = self.output_root / "v9_universe_cleanup_audit.csv"
        univ_json = self.output_root / "v9_universe_cleanup_summary.json"

        violations: List[Dict[str, Any]] = []
        for strat in STRATEGY_NAMES:
            for t in self.v9_results[strat].trades:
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

        init_eq = (
            self.v9_results[STRATEGY_NAMES[0]].config.initial_equity
            if STRATEGY_NAMES and STRATEGY_NAMES[0] in self.v9_results
            else self.v9_sizing_config.fixed_capital_inr
        )
        cfg_payload = {
            "system_version": V9_SYSTEM_VERSION,
            "initial_equity_per_strategy_inr": init_eq,
            "cap_tier_index_mapping": {
                CapTier.SMALLCAP.value: INDEX_KEY_DISPLAY["CNX_SMALLCAP"],
                CapTier.MIDCAP.value: INDEX_KEY_DISPLAY["CNX_MIDCAP"],
                CapTier.LARGECAP.value: INDEX_KEY_DISPLAY["NIFTY_500"],
            },
            "regime_config": asdict(self.regime_config),
            "v9_quality_config": asdict(self.v9_quality_config),
            "v9_sizing_config": asdict(self.v9_sizing_config),
            "exit_strategy": {
                "method": "COST_STOP_S_NET_BE_AND_EMA20_RUNNER",
                "initial_stop": "FROZEN_M4_STRUCTURAL_STOP",
                "partial_booking": "50% at fee-inclusive +2.0R net",
                "post_partial_stop": "Fee-inclusive net breakeven S_net_be (NOT trailing)",
                "runner_exit": "EOD Close < EMA20 -> next session Open",
                "trailing_stops_permitted": False,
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
                    "Current Market Cap (INR Cr)", "Cap Tier", "Tier Reference Index",
                    "Passed V9 Universe", "Exclusion Category", "Exclusion Reason",
                ]
            )
            for isin in sorted(self.universe_classifications.keys()):
                c = self.universe_classifications[isin]
                tier, idx_key = resolve_cap_tier(c.market_cap_cr, self.regime_config)
                w.writerow(
                    [
                        c.canonical_isin, c.db_symbol, c.snapshot_symbol, c.company_name,
                        c.db_primary_series, c.db_is_etf_flag, c.isin_status, c.snapshot_series or "",
                        f"{c.market_cap_cr:.2f}" if c.market_cap_cr is not None else "",
                        tier.value, idx_key, c.passed_full_universe, c.exclusion_category,
                        c.exclusion_reason or "",
                    ]
                )

        ua_dict = asdict(self.universe_audit)
        ua_dict["system_version"] = V9_SYSTEM_VERSION
        ua_dict["executed_universe_violations_in_v9"] = violations
        univ_json.write_text(json.dumps(ua_dict, indent=2), encoding="utf-8")
        return {
            "v9_config_snapshot_json": cfg_json,
            "v9_universe_cleanup_audit_csv": univ_csv,
            "v9_universe_cleanup_summary_json": univ_json,
        }

    def _write_v9_trade_details(self) -> Dict[str, Path]:
        trades_csv = self.output_root / f"v9_trades_detailed_{self._eval_suffix()}.csv"
        rows: List[List[Any]] = []
        for strat in STRATEGY_NAMES:
            sres = self.v9_results[strat]
            sig_by_id = {b.signal_id: b for b in sres.linked_breakouts}
            for t in sres.trades:
                sig = sig_by_id.get(t.signal_id)
                uc = self.universe_classifications.get(t.canonical_isin)
                tags = _parse_v9_trade_tags(t)
                cap_tier = tags.get("V9_CAP_TIER", "")
                idx_key = tags.get("V9_INDEX", "")
                idx_reg = tags.get("V9_REGIME", "")
                pos_pct = tags.get("V9_POS_PCT", "")
                m5_g6g7_relaxed = tags.get("V9_M5_G6G7_RELAXED", "")
                sl_pct = ((t.entry_price - t.initial_stop) / t.entry_price * 100.0) if t.entry_price > 0 else 0.0
                alloc_inr = t.entry_price * t.initial_shares
                exit_reason = t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END"
                exit_px = t.exit_price_weighted if t.exit_price_weighted is not None else t.final_exit_price
                ci_groups = ",".join(sig.chartink_passed_groups) if (sig and sig.chartink_passed_groups) else (
                    "IPO_BASE_GOD_ONLY" if strat == "IPO_BASE" else ""
                )
                v9_meta = (
                    f"Version={V9_SYSTEM_VERSION} | Tier={cap_tier}({idx_key}) | Regime={idx_reg} | "
                    f"SizeTier={t.rolling_tier_at_entry}({pos_pct}) | Chartink={ci_groups} | "
                    f"M5_G6G7_Relaxed={m5_g6g7_relaxed} | MCapCr={uc.market_cap_cr if uc else 'N/A'}"
                )
                rows.append(
                    [
                        V9_SYSTEM_VERSION,
                        strat,
                        t.trade_id,
                        t.symbol,
                        t.canonical_isin,
                        cap_tier,
                        idx_key,
                        idx_reg,
                        t.rolling_tier_at_entry,
                        pos_pct,
                        f"{alloc_inr:.2f}",
                        m5_g6g7_relaxed,
                        f"{uc.market_cap_cr:.2f}" if (uc and uc.market_cap_cr is not None) else "",
                        t.entry_date.isoformat(),
                        f"{t.entry_price:.4f}",
                        t.initial_shares,
                        f"{t.initial_stop:.4f}",
                        f"{sl_pct:.2f}",
                        f"{t.signal_mode}|Pivot={t.pivot_price}|Trig={t.trigger_price}",
                        exit_reason,
                        f"{exit_px:.4f}" if exit_px is not None else "",
                        t.partial_target_hit_date.isoformat() if t.partial_target_hit_date else "",
                        f"{t.partial_exit_price:.4f}" if t.partial_exit_price is not None else "",
                        t.partial_qty_booked,
                        f"{t.partial_realized_pnl:.2f}",
                        f"{t.s_net_be_price:.2f}" if t.s_net_be_price is not None else "",
                        t.final_exit_date.isoformat() if t.final_exit_date else "OPEN_END",
                        f"{t.final_exit_price:.4f}" if t.final_exit_price is not None else "",
                        t.final_exit_qty,
                        f"{t.realized_net_pnl:.2f}",
                        f"{t.r_multiple:.4f}",
                        t.hold_days,
                        f"{t.total_fees:.2f}",
                        v9_meta,
                    ]
                )
        with open(trades_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "System Version", "Strategy", "Trade ID", "Symbol", "ISIN",
                    "Cap Tier", "Tier Index", "Index Regime", "Sizing Mode Tier", "Position Size (%)",
                    "Allocated Capital (INR)", "M5 G6/G7 Relaxed", "Market Cap (INR Cr)",
                    "Entry Date", "Entry Price", "Quantity", "Initial Stop", "Initial SL (%)",
                    "Entry Reason", "Exit Reason", "Exit Price", "Partial +2R Date",
                    "Partial Exit Price", "Partial Qty", "Partial Net P&L", "S_net_be Stop",
                    "Final Exit Date", "Final Exit Price", "Final Exit Qty",
                    "Realized Net P&L (INR)", "R Result", "Hold Days", "Total Fees (INR)",
                    "Applied Rule Metadata",
                ]
            )
            w.writerows(rows)
        return {"v9_trades_detailed_csv": trades_csv}

    def _collect_perf_row(
        self,
        v_lbl: str,
        scope: str,
        trades: List[EvaluatedTradeRecord],
        mdd: float,
        cagr: float,
        util: float,
        total_ret_pct: float,
    ) -> List[Any]:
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
        avg_sl = statistics.mean(
            [((t.entry_price - t.initial_stop) / t.entry_price * 100.0) for t in trades if t.entry_price > 0]
        ) if trades else None
        sl_gt8 = sum(
            1 for t in trades if t.entry_price > 0 and ((t.entry_price - t.initial_stop) / t.entry_price * 100.0) > 8.0
        )
        part_hits = sum(1 for t in trades if t.partial_qty_booked > 0)
        ema_exits = sum(1 for t in closed if t.final_exit_reason == "EMA20_RUNNER_EXIT")
        be_exits = sum(
            1 for t in closed if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH")
        )
        init_exits = sum(
            1 for t in closed if t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT")
        )
        return [
            v_lbl, scope, len(trades), len(closed), _fmt(wr, 2), f"{net_pnl:.2f}",
            _fmt_pf(pf, len(closed)), f"{total_ret_pct:.2f}", f"{cagr:.2f}", f"{mdd:.2f}",
            _fmt(avg_r, 4), _fmt(avg_hold, 1), f"{util:.2f}", _fmt(avg_sl, 2), sl_gt8,
            part_hits, ema_exits, be_exits, init_exits,
        ]

    def _write_v9_performance_and_exit_stats(self) -> Dict[str, Path]:
        perf_csv = self.output_root / "v9_strategy_performance.csv"
        yr_csv = self.output_root / "v9_yearly_performance.csv"
        cmp_csv = self.output_root / "v9_vs_v8_v6_v7_comparison.csv"
        exit_csv = self.output_root / "v9_exit_statistics.csv"

        perf_rows: List[List[Any]] = []
        yr_rows: List[List[Any]] = []
        cmp_rows: List[List[Any]] = []
        exit_rows: List[List[Any]] = []

        all_v9_trades: List[EvaluatedTradeRecord] = []
        v9_mdds: List[float] = []
        v9_utils: List[float] = []
        for strat in STRATEGY_NAMES:
            sr = self.v9_results[strat]
            all_v9_trades.extend(sr.trades)
            v9_mdds.append(sr.overall_summary.max_drawdown_pct)
            v9_utils.append(sr.overall_summary.avg_capital_utilization_pct)
            perf_rows.append(
                self._collect_perf_row(
                    V9_SYSTEM_VERSION, strat, sr.trades,
                    sr.overall_summary.max_drawdown_pct, sr.overall_summary.cagr_pct,
                    sr.overall_summary.avg_capital_utilization_pct, sr.overall_summary.total_return_pct,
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
                    [yr] + self._collect_perf_row(
                        V9_SYSTEM_VERSION, strat, tr_yr,
                        ys.max_drawdown_pct, ys.cagr_pct, ys.avg_capital_utilization_pct, ys.total_return_pct,
                    )
                )

        comb_init = sum(self.v9_results[s].config.initial_equity for s in STRATEGY_NAMES)
        comb_term = sum(self.v9_results[s].overall_summary.terminal_equity for s in STRATEGY_NAMES)
        comb_ret = ((comb_term / comb_init) - 1.0) * 100.0 if comb_init > 0 else 0.0
        n_bars = max(1, len(self.v9_results["VCP"].equity_curve))
        comb_cagr = (((comb_term / comb_init) ** (252.0 / n_bars)) - 1.0) * 100.0 if comb_init > 0 else 0.0
        perf_rows.append(
            self._collect_perf_row(
                V9_SYSTEM_VERSION, "ALL_5_STRATEGIES_COMBINED",
                all_v9_trades, max(v9_mdds) if v9_mdds else 0.0, comb_cagr,
                statistics.mean(v9_utils) if v9_utils else 0.0, comb_ret,
            )
        )
        all_reasons = Counter(t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END" for t in all_v9_trades)
        closed_all = [t for t in all_v9_trades if t.is_closed]
        exit_rows.append(
            [
                "ALL_5_STRATEGIES_COMBINED", len(all_v9_trades), len(closed_all),
                sum(1 for t in all_v9_trades if t.partial_qty_booked > 0),
                sum(1 for t in closed_all if t.final_exit_reason == "EMA20_RUNNER_EXIT"),
                sum(1 for t in closed_all if t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT")),
                sum(1 for t in closed_all if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH")),
                sum(1 for t in all_v9_trades if not t.is_closed),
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
                    self._collect_perf_row(
                        v_lbl, strat, sr.trades,
                        sr.overall_summary.max_drawdown_pct, sr.overall_summary.cagr_pct,
                        sr.overall_summary.avg_capital_utilization_pct, sr.overall_summary.total_return_pct,
                    )
                )
            v_init = sum(smap[s].config.initial_equity for s in STRATEGY_NAMES)
            v_term = sum(smap[s].overall_summary.terminal_equity for s in STRATEGY_NAMES)
            v_ret = ((v_term / v_init) - 1.0) * 100.0 if v_init > 0 else 0.0
            v_nb = max(1, len(smap["VCP"].equity_curve))
            v_cagr = (((v_term / v_init) ** (252.0 / v_nb)) - 1.0) * 100.0 if v_init > 0 else 0.0
            cmp_rows.append(
                self._collect_perf_row(
                    v_lbl, "ALL_5_STRATEGIES_COMBINED", v_tr,
                    max(v_mdds) if v_mdds else 0.0, v_cagr,
                    statistics.mean(v_utils) if v_utils else 0.0, v_ret,
                )
            )

        perf_hdr = [
            "Variant", "Scope", "Executed Trades", "Closed Trades", "Win Rate (%)", "Net P&L (INR)",
            "Profit Factor", "Total Return (%)", "CAGR (%)", "Max DD (%)", "Avg R / Expectancy",
            "Avg Hold Days", "Cap Util (%)", "Avg Initial SL (%)", "Trades With SL > 8%",
            "Partial +2R Hits", "EMA20 Runner Exits", "Breakeven Stop Exits", "Initial Stop Exits",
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
            "v9_strategy_performance_csv": perf_csv,
            "v9_yearly_performance_csv": yr_csv,
            "v9_vs_v8_v6_v7_comparison_csv": cmp_csv,
            "v9_exit_statistics_csv": exit_csv,
        }

    def _write_v9_attrition_and_rejections(self) -> Dict[str, Path]:
        attr_csv = self.output_root / "v9_attrition_funnel.csv"
        rej_csv = self.output_root / "v9_rejected_candidates_audit.csv"
        attr_rows: List[List[Any]] = []
        rej_rows: List[List[Any]] = []

        for strat in STRATEGY_NAMES:
            sr = self.v9_results[strat]
            sigs = _dedup_variant_breakouts(sr)
            exec_keys = {(t.canonical_isin, t.breakout_date) for t in sr.trades}
            n_raw = len(sigs)
            s_univ = [b for b in sigs if b.universe_passed]
            s_ci = [b for b in s_univ if b.chartink_passed]
            s_down = [b for b in s_ci if b.trade_execution_status == "SKIPPED_V9_INDEX_DOWNTREND"]
            s_up_q = [b for b in s_ci if b.trade_execution_status == "SKIPPED_V9_UPTREND_QUALITY_AND_M5"]
            s_cd = [b for b in s_ci if b.trade_execution_status == "SKIPPED_V9_SIDEWAYS_COOLDOWN"]
            s_cap = [b for b in s_ci if "MAX_POS" in b.trade_execution_status or "EXPOSURE" in b.trade_execution_status or "CASH" in b.trade_execution_status]
            s_exec = [b for b in s_ci if (b.canonical_isin, b.breakout_date) in exec_keys]
            n_relaxed_m5 = sum(
                1 for t in sr.trades if _parse_v9_trade_tags(t).get("V9_M5_G6G7_RELAXED") == "True"
            )
            attr_rows.append(
                [
                    strat, n_raw, len(s_univ), len(s_ci),
                    len(s_down), len(s_up_q), len(s_cd), len(s_cap),
                    len(s_exec), n_relaxed_m5,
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
                    reasons.extend([f"V8_STRICT:{c}" for c in b.v8_failed_conditions])
                if not b.v9_uptrend_passed:
                    reasons.extend([f"V9_UP:{c}" for c in b.v9_uptrend_failed_conditions])
                if b.failed_gates:
                    reasons.extend([f"M5:{g}" for g in b.failed_gates])
                if b.trade_execution_status:
                    reasons.append(f"EXEC:{b.trade_execution_status}")
                rej_rows.append(
                    [
                        strat, b.symbol, b.canonical_isin, b.base_id, b.breakout_date.isoformat(),
                        b.signal_decision_date.isoformat() if b.signal_decision_date else "",
                        b.signal_mode,
                        f"{uc.market_cap_cr:.2f}" if (uc and uc.market_cap_cr is not None) else "",
                        b.signal_status, b.trade_execution_status, ";".join(reasons),
                    ]
                )

        with open(attr_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy", "Raw Deduped Signals", "Pass Universe", "Pass Chartink Scanner",
                    "Skipped Index Downtrend", "Skipped Uptrend/Strict Quality+M5",
                    "Skipped Sideways Cooldown", "Blocked Portfolio/Cash/Slot Cap",
                    "Final V9 Executed Trades", "Executed via V9 M5 G6/G7 Relaxation",
                ]
            )
            w.writerows(attr_rows)

        with open(rej_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy", "Symbol", "ISIN", "Base ID", "Breakout Date", "Decision Date",
                    "Signal Mode", "Market Cap (INR Cr)", "Signal Status",
                    "Execution Status", "All Rejection Reasons",
                ]
            )
            w.writerows(rej_rows)

        return {"v9_attrition_funnel_csv": attr_csv, "v9_rejected_candidates_csv": rej_csv}

    def _write_v9_regime_and_timeline(self) -> Dict[str, Path]:
        reg_csv = self.output_root / "v9_regime_performance.csv"
        tl_csv = self.output_root / "v9_tier_index_timeline.csv"

        all_trades = [t for s in STRATEGY_NAMES for t in self.v9_results[s].trades]

        def _summarize_bucket(group_type: str, key: str, trades: List[EvaluatedTradeRecord]) -> List[Any]:
            closed = [t for t in trades if t.is_closed]
            wins = [t for t in closed if t.realized_net_pnl > 0.0]
            losses = [t for t in closed if t.realized_net_pnl < 0.0]
            wr = (len(wins) / float(len(closed)) * 100.0) if closed else None
            net_pnl = sum(t.realized_net_pnl for t in closed)
            gp = sum(t.realized_net_pnl for t in wins)
            gl = abs(sum(t.realized_net_pnl for t in losses))
            pf = (gp / gl) if gl > 1e-9 else (float("inf") if gp > 0 else None)
            avg_r = statistics.mean([t.r_multiple for t in closed]) if closed else None
            pos_pcts: List[float] = []
            notional_inrs: List[float] = []
            relaxed_cnt = 0
            for t in trades:
                tags = _parse_v9_trade_tags(t)
                p_raw = tags.get("V9_POS_PCT", "").rstrip("%")
                if p_raw:
                    pos_pcts.append(float(p_raw))
                notional_inrs.append(t.entry_price * t.initial_shares)
                if tags.get("V9_M5_G6G7_RELAXED") == "True":
                    relaxed_cnt += 1
            return [
                group_type, key, len(trades), len(closed), _fmt(wr, 2), f"{net_pnl:.2f}",
                _fmt_pf(pf, len(closed)), _fmt(avg_r, 4),
                _fmt(statistics.mean(pos_pcts) if pos_pcts else None, 2),
                f"{statistics.mean(notional_inrs):.2f}" if notional_inrs else "0.00",
                sum(1 for t in trades if t.partial_qty_booked > 0),
                relaxed_cnt,
            ]

        by_regime: Dict[str, List[EvaluatedTradeRecord]] = defaultdict(list)
        by_tier: Dict[str, List[EvaluatedTradeRecord]] = defaultdict(list)
        by_tier_reg: Dict[Tuple[str, str], List[EvaluatedTradeRecord]] = defaultdict(list)
        for t in all_trades:
            tags = _parse_v9_trade_tags(t)
            reg = tags.get("V9_REGIME", "UNKNOWN")
            tier = tags.get("V9_CAP_TIER", "UNKNOWN")
            by_regime[reg].append(t)
            by_tier[tier].append(t)
            by_tier_reg[(tier, reg)].append(t)

        reg_rows: List[List[Any]] = []
        for reg in (TierIndexRegime.UPTREND.value, TierIndexRegime.SIDEWAYS.value, TierIndexRegime.DOWNTREND.value):
            reg_rows.append(_summarize_bucket("BY_REGIME", reg, by_regime.get(reg, [])))
        for tier in (CapTier.SMALLCAP.value, CapTier.MIDCAP.value, CapTier.LARGECAP.value):
            reg_rows.append(_summarize_bucket("BY_CAP_TIER", tier, by_tier.get(tier, [])))
        for tier in (CapTier.SMALLCAP.value, CapTier.MIDCAP.value, CapTier.LARGECAP.value):
            for reg in (TierIndexRegime.UPTREND.value, TierIndexRegime.SIDEWAYS.value, TierIndexRegime.DOWNTREND.value):
                reg_rows.append(_summarize_bucket("BY_TIER_AND_REGIME", f"{tier} | {reg}", by_tier_reg.get((tier, reg), [])))

        with open(reg_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Breakdown Type", "Bucket", "Executed Trades", "Closed Trades",
                    "Win Rate (%)", "Net P&L (INR)", "Profit Factor", "Avg R",
                    "Avg Position Size (%)", "Avg Deployed Notional (INR)",
                    "Partial +2R Hits", "M5 G6/G7 Relaxed Trades",
                ]
            )
            w.writerows(reg_rows)

        with open(tl_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Trading Date",
                    "CNX_SMALLCAP Close", "CNX_SMALLCAP SMA20", "CNX_SMALLCAP Slope5 (%)", "CNX_SMALLCAP Regime",
                    "CNX_MIDCAP Close", "CNX_MIDCAP SMA20", "CNX_MIDCAP Slope5 (%)", "CNX_MIDCAP Regime",
                    "NIFTY_500 Close", "NIFTY_500 SMA20", "NIFTY_500 Slope5 (%)", "NIFTY_500 Regime",
                ]
            )
            for dt in self.bundle.eval_trading_dates:
                row_vals: List[Any] = [dt.isoformat()]
                for idx_k in ("CNX_SMALLCAP", "CNX_MIDCAP", "NIFTY_500"):
                    snap = self.tier_regime_table.get_snapshot(idx_k, dt) if self.tier_regime_table else None
                    if snap is None:
                        row_vals.extend(["", "", "", "MISSING"])
                    else:
                        row_vals.extend(
                            [
                                f"{snap.close:.2f}",
                                f"{snap.sma20:.2f}" if snap.sma20 is not None else "",
                                f"{snap.sma20_slope_pct:.3f}" if snap.sma20_slope_pct is not None else "",
                                snap.regime.value,
                            ]
                        )
                w.writerow(row_vals)

        return {"v9_regime_performance_csv": reg_csv, "v9_tier_index_timeline_csv": tl_csv}

    def _write_v9_master_report(self, paths: Dict[str, Path]) -> Path:
        s_dt, e_dt = self._eval_window_bounds()
        yr_span = f"{s_dt.year}-{e_dt.year}"
        md_p = self.output_root / "v9_regime_capital_aware_report.md"
        ua = self.universe_audit
        init_eq = (
            self.v9_results[STRATEGY_NAMES[0]].config.initial_equity
            if STRATEGY_NAMES and STRATEGY_NAMES[0] in self.v9_results
            else self.v9_sizing_config.fixed_capital_inr
        )

        lines: List[str] = [
            f"# V9 Index-Regime & Capital-Aware Backtest Report (`{yr_span}`, `version = {V9_SYSTEM_VERSION}`)",
            "",
            "## 1. V9 Architecture & User-Approved Rules",
            f"- **Fixed Capital Base:** ₹{init_eq:,.0f} per independent strategy simulation (no compounding runaway; cash-clamped so free cash never goes negative).",
            "- **Cap-Tier Index 20DMA Routing (`D-1` causal):**",
            "  - `0 <= MCap <= ₹5,000 Cr` -> `CNX_SMALLCAP` (`NIFTY SMALLCAP 100`)",
            "  - `₹5,000 < MCap <= ₹20,000 Cr` -> `CNX_MIDCAP` (`NIFTY MIDCAP 100`)",
            "  - `₹20,000 < MCap <= ₹70,000 Cr` -> `NIFTY_500` (`Nifty 500`)",
            "- **Regime Definitions & Capital Deployment:**",
            "  - `UPTREND` (`Close > SMA20` and 5d `SMA20` slope `> 0`): `10%-15%` fixed-capital size per trade, up to `10` open / `100%` gross deployed; relaxed minor V8 checks (`ATR5/ATR14<=1.25`, `Range5<=12%`, `Range10<=16%`, etc.), confirmed chase up to `+4%`, and SL <= `18%` (`v9_relaxed_adapted_candidate`).",
            "  - `SIDEWAYS` (transition): Strict V8+M5 rules; starts in `5%` Probe (`3`-session cooldown, max `3` open / `20%` exposure), steps up to `8%` Moderate (max `5` open / `45%` exposure) only when last `<=4` closed trades have `>=2` wins and net R `> 0`, reverting back to `5%` if rolling net R `<= 0`.",
            "  - `DOWNTREND` (`Close < SMA20` and 5d `SMA20` slope `< 0`): `0` new entries (100% cash preservation on new entries).",
            "- **Exit Preservation:** Uses exact V8 unified exit (`M4` structural SL -> `50%` partial at `+2.0R` net -> `S_net_be` floor -> EOD `Close < EMA20` next Open, zero trailing stops).",
            f"- **Universe Filter (Retrospective Snapshot `{ua.snapshot_date}`):** {ua.securities_remaining} / {ua.total_securities_before_filter} eligible NSE `INE*` equities `<= ₹{ua.max_market_cap_cr:,.0f} Cr`.",
            "",
            f"## 2. V9 vs V8 vs V6 vs V7 Comparison (`ALL_5_STRATEGIES_COMBINED`, ₹{init_eq:,.0f}/strategy)",
            "| Variant | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Total Ret (%) | CAGR (%) | Max DD (%) | PF | Avg R | Cap Util (%) | Avg SL (%) | SL>8% |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        with open(paths["v9_vs_v8_v6_v7_comparison_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if r["Scope"] == "ALL_5_STRATEGIES_COMBINED":
                    lines.append(
                        f"| `{r['Variant']}` | {r['Executed Trades']} ({r['Closed Trades']}) | {r['Win Rate (%)']} | "
                        f"₹{float(r['Net P&L (INR)']):,.2f} | {r['Total Return (%)']} | {r['CAGR (%)']} | "
                        f"{r['Max DD (%)']} | {r['Profit Factor']} | {r['Avg R / Expectancy']} | "
                        f"{r['Cap Util (%)']} | {r['Avg Initial SL (%)']} | {r['Trades With SL > 8%']} |"
                    )

        lines.extend(
            [
                "",
                f"## 3. V9 Strategy-Wise Performance (`{yr_span}`)",
                "| Strategy | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Total Ret (%) | CAGR (%) | Max DD (%) | PF | Avg R | Cap Util (%) | Avg SL (%) | SL>8% |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["v9_strategy_performance_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| `{r['Scope']}` | {r['Executed Trades']} ({r['Closed Trades']}) | {r['Win Rate (%)']} | "
                    f"₹{float(r['Net P&L (INR)']):,.2f} | {r['Total Return (%)']} | {r['CAGR (%)']} | "
                    f"{r['Max DD (%)']} | {r['Profit Factor']} | {r['Avg R / Expectancy']} | "
                    f"{r['Cap Util (%)']} | {r['Avg Initial SL (%)']} | {r['Trades With SL > 8%']} |"
                )

        lines.extend(
            [
                "",
                "## 4. V9 Index Regime & Market-Cap Tier Breakdown",
                "| Breakdown Type | Bucket | Executed (Closed) | Win Rate (%) | Net P&L (INR) | PF | Avg R | Avg Pos (%) | Avg Notional (INR) | Relaxed G6/G7 |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["v9_regime_performance_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| `{r['Breakdown Type']}` | `{r['Bucket']}` | {r['Executed Trades']} ({r['Closed Trades']}) | "
                    f"{r['Win Rate (%)']} | ₹{float(r['Net P&L (INR)']):,.2f} | {r['Profit Factor']} | "
                    f"{r['Avg R']} | {r['Avg Position Size (%)']} | ₹{float(r['Avg Deployed Notional (INR)']):,.2f} | "
                    f"{r['M5 G6/G7 Relaxed Trades']} |"
                )

        if self.tier_regime_table is not None:
            lines.extend(["", "## 5. Evaluation Period Tier Index Regime Distribution", "| Tier Index | Uptrend Days | Sideways Days | Downtrend Days | Total |", "| --- | ---: | ---: | ---: | ---: |"])
            for idx_k in ("CNX_SMALLCAP", "CNX_MIDCAP", "NIFTY_500"):
                cnts = Counter(
                    self.tier_regime_table.get_snapshot(idx_k, dt).regime.value
                    for dt in self.bundle.eval_trading_dates
                    if self.tier_regime_table.get_snapshot(idx_k, dt) is not None
                )
                lines.append(
                    f"| `{idx_k}` | {cnts.get('UPTREND', 0)} | {cnts.get('SIDEWAYS', 0)} | "
                    f"{cnts.get('DOWNTREND', 0)} | {sum(cnts.values())} |"
                )

        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return md_p
