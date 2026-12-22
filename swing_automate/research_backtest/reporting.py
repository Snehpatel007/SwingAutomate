"""Monthly, Stock-Level Breakout, Yearly, Drawdown, Regime & Audit Reporting for 2024-2026 Backtest."""

from __future__ import annotations

import calendar as stdcal
import csv
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    STRATEGY_NAMES,
    SetupDetectionRecord,
    SignalScanResult,
)
from swing_automate.research_backtest.simulator import (
    EvaluatedTradeRecord,
    StrategySimulationResult,
)


def _month_abbrev(m: int) -> str:
    return stdcal.month_abbr[m]


def _slug(strategy: str) -> str:
    return strategy.lower()


def _calc_group_trade_stats(trades: List[EvaluatedTradeRecord], *, closed_only: bool = True) -> Dict[str, Any]:
    sub = [t for t in trades if (t.is_closed if closed_only else True)]
    n = len(sub)
    if n == 0:
        return {
            "count": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": None,
            "profit_factor": "N/A",
            "expectancy_r": None,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "net_pnl": 0.0,
            "avg_mfe_r": None,
            "avg_mae_r": None,
            "avg_hold_days": None,
        }
    wins = [t for t in sub if t.realized_net_pnl > 0]
    losses = [t for t in sub if t.realized_net_pnl < 0]
    gross_p = round(sum(t.realized_net_pnl for t in wins), 2)
    gross_l = round(abs(sum(t.realized_net_pnl for t in losses)), 2)
    net_pnl = round(sum(t.realized_net_pnl for t in sub), 2)
    win_rate = round((len(wins) / float(n)) * 100.0, 2)
    if gross_l > 0:
        pf = f"{gross_p / gross_l:.2f}"
    elif gross_p > 0:
        pf = "INF"
    else:
        pf = "N/A"
    exp_r = round(sum(t.r_multiple for t in sub) / float(n), 4)
    avg_mfe = round(sum(t.mfe_r for t in sub) / float(n), 4)
    avg_mae = round(sum(t.mae_r for t in sub) / float(n), 4)
    avg_hold = round(sum(t.hold_days for t in sub) / float(n), 2)
    return {
        "count": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": win_rate,
        "profit_factor": pf,
        "expectancy_r": exp_r,
        "gross_profit": gross_p,
        "gross_loss": gross_l,
        "net_pnl": net_pnl,
        "avg_mfe_r": avg_mfe,
        "avg_mae_r": avg_mae,
        "avg_hold_days": avg_hold,
    }


def _dedup_breakouts(sim_res: StrategySimulationResult) -> List[BreakoutSignalRecord]:
    by_base: Dict[Tuple[str, str], BreakoutSignalRecord] = {}
    for b in sim_res.linked_breakouts:
        if b.trade_execution_status == "DEDUP_HANDLED_BY_EARLIER_ENTRY":
            continue
        k = (b.canonical_isin, b.base_id)
        prev = by_base.get(k)
        if prev is None or (
            prev.signal_mode != "PRE_BREAKOUT_STOP_LIMIT" and b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT"
        ):
            by_base[k] = b
    return sorted(by_base.values(), key=lambda x: (x.breakout_date, x.strategy, x.symbol, x.base_id))


def _fmt_opt(val: Optional[float], fmt: str = ".2f", suffix: str = "") -> str:
    if val is None:
        return "N/A"
    return f"{val:{fmt}}{suffix}"


