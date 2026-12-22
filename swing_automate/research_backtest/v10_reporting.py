"""Dedicated V10 Point-in-Time Annual Market-Cap (10k-70k Cr) 2-Strategy Reporter."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import asdict
from datetime import date
import json
from pathlib import Path
import statistics
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.research_backtest.config import ControlledRiskEnvelope
from swing_automate.research_backtest.controlled_reporting import _dedup_variant_breakouts
from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle
from swing_automate.research_backtest.pit_mcap_provider import (
    PitAnnualMarketCapProvider,
    PitYearlyUniverseSummary,
    V10_STRATEGIES,
    V10_SYSTEM_VERSION,
)
from swing_automate.research_backtest.signal_scanner import SignalScanResult
from swing_automate.research_backtest.simulator import (
    EvaluatedTradeRecord,
    StrategySimulationResult,
)
from swing_automate.research_backtest.v9_quality import V9QualityConfig, V9SizingConfig
from swing_automate.research_backtest.v9_regime import (
    CapTier,
    Index20DMARegimeConfig,
    TierIndexRegime,
    TierIndexRegimeTable,
)


def _fmt(v: Optional[float], prec: int = 2, suffix: str = "") -> str:
    return "N/A" if v is None else f"{v:.{prec}f}{suffix}"


def _fmt_pf(pf: Any, n_closed: int) -> str:
    if n_closed == 0 or pf is None:
        return "N/A"
    if pf == float("inf"):
        return "INF"
    return f"{float(pf):.2f}"


def _parse_v9_tags(trade: EvaluatedTradeRecord) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for tg in trade.execution_tags:
        if "=" in tg and tg.startswith("V9_"):
            k, v = tg.split("=", 1)
            out[k] = v
    return out


class V10Reporter:
    """Writes isolated V10 yearly PIT market-cap reports for POLE_AND_FLAG + CONVENTIONAL_CONSOLIDATION."""

    def __init__(
        self,
        *,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        v10_results: Dict[str, StrategySimulationResult],
        v8_same_universe_results: Optional[Dict[str, StrategySimulationResult]],
        pit_provider: PitAnnualMarketCapProvider,
        tier_regime_table: TierIndexRegimeTable,
        controlled_envelope: ControlledRiskEnvelope,
        output_root: Path,
        regime_config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
        v9_quality_config: V9QualityConfig = V9QualityConfig(),
        v9_sizing_config: V9SizingConfig = V9SizingConfig(),
        v9_baseline_dir: Optional[Path] = Path("evaluations/v9_regime_capital_aware_2021_2026"),
        hf_db_path: Optional[Path] = None,
    ) -> None:
        self.bundle = bundle
        self.scan_result = scan_result
        self.v10_results = v10_results
        self.v8_same_universe_results = v8_same_universe_results
        self.pit_provider = pit_provider
        self.tier_regime_table = tier_regime_table
        self.controlled_envelope = controlled_envelope
        self.output_root = output_root
        self.regime_config = regime_config
        self.v9_quality_config = v9_quality_config
        self.v9_sizing_config = v9_sizing_config
        self.v9_baseline_dir = v9_baseline_dir
        self.hf_db_path = hf_db_path

    def _eval_bounds(self) -> Tuple[date, date]:
        dts = self.bundle.eval_trading_dates
        return (dts[0], dts[-1]) if dts else (date(2021, 1, 1), date(2026, 12, 8))

    def _suffix(self) -> str:
        s_dt, e_dt = self._eval_bounds()
        return f"{s_dt.year}_{e_dt.year}"

    def generate_all(self) -> Dict[str, Path]:
        self.output_root.mkdir(parents=True, exist_ok=True)
        out: Dict[str, Path] = {}
        out.update(self._write_pit_universe_files())
        out.update(self._write_trades_and_tranches())
        out.update(self._write_performance_and_yearly_cagr())
        out.update(self._write_regime_and_attrition())
        out.update(self._write_audit_and_reconciliation(out))
        out["v10_final_report_md"] = self._write_master_report(out)
        return out

    def _write_pit_universe_files(self) -> Dict[str, Path]:
        counts_csv = self.output_root / "v10_yearly_pit_universe_counts.csv"
        roster_csv = self.output_root / "v10_yearly_pit_eligible_companies.csv"
        summaries: List[PitYearlyUniverseSummary] = self.pit_provider.build_yearly_summaries(
            securities=self.bundle.securities
        )

        with open(counts_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Year", "AMFI Period (6M Ended)", "Source XLSX", "SHA256",
                    "Total AMFI Rows", "NSE Common Rows in DB", "Yearly Min Floor X (INR Cr)",
                    "Excluded Large Cap (1-100)", "Below Yearly Floor X",
                    "Above Max MCap", "Eligible Companies (Mid+Small >= X)",
                    "Smallcap Eligible (251+ -> CNX_SMALLCAP)",
                    "Midcap Eligible (101-250 -> CNX_MIDCAP)",
                    "Largecap Eligible (1-100 -> NIFTY_500)",
                    "Full AMFI Midcap Total", "Midcap Min MCap (INR Cr)", "Midcap Max MCap (INR Cr)",
                    "Full AMFI Smallcap Total", "Smallcap Min MCap (INR Cr)", "Smallcap Max MCap (INR Cr)",
                ]
            )
            for s in summaries:
                w.writerow(
                    [
                        s.effective_year, s.amfi_period, s.source_filename, s.sha256[:16],
                        s.total_amfi_rows, s.nse_common_rows, f"{s.min_mcap_floor_cr:.0f}",
                        s.excluded_largecap_count, s.below_min_mcap_count,
                        s.above_max_mcap_count, s.eligible_count,
                        s.smallcap_eligible_count, s.midcap_eligible_count, s.largecap_eligible_count,
                        s.nse_midcap_total_count,
                        f"{s.nse_midcap_min_cr:.2f}" if s.nse_midcap_min_cr is not None else "",
                        f"{s.nse_midcap_max_cr:.2f}" if s.nse_midcap_max_cr is not None else "",
                        s.nse_smallcap_total_count,
                        f"{s.nse_smallcap_min_cr:.2f}" if s.nse_smallcap_min_cr is not None else "",
                        f"{s.nse_smallcap_max_cr:.2f}" if s.nse_smallcap_max_cr is not None else "",
                    ]
                )

        with open(roster_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Year", "AMFI Period", "AMFI Rank", "Canonical ISIN", "NSE Symbol", "Company Name",
                    "PIT Market Cap (INR Cr)", "SEBI Tier Label", "Tier Index", "SEBI Category",
                ]
            )
            for yr in sorted(self.pit_provider.records_by_year.keys()):
                for rec in self.pit_provider.eligible_records_for_year(yr, securities=self.bundle.securities):
                    w.writerow(
                        [
                            rec.effective_year, rec.amfi_period, rec.amfi_rank or "",
                            rec.canonical_isin, rec.nse_symbol,
                            rec.company_name, f"{rec.market_cap_cr:.2f}",
                            rec.sebi_tier_label or rec.cap_tier.value,
                            rec.tier_index_key, rec.sebi_category,
                        ]
                    )

        return {"v10_yearly_pit_universe_counts_csv": counts_csv, "v10_yearly_pit_eligible_companies_csv": roster_csv}

    def _write_trades_and_tranches(self) -> Dict[str, Path]:
        suf = self._suffix()
        trades_csv = self.output_root / f"v10_trades_detailed_{suf}.csv"
        tranches_csv = self.output_root / f"v10_tranche_level_trades_{suf}.csv"
        eq_csv = self.output_root / f"v10_equity_curves_{suf}.csv"

        tr_rows: List[List[Any]] = []
        trn_rows: List[List[Any]] = []
        for strat in V10_STRATEGIES:
            sres = self.v10_results[strat]
            sig_by_id = {b.signal_id: b for b in sres.linked_breakouts}
            for t in sres.trades:
                sig = sig_by_id.get(t.signal_id)
                tags = _parse_v9_tags(t)
                pit_yr = tags.get("V9_PIT_MCAP_YEAR", str(t.entry_date.year))
                pit_mcap = tags.get("V9_PIT_MCAP_CR", "")
                pit_rank = tags.get("V9_SEBI_RANK", "")
                cap_tier = tags.get("V9_CAP_TIER", "")
                idx_key = tags.get("V9_INDEX", "")
                idx_reg = tags.get("V9_REGIME", "")
                pos_pct = tags.get("V9_POS_PCT", "")
                m5_rel = tags.get("V9_M5_G6G7_RELAXED", "")
                sl_pct = ((t.entry_price - t.initial_stop) / t.entry_price * 100.0) if t.entry_price > 0 else 0.0
                alloc_inr = t.entry_price * t.initial_shares
                exit_reason = t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END"
                exit_px = t.exit_price_weighted if t.exit_price_weighted is not None else t.final_exit_price
                ci_groups = ",".join(sig.chartink_passed_groups) if (sig and sig.chartink_passed_groups) else ""

                tr_rows.append(
                    [
                        V10_SYSTEM_VERSION, strat, t.trade_id, t.symbol, t.canonical_isin,
                        pit_yr, pit_rank, pit_mcap, cap_tier, idx_key, idx_reg, t.rolling_tier_at_entry,
                        pos_pct, f"{alloc_inr:.2f}", m5_rel, t.entry_date.isoformat(),
                        f"{t.entry_price:.4f}", t.initial_shares, t.remaining_shares,
                        f"{t.initial_stop:.4f}", f"{sl_pct:.2f}",
                        f"{t.signal_mode}|Pivot={t.pivot_price}|Trig={t.trigger_price}|Chartink={ci_groups}",
                        exit_reason, f"{exit_px:.4f}" if exit_px is not None else "",
                        t.partial_target_hit_date.isoformat() if t.partial_target_hit_date else "",
                        f"{t.partial_exit_price:.4f}" if t.partial_exit_price is not None else "",
                        t.partial_qty_booked, f"{t.partial_realized_pnl:.2f}",
                        f"{t.s_net_be_price:.2f}" if t.s_net_be_price is not None else "",
                        t.final_exit_date.isoformat() if t.final_exit_date else "OPEN_END",
                        f"{t.final_exit_price:.4f}" if t.final_exit_price is not None else "",
                        t.final_exit_qty, f"{t.realized_net_pnl:.2f}",
                        f"{t.r_multiple:.4f}", t.hold_days, f"{t.total_fees:.2f}", f"{t.dp_charges:.2f}",
                        t.is_closed,
                    ]
                )
                for idx_tr, tc in enumerate(t.tranches, start=1):
                    trn_rows.append(
                        [
                            strat, t.trade_id, idx_tr, t.symbol, t.canonical_isin,
                            t.entry_date.isoformat(), tc.exit_date.isoformat(),
                            tc.shares, f"{tc.exit_price:.4f}", tc.exit_reason,
                            f"{tc.net_pnl:.2f}", f"{tc.sell_turnover_fee:.2f}", f"{tc.dp_fee_debited:.2f}",
                        ]
                    )

        with open(trades_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "System Version", "Strategy", "Trade ID", "Symbol", "ISIN",
                    "PIT Year", "AMFI Rank", "PIT Market Cap (INR Cr)", "SEBI Tier", "Tier Index",
                    "Index Regime", "Sizing Mode Tier", "Position Size (%)",
                    "Allocated Capital (INR)", "M5 G6/G7 Relaxed", "Entry Date",
                    "Entry Price", "Position Qty", "Remaining Qty", "Initial Stop",
                    "Initial SL (%)", "Entry Reason", "Exit Reason", "Exit Price",
                    "Partial +2R Date", "Partial Exit Price", "Partial Qty", "Partial Net P&L",
                    "S_net_be Stop", "Final Exit Date", "Final Exit Price", "Final Exit Qty",
                    "Realized Net P&L (INR)", "R Result", "Hold Days",
                    "Total Fees (INR)", "DP Charges (INR)", "Is Closed",
                ]
            )
            w.writerows(tr_rows)

        with open(tranches_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy", "Trade ID", "Tranche Index", "Symbol", "ISIN",
                    "Entry Date", "Tranche Exit Date", "Tranche Qty Booked",
                    "Tranche Exit Price", "Tranche Exit Reason", "Tranche Net P&L",
                    "Tranche Fees", "Tranche DP Charge",
                ]
            )
            w.writerows(trn_rows)

        with open(eq_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Strategy", "Session Date", "Equity (INR)", "Cash (INR)", "Deployed Capital (INR)", "Exposure (%)", "Open Positions", "Drawdown (%)"])
            for strat in V10_STRATEGIES:
                for pt in self.v10_results[strat].equity_curve:
                    exp_pct = (pt.active_holdings_value / pt.e_accounting * 100.0) if pt.e_accounting > 0 else 0.0
                    w.writerow(
                        [
                            strat, pt.session_date.isoformat(), f"{pt.e_accounting:.2f}", f"{pt.free_cash:.2f}",
                            f"{pt.active_holdings_value:.2f}", f"{exp_pct:.2f}",
                            pt.open_positions_count, f"{pt.drawdown_pct:.4f}",
                        ]
                    )

        return {
            "v10_trades_detailed_csv": trades_csv,
            "v10_tranche_level_trades_csv": tranches_csv,
            "v10_equity_curves_csv": eq_csv,
        }

    def _collect_row(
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
        be_exits = sum(1 for t in closed if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH"))
        init_exits = sum(1 for t in closed if t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT"))
        return [
            v_lbl, scope, len(trades), len(closed), _fmt(wr, 2), f"{net_pnl:.2f}",
            _fmt_pf(pf, len(closed)), f"{total_ret_pct:.2f}", f"{cagr:.2f}", f"{mdd:.2f}",
            _fmt(avg_r, 4), _fmt(avg_hold, 1), f"{util:.2f}", _fmt(avg_sl, 2), sl_gt8,
            part_hits, ema_exits, be_exits, init_exits,
        ]

    def _write_performance_and_yearly_cagr(self) -> Dict[str, Path]:
        perf_csv = self.output_root / "v10_strategy_performance.csv"
        yr_csv = self.output_root / "v10_yearly_performance.csv"
        yr_cagr_csv = self.output_root / "v10_yearly_cagr_summary.csv"
        cmp_csv = self.output_root / "v10_vs_v9_2strat_comparison.csv"
        exit_csv = self.output_root / "v10_exit_statistics.csv"

        perf_rows: List[List[Any]] = []
        yr_rows: List[List[Any]] = []
        exit_rows: List[List[Any]] = []
        all_trades: List[EvaluatedTradeRecord] = []
        mdds: List[float] = []
        utils: List[float] = []

        for strat in V10_STRATEGIES:
            sr = self.v10_results[strat]
            all_trades.extend(sr.trades)
            mdds.append(sr.overall_summary.max_drawdown_pct)
            utils.append(sr.overall_summary.avg_capital_utilization_pct)
            perf_rows.append(
                self._collect_row(
                    V10_SYSTEM_VERSION, strat, sr.trades,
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
                ys = sr.yearly_summaries[yr]
                tr_yr = [
                    t for t in sr.trades
                    if (t.is_closed and t.exit_date and str(t.exit_date.year) == yr)
                    or (not t.is_closed and str(t.entry_date.year) == yr)
                ]
                yr_rows.append(
                    [yr] + self._collect_row(
                        V10_SYSTEM_VERSION, strat, tr_yr,
                        ys.max_drawdown_pct, ys.cagr_pct, ys.avg_capital_utilization_pct, ys.total_return_pct,
                    )
                )

        comb_init = sum(self.v10_results[s].config.initial_equity for s in V10_STRATEGIES)
        comb_term = sum(self.v10_results[s].overall_summary.terminal_equity for s in V10_STRATEGIES)
        comb_ret = ((comb_term / comb_init) - 1.0) * 100.0 if comb_init > 0 else 0.0
        n_bars = max(1, len(self.v10_results[V10_STRATEGIES[0]].equity_curve))
        comb_cagr = (((comb_term / comb_init) ** (252.0 / n_bars)) - 1.0) * 100.0 if comb_init > 0 else 0.0
        perf_rows.append(
            self._collect_row(
                V10_SYSTEM_VERSION, "COMBINED_2_STRATEGIES",
                all_trades, max(mdds) if mdds else 0.0, comb_cagr,
                statistics.mean(utils) if utils else 0.0, comb_ret,
            )
        )
        all_reasons = Counter(t.final_exit_reason if t.is_closed else "OPEN_AT_PERIOD_END" for t in all_trades)
        closed_all = [t for t in all_trades if t.is_closed]
        exit_rows.append(
            [
                "COMBINED_2_STRATEGIES", len(all_trades), len(closed_all),
                sum(1 for t in all_trades if t.partial_qty_booked > 0),
                sum(1 for t in closed_all if t.final_exit_reason == "EMA20_RUNNER_EXIT"),
                sum(1 for t in closed_all if t.final_exit_reason in ("INITIAL_STOP_HIT", "GAP_THROUGH_STOP", "STOP_LOSS_HIT")),
                sum(1 for t in closed_all if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH")),
                sum(1 for t in all_trades if not t.is_closed),
                json.dumps(dict(all_reasons)),
            ]
        )

        # Yearly 2-strategy combined equity & annualized CAGR table
        yr_day_counts = Counter(dt.year for dt in self.bundle.eval_trading_dates)
        yr_cagr_rows: List[List[Any]] = []
        years_sorted = sorted({int(y) for s in V10_STRATEGIES for y in self.v10_results[s].yearly_summaries.keys()})
        for yr_i in years_sorted:
            yr_s = str(yr_i)
            ini_sum = sum(self.v10_results[s].yearly_summaries[yr_s].initial_equity for s in V10_STRATEGIES)
            end_sum = sum(self.v10_results[s].yearly_summaries[yr_s].terminal_equity for s in V10_STRATEGIES)
            ret_yr = ((end_sum / ini_sum) - 1.0) * 100.0 if ini_sum > 0 else 0.0
            d_cnt = max(1, yr_day_counts.get(yr_i, 252))
            cagr_yr = (((end_sum / ini_sum) ** (252.0 / d_cnt)) - 1.0) * 100.0 if ini_sum > 0 else 0.0
            tr_cl_yr = sum(
                1 for t in all_trades if t.is_closed and t.exit_date and t.exit_date.year == yr_i
            )
            pnl_yr = sum(
                t.realized_net_pnl for t in all_trades if t.is_closed and t.exit_date and t.exit_date.year == yr_i
            )
            pf_cagr = self.v10_results["POLE_AND_FLAG"].yearly_summaries[yr_s].cagr_pct
            cc_cagr = self.v10_results["CONVENTIONAL_CONSOLIDATION"].yearly_summaries[yr_s].cagr_pct
            util_yr = statistics.mean(self.v10_results[s].yearly_summaries[yr_s].avg_capital_utilization_pct for s in V10_STRATEGIES)
            yr_cagr_rows.append(
                [
                    yr_i, d_cnt, f"{ini_sum:.2f}", f"{end_sum:.2f}",
                    f"{ret_yr:.2f}", f"{cagr_yr:.2f}", tr_cl_yr, f"{pnl_yr:.2f}",
                    f"{util_yr:.2f}", f"{pf_cagr:.2f}", f"{cc_cagr:.2f}",
                ]
            )

        # Build comparison rows (V10 vs same-universe V8 + saved V9 2-strategy slice from 0-70k static)
        cmp_rows = [list(r) for r in perf_rows]
        if self.v8_same_universe_results is not None:
            v8_tr: List[EvaluatedTradeRecord] = []
            v8_mdds: List[float] = []
            v8_utils: List[float] = []
            for strat in V10_STRATEGIES:
                sr = self.v8_same_universe_results[strat]
                v8_tr.extend(sr.trades)
                v8_mdds.append(sr.overall_summary.max_drawdown_pct)
                v8_utils.append(sr.overall_summary.avg_capital_utilization_pct)
                cmp_rows.append(
                    self._collect_row(
                        "V8_ON_SAME_PIT_UNIVERSE", strat, sr.trades,
                        sr.overall_summary.max_drawdown_pct, sr.overall_summary.cagr_pct,
                        sr.overall_summary.avg_capital_utilization_pct, sr.overall_summary.total_return_pct,
                    )
                )
            v8_init = sum(self.v8_same_universe_results[s].config.initial_equity for s in V10_STRATEGIES)
            v8_term = sum(self.v8_same_universe_results[s].overall_summary.terminal_equity for s in V10_STRATEGIES)
            v8_ret = ((v8_term / v8_init) - 1.0) * 100.0 if v8_init > 0 else 0.0
            v8_cagr = (((v8_term / v8_init) ** (252.0 / n_bars)) - 1.0) * 100.0 if v8_init > 0 else 0.0
            cmp_rows.append(
                self._collect_row(
                    "V8_ON_SAME_PIT_UNIVERSE", "COMBINED_2_STRATEGIES", v8_tr,
                    max(v8_mdds) if v8_mdds else 0.0, v8_cagr,
                    statistics.mean(v8_utils) if v8_utils else 0.0, v8_ret,
                )
            )

        if self.v9_baseline_dir and (self.v9_baseline_dir / "v9_strategy_performance.csv").is_file():
            with open(self.v9_baseline_dir / "v9_strategy_performance.csv", "r", encoding="utf-8") as fh:
                v9_rows = {r["Scope"]: r for r in csv.DictReader(fh)}
            for strat in V10_STRATEGIES:
                if strat in v9_rows:
                    vr = v9_rows[strat]
                    cmp_rows.append(
                        [
                            "V9_STATIC_2026_0_TO_70K_2STRAT", strat,
                            vr["Executed Trades"], vr["Closed Trades"], vr["Win Rate (%)"],
                            vr["Net P&L (INR)"], vr["Profit Factor"], vr["Total Return (%)"],
                            vr["CAGR (%)"], vr["Max DD (%)"], vr["Avg R / Expectancy"],
                            vr["Avg Hold Days"], vr["Cap Util (%)"], vr["Avg Initial SL (%)"],
                            vr["Trades With SL > 8%"], vr["Partial +2R Hits"],
                            vr["EMA20 Runner Exits"], vr["Breakeven Stop Exits"], vr["Initial Stop Exits"],
                        ]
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
                yr_cagr_csv,
                [
                    "Year", "Trading Days", "Opening Combined Equity (INR)", "Closing Combined Equity (INR)",
                    "Combined Annual Return (%)", "Combined Annualized CAGR (%)", "Closed Trades",
                    "Realized Net P&L (INR)", "Avg Cap Util (%)",
                    "POLE_AND_FLAG CAGR (%)", "CONVENTIONAL_CONSOLIDATION CAGR (%)",
                ],
                yr_cagr_rows,
            ),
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
            "v10_strategy_performance_csv": perf_csv,
            "v10_yearly_performance_csv": yr_csv,
            "v10_yearly_cagr_summary_csv": yr_cagr_csv,
            "v10_vs_v9_2strat_comparison_csv": cmp_csv,
            "v10_exit_statistics_csv": exit_csv,
        }

    def _write_regime_and_attrition(self) -> Dict[str, Path]:
        reg_csv = self.output_root / "v10_regime_performance.csv"
        attr_csv = self.output_root / "v10_attrition_funnel.csv"

        all_trades = [t for s in V10_STRATEGIES for t in self.v10_results[s].trades]
        by_regime: Dict[str, List[EvaluatedTradeRecord]] = defaultdict(list)
        by_tier: Dict[str, List[EvaluatedTradeRecord]] = defaultdict(list)
        by_idx: Dict[str, List[EvaluatedTradeRecord]] = defaultdict(list)
        for t in all_trades:
            tags = _parse_v9_tags(t)
            by_regime[tags.get("V9_REGIME", "UNKNOWN")].append(t)
            by_tier[tags.get("V9_CAP_TIER", "UNKNOWN")].append(t)
            by_idx[tags.get("V9_INDEX", "UNKNOWN")].append(t)

        reg_rows: List[List[Any]] = []
        for gtype, keys, dmap in (
            ("BY_REGIME", (TierIndexRegime.UPTREND.value, TierIndexRegime.SIDEWAYS.value, TierIndexRegime.DOWNTREND.value), by_regime),
            ("BY_SEBI_TIER", ("SEBI_SMALLCAP_251PLUS", "SEBI_MIDCAP_101_250", "SEBI_LARGECAP_1_100"), by_tier),
            ("BY_TIER_INDEX", ("CNX_SMALLCAP", "CNX_MIDCAP", "NIFTY_500"), by_idx),
        ):
            for k in keys:
                trs = dmap.get(k, [])
                cl = [t for t in trs if t.is_closed]
                wins = [t for t in cl if t.realized_net_pnl > 0.0]
                losses = [t for t in cl if t.realized_net_pnl < 0.0]
                wr = (len(wins) / float(len(cl)) * 100.0) if cl else None
                gp = sum(t.realized_net_pnl for t in wins)
                gl = abs(sum(t.realized_net_pnl for t in losses))
                pf = (gp / gl) if gl > 1e-9 else (float("inf") if gp > 0 else None)
                avg_r = statistics.mean([t.r_multiple for t in cl]) if cl else None
                pos_pcts = [float(_parse_v9_tags(t).get("V9_POS_PCT", "0").rstrip("%")) for t in trs]
                reg_rows.append(
                    [
                        gtype, k, len(trs), len(cl), _fmt(wr, 2),
                        f"{sum(t.realized_net_pnl for t in cl):.2f}",
                        _fmt_pf(pf, len(cl)), _fmt(avg_r, 4),
                        _fmt(statistics.mean(pos_pcts) if pos_pcts else None, 2),
                        sum(1 for t in trs if _parse_v9_tags(t).get("V9_M5_G6G7_RELAXED") == "True"),
                    ]
                )

        with open(reg_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Breakdown Type", "Bucket", "Executed Trades", "Closed Trades", "Win Rate (%)", "Net P&L (INR)", "Profit Factor", "Avg R", "Avg Pos Size (%)", "M5 G6/G7 Relaxed"])
            w.writerows(reg_rows)

        attr_rows: List[List[Any]] = []
        for strat in V10_STRATEGIES:
            sr = self.v10_results[strat]
            sigs = _dedup_variant_breakouts(sr)
            exec_keys = {(t.canonical_isin, t.breakout_date) for t in sr.trades}
            s_univ = [b for b in sigs if b.universe_passed]
            s_ci = [b for b in s_univ if b.chartink_passed]
            s_down = [b for b in s_ci if b.trade_execution_status.startswith("SKIPPED_V9_DOWNTREND") or b.trade_execution_status.startswith("SKIPPED_V9_INDEX_DOWNTREND")]
            s_qual = [b for b in s_ci if "QUALITY" in b.trade_execution_status or "NOT_SUBMITTED" in b.trade_execution_status or "M5" in b.trade_execution_status]
            s_cd = [b for b in s_ci if "COOLDOWN" in b.trade_execution_status]
            s_cap = [b for b in s_ci if "MAX_POS" in b.trade_execution_status or "CAP_REACHED" in b.trade_execution_status or "EXPOSURE" in b.trade_execution_status or "CASH" in b.trade_execution_status]
            s_exec = [b for b in s_ci if (b.canonical_isin, b.breakout_date) in exec_keys]
            attr_rows.append(
                [strat, len(sigs), len(s_univ), len(s_ci), len(s_down), len(s_qual), len(s_cd), len(s_cap), len(s_exec)]
            )

        with open(attr_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Strategy", "Raw Deduped Signals (Scanned)", "Pass Annual PIT Universe", "Pass Chartink", "Skipped Downtrend", "Skipped Quality/M5", "Skipped Sideways Cooldown", "Blocked Portfolio Cap", "Final Executed"])
            w.writerows(attr_rows)

        return {"v10_regime_performance_csv": reg_csv, "v10_attrition_funnel_csv": attr_csv}

    def _write_audit_and_reconciliation(self, paths: Dict[str, Path]) -> Dict[str, Path]:
        audit_p = self.output_root / "audit_summary.json"
        with open(paths["v10_trades_detailed_csv"], "r", encoding="utf-8") as fh:
            trd_rows = list(csv.DictReader(fh))
        with open(paths["v10_tranche_level_trades_csv"], "r", encoding="utf-8") as fh:
            trn_rows = list(csv.DictReader(fh))
        with open(paths["v10_strategy_performance_csv"], "r", encoding="utf-8") as fh:
            perf_rows = [r for r in csv.DictReader(fh) if r["Scope"] in V10_STRATEGIES]
        with open(paths["v10_yearly_performance_csv"], "r", encoding="utf-8") as fh:
            yr_rows = list(csv.DictReader(fh))

        tranches_by_trade: Dict[Tuple[str, str], List[Dict[str, str]]] = defaultdict(list)
        for tr_r in trn_rows:
            tranches_by_trade[(tr_r["Strategy"], tr_r["Trade ID"])].append(tr_r)

        mismatches = 0
        mcap_violations: List[Dict[str, Any]] = []
        downtrend_violations = 0
        for t in trd_rows:
            subs = tranches_by_trade.get((t["Strategy"], t["Trade ID"]), [])
            pnl_sum = round(sum(float(x["Tranche Net P&L"]) for x in subs), 2)
            tr_pnl = round(float(t["Realized Net P&L (INR)"]), 2)
            if t["Is Closed"] == "True" and abs(pnl_sum - tr_pnl) > 0.05:
                mismatches += 1
            pit_val = float(t["PIT Market Cap (INR Cr)"]) if t["PIT Market Cap (INR Cr)"] else None
            yr_floor = self.pit_provider.min_mcap_for_year(int(t["PIT Year"]))
            max_cap = self.pit_provider.max_market_cap_cr
            if pit_val is None or pit_val < yr_floor or (max_cap is not None and pit_val > max_cap):
                mcap_violations.append({"trade_id": t["Trade ID"], "symbol": t["Symbol"], "pit_yr": t["PIT Year"], "pit_mcap": pit_val, "min_floor": yr_floor})
                mismatches += 1
            if t["Index Regime"] == "DOWNTREND":
                downtrend_violations += 1
                mismatches += 1

        for pr in perf_rows:
            s = pr["Scope"]
            sub_t = [t for t in trd_rows if t["Strategy"] == s]
            sub_y = [y for y in yr_rows if y["Scope"] == s]
            if int(pr["Executed Trades"]) != len(sub_t):
                mismatches += 1
            if int(pr["Closed Trades"]) != sum(1 for t in sub_t if t["Is Closed"] == "True"):
                mismatches += 1
            if int(pr["Closed Trades"]) != sum(int(y["Closed Trades"]) for y in sub_y):
                mismatches += 1
            tr_real = round(sum(float(t["Realized Net P&L (INR)"]) for t in sub_t if t["Is Closed"] == "True"), 2)
            if abs(float(pr["Net P&L (INR)"]) - tr_real) > 0.15:
                mismatches += 1

        payload = {
            "system_version": V10_SYSTEM_VERSION,
            "strategies_included": list(V10_STRATEGIES),
            "compound_capital": self.v9_sizing_config.compound_capital,
            "initial_capital_inr": self.v9_sizing_config.fixed_capital_inr,
            "yearly_min_mcap_floors_cr": (
                self.pit_provider.min_market_cap_cr_by_year
                if self.pit_provider.min_market_cap_cr_by_year is not None
                else self.pit_provider.min_market_cap_cr
            ),
            "max_market_cap_cr": self.pit_provider.max_market_cap_cr,
            "allowed_sebi_tiers": (
                [t.name for t in self.pit_provider.allowed_sebi_tiers]
                if self.pit_provider.allowed_sebi_tiers is not None
                else "ALL"
            ),
            "reconciliation": {
                "passed": mismatches == 0,
                "mismatches": mismatches,
                "trades_csv_rows": len(trd_rows),
                "tranche_csv_rows": len(trn_rows),
                "pit_mcap_violations": mcap_violations,
                "downtrend_violations": downtrend_violations,
            },
            "hf_db_path": str(self.hf_db_path) if self.hf_db_path else None,
        }
        audit_p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return {"audit_summary_json": audit_p}

    def _write_master_report(self, paths: Dict[str, Path]) -> Path:
        s_dt, e_dt = self._eval_bounds()
        yr_span = f"{s_dt.year}-{e_dt.year}"
        md_p = self.output_root / "v10_pit_mcap_report.md"
        init_eq = self.v10_results[V10_STRATEGIES[0]].config.initial_equity
        cap_mode_lbl = (
            f"COMPOUNDED on current EOD equity (starting ₹{init_eq:,.0f}/strategy = ₹{init_eq * 2:,.0f} total)"
            if self.v9_sizing_config.compound_capital
            else f"FIXED ₹{init_eq:,.0f} per strategy (= ₹{init_eq * 2:,.0f} total)"
        )
        lines: List[str] = [
            f"# V10 Yearly PIT Market-Cap Backtest Report (`{yr_span}`, `version = {V10_SYSTEM_VERSION}`)",
            "",
            "## 1. Scope & PIT Universe Design",
            f"- **Strategies Included Only:** `POLE_AND_FLAG` and `CONVENTIONAL_CONSOLIDATION` (**Capital Mode:** {cap_mode_lbl}).",
            "- **Annual Point-in-Time Universe:** All SEBI/AMFI Mid Cap (`Rank 101–250`) and Small Cap (`Rank 251+`) common equities (Large Cap `Rank 1–100` excluded; **no upper market-cap ceiling**) filtered by progressive yearly minimum market-cap floor `X[Year]`: `2021 >= ₹1,000 Cr`, `2022 >= ₹2,000 Cr`, `2023 >= ₹3,000 Cr`, `2024 >= ₹4,000 Cr`, `2025 >= ₹5,000 Cr`, `2026 >= ₹6,000 Cr`.",
            "- **Dynamic Yearly Index Tier Routing (SEBI Circular Ranks):** `Rank 101–250 (Mid Cap) -> CNX_MIDCAP` (`NIFTY MIDCAP 100`), `Rank 251+ (Small Cap) -> CNX_SMALLCAP` (`NIFTY SMALLCAP 100`), re-evaluated every trading year from AMFI PIT rank.",
            "- **V9 Regime & Capital Allocation Rules Preserved:** Uptrend `10–15%` fixed size (up to `10` open / `100%` deployed, relaxed M5 G6/G7 up to 18% SL, +4% chase), Sideways strict `5%` Probe (`3d` cooldown) stepping up to `8%` Moderate on winning probes, Downtrend `0` new entries, unified `+2.0R -> S_net_be -> EMA20` exit.",
            "",
            "## 2. Yearly Eligible NSE Midcap & Smallcap Companies (`>= X[Year]`, No Upper Cap)",
            "| Year | AMFI Baseline Period | Floor `X` (Cr) | Excl. Large Cap (`1–100`) | Below `X` | Eligible (`Mid+Small`) | Smallcap (`251+ -> CNX_SMALLCAP`) | Midcap (`101–250 -> CNX_MIDCAP`) | AMFI Midcap Range (Cr) | AMFI Smallcap Range (Cr) |",
            "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
        ]
        with open(paths["v10_yearly_pit_universe_counts_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| {r['Year']} | {r['AMFI Period (6M Ended)']} | ₹{float(r['Yearly Min Floor X (INR Cr)']):,.0f} | "
                    f"{r['Excluded Large Cap (1-100)']} | {r['Below Yearly Floor X']} | "
                    f"**{r['Eligible Companies (Mid+Small >= X)']}** | "
                    f"{r['Smallcap Eligible (251+ -> CNX_SMALLCAP)']} | {r['Midcap Eligible (101-250 -> CNX_MIDCAP)']} | "
                    f"₹{float(r['Midcap Min MCap (INR Cr)']):,.0f}–₹{float(r['Midcap Max MCap (INR Cr)']):,.0f} | "
                    f"₹{float(r['Smallcap Min MCap (INR Cr)']):,.0f}–₹{float(r['Smallcap Max MCap (INR Cr)']):,.0f} |"
                )

        lines.extend(
            [
                "",
                f"## 3. V10 Strategy & 2-Strategy Combined Performance (`{yr_span}`)",
                "| Variant | Scope | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Total Ret (%) | CAGR (%) | Max DD (%) | PF | Avg R | Cap Util (%) |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["v10_vs_v9_2strat_comparison_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| `{r['Variant']}` | `{r['Scope']}` | {r['Executed Trades']} ({r['Closed Trades']}) | "
                    f"{r['Win Rate (%)']} | ₹{float(r['Net P&L (INR)']):,.2f} | {r['Total Return (%)']} | "
                    f"{r['CAGR (%)']} | {r['Max DD (%)']} | {r['Profit Factor']} | {r['Avg R / Expectancy']} | {r['Cap Util (%)']} |"
                )

        lines.extend(
            [
                "",
                "## 4. V10 Yearly Combined & Per-Strategy CAGR (`2021–2026`)",
                "| Year | Days | Opening Equity (₹) | Closing Equity (₹) | Annual Ret (%) | Combined CAGR (%) | Closed | Realized Net P&L (₹) | Cap Util (%) | `POLE_AND_FLAG` CAGR | `CONVENTIONAL_CONSOLIDATION` CAGR |",
                "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["v10_yearly_cagr_summary_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| {r['Year']} | {r['Trading Days']} | ₹{float(r['Opening Combined Equity (INR)']):,.2f} | "
                    f"₹{float(r['Closing Combined Equity (INR)']):,.2f} | {r['Combined Annual Return (%)']}% | "
                    f"**{r['Combined Annualized CAGR (%)']}%** | {r['Closed Trades']} | "
                    f"₹{float(r['Realized Net P&L (INR)']):,.2f} | {r['Avg Cap Util (%)']}% | "
                    f"{r['POLE_AND_FLAG CAGR (%)']}% | {r['CONVENTIONAL_CONSOLIDATION CAGR (%)']}% |"
                )

        lines.extend(
            [
                "",
                "## 5. V10 Index Regime & Cap Tier Breakdown",
                "| Breakdown | Bucket | Executed (Closed) | Win Rate (%) | Net P&L (INR) | PF | Avg R | Avg Pos (%) | Relaxed G6/G7 |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        with open(paths["v10_regime_performance_csv"], "r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lines.append(
                    f"| `{r['Breakdown Type']}` | `{r['Bucket']}` | {r['Executed Trades']} ({r['Closed Trades']}) | "
                    f"{r['Win Rate (%)']} | ₹{float(r['Net P&L (INR)']):,.2f} | {r['Profit Factor']} | "
                    f"{r['Avg R']} | {r['Avg Pos Size (%)']} | {r['M5 G6/G7 Relaxed']} |"
                )

        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return md_p