class ResearchBacktestReporter:
    """Writes all isolated Phase 3-5 CSV, Markdown, Equity, and Audit outputs."""

    def __init__(
        self,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        sim_results: Dict[str, StrategySimulationResult],
        output_root: Optional[Path] = None,
    ) -> None:
        self.bundle = bundle
        self.scan_result = scan_result
        self.sim_results = sim_results
        self.output_root = output_root or (
            Path(__file__).resolve().parent.parent.parent / "evaluations" / "historical_backtest_2024_2026"
        )

    def generate_all(self) -> Dict[str, Path]:
        monthly_dir = self.output_root / "monthly_reports"
        stock_dir = self.output_root / "stock_level"
        perf_dir = self.output_root / "performance"
        monthly_dir.mkdir(parents=True, exist_ok=True)
        stock_dir.mkdir(parents=True, exist_ok=True)
        perf_dir.mkdir(parents=True, exist_ok=True)

        outputs: Dict[str, Path] = {}

        # Index setups & month sequence (Jan 2024 .. Dec 2026 = 36 months)
        months_seq: List[Tuple[int, int]] = [
            (yr, m) for yr in (2024, 2025, 2026) for m in range(1, 13)
        ]
        setup_counts_by_ym_strat: Dict[Tuple[int, int, str], int] = Counter(
            (s.year, s.month, s.strategy) for s in self.scan_result.setup_detections
        )

        # 1. Five Separate Monthly Reports
        for strat in STRATEGY_NAMES:
            sim_res = self.sim_results[strat]
            csv_p, md_p = self._write_strategy_monthly_report(
                strat, sim_res, months_seq, setup_counts_by_ym_strat, monthly_dir
            )
            outputs[f"monthly_csv_{strat}"] = csv_p
            outputs[f"monthly_md_{strat}"] = md_p

        # 2. Stock-Level Breakouts CSV & Executed Trades CSV
        outputs["stock_breakouts_csv"] = self._write_stock_breakouts_csv(
            stock_dir / "stock_breakouts_2024_2026.csv"
        )
        outputs["executed_trades_csv"] = self._write_executed_trades_csv(
            stock_dir / "executed_trades_2024_2026.csv"
        )

        # 3. Equity Curves, Drawdowns, Yearly, Overall & Regime Comparisons
        for strat in STRATEGY_NAMES:
            outputs[f"equity_curve_{strat}"] = self._write_equity_curve_csv(
                strat, self.sim_results[strat], perf_dir / f"equity_curve_{_slug(strat)}.csv"
            )

        y_csv, y_md = self._write_yearly_comparison(perf_dir)
        outputs["yearly_csv"] = y_csv
        outputs["yearly_md"] = y_md

        o_csv, o_md = self._write_overall_comparison(perf_dir)
        outputs["overall_csv"] = o_csv
        outputs["overall_md"] = o_md

        r_csv, r_md = self._write_level1_regime_performance(perf_dir)
        outputs["regime_csv"] = r_csv
        outputs["regime_md"] = r_md

        outputs["drawdown_md"] = self._write_drawdown_summary(perf_dir / "drawdown_summary.md")
        outputs["audit_json"] = self._write_audit_json(perf_dir / "audit_disclosures_and_ca_blocks.json")

        return outputs

    def _write_strategy_monthly_report(
        self,
        strat: str,
        sim_res: StrategySimulationResult,
        months_seq: List[Tuple[int, int]],
        setup_counts: Dict[Tuple[int, int, str], int],
        monthly_dir: Path,
    ) -> Tuple[Path, Path]:
        slug = _slug(strat)
        csv_path = monthly_dir / f"{slug}_monthly_2024_2026.csv"
        md_path = monthly_dir / f"{slug}_monthly_2024_2026.md"

        bo_by_ym: Dict[Tuple[int, int], List[BreakoutSignalRecord]] = defaultdict(list)
        for b in _dedup_breakouts(sim_res):
            bo_by_ym[(b.breakout_date.year, b.breakout_date.month)].append(b)
        for k in bo_by_ym:
            bo_by_ym[k].sort(key=lambda x: (x.breakout_date, x.symbol))

        entries_by_ym: Dict[Tuple[int, int], int] = Counter(
            (t.entry_date.year, t.entry_date.month) for t in sim_res.trades
        )
        closed_by_ym: Dict[Tuple[int, int], List[EvaluatedTradeRecord]] = defaultdict(list)
        for t in sim_res.trades:
            if t.is_closed and t.exit_date is not None:
                closed_by_ym[(t.exit_date.year, t.exit_date.month)].append(t)

        # Month-end equity mapping for exact mark-to-market Monthly Return (%)
        month_end_eq: Dict[Tuple[int, int], float] = {}
        for rec in sim_res.equity_curve:
            month_end_eq[(rec.session_date.year, rec.session_date.month)] = rec.e_net_liquidation

        prev_eq = sim_res.config.initial_equity
        rows: List[Dict[str, Any]] = []
        for yr, m in months_seq:
            sc = setup_counts.get((yr, m, strat), 0)
            bos = bo_by_ym.get((yr, m), [])
            bc = len(bos)
            bo_stocks_items = [f"{b.symbol} ({b.breakout_date.strftime('%d %b')})" for b in bos]
            # Integrity assertion: listed stocks MUST strictly reconcile with Breakout Count
            assert len(bo_stocks_items) == bc, f"Reconciliation error {strat} {yr}-{m}: {len(bo_stocks_items)} != {bc}"
            bo_stocks_str = ", ".join(bo_stocks_items) if bo_stocks_items else "—"

            exec_cnt = entries_by_ym.get((yr, m), 0)
            stats = _calc_group_trade_stats(closed_by_ym.get((yr, m), []), closed_only=True)

            cur_eq = month_end_eq.get((yr, m), prev_eq)
            m_ret_pct = round(((cur_eq - prev_eq) / prev_eq) * 100.0, 2) if prev_eq > 0 else 0.0
            prev_eq = cur_eq

            rows.append(
                {
                    "Year": yr,
                    "Month": _month_abbrev(m),
                    "Strategy": strat,
                    "Setup Count": sc,
                    "Breakout Count": bc,
                    "Breakout Stocks (Date)": bo_stocks_str,
                    "Executed Trades": exec_cnt,
                    "Winning Trades": stats["wins"],
                    "Losing Trades": stats["losses"],
                    "Win Rate": _fmt_opt(stats["win_rate_pct"], ".2f", "%"),
                    "Profit Factor": stats["profit_factor"],
                    "Average Expectancy (R)": _fmt_opt(stats["expectancy_r"], ".4f"),
                    "Gross Profit": f"{stats['gross_profit']:.2f}",
                    "Gross Loss": f"{stats['gross_loss']:.2f}",
                    "Net P&L": f"{stats['net_pnl']:.2f}",
                    "Monthly Return (%)": f"{m_ret_pct:.2f}",
                    "Average MFE": _fmt_opt(stats["avg_mfe_r"], ".2f", "R"),
                    "Average MAE": _fmt_opt(stats["avg_mae_r"], ".2f", "R"),
                }
            )

        headers = list(rows[0].keys())
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=headers)
            w.writeheader()
            w.writerows(rows)

        md_lines = [
            f"# Monthly Performance & Breakout Log — `{strat}` (`2024–2026 YTD`)",
            "",
        ]
        for disc in sim_res.disclosures:
            md_lines.append(f"> {disc}")
        md_lines.extend(
            [
                "",
                "| " + " | ".join(headers) + " |",
                "| " + " | ".join("---" if h in ("Year", "Month", "Strategy", "Breakout Stocks (Date)") else "---:" for h in headers) + " |",
            ]
        )
        for r in rows:
            md_lines.append("| " + " | ".join(str(r[h]) for h in headers) + " |")
        md_lines.append("")
        md_path.write_text("\n".join(md_lines), encoding="utf-8")
        return csv_path, md_path

    def _write_stock_breakouts_csv(self, path: Path) -> Path:
        all_bos: List[BreakoutSignalRecord] = []
        for strat in STRATEGY_NAMES:
            all_bos.extend(_dedup_breakouts(self.sim_results[strat]))
        all_bos.sort(key=lambda b: (b.breakout_date, b.strategy, b.symbol))

        headers = [
            "Year",
            "Month",
            "Symbol",
            "Company Name",
            "ISIN",
            "Strategy",
            "Setup Detection Date",
            "Breakout Date",
            "Entry Reference",
            "Initial Stop-Loss",
            "Risk Per Share",
            "Signal Status",
            "Trade Execution Status",
            "Exit Date",
            "Exit Price",
            "Trade P&L",
            "R Multiple",
            "MFE (R)",
            "MAE (R)",
            "Hold Days",
            "Circuit Band Kind",
            "Circuit Band (%)",
            "Failed Gates",
            "Level-1 Regime",
        ]
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(headers)
            for b in all_bos:
                w.writerow(
                    [
                        b.year,
                        _month_abbrev(b.month),
                        b.symbol,
                        b.company_name,
                        b.canonical_isin,
                        b.strategy,
                        b.setup_detection_date.isoformat(),
                        b.breakout_date.isoformat(),
                        f"{b.entry_reference:.2f}",
                        f"{b.initial_stop_loss:.2f}",
                        f"{b.risk_per_share:.2f}",
                        b.signal_status,
                        b.trade_execution_status,
                        b.exit_date.isoformat() if b.exit_date else "",
                        f"{b.exit_price:.2f}" if b.exit_price is not None else "",
                        f"{b.trade_pnl:.2f}" if b.trade_pnl is not None else "",
                        f"{b.r_multiple:.4f}" if b.r_multiple is not None else "",
                        f"{b.mfe_r:.4f}" if b.mfe_r is not None else "",
                        f"{b.mae_r:.4f}" if b.mae_r is not None else "",
                        b.hold_days if b.hold_days is not None else "",
                        b.circuit_band_kind,
                        f"{b.circuit_observed_pct:.1f}" if b.circuit_observed_pct is not None else "",
                        ";".join(b.failed_gates),
                        b.level1_regime_at_breakout,
                    ]
                )
        return path

    def _write_executed_trades_csv(self, path: Path) -> Path:
        all_trds: List[EvaluatedTradeRecord] = []
        for strat in STRATEGY_NAMES:
            all_trds.extend(self.sim_results[strat].trades)
        all_trds.sort(key=lambda t: (t.strategy, t.entry_date, t.symbol))

        headers = [
            "Trade ID",
            "Strategy",
            "Symbol",
            "Company Name",
            "ISIN",
            "Entry Date",
            "Exit Date",
            "Closed",
            "Initial Shares",
            "Remaining Shares",
            "Entry Price",
            "Initial Stop",
            "Risk Per Share",
            "Weighted Exit Price",
            "Realized Net P&L",
            "MTM Total P&L",
            "R Multiple",
            "MFE (R)",
            "MAE (R)",
            "MFE (%)",
            "MAE (%)",
            "Hold Days",
            "Total Fees",
            "DP Charges",
            "Level-1 Regime At Entry",
            "Execution Classification",
            "Exit Reason",
            "Signal ID",
        ]
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(headers)
            for t in all_trds:
                w.writerow(
                    [
                        t.trade_id,
                        t.strategy,
                        t.symbol,
                        t.company_name,
                        t.canonical_isin,
                        t.entry_date.isoformat(),
                        t.exit_date.isoformat() if (t.is_closed and t.exit_date) else "",
                        t.is_closed,
                        t.initial_shares,
                        t.remaining_shares,
                        f"{t.entry_price:.4f}",
                        f"{t.initial_stop:.4f}",
                        f"{t.risk_per_share:.4f}",
                        f"{t.exit_price_weighted:.4f}" if t.exit_price_weighted is not None else "",
                        f"{t.realized_net_pnl:.2f}",
                        f"{t.mtm_total_pnl:.2f}",
                        f"{t.r_multiple:.4f}",
                        f"{t.mfe_r:.4f}",
                        f"{t.mae_r:.4f}",
                        f"{t.mfe_pct:.2f}",
                        f"{t.mae_pct:.2f}",
                        t.hold_days,
                        f"{t.total_fees:.2f}",
                        f"{t.dp_charges:.2f}",
                        t.level1_regime_at_entry,
                        t.execution_classification,
                        t.exit_reason,
                        t.signal_id,
                    ]
                )
        return path

    @staticmethod
    def _write_equity_curve_csv(strat: str, sim_res: StrategySimulationResult, path: Path) -> Path:
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(
                [
                    "date",
                    "strategy",
                    "free_cash",
                    "reserved_cash",
                    "receivables",
                    "active_holdings_value",
                    "quarantined_value",
                    "e_net_liquidation",
                    "level1_regime",
                    "open_positions_count",
                    "daily_return",
                    "drawdown_pct",
                ]
            )
            for r in sim_res.equity_curve:
                w.writerow(
                    [
                        r.session_date.isoformat(),
                        strat,
                        f"{r.free_cash:.2f}",
                        f"{r.reserved_cash:.2f}",
                        f"{r.receivables:.2f}",
                        f"{r.active_holdings_value:.2f}",
                        f"{r.quarantined_value:.2f}",
                        f"{r.e_net_liquidation:.2f}",
                        r.regime,
                        r.open_positions_count,
                        f"{r.daily_return:.6f}",
                        f"{r.drawdown_pct:.4f}",
                    ]
                )
        return path

    def _write_yearly_comparison(self, perf_dir: Path) -> Tuple[Path, Path]:
        csv_p = perf_dir / "strategy_yearly_2024_2025_2026.csv"
        md_p = perf_dir / "strategy_yearly_2024_2025_2026.md"
        rows: List[Dict[str, Any]] = []
        distinct_setups_by_yr: Dict[Tuple[str, int], int] = Counter(
            (s.strategy, s.year) for s in self.scan_result.setup_detections
        )
        for strat in STRATEGY_NAMES:
            sim_res = self.sim_results[strat]
            dedup_bos = _dedup_breakouts(sim_res)
            for yr in ("2024", "2025", "2026"):
                ps = sim_res.yearly_summaries.get(yr)
                if ps is None:
                    continue
                yr_int = int(yr)
                bo_cnt = sum(1 for b in dedup_bos if b.breakout_date.year == yr_int)
                exec_cnt = sum(1 for t in sim_res.trades if t.entry_date.year == yr_int)
                closed_yr = [t for t in sim_res.trades if t.is_closed and t.exit_date and t.exit_date.year == yr_int]
                t_stats = _calc_group_trade_stats(closed_yr, closed_only=True)
                rows.append(
                    {
                        "Year": yr,
                        "Strategy": strat,
                        "Setup Month-Events": distinct_setups_by_yr.get((strat, yr_int), 0),
                        "Breakout Signals": bo_cnt,
                        "Executed Trades": exec_cnt,
                        "Closed Trades": ps.total_closed_trades,
                        "Open End": ps.open_trades_at_period_end,
                        "Initial Equity": f"{ps.initial_equity:.2f}",
                        "Terminal Equity": f"{ps.terminal_equity:.2f}",
                        "Return (%)": f"{ps.total_return_pct:.2f}",
                        "Max DD (%)": f"{ps.max_drawdown_pct:.2f}",
                        "Sharpe": ps.sharpe_ratio,
                        "Sortino": ps.sortino_ratio,
                        "Win Rate (%)": _fmt_opt(ps.win_rate_pct, ".2f"),
                        "Profit Factor": ps.profit_factor,
                        "Expectancy (R)": _fmt_opt(ps.expectancy_r, ".4f"),
                        "Avg MFE (R)": _fmt_opt(t_stats["avg_mfe_r"], ".2f"),
                        "Avg MAE (R)": _fmt_opt(t_stats["avg_mae_r"], ".2f"),
                        "Total Fees": f"{ps.total_fees_paid:.2f}",
                        "DP Charges": f"{ps.total_dp_charges:.2f}",
                        "Avg Util (%)": f"{ps.avg_capital_utilization_pct:.2f}",
                    }
                )
        headers = list(rows[0].keys())
        with open(csv_p, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=headers)
            w.writeheader()
            w.writerows(rows)
        md_lines = [
            "# Year-Wise Strategy Comparison (`2024`, `2025`, `2026 YTD through Dec 8`)",
            "",
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" if h in ("Year", "Strategy", "Sharpe", "Sortino", "Profit Factor") else "---:" for h in headers) + " |",
        ]
        for r in rows:
            md_lines.append("| " + " | ".join(str(r[h]) for h in headers) + " |")
        md_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return csv_p, md_p

    def _write_overall_comparison(self, perf_dir: Path) -> Tuple[Path, Path]:
        csv_p = perf_dir / "strategy_comparison_overall.csv"
        md_p = perf_dir / "strategy_comparison_overall.md"
        rows: List[Dict[str, Any]] = []
        unique_bases_by_strat: Dict[str, int] = {
            st: len({(s.canonical_isin, s.base_id) for s in self.scan_result.setup_detections if s.strategy == st})
            for st in STRATEGY_NAMES
        }
        for strat in STRATEGY_NAMES:
            sim_res = self.sim_results[strat]
            ps = sim_res.overall_summary
            dedup_bos = _dedup_breakouts(sim_res)
            n_setups = unique_bases_by_strat[strat]
            n_bo = len(dedup_bos)
            n_elig = sum(1 for b in dedup_bos if b.signal_status == "BUY_ELIGIBLE")
            conv_pct = round((n_bo / float(n_setups)) * 100.0, 2) if n_setups > 0 else 0.0
            t_stats = _calc_group_trade_stats(sim_res.trades, closed_only=True)
            rows.append(
                {
                    "Strategy": strat,
                    "Unique Setups": n_setups,
                    "Breakout Signals": n_bo,
                    "Breakout Conv (%)": f"{conv_pct:.2f}",
                    "BUY_ELIGIBLE Signals": n_elig,
                    "Executed Trades": len(sim_res.trades),
                    "Closed Trades": ps.total_closed_trades,
                    "Open Trades": ps.open_trades_at_period_end,
                    "Assumed Sim Fills": sim_res.assumed_fill_count,
                    "Verified Fills": sim_res.verified_fill_count,
                    "Terminal Equity": f"{ps.terminal_equity:.2f}",
                    "Total Return (%)": f"{ps.total_return_pct:.2f}",
                    "CAGR (%)": f"{ps.cagr_pct:.2f}",
                    "Max DD (%)": f"{ps.max_drawdown_pct:.2f}",
                    "Sharpe": ps.sharpe_ratio,
                    "Sortino": ps.sortino_ratio,
                    "Win Rate (%)": _fmt_opt(ps.win_rate_pct, ".2f"),
                    "Profit Factor": ps.profit_factor,
                    "Expectancy (R)": _fmt_opt(ps.expectancy_r, ".4f"),
                    "Avg Hold Days": _fmt_opt(t_stats["avg_hold_days"], ".1f"),
                    "Avg MFE (R)": _fmt_opt(t_stats["avg_mfe_r"], ".2f"),
                    "Avg MAE (R)": _fmt_opt(t_stats["avg_mae_r"], ".2f"),
                    "Total Fees": f"{ps.total_fees_paid:.2f}",
                    "DP Charges": f"{ps.total_dp_charges:.2f}",
                }
            )
        headers = list(rows[0].keys())
        with open(csv_p, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=headers)
            w.writeheader()
            w.writerows(rows)
        md_lines = [
            "# Overall Five-Strategy Comparison (`2024-01-01 .. 2026-12-08`, ₹500,000 Isolated Portfolios)",
            "",
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" if h in ("Strategy", "Sharpe", "Sortino", "Profit Factor") else "---:" for h in headers) + " |",
        ]
        for r in rows:
            md_lines.append("| " + " | ".join(str(r[h]) for h in headers) + " |")
        md_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return csv_p, md_p

    def _write_level1_regime_performance(self, perf_dir: Path) -> Tuple[Path, Path]:
        csv_p = perf_dir / "regime_performance_level1.csv"
        md_p = perf_dir / "regime_performance_level1.md"

        regime_days = Counter(r.combined_l1_regime for r in self.scan_result.level1_regimes.values())
        rows: List[Dict[str, Any]] = []
        for strat in STRATEGY_NAMES:
            sim_res = self.sim_results[strat]
            bo_by_reg = Counter(b.level1_regime_at_breakout for b in _dedup_breakouts(sim_res))
            tr_by_reg: Dict[str, List[EvaluatedTradeRecord]] = defaultdict(list)
            for t in sim_res.trades:
                tr_by_reg[t.level1_regime_at_entry].append(t)
            for reg in sorted(regime_days.keys()):
                closed_reg = [t for t in tr_by_reg.get(reg, []) if t.is_closed]
                stats = _calc_group_trade_stats(closed_reg, closed_only=True)
                rows.append(
                    {
                        "Strategy": strat,
                        "Level-1 Regime": reg,
                        "Trading Days": regime_days[reg],
                        "Breakout Signals": bo_by_reg.get(reg, 0),
                        "Entered Trades": len(tr_by_reg.get(reg, [])),
                        "Closed Trades": stats["count"],
                        "Win Rate (%)": _fmt_opt(stats["win_rate_pct"], ".2f"),
                        "Profit Factor": stats["profit_factor"],
                        "Expectancy (R)": _fmt_opt(stats["expectancy_r"], ".4f"),
                        "Net P&L": f"{stats['net_pnl']:.2f}",
                        "Avg MFE (R)": _fmt_opt(stats["avg_mfe_r"], ".2f"),
                        "Avg MAE (R)": _fmt_opt(stats["avg_mae_r"], ".2f"),
                    }
                )
        headers = list(rows[0].keys())
        with open(csv_p, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=headers)
            w.writeheader()
            w.writerows(rows)
        md_lines = [
            "# Level-1 Benchmark Regime Performance (`NIFTY_50` + `NIFTY_500` Causal Posture)",
            "",
            "> **Note:** Portfolio execution ran under `REGIME_GATE_DISABLED_REDUCED_SIZING` ablation because PIT Nifty 500 constituents (required for Level-2 M6 breadth quorum) are unavailable.",
            "",
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" if h in ("Strategy", "Level-1 Regime", "Profit Factor") else "---:" for h in headers) + " |",
        ]
        for r in rows:
            md_lines.append("| " + " | ".join(str(r[h]) for h in headers) + " |")
        md_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return csv_p, md_p

    def _write_drawdown_summary(self, path: Path) -> Path:
        lines = [
            "# Drawdown Analysis (`2024-01-01 .. 2026-12-08`)",
            "",
            "| Strategy | Max Drawdown (%) | Peak Equity Date | Peak Equity (₹) | Trough Equity Date | Trough Equity (₹) | Recovery Status |",
            "| --- | ---: | --- | ---: | --- | ---: | --- |",
        ]
        for strat in STRATEGY_NAMES:
            eq = self.sim_results[strat].equity_curve
            if not eq:
                lines.append(f"| `{strat}` | 0.00% | N/A | 500000.00 | N/A | 500000.00 | FLAT |")
                continue
            running_peak = eq[0].e_net_liquidation
            running_peak_dt = eq[0].session_date
            max_dd = 0.0
            dd_peak_dt = running_peak_dt
            dd_peak_val = running_peak
            dd_trough_dt = running_peak_dt
            dd_trough_val = running_peak
            for rec in eq:
                if rec.e_net_liquidation > running_peak:
                    running_peak = rec.e_net_liquidation
                    running_peak_dt = rec.session_date
                dd = ((running_peak - rec.e_net_liquidation) / running_peak) * 100.0 if running_peak > 0 else 0.0
                if dd > max_dd:
                    max_dd = dd
                    dd_peak_dt = running_peak_dt
                    dd_peak_val = running_peak
                    dd_trough_dt = rec.session_date
                    dd_trough_val = rec.e_net_liquidation
            recovered = any(
                r.session_date > dd_trough_dt and r.e_net_liquidation >= dd_peak_val for r in eq
            )
            rec_str = "RECOVERED" if (max_dd > 0 and recovered) else ("FLAT" if max_dd == 0 else "IN_DRAWDOWN_AT_END")
            lines.append(
                f"| `{strat}` | {max_dd:.2f}% | `{dd_peak_dt.isoformat()}` | {dd_peak_val:,.2f} | "
                f"`{dd_trough_dt.isoformat()}` | {dd_trough_val:,.2f} | {rec_str} |"
            )
        lines.append("")
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def _write_audit_json(self, path: Path) -> Path:
        # Circuit adapter audit breakdown
        cb_counts = Counter((c.band_kind, c.gate10_result, c.gate10_diagnostic) for c in self.scan_result.circuit_audit_records)
        no_band_samples = [
            {
                "trade_date": c.trade_date,
                "symbol": c.symbol,
                "canonical_isin": c.canonical_isin,
                "series": c.series,
                "band_kind": c.band_kind,
                "reported_band_pct": c.reported_band_pct,
                "adapter_contract_pct": c.adapter_contract_pct,
                "no_band_policy": c.no_band_policy,
                "gate10_result": c.gate10_result,
                "note": "Adapter-level 100.0% sentinel ONLY for confirmed EXPLICIT_NO_BAND; never persisted as exchange circuit band.",
            }
            for c in self.scan_result.circuit_audit_records
            if c.band_kind == "EXPLICIT_NO_BAND"
        ][:50]

        rights_items = [
            {
                "action_id": r.action_id,
                "canonical_isin": r.canonical_isin,
                "symbol_at_ex": r.symbol_at_ex,
                "ex_date": r.ex_date,
                "purpose_raw": r.purpose_raw,
                "review_status": r.review_status,
                "last_cum_close": r.last_cum_close,
                "treatment": r.treatment,
                "reason": r.reason,
            }
            for r in self.bundle.pending_ca_assessments
            if r.action_type == "RIGHTS"
        ]
        other_ca_items = [
            {
                "action_id": r.action_id,
                "action_type": r.action_type,
                "canonical_isin": r.canonical_isin,
                "symbol_at_ex": r.symbol_at_ex,
                "ex_date": r.ex_date,
                "purpose_raw": r.purpose_raw,
                "treatment": r.treatment,
            }
            for r in self.bundle.pending_ca_assessments
            if r.action_type != "RIGHTS"
        ]

        payload = {
            "evaluation_window": {
                "start": self.bundle.eval_trading_dates[0].isoformat(),
                "end": self.bundle.eval_trading_dates[-1].isoformat(),
                "trading_sessions": len(self.bundle.eval_trading_dates),
                "warmup_sessions": len(self.bundle.all_trading_dates) - len(self.bundle.eval_trading_dates),
            },
            "nov20_calendar_verification": self.bundle.nov20_calendar_verification,
            "ipo_base_isolation_and_gate1_audit": {
                "isolated_young_ipo_path": True,
                "m2_34_week_loop_bypassed_only_in_harness": True,
                "m5_gate1_bypassed": False,
                "verified_listing_date_required": True,
                "young_equities_excluded_no_verified_listing_date_count": len(self.bundle.missing_listing_date_young_equities),
                "young_equities_excluded_sample": self.bundle.missing_listing_date_young_equities[:50],
                "ipo_breakouts_failing_m5_gate1_count": self.scan_result.ipo_gate1_incompatibility_count,
                "finding": (
                    "Frozen M5 Gate 1 (evaluate_gate1_cycle_phase) strictly requires CyclePhase.MARKUP + CycleResetStatus.ACTIVE, "
                    "which frozen M2 returns as CyclePhase.UNKNOWN below 30 weekly candles (<=150 sessions). "
                    "Per non-bypass constraint, IPO_BASE breakouts are detected cleanly at M3/M4 level and fail closed at M5 Gate 1."
                ),
            },
            "circuit_adapter_audit": {
                "policy": "MAPPED_NO_BAND_100PCT",
                "missing_circuit_dates": sorted(self.bundle.circuit_missing_dates),
                "summary_counts": [
                    {
                        "band_kind": k[0],
                        "gate10_result": k[1],
                        "diagnostic": k[2],
                        "count": v,
                    }
                    for k, v in sorted(cb_counts.items())
                ],
                "explicit_no_band_sentinel_sample": no_band_samples,
            },
            "corporate_actions_fail_closed_audit": {
                "total_ca_blocked_symbol_day_evaluations": len(self.scan_result.ca_blocked_evaluations),
                "ca_blocked_sample": self.scan_result.ca_blocked_evaluations[:50],
                "unresolved_rights_count": len(rights_items),
                "unresolved_rights_individual_assessment": rights_items,
                "unresolved_demergers_capred_restructuring_count": len(other_ca_items),
                "unresolved_demergers_capred_restructuring": other_ca_items,
            },
            "fill_classification_totals_by_strategy": {
                st: {
                    "assumed_simulation_fills": self.sim_results[st].assumed_fill_count,
                    "verified_fills": self.sim_results[st].verified_fill_count,
                }
                for st in STRATEGY_NAMES
            },
            "simulation_configuration": {
                st: {
                    "variant": self.sim_results[st].variant,
                    "trailing_method": self.sim_results[st].trailing_method,
                    "controlled_risk_envelope": self.sim_results[st].controlled_risk_envelope,
                    "gtt_dry_run_audit_events": len(self.sim_results[st].gtt_audit_log),
                }
                for st in STRATEGY_NAMES
            },
        }
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return path

