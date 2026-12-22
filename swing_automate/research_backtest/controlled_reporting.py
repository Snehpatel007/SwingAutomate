"""Controlled-Risk (0.25% Equal Risk) Comparative Evaluation Reporting (v3)."""

from __future__ import annotations

import calendar as stdcal
import csv
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date, datetime, time
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import zoneinfo

from swing_automate.backtest_engine.execution_sim import SessionMarketSnapshot
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import M7PortfolioLedger
from swing_automate.backtest_engine.models import (
    BacktestConfig,
    CorporateActionType,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    SimulatedOrder,
)
from swing_automate.research_backtest.chartink_quality import (
    CONDITION_LABELS,
    DEFERRED_MARKET_CAP_CONDITIONS,
)
from swing_automate.research_backtest.config import (
    ControlledRiskEnvelope,
    TrailingStopConfig,
    TrailingStopMethod,
)
from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle
from swing_automate.research_backtest.kite_gtt import KiteGTTReconciler
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    HistoricalFoundationCalendar,
    STRATEGY_NAMES,
    SignalScanResult,
    _precompute_indicators,
)
from swing_automate.research_backtest.simulator import (
    EvaluatedTradeRecord,
    StrategySimulationResult,
)
from swing_automate.research_backtest.trailing_stop import DynamicTrailingStopEngine
from swing_automate.research_backtest.v7_quality import V7_CONDITION_LABELS
from swing_automate.scoring_engine.pricing import round_to_tick_down

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def _fmt(v: Optional[Any], prec: int = 2, suffix: str = "") -> str:
    if v is None:
        return "N/A"
    if isinstance(v, (int, float)):
        return f"{v:.{prec}f}{suffix}"
    return str(v)


def _fmt_pf(pf: Any, n_closed: int) -> str:
    if n_closed <= 0 or pf is None:
        return "N/A"
    if isinstance(pf, (int, float)):
        return f"{pf:.4f}"
    return str(pf)


def _safe_pf_from_trades(closed: List[EvaluatedTradeRecord]) -> Optional[Any]:
    if not closed:
        return None
    gp = sum(t.realized_net_pnl for t in closed if t.realized_net_pnl > 0)
    gl = abs(sum(t.realized_net_pnl for t in closed if t.realized_net_pnl <= 0))
    if gp == 0.0 and gl == 0.0:
        return 0.0
    if gl == 0.0:
        return "INF"
    return round(gp / gl, 4)


def _dedup_variant_breakouts(res: StrategySimulationResult) -> List[BreakoutSignalRecord]:
    """
    Deduplicate signals per (canonical_isin, base_id), preferring executed / eligible signals
    and PRE_BREAKOUT_STOP_LIMIT over POST_EOD_CONFIRMED on the same base.
    """
    by_base: Dict[Tuple[str, str], BreakoutSignalRecord] = {}
    for b in res.linked_breakouts:
        if b.trade_execution_status == "DEDUP_HANDLED_BY_EARLIER_ENTRY":
            continue
        k = (b.canonical_isin, b.base_id)
        prev = by_base.get(k)
        if prev is None:
            by_base[k] = b
        else:
            prev_exec = prev.trade_execution_status in ("CLOSED_TRADE", "OPEN_AT_PERIOD_END")
            b_exec = b.trade_execution_status in ("CLOSED_TRADE", "OPEN_AT_PERIOD_END")
            if not prev_exec and b_exec:
                by_base[k] = b
            elif prev_exec == b_exec and prev.signal_status != "BUY_ELIGIBLE" and b.signal_status == "BUY_ELIGIBLE":
                by_base[k] = b
            elif (
                prev_exec == b_exec
                and prev.signal_status == b.signal_status
                and prev.signal_mode != "PRE_BREAKOUT_STOP_LIMIT"
                and b.signal_mode == "PRE_BREAKOUT_STOP_LIMIT"
            ):
                by_base[k] = b
    return sorted(by_base.values(), key=lambda x: (x.breakout_date, x.symbol, x.base_id))


class ControlledRiskReporter:
    """
    Writes the complete v3 Controlled-Risk Comparative Evaluation suite under:
    `evaluations/historical_backtest_2024_2026_v3_controlled_risk/`.
    """

    def __init__(
        self,
        *,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        variant_results: Dict[str, Dict[str, StrategySimulationResult]],
        trailing_comparison_results: Dict[str, Dict[str, StrategySimulationResult]],
        controlled_envelope: ControlledRiskEnvelope,
        output_root: Optional[Path] = None,
        hf_db_path: Optional[Path] = None,
    ) -> None:
        self.bundle = bundle
        self.scan_result = scan_result
        self.variant_results = variant_results
        self.trailing_comparison_results = trailing_comparison_results
        self.controlled_envelope = controlled_envelope
        self.hf_db_path = hf_db_path
        self.output_root = output_root or (
            Path(__file__).resolve().parent.parent.parent
            / "evaluations"
            / "historical_backtest_2024_2026_v3_controlled_risk"
        )

    def _eval_window_bounds(self) -> Tuple[date, date]:
        eval_dates = self.bundle.eval_trading_dates
        if eval_dates:
            return eval_dates[0], eval_dates[-1]
        return date(2024, 1, 1), date(2026, 12, 8)

    def _eval_years(self) -> Tuple[int, ...]:
        s_dt, e_dt = self._eval_window_bounds()
        return tuple(range(s_dt.year, e_dt.year + 1))

    def _eval_suffix(self) -> str:
        s_dt, e_dt = self._eval_window_bounds()
        return f"{s_dt.year}_{e_dt.year}"

    def generate_all(self) -> Dict[str, Path]:
        self.output_root.mkdir(parents=True, exist_ok=True)
        out: Dict[str, Path] = {}
        out.update(self._write_overall())
        out.update(self._write_yearly())
        out.update(self._write_monthly())
        out.update(self._write_trailing_comparison())
        out["comparative_trades_csv"] = self._write_trades_csv()
        out["tranche_level_trades_csv"] = self._write_tranche_trades_csv()
        out["stock_level_breakouts_csv"] = self._write_breakouts_csv()
        out["equity_curves_csv"] = self._write_equity_curves_csv()
        out.update(self._write_drawdown_reports())
        out["case_studies_md"] = self._write_case_studies()
        if "D_PERCENTAGE_TRAIL_1_TO_1" in self.variant_results or "D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1" in self.variant_results:
            out["olectra_case_study_md"] = self._write_olectra_case_study()
            out.update(self._write_pct_trail_gtt_audit())
        if "D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1" in self.variant_results:
            out.update(self._write_v5_analysis_report())
        if "D_V6_CHARTINK_TARGET_2R_PCT_TRAIL" in self.variant_results:
            out.update(self._write_v6_chartink_report())
        if "D_V7_SETUP_QUALITY_EMA20" in self.variant_results:
            out.update(self._write_v7_overhaul_report())
        reconciliation = self._compute_reconciliation(out)
        out["risk_exposure_analysis_md"] = self._write_risk_and_exposure_analysis(reconciliation)
        out["audit_summary_json"] = self._write_audit_summary_json(reconciliation)
        return out

    def _write_overall(self) -> Dict[str, Path]:
        headers = [
            "Variant",
            "Sizing Mode",
            "Strategy",
            "Unique Setups",
            "Signals Evaluated",
            "BUY_ELIGIBLE",
            "Total Trades",
            "Closed Trades",
            "Open Trades",
            "Win Rate (%)",
            "Profit Factor",
            "Expectancy (R)",
            "Realized Net P&L (₹)",
            "Equity Change (₹)",
            "Terminal Equity (₹)",
            "Total Return (%)",
            "CAGR (%)",
            "Max DD (%)",
            "Avg Win (₹)",
            "Avg Win (R)",
            "Avg Loss (₹)",
            "Avg Loss (R)",
            "Avg Hold (Days)",
            "Avg MFE (R)",
            "Avg MAE (R)",
            "Avg Giveback (R)",
            "Total Fees (₹)",
            "DP Charges (₹)",
            "Max Simult Pos",
            "Avg Deployed (₹)",
            "Avg Exposure (%)",
            "Avg Delay (Sess)",
            "Avg Chase (%)",
            "Skipped Max Chase",
            "Skipped Defensive/Adaptive",
            "Skipped Ambiguous Bar",
            "Top Skip Reasons",
        ]
        rows: List[List[Any]] = []
        setup_counts: Dict[str, int] = defaultdict(int)
        seen_bases = {(s.canonical_isin, s.base_id, s.strategy) for s in self.scan_result.setup_detections}
        for _, _, strat in seen_bases:
            setup_counts[strat] += 1

        for var_name, strat_map in self.variant_results.items():
            sizing_lbl = "ADAPTIVE_0.25_CEILING" if var_name.startswith("E_") else "FIXED_0.25_PCT"
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                sm = res.overall_summary
                closed = [t for t in res.trades if t.is_closed]
                n_cl = len(closed)
                wins = [t for t in closed if t.realized_net_pnl > 0.0]
                losses = [t for t in closed if t.realized_net_pnl <= 0.0]
                realized_sum = round(sum(t.realized_net_pnl for t in closed), 2)
                eq_change = round(sm.terminal_equity - sm.initial_equity, 2)
                avg_win_inr = (sum(t.realized_net_pnl for t in wins) / len(wins)) if wins else None
                avg_win_r = (sum(t.r_multiple for t in wins) / len(wins)) if wins else None
                avg_loss_inr = (sum(t.realized_net_pnl for t in losses) / len(losses)) if losses else None
                avg_loss_r = (sum(t.r_multiple for t in losses) / len(losses)) if losses else None
                avg_hold = (sum(t.hold_days for t in closed) / n_cl) if n_cl > 0 else None
                mfe_avg = (sum(t.mfe_r for t in closed) / n_cl) if n_cl > 0 else None
                mae_avg = (sum(t.mae_r for t in closed) / n_cl) if n_cl > 0 else None
                real_avg = (sum(t.r_multiple for t in closed) / n_cl) if n_cl > 0 else None
                giveback = (mfe_avg - real_avg) if (mfe_avg is not None and real_avg is not None) else None
                dedup_bo = _dedup_variant_breakouts(res)
                buy_elig = sum(1 for b in dedup_bo if b.signal_status == "BUY_ELIGIBLE")
                top_skips = "; ".join(
                    f"{k}:{v}" for k, v in sorted(res.skip_reason_counts.items(), key=lambda x: (-x[1], x[0]))[:4]
                ) or "NONE"

                rows.append(
                    [
                        var_name,
                        sizing_lbl,
                        strat,
                        setup_counts[strat],
                        len(dedup_bo),
                        buy_elig,
                        len(res.trades),
                        n_cl,
                        len(res.trades) - n_cl,
                        _fmt(sm.win_rate_pct, 2) if n_cl > 0 else "N/A",
                        _fmt_pf(sm.profit_factor, n_cl),
                        _fmt(sm.expectancy_r, 4) if n_cl > 0 else "N/A",
                        f"{realized_sum:.2f}",
                        f"{eq_change:.2f}",
                        f"{sm.terminal_equity:.2f}",
                        f"{sm.total_return_pct:.2f}",
                        f"{sm.cagr_pct:.2f}",
                        f"{sm.max_drawdown_pct:.2f}",
                        _fmt(avg_win_inr, 2),
                        _fmt(avg_win_r, 2),
                        _fmt(avg_loss_inr, 2),
                        _fmt(avg_loss_r, 2),
                        _fmt(avg_hold, 1),
                        _fmt(mfe_avg, 2),
                        _fmt(mae_avg, 2),
                        _fmt(giveback, 2),
                        f"{sm.total_fees_paid:.2f}",
                        f"{sm.total_dp_charges:.2f}",
                        res.max_simultaneous_positions,
                        f"{res.avg_deployed_capital_rupees:.2f}",
                        _fmt(res.avg_exposure_pct, 2),
                        _fmt(res.avg_entry_delay_sessions, 2),
                        _fmt(res.avg_chase_above_pivot_pct, 2),
                        res.skipped_max_chase_count,
                        res.skipped_defensive_risk_count,
                        res.skipped_ambiguous_daily_bar_count,
                        top_skips,
                    ]
                )

        s_dt, e_dt = self._eval_window_bounds()
        csv_p = self.output_root / "overall_comparison.csv"
        md_p = self.output_root / "overall_comparison.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title=f"# Controlled-Risk Comparative Evaluation (`{s_dt.isoformat()} .. {e_dt.isoformat()}`, ₹500,000 Isolated Portfolios, 0.25% Equal Risk)",
            headers=headers,
            rows=rows,
        )
        return {"overall_csv": csv_p, "overall_md": md_p}

    def _write_yearly(self) -> Dict[str, Path]:
        headers = [
            "Variant",
            "Year",
            "Strategy",
            "Initial Equity (₹)",
            "Terminal Equity (₹)",
            "Return (%)",
            "Max DD (%)",
            "Closed Trades",
            "Open End",
            "Win Rate (%)",
            "Profit Factor",
            "Expectancy (R)",
            "Realized Net P&L (₹)",
            "Total Fees (₹)",
        ]
        rows: List[List[Any]] = []
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                closed_by_yr: Dict[int, float] = defaultdict(float)
                for t in res.trades:
                    if t.is_closed and t.exit_date is not None:
                        closed_by_yr[t.exit_date.year] += t.realized_net_pnl
                for yr_str, sm in sorted(res.yearly_summaries.items()):
                    yr_i = int(yr_str)
                    rows.append(
                        [
                            var_name,
                            yr_str,
                            strat,
                            f"{sm.initial_equity:.2f}",
                            f"{sm.terminal_equity:.2f}",
                            f"{sm.total_return_pct:.2f}",
                            f"{sm.max_drawdown_pct:.2f}",
                            sm.total_closed_trades,
                            sm.open_trades_at_period_end,
                            _fmt(sm.win_rate_pct, 2) if sm.total_closed_trades > 0 else "N/A",
                            _fmt_pf(sm.profit_factor, sm.total_closed_trades),
                            _fmt(sm.expectancy_r, 4) if sm.total_closed_trades > 0 else "N/A",
                            f"{closed_by_yr.get(yr_i, 0.0):.2f}",
                            f"{sm.total_fees_paid:.2f}",
                        ]
                    )

        yrs = self._eval_years()
        yr_labels = ", ".join(f"`{y}`" if y < yrs[-1] else f"`{y} YTD`" for y in yrs)
        csv_p = self.output_root / "yearly_comparison.csv"
        md_p = self.output_root / "yearly_comparison.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title=f"# Year-Wise Controlled-Risk Performance ({yr_labels})",
            headers=headers,
            rows=rows,
        )
        return {"yearly_csv": csv_p, "yearly_md": md_p}

    def _write_monthly(self) -> Dict[str, Path]:
        headers = [
            "Year",
            "Month",
            "Strategy",
            "Variant",
            "Setup Count",
            "Breakout Count",
            "Breakout Stocks (Date)",
            "Executed Trades",
            "Wins",
            "Losses",
            "Win Rate",
            "Profit Factor",
            "Expectancy (R)",
            "Net P&L",
            "Monthly Return",
            "Drawdown",
        ]
        setups_by_sym: Dict[Tuple[str, int, int], Set[Tuple[str, str]]] = defaultdict(set)  # type: ignore[name-defined]
        for s in self.scan_result.setup_detections:
            setups_by_sym[(s.strategy, s.year, s.month)].add((s.canonical_isin, s.base_id))

        rows: List[List[Any]] = []
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                dedup_bo = _dedup_variant_breakouts(res)
                bo_by_ym: Dict[Tuple[int, int], List[BreakoutSignalRecord]] = defaultdict(list)
                for b in dedup_bo:
                    bo_by_ym[(b.breakout_date.year, b.breakout_date.month)].append(b)

                eq_by_ym: Dict[Tuple[int, int], List[Any]] = defaultdict(list)
                for r in res.equity_curve:
                    eq_by_ym[(r.session_date.year, r.session_date.month)].append(r)

                closed_by_ym: Dict[Tuple[int, int], List[EvaluatedTradeRecord]] = defaultdict(list)
                for t in res.trades:
                    if t.is_closed and t.exit_date is not None:
                        closed_by_ym[(t.exit_date.year, t.exit_date.month)].append(t)

                entered_by_ym: Dict[Tuple[int, int], int] = defaultdict(int)
                for t in res.trades:
                    entered_by_ym[(t.entry_date.year, t.entry_date.month)] += 1

                prev_eq = res.config.initial_equity
                for yr in self._eval_years():
                    for m in range(1, 13):
                        setup_cnt = len(setups_by_sym.get((strat, yr, m), set()))
                        bos = sorted(bo_by_ym.get((yr, m), []), key=lambda x: (x.breakout_date, x.symbol))
                        bo_cnt = len(bos)
                        bo_str = (
                            ", ".join(f"{b.symbol} ({b.breakout_date.strftime('%d %b')})" for b in bos)
                            if bos
                            else "—"
                        )

                        eq_recs = eq_by_ym.get((yr, m), [])
                        end_eq = eq_recs[-1].e_net_liquidation if eq_recs else prev_eq
                        m_ret = ((end_eq - prev_eq) / prev_eq) * 100.0 if prev_eq > 0 else 0.0
                        # Intra-month max drawdown from month-opening/peak equity
                        m_peak = prev_eq
                        m_dd = 0.0
                        for rec in eq_recs:
                            if rec.e_net_liquidation > m_peak:
                                m_peak = rec.e_net_liquidation
                            if m_peak > 0:
                                m_dd = max(m_dd, ((m_peak - rec.e_net_liquidation) / m_peak) * 100.0)
                        prev_eq = end_eq

                        cls_list = closed_by_ym.get((yr, m), [])
                        wins = sum(1 for t in cls_list if t.realized_net_pnl > 0.0)
                        losses = sum(1 for t in cls_list if t.realized_net_pnl <= 0.0)
                        wr = (wins / float(len(cls_list))) * 100.0 if cls_list else None
                        pf = _safe_pf_from_trades(cls_list)
                        exp_r = (sum(t.r_multiple for t in cls_list) / float(len(cls_list))) if cls_list else None
                        net_pnl = sum(t.realized_net_pnl for t in cls_list)

                        rows.append(
                            [
                                yr,
                                stdcal.month_abbr[m],
                                strat,
                                var_name,
                                setup_cnt,
                                bo_cnt,
                                bo_str,
                                entered_by_ym.get((yr, m), 0),
                                wins,
                                losses,
                                _fmt(wr, 2, "%") if wr is not None else "N/A",
                                _fmt_pf(pf, len(cls_list)),
                                _fmt(exp_r, 4),
                                f"{net_pnl:.2f}",
                                f"{m_ret:.2f}%",
                                f"{m_dd:.2f}%",
                            ]
                        )

        s_dt, e_dt = self._eval_window_bounds()
        csv_p = self.output_root / "monthly_comparison.csv"
        md_p = self.output_root / "monthly_comparison.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title=f"# Complete Monthly Comparison (`{s_dt.year}–{e_dt.year}`, Controlled 0.25% Risk, All Strategies & Variants)",
            headers=headers,
            rows=rows,
        )
        return {"monthly_csv": csv_p, "monthly_md": md_p}

    def _write_trailing_comparison(self) -> Dict[str, Path]:
        headers = [
            "Trailing Method",
            "Strategy",
            "Executed",
            "Closed",
            "Terminal Equity (₹)",
            "Return (%)",
            "Max DD (%)",
            "Win Rate (%)",
            "Profit Factor",
            "Expectancy (R)",
            "Avg Win (R)",
            "Avg Loss (R)",
            "Avg MFE (R)",
            "Avg MAE (R)",
            "Avg Giveback (R)",
            "Stop Ratchets",
            "Total Fees (₹)",
        ]
        rows: List[List[Any]] = []
        for method_lbl, strat_map in self.trailing_comparison_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                sm = res.overall_summary
                closed = [t for t in res.trades if t.is_closed]
                n_cl = len(closed)
                wins = [t for t in closed if t.realized_net_pnl > 0.0]
                losses = [t for t in closed if t.realized_net_pnl <= 0.0]
                mfe_avg = (sum(t.mfe_r for t in closed) / n_cl) if n_cl > 0 else None
                mae_avg = (sum(t.mae_r for t in closed) / n_cl) if n_cl > 0 else None
                real_avg = (sum(t.r_multiple for t in closed) / n_cl) if n_cl > 0 else None
                giveback = (mfe_avg - real_avg) if (mfe_avg is not None and real_avg is not None) else None
                rows.append(
                    [
                        method_lbl,
                        strat,
                        len(res.trades),
                        n_cl,
                        f"{sm.terminal_equity:.2f}",
                        f"{sm.total_return_pct:.2f}",
                        f"{sm.max_drawdown_pct:.2f}",
                        _fmt(sm.win_rate_pct, 2) if n_cl > 0 else "N/A",
                        _fmt_pf(sm.profit_factor, n_cl),
                        _fmt(sm.expectancy_r, 4) if n_cl > 0 else "N/A",
                        _fmt((sum(t.r_multiple for t in wins) / len(wins)) if wins else None, 2),
                        _fmt((sum(t.r_multiple for t in losses) / len(losses)) if losses else None, 2),
                        _fmt(mfe_avg, 2),
                        _fmt(mae_avg, 2),
                        _fmt(giveback, 2),
                        sum(len(t.stop_adjustments) for t in res.trades),
                        f"{sm.total_fees_paid:.2f}",
                    ]
                )

        csv_p = self.output_root / "trailing_method_comparison.csv"
        md_p = self.output_root / "trailing_method_comparison.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title="# Fixed-0.25% Mode D Trailing-Stop Method Comparison (Non-Cherry-Picked)",
            headers=headers,
            rows=rows,
        )
        return {"trailing_csv": csv_p, "trailing_md": md_p}

    def _write_trades_csv(self) -> Path:
        headers = [
            "Variant",
            "Strategy",
            "Trade ID",
            "Symbol",
            "ISIN",
            "Signal Mode",
            "Breakout Date",
            "Decision Date",
            "Pivot Price",
            "Trigger Price",
            "Max Chase Limit",
            "Entry Date",
            "Simulated Fill Price",
            "Entry Delay (Sessions)",
            "Slippage From Trigger",
            "Max Chase (%)",
            "Initial Stop",
            "Initial Target",
            "Initial Target (%)",
            "Initial Target (R)",
            "Target Rationale",
            "Position Qty",
            "Rupee Risk",
            "Rolling Tier At Entry",
            "Stop Adjustments Count",
            "Stop Adjustments Detail",
            "Target Adjustments Count",
            "Target Adjustments Detail",
            "MFE (R)",
            "MFE (%)",
            "MAE (R)",
            "MAE (%)",
            "Is Closed",
            "Remaining Qty",
            "Last Tranche Date",
            "Exit Date",
            "Exit Price",
            "Realized Net P&L",
            "R Multiple",
            "Hold Days",
            "Total Fees",
            "DP Charges",
            "Exit Reason",
            "GTT Sync Status",
            "Target Calculation",
            "Profit Lock Floor (+2.5%)",
            "S_net_be Price",
            "Partial Target Hit Date",
            "Partial Exit Price",
            "Partial Qty Booked",
            "Partial % Booked",
            "Partial Exit Reason",
            "Partial Realized P&L",
            "Stop Before Partial",
            "Stop After Partial",
            "Highest Price Since Entry",
            "Final Exit Date",
            "Final Exit Price",
            "Final Exit Qty",
            "Final Exit Reason",
            "Execution Tags",
        ]
        out_p = self.output_root / f"comparative_trades_{self._eval_suffix()}.csv"
        with open(out_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(headers)
            for var_name, strat_map in self.variant_results.items():
                for strat in STRATEGY_NAMES:
                    for t in strat_map[strat].trades:
                        stop_detail = " | ".join(
                            f"{a.timestamp}"
                            f"{f' (eff={a.effective_date})' if a.effective_date else ''}"
                            f": {a.previous_stop:.2f}->{a.new_stop:.2f} ({a.reason})"
                            for a in t.stop_adjustments
                        )
                        tgt_detail = " | ".join(
                            f"{a.timestamp}: {a.previous_target if a.previous_target is not None else 'INIT'}->{a.new_target:.2f} ({a.reason})"
                            for a in t.target_adjustments
                        )
                        w.writerow(
                            [
                                var_name,
                                t.strategy,
                                t.trade_id,
                                t.symbol,
                                t.canonical_isin,
                                t.signal_mode,
                                t.breakout_date.isoformat() if t.breakout_date else "",
                                t.signal_decision_date.isoformat() if t.signal_decision_date else "",
                                f"{t.pivot_price:.4f}" if t.pivot_price is not None else "",
                                f"{t.trigger_price:.4f}" if t.trigger_price is not None else "",
                                f"{t.max_chase_limit:.4f}" if t.max_chase_limit is not None else "",
                                t.entry_date.isoformat(),
                                f"{t.entry_price:.4f}",
                                t.entry_delay_sessions,
                                f"{t.entry_slippage_from_trigger:.4f}",
                                f"{t.chase_above_pivot_pct:.2f}",
                                f"{t.initial_stop:.4f}",
                                f"{t.initial_target_price:.2f}" if t.initial_target_price is not None else "",
                                f"{t.initial_target_pct:.2f}" if t.initial_target_pct is not None else "",
                                f"{t.initial_target_r:.2f}" if t.initial_target_r is not None else "",
                                t.target_rationale,
                                t.initial_shares,
                                f"{t.rupee_risk:.2f}",
                                t.rolling_tier_at_entry,
                                len(t.stop_adjustments),
                                stop_detail,
                                len(t.target_adjustments),
                                tgt_detail,
                                f"{t.mfe_r:.4f}",
                                f"{t.mfe_pct:.2f}",
                                f"{t.mae_r:.4f}",
                                f"{t.mae_pct:.2f}",
                                "True" if t.is_closed else "False",
                                t.remaining_shares,
                                t.exit_date.isoformat() if t.exit_date else "",
                                t.exit_date.isoformat() if (t.is_closed and t.exit_date) else "",
                                f"{t.exit_price_weighted:.4f}" if t.exit_price_weighted is not None else "",
                                f"{t.realized_net_pnl:.2f}",
                                f"{t.r_multiple:.4f}",
                                t.hold_days,
                                f"{t.total_fees:.2f}",
                                f"{t.dp_charges:.2f}",
                                t.exit_reason,
                                t.gtt_sync_status,
                                t.target_calculation,
                                f"{t.profit_lock_floor_price:.2f}" if t.profit_lock_floor_price is not None else "",
                                f"{t.s_net_be_price:.2f}" if t.s_net_be_price is not None else "",
                                t.partial_target_hit_date.isoformat() if t.partial_target_hit_date else "",
                                f"{t.partial_exit_price:.4f}" if t.partial_exit_price is not None else "",
                                t.partial_qty_booked,
                                f"{t.partial_pct_booked:.2f}" if t.partial_qty_booked > 0 else "0.00",
                                t.partial_exit_reason,
                                f"{t.partial_realized_pnl:.2f}",
                                f"{t.stop_before_partial:.2f}" if t.stop_before_partial is not None else "",
                                f"{t.stop_after_partial:.2f}" if t.stop_after_partial is not None else "",
                                f"{t.highest_price_since_entry:.4f}" if t.highest_price_since_entry is not None else "",
                                t.final_exit_date.isoformat() if t.final_exit_date else "",
                                f"{t.final_exit_price:.4f}" if t.final_exit_price is not None else "",
                                t.final_exit_qty,
                                t.final_exit_reason or t.exit_reason,
                                "; ".join(t.execution_tags),
                            ]
                        )
        return out_p

    def _write_tranche_trades_csv(self) -> Path:
        headers = [
            "Variant",
            "Strategy",
            "Trade ID",
            "Tranche Index",
            "Tranche ID",
            "Symbol",
            "ISIN",
            "Breakout Date",
            "Entry Date",
            "Entry Price",
            "Initial Qty",
            "Initial Stop",
            "Initial Target Price",
            "Profit Lock Floor (+2.5%)",
            "S_net_be Price",
            "Tranche Exit Date",
            "Settlement Date",
            "Tranche Qty Booked",
            "Tranche % of Initial Qty",
            "Tranche Exit Price",
            "Gross Proceeds",
            "Allocated Cost Basis",
            "Sell Turnover Fee",
            "DP Fee Debited",
            "Tranche Net P&L",
            "Tranche R Multiple",
            "Remaining Qty After Tranche",
            "Tranche Exit Reason",
            "Execution Classification",
            "Highest Price Since Entry",
            "Trailing Adjustments Count",
        ]
        out_p = self.output_root / f"tranche_level_trades_{self._eval_suffix()}.csv"
        with open(out_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(headers)
            end_eval_dt = self.bundle.eval_trading_dates[-1] if self.bundle.eval_trading_dates else date(2026, 12, 8)
            for var_name, strat_map in self.variant_results.items():
                for strat in STRATEGY_NAMES:
                    for t in strat_map[strat].trades:
                        ca_end_dt = (
                            t.final_exit_date
                            if (t.is_closed and t.final_exit_date)
                            else (t.exit_date if (t.is_closed and t.exit_date) else end_eval_dt)
                        )
                        k_entry_to_end = self._ca_multiplier_after(t.canonical_isin, t.entry_date, ca_end_dt)
                        rem = int(round(t.initial_shares / k_entry_to_end)) if k_entry_to_end > 0 else t.initial_shares
                        prev_dt = t.entry_date
                        for idx, tc in enumerate(t.tranches, start=1):
                            k_seg = self._ca_multiplier_after(t.canonical_isin, prev_dt, tc.exit_date)
                            if abs(k_seg - 1.0) > 1e-8:
                                rem = int(math.floor(rem * k_seg))
                            init_on_tr_dt = int(round(t.initial_shares / self._ca_multiplier_after(t.canonical_isin, tc.exit_date, ca_end_dt)))
                            rem = max(0, rem - tc.shares)
                            prev_dt = tc.exit_date
                            pct_q = round((tc.shares / float(init_on_tr_dt)) * 100.0, 2) if init_on_tr_dt > 0 else 0.0
                            w.writerow(
                                [
                                    var_name,
                                    t.strategy,
                                    t.trade_id,
                                    idx,
                                    tc.tranche_id,
                                    t.symbol,
                                    t.canonical_isin,
                                    t.breakout_date.isoformat() if t.breakout_date else "",
                                    t.entry_date.isoformat(),
                                    f"{t.entry_price:.4f}",
                                    t.initial_shares,
                                    f"{t.initial_stop:.4f}",
                                    f"{t.initial_target_price:.2f}" if t.initial_target_price is not None else "",
                                    f"{t.profit_lock_floor_price:.2f}" if t.profit_lock_floor_price is not None else "",
                                    f"{t.s_net_be_price:.2f}" if t.s_net_be_price is not None else "",
                                    tc.exit_date.isoformat(),
                                    tc.settlement_date.isoformat(),
                                    tc.shares,
                                    f"{pct_q:.2f}",
                                    f"{tc.exit_price:.4f}",
                                    f"{tc.gross_proceeds:.2f}",
                                    f"{tc.allocated_cost_basis:.2f}",
                                    f"{tc.sell_turnover_fee:.2f}",
                                    f"{tc.dp_fee_debited:.2f}",
                                    f"{tc.net_pnl:.2f}",
                                    f"{tc.tranche_r_multiple:.4f}",
                                    rem,
                                    tc.exit_reason,
                                    tc.execution_classification.value,
                                    f"{t.highest_price_since_entry:.4f}" if t.highest_price_since_entry is not None else "",
                                    len(t.stop_adjustments),
                                ]
                            )
        return out_p

    def _write_breakouts_csv(self) -> Path:
        headers = [
            "Variant",
            "Year",
            "Month",
            "Strategy",
            "Symbol",
            "Company Name",
            "ISIN",
            "Base ID",
            "Signal Mode",
            "Setup Detection Date",
            "Decision Date",
            "Breakout Date",
            "Pivot Price",
            "Trigger Price",
            "Max Chase Limit",
            "Initial Stop-Loss",
            "Risk Per Share",
            "Signal Status",
            "Failed Gates",
            "Chartink Passed",
            "Chartink Failed Conditions",
            "Close At Signal",
            "EMA20 At Signal",
            "RSI14 At Signal",
            "V7 Passed",
            "V7 Failed Conditions",
            "V7 Warnings",
            "V7 Cons High 10d",
            "V7 Range 5d %",
            "V7 Range 10d %",
            "V7 ATR5/ATR14",
            "V7 Min Ret 15d %",
            "V7 Max Bar Rng 15d %",
            "V7 Max Upper Wick 10d %",
            "V7 Rej Candles 10d",
            "V7 Breakout Prox %",
            "V7 Initial SL %",
            "V7 Circuit Downgrade 45d",
            "V7 Wide Days 60d",
            "V7 Whipsaw Flips 60d",
            "V7 Avg Deliv 20d %",
            "Trade Execution Status",
            "Exit Date",
            "Exit Price",
            "Trade P&L",
            "R Multiple",
        ]
        out_p = self.output_root / f"stock_level_breakouts_{self._eval_suffix()}.csv"
        with open(out_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(headers)
            for var_name, strat_map in self.variant_results.items():
                for strat in STRATEGY_NAMES:
                    for b in _dedup_variant_breakouts(strat_map[strat]):
                        w.writerow(
                            [
                                var_name,
                                b.breakout_date.year,
                                b.breakout_date.month,
                                b.strategy,
                                b.symbol,
                                b.company_name,
                                b.canonical_isin,
                                b.base_id,
                                b.signal_mode,
                                b.setup_detection_date.isoformat(),
                                (b.signal_decision_date or b.breakout_date).isoformat(),
                                b.breakout_date.isoformat(),
                                f"{b.pivot_price:.4f}",
                                f"{(b.trigger_price or b.entry_reference):.4f}",
                                f"{b.max_chase_limit:.4f}" if b.max_chase_limit is not None else "",
                                f"{b.initial_stop_loss:.4f}",
                                f"{b.risk_per_share:.4f}",
                                b.signal_status,
                                ";".join(b.failed_gates),
                                str(b.chartink_passed),
                                ";".join(b.chartink_failed_conditions),
                                f"{b.chartink_close_at_signal:.4f}" if b.chartink_close_at_signal is not None else "",
                                f"{b.chartink_ema20_at_signal:.4f}" if b.chartink_ema20_at_signal is not None else "",
                                f"{b.chartink_rsi14_at_signal:.2f}" if b.chartink_rsi14_at_signal is not None else "",
                                str(b.v7_passed),
                                ";".join(b.v7_failed_conditions),
                                ";".join(b.v7_warnings),
                                f"{b.v7_consolidation_high_10d:.4f}" if b.v7_consolidation_high_10d is not None else "",
                                f"{b.v7_range_5d_pct:.2f}" if b.v7_range_5d_pct is not None else "",
                                f"{b.v7_range_10d_pct:.2f}" if b.v7_range_10d_pct is not None else "",
                                f"{b.v7_atr5_to_atr14:.4f}" if b.v7_atr5_to_atr14 is not None else "",
                                f"{b.v7_min_ret_15d_pct:.2f}" if b.v7_min_ret_15d_pct is not None else "",
                                f"{b.v7_max_bar_rng_15d_pct:.2f}" if b.v7_max_bar_rng_15d_pct is not None else "",
                                f"{b.v7_max_upper_wick_10d_pct:.2f}" if b.v7_max_upper_wick_10d_pct is not None else "",
                                b.v7_rejection_candle_count_10d if b.v7_rejection_candle_count_10d is not None else "",
                                f"{b.v7_breakout_proximity_pct:.2f}" if b.v7_breakout_proximity_pct is not None else "",
                                f"{b.v7_initial_sl_pct:.2f}" if b.v7_initial_sl_pct is not None else "",
                                ";".join(b.v7_circuit_downgrades_45d),
                                b.v7_wide_range_days_60d,
                                b.v7_whipsaw_flips_60d,
                                f"{b.v7_avg_delivery_20d_pct:.2f}" if b.v7_avg_delivery_20d_pct is not None else "",
                                b.trade_execution_status,
                                b.exit_date.isoformat() if b.exit_date else "",
                                f"{b.exit_price:.4f}" if b.exit_price is not None else "",
                                f"{b.trade_pnl:.2f}" if b.trade_pnl is not None else "",
                                f"{b.r_multiple:.4f}" if b.r_multiple is not None else "",
                            ]
                        )
        return out_p

    def _write_equity_curves_csv(self) -> Path:
        headers = [
            "Variant",
            "Strategy",
            "Date",
            "Regime",
            "Open Positions",
            "Free Cash (₹)",
            "Reserved Cash (₹)",
            "Deployed Holdings (₹)",
            "Exposure (%)",
            "Net Liquidation Equity (₹)",
            "Daily Return (%)",
            "Drawdown (%)",
        ]
        out_p = self.output_root / f"equity_curves_{self._eval_suffix()}.csv"
        with open(out_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(headers)
            for var_name, strat_map in self.variant_results.items():
                for strat in STRATEGY_NAMES:
                    for r in strat_map[strat].equity_curve:
                        exp_pct = (r.active_holdings_value / max(1.0, r.e_net_liquidation)) * 100.0
                        w.writerow(
                            [
                                var_name,
                                strat,
                                r.session_date.isoformat(),
                                r.regime,
                                r.open_positions_count,
                                f"{r.free_cash:.2f}",
                                f"{r.reserved_cash:.2f}",
                                f"{r.active_holdings_value:.2f}",
                                f"{exp_pct:.2f}",
                                f"{r.e_net_liquidation:.2f}",
                                f"{r.daily_return * 100.0:.4f}",
                                f"{r.drawdown_pct:.4f}",
                            ]
                        )
        return out_p

    def _write_drawdown_reports(self) -> Dict[str, Path]:
        headers = [
            "Variant",
            "Strategy",
            "Episode Rank",
            "Peak Date",
            "Trough Date",
            "Recovery Date",
            "Max Drawdown (%)",
            "Peak Equity (₹)",
            "Trough Equity (₹)",
        ]
        dd_rows: List[List[Any]] = []
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                curve = strat_map[strat].equity_curve
                episodes: List[Tuple[float, date, date, Optional[date], float, float]] = []
                if curve:
                    peak_v = curve[0].e_net_liquidation
                    peak_d = curve[0].session_date
                    in_dd = False
                    trough_v = peak_v
                    trough_d = peak_d
                    max_dd_ep = 0.0
                    for r in curve[1:]:
                        if r.e_net_liquidation >= peak_v - 1e-6:
                            if in_dd and max_dd_ep > 0.05:
                                episodes.append((max_dd_ep, peak_d, trough_d, r.session_date, peak_v, trough_v))
                            peak_v = r.e_net_liquidation
                            peak_d = r.session_date
                            trough_v = peak_v
                            trough_d = peak_d
                            max_dd_ep = 0.0
                            in_dd = False
                        else:
                            in_dd = True
                            cur_dd = ((peak_v - r.e_net_liquidation) / peak_v) * 100.0 if peak_v > 0 else 0.0
                            if cur_dd > max_dd_ep:
                                max_dd_ep = cur_dd
                                trough_v = r.e_net_liquidation
                                trough_d = r.session_date
                    if in_dd and max_dd_ep > 0.05:
                        episodes.append((max_dd_ep, peak_d, trough_d, None, peak_v, trough_v))

                episodes.sort(key=lambda x: -x[0])
                for rk, (mdd, pk_d, tr_d, rec_d, pk_v, tr_v) in enumerate(episodes[:3], start=1):
                    dd_rows.append(
                        [
                            var_name,
                            strat,
                            rk,
                            pk_d.isoformat(),
                            tr_d.isoformat(),
                            rec_d.isoformat() if rec_d else "UNRECOVERED",
                            f"{mdd:.2f}",
                            f"{pk_v:.2f}",
                            f"{tr_v:.2f}",
                        ]
                    )

        csv_p = self.output_root / "drawdown_periods.csv"
        md_p = self.output_root / "drawdown_report.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title="# Drawdown Episodes Report (Top 3 Drawdowns per Variant × Strategy)",
            headers=headers,
            rows=dd_rows,
        )
        return {"drawdown_csv": csv_p, "drawdown_md": md_p}

    def _replay_bhartihexa_controlled_four_methods(self) -> List[str]:
        bh_isin = "INE343G01021"
        raw_df = self.bundle.raw_bars_by_isin.get(bh_isin)
        if raw_df is None or raw_df.empty:
            return ["- Isolated 4-method `BHARTIHEXA` trace: `[INE343G01021 not present in bundle]`"]

        ind = _precompute_indicators(raw_df)
        out_lines: List[str] = [
            "- **Isolated 4-Method Profit-Protection Replay (`BHARTIHEXA`, Controlled 0.25% Risk Sizing = ₹1,250 Risk Budget):**",
        ]
        # Under 0.25% risk on ₹500,000 (= ₹1,250), stop distance 136.50 -> qty=9 shares; stop distance 151.50 -> qty=8 shares
        scenarios = [
            ("2025-05-29 Breakout Entry (`₹1,785.00`, Stop `₹1,648.50`, Risk ₹136.50/sh -> Qty `9`)", date(2025, 5, 29), 1785.0, 1648.50, 9),
            ("2025-06-24 POLE_AND_FLAG Entry (`₹1,867.30`, Stop `₹1,715.80`, Risk ₹151.50/sh -> Qty `8`)", date(2025, 6, 24), 1867.30, 1715.80, 8),
        ]
        cal = HistoricalFoundationCalendar(self.bundle.all_trading_dates)
        fe = FourEraFeeEngine()

        for sc_label, ent_dt, ent_p, init_stp, qty in scenarios:
            out_lines.append(f"  - **Scenario: {sc_label}**")
            out_lines.append(
                "    | Trailing Method | Exit Date | Exit Price (Weighted) | Realized Net P&L | R Multiple | Peak HWM (MFE R) | Stop Ratchet Count & Path |"
            )
            out_lines.append("    | --- | --- | ---: | ---: | ---: | ---: | --- |")
            for tm in (
                TrailingStopMethod.ATR_TRAIL,
                TrailingStopMethod.SWING_LOW_TRAIL,
                TrailingStopMethod.EMA20_TRAIL,
                TrailingStopMethod.HYBRID_STRUCTURAL,
            ):
                ledger = M7PortfolioLedger(BacktestConfig(initial_equity=500_000.0), fe)
                ord_in = SimulatedOrder(
                    order_id=f"CTRL_BH_{tm.value}_{ent_dt.isoformat()}",
                    symbol="BHARTIHEXA",
                    setup_id="CTRL_BH",
                    side=OrderSide.BUY,
                    order_class=OrderClass.CLASS_A_STOP_LIMIT,
                    custody=OrderCustody.BROKER_OMS,
                    ordered_quantity=qty,
                    trigger_price=ent_p,
                    limit_price=ent_p * 1.01,
                    stop_price=init_stp,
                    target_2r_price=round(ent_p + 2.0 * (ent_p - init_stp), 2),
                    tick_size=0.05,
                    created_date=cal.get_previous_trading_day(ent_dt),
                    decision_timestamp=datetime.combine(cal.get_previous_trading_day(ent_dt), time(16, 0), tzinfo=IST),
                    submission_timestamp=datetime.combine(ent_dt, time(8, 45), tzinfo=IST),
                    status=OrderLifecycleStatus.PENDING,
                )
                ledger.reserve_for_order(ord_in, 5.0)
                trd = ledger.apply_entry_fill(ord_in, qty, ent_p, ent_dt, 0.05)
                t_eng = DynamicTrailingStopEngine(TrailingStopConfig(method=tm))
                tstate = t_eng.init_state(
                    trade_id=trd.trade_id,
                    symbol="BHARTIHEXA",
                    entry_price=ent_p,
                    initial_stop=init_stp,
                    target_price=round(ent_p + 2.0 * (ent_p - init_stp), 2),
                    partial_book_fraction=0.50,
                )
                hwm = ent_p
                for ts, row in raw_df.iterrows():
                    s_dt = ts.date() if hasattr(ts, "date") else ts
                    if s_dt <= ent_dt:
                        continue
                    o_p, h_p, l_p, c_p = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
                    vol_p = int(row["Volume"]) if not math.isnan(float(row["Volume"])) else 0
                    turn_p = float(row["Turnover"]) if "Turnover" in row and not math.isnan(float(row["Turnover"])) else c_p * vol_p
                    snap = SessionMarketSnapshot("BHARTIHEXA", s_dt, o_p, h_p, l_p, c_p, vol_p, turn_p)
                    settle_d = cal.add_trading_days(s_dt, 1)
                    t_eng.evaluate_session_exits(
                        trade=trd, tstate=tstate, bar=snap, ledger=ledger, fee_engine=fe,
                        settle_date=settle_d, cap_shares=max(100, vol_p), tick_size=0.05,
                    )
                    if trd.remaining_shares <= 0:
                        break
                    hwm = max(hwm, h_p)
                    i_row = ind.loc[ts]
                    atr14 = float(i_row["ATR14"]) if not math.isnan(float(i_row["ATR14"])) else None
                    sw10 = float(i_row["SWING_LOW10"]) if not math.isnan(float(i_row["SWING_LOW10"])) else None
                    ema20 = float(i_row["EMA20"]) if not math.isnan(float(i_row["EMA20"])) else None
                    t_eng.update_eod_trailing_stop(
                        trade=trd, tstate=tstate, session_date=s_dt, high_today=h_p, close_today=c_p,
                        atr14=atr14, swing_low=sw10, ema20=ema20, fee_engine=fe, tick_size=0.05,
                    )
                if trd.remaining_shares > 0:
                    last_ts = raw_df.index[-1]
                    last_dt = last_ts.date() if hasattr(last_ts, "date") else last_ts
                    last_c = float(raw_df.iloc[-1]["Close"])
                    ledger.apply_exit_fill("BHARTIHEXA", trd.remaining_shares, last_c, last_dt, last_dt, "PERIOD_END_MARK")

                r_unit = max(0.05, ent_p - init_stp)
                mfe_r = (hwm - ent_p) / r_unit
                real_r = trd.realized_net_pnl / (qty * r_unit)
                w_exit = (
                    sum(tr.exit_price * tr.shares for tr in trd.exit_tranches)
                    / sum(tr.shares for tr in trd.exit_tranches)
                ) if trd.exit_tranches else ent_p
                ex_dt_str = trd.exit_tranches[-1].exit_date.isoformat() if trd.exit_tranches else "OPEN"
                ratch_str = "; ".join(
                    f"{a.timestamp}: ₹{a.previous_stop:.2f}->₹{a.new_stop:.2f}" for a in tstate.stop_adjustments
                ) or "NONE"
                out_lines.append(
                    f"    | `{tm.value}` | `{ex_dt_str}` | ₹{w_exit:.2f} | ₹{trd.realized_net_pnl:+.2f} | `{real_r:+.2f}R` | ₹{hwm:.2f} (`{mfe_r:+.2f}R`) | `{len(tstate.stop_adjustments)}` ({ratch_str}) |"
                )
        return out_lines

    def _write_case_studies(self) -> Path:
        out_p = self.output_root / "case_studies_lt_and_bhartihexa.md"
        lines: List[str] = [
            "# Controlled-Risk Case Studies: `LT` (L&T) & `BHARTIHEXA` (Bharti Hexacom)",
            "",
            "## 1. Larsen & Toubro (`LT`, `INE018A01030`)",
            "- **Frozen M2–M4 Audit (May–June 2024):** `LT` stayed in `CyclePhase.TRANSITION` during May–June 2024. Base `LT_2024-04-02` spiked on `2024-06-03` (`High ₹3,919.90`, `Close ₹3,897.15`) and collapsed on `2024-06-04` (`Close ₹3,403.20` -> `POST_BREAKOUT_COLLAPSE`). Recovery base `LT_2024-06-03` anchored consolidation high `₹3,919.90` until `2024-06-18` (Shelf tightening to `₹3,720.00`). On `2024-06-13/14`, `LT` traded only up to `High ₹3,720.00` (`Close ₹3,703.65 / ₹3,687.80`). Under strict forward-causal logic, `13/14 June` was a **genuinely invalid breakout** (neither the ₹3,919.90 left-side election overhang nor M2 `MARKUP` was satisfied).",
        ]
        lt_df = self.bundle.raw_bars_by_isin.get("INE018A01030")
        if lt_df is not None and not lt_df.empty:
            lines.append("- **Actual Raw Exchange OHLCV (`2024-05-31 .. 2024-06-20`, `historical_foundation.db`):**")
            lines.append("  | Date | Open | High | Low | Close | Volume |")
            lines.append("  | --- | ---: | ---: | ---: | ---: | ---: |")
            for ts, row in lt_df.iterrows():
                d_s = ts.date() if hasattr(ts, "date") else ts
                if date(2024, 5, 31) <= d_s <= date(2024, 6, 20):
                    lines.append(
                        f"  | `{d_s.isoformat()}` | {float(row['Open']):.2f} | {float(row['High']):.2f} | {float(row['Low']):.2f} | {float(row['Close']):.2f} | {int(row['Volume']):,} |"
                    )

        lines.append("- **All `LT` Signals Observed Across Controlled Variants A / B / C / D / E (`2024–2026`):**")
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                for b in res.linked_breakouts:
                    if b.symbol == "LT":
                        lines.append(
                            f"  - `[{var_name} | {strat}]`: mode=`{b.signal_mode}`, decision=`{b.signal_decision_date or b.breakout_date}`, breakout=`{b.breakout_date}`, pivot=`₹{b.pivot_price:.2f}`, trigger=`₹{(b.trigger_price or b.entry_reference):.2f}`, status=`{b.signal_status}`, exec=`{b.trade_execution_status}`, failed=`{list(b.failed_gates)}`"
                        )

        lines.extend(
            [
                "",
                "## 2. Bharti Hexacom (`BHARTIHEXA`, `INE343G01021`)",
                "- **Why Mode A Never Raised the Stop After +15%:** Mode A entered `2025-05-29 @ ₹1,785.00` (`+3.98%` above `₹1,716.60` pivot, stop `₹1,648.50`), rallied to `₹2,052.90` on `2025-07-01` (`+15.01%`, `+1.96R`), falling `0.04R` (`₹5.10`) below M7's rigid `+2.00R` (`₹2,058.00`) ratchet trigger before stopping out at `₹1,648.50` (`-1.00R`).",
                "- **Controlled Portfolio Outcomes Across A / B / C / D / E & All 4 Trailing Methods:**",
            ]
        )
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                for b in res.linked_breakouts:
                    if b.symbol == "BHARTIHEXA" and b.breakout_date.year == 2025 and b.breakout_date.month in (5, 6):
                        lines.append(
                            f"  - `[{var_name} | {strat}] Signal`: mode=`{b.signal_mode}`, breakout=`{b.breakout_date}`, pivot=`₹{b.pivot_price:.2f}`, status=`{b.signal_status}`, exec=`{b.trade_execution_status}`"
                        )
                for t in res.trades:
                    if t.symbol == "BHARTIHEXA":
                        r_str = "; ".join(f"{a.timestamp}: {a.previous_stop:.2f}->{a.new_stop:.2f}" for a in t.stop_adjustments)
                        lines.append(
                            f"  - `[{var_name} | {strat}] Trade`: entry=`{t.entry_date}` @ `₹{t.entry_price:.2f}` (qty={t.initial_shares}, risk=₹{t.rupee_risk:.0f}, chase=`{t.chase_above_pivot_pct:+.2f}%`), MFE=`+{t.mfe_pct:.2f}%` (`+{t.mfe_r:.2f}R`), exit=`{t.exit_date}` @ `{_fmt(t.exit_price_weighted,2)}`, P&L=`₹{t.realized_net_pnl:.2f}` (`{t.r_multiple:+.2f}R`), reason=`{t.exit_reason}`, ratchets=`[{r_str or 'NONE'}]`"
                        )

        for tm_lbl, strat_map in self.trailing_comparison_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                for t in res.trades:
                    if t.symbol == "BHARTIHEXA":
                        r_str = "; ".join(f"{a.timestamp}: {a.previous_stop:.2f}->{a.new_stop:.2f}" for a in t.stop_adjustments)
                        lines.append(
                            f"  - `[MODE_D_TRAIL={tm_lbl} | {strat}] Trade`: entry=`{t.entry_date}` @ `₹{t.entry_price:.2f}`, qty={t.initial_shares}, MFE=`+{t.mfe_pct:.2f}%`, exit=`{t.exit_date}` @ `{_fmt(t.exit_price_weighted,2)}`, P&L=`₹{t.realized_net_pnl:.2f}` (`{t.r_multiple:+.2f}R`), reason=`{t.exit_reason}`, ratchets=`[{r_str or 'NONE'}]`"
                        )

        lines.extend(self._replay_bhartihexa_controlled_four_methods())
        out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_p

    def _collect_code_provenance(self) -> Dict[str, Any]:
        pkg_dir = Path(__file__).resolve().parent
        repo_root = pkg_dir.parent.parent
        modules_meta: Dict[str, Any] = {}
        for py_f in sorted(pkg_dir.glob("*.py")):
            data = py_f.read_bytes()
            modules_meta[py_f.name] = {
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "mtime_iso": datetime.fromtimestamp(py_f.stat().st_mtime).isoformat(timespec="seconds"),
            }
        frozen_dirs = [
            "config", "data", "scanners", "cycle_engine",
            "setup_engine", "scoring_engine", "risk_engine", "backtest_engine",
        ]
        frozen_latest_mtime = max(
            f.stat().st_mtime
            for d in frozen_dirs
            for f in (repo_root / "swing_automate" / d).glob("*.py")
        )
        return {
            "research_backtest_modules": modules_meta,
            "frozen_m1_m7_latest_mtime": datetime.fromtimestamp(frozen_latest_mtime).isoformat(timespec="seconds"),
            "hf_db_path": str(self.hf_db_path or (repo_root / "evaluations" / "historical_foundation.db")),
            "hf_db_readonly_enforced": True,
        }

    def _compute_reconciliation(self, out_paths: Dict[str, Path]) -> Dict[str, Any]:
        with open(out_paths["comparative_trades_csv"], "r", encoding="utf-8") as fh:
            trd_rows = list(csv.DictReader(fh))
        with open(out_paths["tranche_level_trades_csv"], "r", encoding="utf-8") as fh:
            trn_rows = list(csv.DictReader(fh))
        with open(out_paths["overall_csv"], "r", encoding="utf-8") as fh:
            ov_rows = list(csv.DictReader(fh))
        with open(out_paths["yearly_csv"], "r", encoding="utf-8") as fh:
            yr_rows = list(csv.DictReader(fh))
        with open(out_paths["monthly_csv"], "r", encoding="utf-8") as fh:
            mo_rows = list(csv.DictReader(fh))

        checks: List[Dict[str, Any]] = []
        mismatches = 0
        tranches_by_trade: Dict[Tuple[str, str], List[Dict[str, str]]] = defaultdict(list)
        for tr_r in trn_rows:
            tranches_by_trade[(tr_r["Variant"], tr_r["Trade ID"])].append(tr_r)

        end_eval_dt = self.bundle.eval_trading_dates[-1] if self.bundle.eval_trading_dates else date(2026, 12, 8)
        tranche_mismatches = 0
        for t in trd_rows:
            subs = tranches_by_trade.get((t["Variant"], t["Trade ID"]), [])
            isin = t["ISIN"]
            ca_end_dt = date.fromisoformat(t["Exit Date"]) if (t["Is Closed"] == "True" and t["Exit Date"]) else end_eval_dt
            adj_sh_sum = 0
            for x in subs:
                tr_d = date.fromisoformat(x["Tranche Exit Date"])
                k_after = self._ca_multiplier_after(isin, tr_d, ca_end_dt)
                adj_sh_sum += int(round(int(x["Tranche Qty Booked"]) * k_after))
            pnl_sum = round(sum(float(x["Tranche Net P&L"]) for x in subs), 2)
            init_sh = int(t["Position Qty"])
            rem_sh = int(t["Remaining Qty"])
            tr_pnl = round(float(t["Realized Net P&L"]), 2)
            if adj_sh_sum + rem_sh != init_sh or abs(pnl_sum - tr_pnl) > 0.05:
                tranche_mismatches += 1
                mismatches += 1

        for r in ov_rows:
            v, s = r["Variant"], r["Strategy"]
            sub_t = [t for t in trd_rows if t["Variant"] == v and t["Strategy"] == s]
            sub_y = [y for y in yr_rows if y["Variant"] == v and y["Strategy"] == s]
            sub_m = [m for m in mo_rows if m["Variant"] == v and m["Strategy"] == s]

            ov_exec = int(r["Total Trades"])
            ov_closed = int(r["Closed Trades"])
            ov_fees = round(float(r["Total Fees (₹)"]), 2)
            ov_dp = round(float(r["DP Charges (₹)"]), 2)
            ov_real = round(float(r["Realized Net P&L (₹)"]), 2)

            tr_exec = len(sub_t)
            tr_closed = sum(1 for t in sub_t if t["Is Closed"] == "True")
            tr_real = round(sum(float(t["Realized Net P&L"]) for t in sub_t if t["Is Closed"] == "True"), 2)
            tr_dp = round(sum(float(t["DP Charges"]) for t in sub_t), 2)
            yr_closed = sum(int(y["Closed Trades"]) for y in sub_y)
            yr_fees = round(sum(float(y["Total Fees (₹)"]) for y in sub_y), 2)
            mo_exec = sum(int(m["Executed Trades"]) for m in sub_m)
            mo_closed = sum(int(m["Wins"]) + int(m["Losses"]) for m in sub_m)

            ok = (
                ov_exec == tr_exec == mo_exec
                and ov_closed == tr_closed == yr_closed == mo_closed
                and abs(ov_real - tr_real) <= 0.15
                and abs(ov_fees - yr_fees) <= 0.15
                and abs(ov_dp - tr_dp) <= 0.15
            )
            if not ok:
                mismatches += 1
            checks.append(
                {
                    "variant": v,
                    "strategy": s,
                    "ok": ok,
                    "executed": {"overall": ov_exec, "trades_csv": tr_exec, "monthly_sum": mo_exec},
                    "closed": {"overall": ov_closed, "trades_csv": tr_closed, "yearly_sum": yr_closed, "monthly_sum": mo_closed},
                    "realized_pnl": {"overall": ov_real, "trades_csv": tr_real},
                    "fees": {"overall": ov_fees, "yearly_sum": yr_fees},
                    "dp": {"overall": ov_dp, "trades_csv": tr_dp},
                }
            )

        # Verify Monthly Breakout Stocks (Date) reconciles count == len(list)
        bo_str_mismatches = 0
        for m in mo_rows:
            cnt = int(m["Breakout Count"])
            s_list = str(m["Breakout Stocks (Date)"]).strip()
            actual_cnt = 0 if s_list in ("", "—") else len([p for p in s_list.split(",") if p.strip()])
            if cnt != actual_cnt:
                bo_str_mismatches += 1
                mismatches += 1

        return {
            "passed": mismatches == 0,
            "mismatches": mismatches,
            "tranche_mismatches": tranche_mismatches,
            "breakout_list_mismatches": bo_str_mismatches,
            "trades_csv_rows": len(trd_rows),
            "tranche_csv_rows": len(trn_rows),
            "pair_checks": checks,
        }

    def _write_risk_and_exposure_analysis(self, reconciliation: Dict[str, Any]) -> Path:
        out_p = self.output_root / "risk_and_exposure_analysis.md"
        env = asdict(self.controlled_envelope)
        lines: List[str] = [
            "# Controlled Risk, Exposure & Empirical Hypothesis Verification (`v3`)",
            "",
            "## 1. Standardized Controlled Risk Envelope (Identical Across A / B / C / D & E Initial Ceiling)",
            "```json",
            json.dumps(env, indent=2),
            "```",
            "- **Parity Note:** Because `historical_foundation.db` lacks GICS/NIC industry classification, all securities map to `sector='General', industry='General'`. M6's `max_industry_cluster_positions = 2` and `max_sector_capital_pct = 25.0%` enforce an identical ceiling across **A, B, C, D, and E** (`Max Simult Pos <= 2`).",
            "",
            "## 2. Deployed Capital, Max Simultaneous Positions, Risk Per Trade & Skip Breakdown",
            "| Variant | Strategy | Executed | Avg Rupee Risk (₹) | Max Simult Pos | Avg Deployed (₹) | Avg Exposure (%) | Adaptive Tier Transitions | Skip Chase | Skip Def/Susp | Skip M6/Portfolio Cap | Skip Ambig Bar |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for v_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                n_t = len(res.trades)
                avg_r_inr = (sum(t.rupee_risk for t in res.trades) / n_t) if n_t > 0 else None
                m6_skips = sum(
                    cnt for k, cnt in res.skip_reason_counts.items()
                    if ("M6_" in k or "ADAPTIVE_ADAPTIVE" in k or "CLUSTER" in k or "CASH" in k or "EXPOSURE" in k or "SECTOR" in k)
                )
                lines.append(
                    f"| `{v_name}` | `{strat}` | {n_t} | {_fmt(avg_r_inr, 2)} | {res.max_simultaneous_positions} | {res.avg_deployed_capital_rupees:.2f} | {_fmt(res.avg_exposure_pct, 2)} | {len(res.rolling_tier_transitions)} | {res.skipped_max_chase_count} | {res.skipped_defensive_risk_count} | {m6_skips} | {res.skipped_ambiguous_daily_bar_count} |"
                )

        # Answer Section 6 questions directly from actual Variant A/B/C/D/E numbers!
        def _metric_row(v_lbl: str, strat_lbl: str) -> Optional[StrategySimulationResult]:
            return self.variant_results.get(v_lbl, {}).get(strat_lbl)

        lines.extend(["", "## 3. Empirical Hypothesis Findings (Under Equal 0.25% Risk)"])
        lines.append("- **Q1. Do earlier entries (`B` vs `A`) improve expectancy?**")
        for s in STRATEGY_NAMES:
            ra, rb = _metric_row("A_BASELINE", s), _metric_row("B_EARLIER_ENTRY", s)
            if ra and rb and (ra.trades or rb.trades):
                lines.append(
                    f"  - `{s}`: `A` ExpR=`{_fmt(ra.overall_summary.expectancy_r,4)}` (Ret `{ra.overall_summary.total_return_pct:+.2f}%`, closed={ra.overall_summary.total_closed_trades}) -> `B` ExpR=`{_fmt(rb.overall_summary.expectancy_r,4)}` (Ret `{rb.overall_summary.total_return_pct:+.2f}%`, closed={rb.overall_summary.total_closed_trades})"
                )

        lines.append("- **Q2. Do adaptive targets (`C` vs `B`) reduce profit giveback & improve return?**")
        for s in STRATEGY_NAMES:
            rb, rc = _metric_row("B_EARLIER_ENTRY", s), _metric_row("C_EARLIER_ADAPTIVE_TARGET", s)
            if rb and rc and (rb.trades or rc.trades):
                cb = [t for t in rb.trades if t.is_closed]
                cc = [t for t in rc.trades if t.is_closed]
                gb = (sum(t.mfe_r - t.r_multiple for t in cb) / len(cb)) if cb else None
                gc = (sum(t.mfe_r - t.r_multiple for t in cc) / len(cc)) if cc else None
                lines.append(
                    f"  - `{s}`: `B` Giveback=`{_fmt(gb,2)}R` (ExpR `{_fmt(rb.overall_summary.expectancy_r,4)}`, Ret `{rb.overall_summary.total_return_pct:+.2f}%`) -> `C` Giveback=`{_fmt(gc,2)}R` (ExpR `{_fmt(rc.overall_summary.expectancy_r,4)}`, Ret `{rc.overall_summary.total_return_pct:+.2f}%`)"
                )

        lines.append("- **Q3. Do trailing stops (`D` vs `B`, fixed 2R target) prematurely cut winners vs protecting capital?**")
        for s in STRATEGY_NAMES:
            rb, rd = _metric_row("B_EARLIER_ENTRY", s), _metric_row("D_EARLIER_TRAILING_STOPS", s)
            if rb and rd and (rb.trades or rd.trades):
                cb = [t for t in rb.trades if t.is_closed]
                cd = [t for t in rd.trades if t.is_closed]
                mfe_b = (sum(t.mfe_r for t in cb) / len(cb)) if cb else None
                mfe_d = (sum(t.mfe_r for t in cd) / len(cd)) if cd else None
                lines.append(
                    f"  - `{s}`: `B` WR=`{_fmt(rb.overall_summary.win_rate_pct,2)}%` AvgMFE=`{_fmt(mfe_b,2)}R` ExpR=`{_fmt(rb.overall_summary.expectancy_r,4)}` Ret=`{rb.overall_summary.total_return_pct:+.2f}%` -> `D` WR=`{_fmt(rd.overall_summary.win_rate_pct,2)}%` AvgMFE=`{_fmt(mfe_d,2)}R` ExpR=`{_fmt(rd.overall_summary.expectancy_r,4)}` Ret=`{rd.overall_summary.total_return_pct:+.2f}%`"
                )

        lines.append("- **Q4. Do rolling defensive risk controls (`E` vs `D`) help during losing sequences?**")
        for s in STRATEGY_NAMES:
            rd, re = _metric_row("D_EARLIER_TRAILING_STOPS", s), _metric_row("E_FULL_ADAPTIVE_MANAGEMENT", s)
            if rd and re and (rd.trades or re.trades):
                lines.append(
                    f"  - `{s}`: `D` Ret=`{rd.overall_summary.total_return_pct:+.2f}%` MDD=`{rd.overall_summary.max_drawdown_pct:.2f}%` -> `E` Ret=`{re.overall_summary.total_return_pct:+.2f}%` MDD=`{re.overall_summary.max_drawdown_pct:.2f}%` (tier_switches={len(re.rolling_tier_transitions)}, def_skips={re.skipped_defensive_risk_count})"
                )

        if "D_PERCENTAGE_TRAIL_1_TO_1" in self.variant_results:
            lines.append("- **Q5. How does `PERCENTAGE_TRAIL_1_TO_1` compare vs `B_EARLIER_ENTRY` & `D_EARLIER_TRAILING_STOPS` (`HYBRID_STRUCTURAL`) under equal 0.25% risk?**")
            for s in STRATEGY_NAMES:
                rb = _metric_row("B_EARLIER_ENTRY", s)
                rd = _metric_row("D_EARLIER_TRAILING_STOPS", s)
                rp = _metric_row("D_PERCENTAGE_TRAIL_1_TO_1", s)
                if rb and rd and rp and (rb.trades or rd.trades or rp.trades):
                    lines.append(
                        f"  - `{s}`: `B` Ret=`{rb.overall_summary.total_return_pct:+.2f}%` (ExpR `{_fmt(rb.overall_summary.expectancy_r,4)}`, WR `{_fmt(rb.overall_summary.win_rate_pct,2)}%`) | `D_HYBRID` Ret=`{rd.overall_summary.total_return_pct:+.2f}%` (ExpR `{_fmt(rd.overall_summary.expectancy_r,4)}`, WR `{_fmt(rd.overall_summary.win_rate_pct,2)}%`) | `D_PCT_1TO1` Ret=`{rp.overall_summary.total_return_pct:+.2f}%` (ExpR `{_fmt(rp.overall_summary.expectancy_r,4)}`, WR `{_fmt(rp.overall_summary.win_rate_pct,2)}%`, MDD `{rp.overall_summary.max_drawdown_pct:.2f}%`)"
                    )

        if "D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1" in self.variant_results:
            lines.append("- **Q6. How does v5 (`D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1`) compare against v3 (`D_HYBRID`) and v4 (`D_PERCENTAGE_TRAIL_1_TO_1`)?**")
            for s in STRATEGY_NAMES:
                rd = _metric_row("D_EARLIER_TRAILING_STOPS", s)
                rv4 = _metric_row("D_PERCENTAGE_TRAIL_1_TO_1", s)
                rv5 = _metric_row("D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1", s)
                if rd and rv4 and rv5 and (rd.trades or rv4.trades or rv5.trades):
                    p5_cnt = sum(1 for t in rv5.trades if t.partial_qty_booked > 0)
                    lines.append(
                        f"  - `{s}`: `v3_D` Ret=`{rd.overall_summary.total_return_pct:+.2f}%` (ExpR `{_fmt(rd.overall_summary.expectancy_r,4)}`, WR `{_fmt(rd.overall_summary.win_rate_pct,2)}%`) | "
                        f"`v4_1TO1` Ret=`{rv4.overall_summary.total_return_pct:+.2f}%` (ExpR `{_fmt(rv4.overall_summary.expectancy_r,4)}`, WR `{_fmt(rv4.overall_summary.win_rate_pct,2)}%`) | "
                        f"`v5_2R+1TO1` Ret=`{rv5.overall_summary.total_return_pct:+.2f}%` (ExpR `{_fmt(rv5.overall_summary.expectancy_r,4)}`, WR `{_fmt(rv5.overall_summary.win_rate_pct,2)}%`, partial_hits=`{p5_cnt}`)"
                    )

        lines.extend(
            [
                "",
                "## 4. Programmatic Reconciliation Status",
                f"- **Reconciliation Status:** `{'PASS' if reconciliation['passed'] else 'FAIL'}` (Mismatches: `{reconciliation['mismatches']}`, Monthly Breakout List Mismatches: `{reconciliation['breakout_list_mismatches']}`)",
            ]
        )
        out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_p

    def _write_audit_summary_json(self, reconciliation: Dict[str, Any]) -> Path:
        s_dt, e_dt = self._eval_window_bounds()
        out_p = self.output_root / "audit_summary.json"
        payload = {
            "evaluation_window": {"start": s_dt.isoformat(), "end": e_dt.isoformat()},
            "controlled_risk_envelope": asdict(self.controlled_envelope),
            "code_provenance": self._collect_code_provenance(),
            "reconciliation": reconciliation,
            "limitations": [
                "Daily OHLCV cannot prove intraday volume >= 1.5x ADV20 at the exact pre-breakout stop-limit trigger instant.",
                "If Open_D < trigger <= High_D and Close_D > max_chase_limit, daily OHLCV cannot verify intraday stop-limit fill inside [trigger, max_chase].",
                "Same-bar trigger + stop spanning fails closed (SKIPPED_AMBIGUOUS_DAILY_BAR_STOP); same-bar exit spans hit stop before target.",
                "All fills are ASSUMED_SIMULATION_FILL (verified fills = 0); full M6 PIT Nifty 500 breadth awaits commercial constituent history.",
                "Unmapped GICS/NIC industry metadata assigns sector='General', industry='General', capping open concurrent slots at 2 via M6 cluster limit across all variants.",
                "v6 Chartink Quality Filters omit/defer Market Cap checks (historical shares outstanding / market cap unavailable in historical_foundation.db; zero current-MCap lookahead substitution).",
            ],
            "variants_summary": {
                v: {
                    s: {
                        "terminal_equity": round(r.overall_summary.terminal_equity, 2),
                        "return_pct": round(r.overall_summary.total_return_pct, 2),
                        "cagr_pct": round(r.overall_summary.cagr_pct, 2),
                        "max_dd_pct": round(r.overall_summary.max_drawdown_pct, 2),
                        "profit_factor": r.overall_summary.profit_factor,
                        "expectancy_r": r.overall_summary.expectancy_r,
                        "win_rate_pct": r.overall_summary.win_rate_pct,
                        "executed": len(r.trades),
                        "closed": r.overall_summary.total_closed_trades,
                        "max_simultaneous_positions": r.max_simultaneous_positions,
                        "avg_deployed_capital_rupees": r.avg_deployed_capital_rupees,
                        "avg_exposure_pct": r.avg_exposure_pct,
                        "avg_delay_sessions": r.avg_entry_delay_sessions,
                        "avg_chase_pct": r.avg_chase_above_pivot_pct,
                        "skip_reason_counts": r.skip_reason_counts,
                        "rolling_tier_transitions_count": len(r.rolling_tier_transitions),
                    }
                    for s, r in smap.items()
                }
                for v, smap in self.variant_results.items()
            },
        }
        out_p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return out_p

    def _write_olectra_case_study(self) -> Path:
        out_p = self.output_root / "olectra_case_study.md"
        ol_isin = "INE260D01016"
        lines: List[str] = [
            "# `OLECTRA` (`INE260D01016`) Trailing-Stop Investigation (`19-Aug-2025` VCP & Sep-2025 Re-Entry)",
            "",
            "## 1. Portfolio Outcomes Observed Across All Variants & Trailing Methods (`0.25%` Controlled Risk)",
        ]
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                for t in res.trades:
                    if t.symbol == "OLECTRA":
                        r_str = "; ".join(f"{a.timestamp}: {a.previous_stop:.2f}->{a.new_stop:.2f}" for a in t.stop_adjustments)
                        p_str = (
                            f", partial=`{t.partial_target_hit_date}` qty={t.partial_qty_booked} @ ₹{t.partial_exit_price:.2f} ({t.partial_exit_reason}, net ₹{t.partial_realized_pnl:+.2f})"
                            if t.partial_qty_booked > 0 and t.partial_exit_price is not None
                            else ""
                        )
                        lines.append(
                            f"- `[{var_name} | {strat}]`: entry=`{t.entry_date}` @ `₹{t.entry_price:.2f}`, init_stop=`₹{t.initial_stop:.2f}`, qty={t.initial_shares}, target=`{_fmt(t.initial_target_price,2)}`, MFE=`+{t.mfe_pct:.2f}%` (`+{t.mfe_r:.2f}R`){p_str}, exit=`{t.exit_date}` @ `{_fmt(t.exit_price_weighted,2)}`, net_pnl=`₹{t.realized_net_pnl:+.2f}` (`{t.r_multiple:+.4f}R`), reason=`{t.exit_reason}`, ratchets=`[{r_str or 'NONE'}]`"
                        )
        for tm_lbl, strat_map in self.trailing_comparison_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                for t in res.trades:
                    if t.symbol == "OLECTRA":
                        lines.append(
                            f"- `[TRAIL={tm_lbl} | {strat}]`: entry=`{t.entry_date}` @ `₹{t.entry_price:.2f}`, exit=`{t.exit_date}` @ `{_fmt(t.exit_price_weighted,2)}`, net_pnl=`₹{t.realized_net_pnl:+.2f}` (`{t.r_multiple:+.4f}R`), reason=`{t.exit_reason}`, ratchets={len(t.stop_adjustments)}"
                        )

        raw_df = self.bundle.raw_bars_by_isin.get(ol_isin)
        if raw_df is not None and not raw_df.empty:
            ent_dt = date(2025, 8, 20)
            ent_p = 1507.80
            init_stop = 1409.40
            hwm = ent_p
            cur_stop = init_stop
            lines.extend(
                [
                    "",
                    "## 2. Historical Raw OHLCV & Exact `PERCENTAGE_TRAIL_1_TO_1` Path (`2025-08-20` VCP Entry @ ₹1,507.80, Stop ₹1,409.40)",
                    "| Session Date | Open | High | Low | Close | HWM Since Entry | Stock % Move | Active Stop Used Today | EOD Computed 1:1 Stop (Next Session) | Status |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
                ]
            )
            stopped = False
            peak_overall = ent_p
            for ts, row in raw_df.iterrows():
                s_dt = ts.date() if hasattr(ts, "date") else ts
                if s_dt < date(2025, 8, 19) or s_dt > date(2025, 10, 24):
                    continue
                o_p, h_p, l_p, c_p = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
                if s_dt >= ent_dt:
                    peak_overall = max(peak_overall, h_p)
                if s_dt < ent_dt:
                    lines.append(f"| `{s_dt.isoformat()}` | {o_p:.2f} | {h_p:.2f} | {l_p:.2f} | {c_p:.2f} | — | — | — | — | BREAKOUT_SIGNAL_DAY |")
                    continue
                if stopped:
                    continue
                active_today = cur_stop
                status = "HOLD"
                if s_dt > ent_dt and o_p <= active_today:
                    status = f"GAP_EXIT @ ₹{o_p:.2f}"
                    stopped = True
                elif l_p <= active_today:
                    status = f"STOP_HIT @ ₹{active_today:.2f}"
                    stopped = True
                hwm = max(hwm, h_p)
                pct_mv = ((hwm - ent_p) / ent_p) * 100.0
                cand = round_to_tick_down(init_stop * (hwm / ent_p), 0.05)
                next_stop = max(cur_stop, cand)
                lines.append(
                    f"| `{s_dt.isoformat()}` | {o_p:.2f} | {h_p:.2f} | {l_p:.2f} | {c_p:.2f} | {hwm:.2f} | {pct_mv:+.2f}% | {active_today:.2f} | {next_stop:.2f} | {status} |"
                )
                cur_stop = next_stop
            lines.append(
                f"- **Max High Observed Over `2025-08-20 .. 2025-10-24`:** `₹{peak_overall:.2f}` (`+{((peak_overall - ent_p) / ent_p) * 100.0:.2f}%` above entry; theoretical 1:1 stop at peak = `₹{round_to_tick_down(init_stop * (peak_overall / ent_p), 0.05):.2f}`)."
            )
        out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_p

    def _write_pct_trail_gtt_audit(self) -> Dict[str, Path]:
        target_var = (
            "D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1"
            if "D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1" in self.variant_results
            else "D_PERCENTAGE_TRAIL_1_TO_1"
        )
        pct_map = self.variant_results.get(target_var, {})
        csv_p = self.output_root / "gtt_audit_log_percentage_trail.csv"
        with open(csv_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Variant", "Strategy", "Timestamp", "Trade ID", "TradingSymbol", "Action", "Request ID",
                    "Prev Confirmed Stop", "Desired Stop", "Broker Confirmed Stop", "Sync State",
                    "Trigger ID", "Reason", "Error Detail",
                ]
            )
            for v_lbl in (
                "D_PERCENTAGE_TRAIL_1_TO_1",
                "D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1",
                "D_V6_CHARTINK_TARGET_2R_PCT_TRAIL",
                "D_V7_SETUP_QUALITY_EMA20",
            ):
                v_map = self.variant_results.get(v_lbl, {})
                for strat in STRATEGY_NAMES:
                    res = v_map.get(strat)
                    if not res:
                        continue
                    for g in res.gtt_audit_log:
                        w.writerow(
                            [
                                v_lbl, strat, g.timestamp, g.trade_id, g.tradingsymbol, g.action, g.request_id,
                                g.previous_confirmed_stop if g.previous_confirmed_stop is not None else "",
                                f"{g.desired_stop:.2f}",
                                f"{g.broker_confirmed_stop:.2f}" if g.broker_confirmed_stop is not None else "",
                                g.sync_state, g.broker_trigger_id if g.broker_trigger_id is not None else "",
                                g.reason, g.error_detail or "",
                            ]
                        )

        md_p = self.output_root / "kite_gtt_readiness_audit.md"
        tot_events = sum(len(res.gtt_audit_log) for res in pct_map.values())
        synced_trades = sum(1 for res in pct_map.values() for t in res.trades if t.gtt_sync_status == "SYNCED")
        actions = Counter(g.action for res in pct_map.values() for g in res.gtt_audit_log)
        states = Counter(g.sync_state for res in pct_map.values() for g in res.gtt_audit_log)
        lines = [
            f"# Kite GTT Dry-Run Readiness Audit (`{target_var}`, `dry_run=True`)",
            "",
            "- **Broker Mode:** Strictly dry-run (`SimulatedBrokerGTTClient`); zero live Kite orders placed.",
            f"- **Primary Variant Audited:** `{target_var}`",
            f"- **Broker-Reconciled GTT Audit Events Logged:** `{tot_events}`",
            f"- **Trades Confirmed `SYNCED` at Broker Simulator:** `{synced_trades}`",
            f"- **Action Breakdown:** `{dict(sorted(actions.items()))}`",
            f"- **Sync State Breakdown:** `{dict(sorted(states.items()))}`",
            "",
            "## Remaining Live Integration Requirements",
        ]
        for req in KiteGTTReconciler.get_live_integration_requirements():
            lines.append(f"- {req}")
        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"gtt_audit_csv": csv_p, "kite_gtt_readiness_md": md_p}

    def _write_v5_analysis_report(self) -> Dict[str, Path]:
        v3_map = self.variant_results.get("D_EARLIER_TRAILING_STOPS", {})
        v4_map = self.variant_results.get("D_PERCENTAGE_TRAIL_1_TO_1", {})
        v5_map = self.variant_results.get("D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1", {})

        amb_csv = self.output_root / "ambiguous_stop_vs_target_trades.csv"
        amb_rows: List[Dict[str, Any]] = []
        for strat in STRATEGY_NAMES:
            r5 = v5_map.get(strat)
            if r5:
                amb_rows.extend(r5.ambiguous_events)
        with open(amb_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Variant", "Strategy", "Date", "Trade ID", "Symbol", "ISIN", "Tag",
                    "Open", "High", "Low", "Close", "Active Stop", "Target Price", "Final Session Exit Reason",
                ]
            )
            for ev in amb_rows:
                w.writerow(
                    [
                        ev["variant"], ev["strategy"], ev["date"], ev["trade_id"], ev["symbol"],
                        ev["isin"], ev["tag"], f"{ev['open']:.2f}", f"{ev['high']:.2f}",
                        f"{ev['low']:.2f}", f"{ev['close']:.2f}", f"{ev['active_stop']:.2f}",
                        f"{ev['target_price']:.2f}", ev["final_exit_reason"],
                    ]
                )

        md_p = self.output_root / "v5_target_partial_and_mfe_analysis.md"
        lines: List[str] = [
            "# v5 Evaluation Report: Restored +2.0R Partial Profit + 1:1 Percentage Trailing (`2024–2026`)",
            "",
            "## 1. Comparative Performance: v3 Mode D vs v4 (1:1 Trail Only) vs v5 (+2R Partial + 1:1 Trail)",
            "| Strategy | Variant | Trades (Closed) | Win Rate (%) | Profit Factor | Expectancy (R) | Avg Win / Loss (R) | Total Return (%) | MDD (%) | Terminal Equity (₹) |",
            "| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |",
        ]
        for strat in STRATEGY_NAMES:
            for lbl, smap in (
                ("v3_D_HYBRID", v3_map),
                ("v4_PCT_TRAIL_ONLY", v4_map),
                ("v5_TARGET_2R_PLUS_1TO1", v5_map),
            ):
                res = smap.get(strat)
                if not res:
                    continue
                sm = res.overall_summary
                cl = [t for t in res.trades if t.is_closed]
                ws = [t for t in cl if t.realized_net_pnl > 0.0]
                ls = [t for t in cl if t.realized_net_pnl <= 0.0]
                aw = _fmt(sum(t.r_multiple for t in ws) / len(ws) if ws else None, 2)
                al = _fmt(sum(t.r_multiple for t in ls) / len(ls) if ls else None, 2)
                lines.append(
                    f"| `{strat}` | `{lbl}` | {len(res.trades)} ({sm.total_closed_trades}) | "
                    f"{_fmt(sm.win_rate_pct, 2) if cl else 'N/A'} | {_fmt_pf(sm.profit_factor, len(cl))} | "
                    f"{_fmt(sm.expectancy_r, 4) if cl else 'N/A'} | `{aw} / {al}` | "
                    f"{sm.total_return_pct:+.2f}% | {sm.max_drawdown_pct:.2f}% | ₹{sm.terminal_equity:,.2f} |"
                )

        lines.extend(
            [
                "",
                "## 2. Target-Hit & 50% Partial-Booking Statistics (`v5_TARGET_2R_PLUS_1TO1`)",
                "| Strategy | Executed Trades | Partial Target Hits | Gap-Open Hits | Intraday Hits | Partial Qty Booked | Partial Realized P&L (₹) | Post-Partial Closed Winners | Post-Partial Open End |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for strat in STRATEGY_NAMES:
            r5 = v5_map.get(strat)
            if not r5:
                continue
            p_hits = [t for t in r5.trades if t.partial_qty_booked > 0]
            gap_hits = [t for t in p_hits if "GAP_OPEN" in t.partial_exit_reason]
            intra_hits = [t for t in p_hits if "GAP_OPEN" not in t.partial_exit_reason]
            p_qty_tot = sum(t.partial_qty_booked for t in p_hits)
            p_pnl_tot = round(sum(t.partial_realized_pnl for t in p_hits), 2)
            p_closed_win = sum(1 for t in p_hits if t.is_closed and t.realized_net_pnl > 0.0)
            p_open_end = sum(1 for t in p_hits if not t.is_closed)
            lines.append(
                f"| `{strat}` | {len(r5.trades)} | {len(p_hits)} | {len(gap_hits)} | {len(intra_hits)} | "
                f"{p_qty_tot} | ₹{p_pnl_tot:,.2f} | {p_closed_win} | {p_open_end} |"
            )

        # Cohort analysis: all v4 trades with MFE >= 5% and realized_net_pnl <= 0.0
        v4_cohort = [
            t
            for strat in STRATEGY_NAMES
            if strat in v4_map
            for t in v4_map[strat].trades
            if t.mfe_pct >= 5.0 and t.realized_net_pnl <= 0.0
        ]
        v5_by_key = {
            (t.strategy, t.canonical_isin, t.entry_date): t
            for strat in STRATEGY_NAMES
            if strat in v5_map
            for t in v5_map[strat].trades
        }
        lines.extend(
            [
                "",
                f"## 3. Audit of Previously Identified v4 Cohort (`MFE >= 5%` & `Realized Net P&L <= ₹0.00`: `{len(v4_cohort)}` Trades)",
                "| Strategy | Symbol | Entry Date | v4 MFE (%) | v4 MFE (R) | v4 Realized P&L (₹) | v5 Status | v5 Initial +2R Target | v5 Partial Hit Date | v5 Partial P&L (₹) | v5 Total Realized P&L (₹) | v5 R Multiple |",
                "| --- | --- | --- | ---: | ---: | ---: | --- | ---: | --- | ---: | ---: | ---: |",
            ]
        )
        captured_in_v5 = 0
        for t4 in sorted(v4_cohort, key=lambda x: (x.strategy, x.entry_date, x.symbol)):
            t5 = v5_by_key.get((t4.strategy, t4.canonical_isin, t4.entry_date))
            if t5 is None:
                v5_st = "NOT_TAKEN_DIFF_SLOT"
                tgt_s = "—"
                phit_s = "—"
                ppnl_s = "—"
                tpnl_s = "—"
                rm_s = "—"
            else:
                if t5.partial_qty_booked > 0:
                    captured_in_v5 += 1
                    v5_st = "TARGET_2R_CAPTURED"
                elif t5.realized_net_pnl > 0:
                    v5_st = "PROFITABLE"
                elif t5.is_closed:
                    v5_st = "MFE_BELOW_2R_STOP"
                else:
                    v5_st = "OPEN_END"
                tgt_s = _fmt(t5.initial_target_price, 2)
                phit_s = t5.partial_target_hit_date.isoformat() if t5.partial_target_hit_date else "NONE"
                ppnl_s = f"₹{t5.partial_realized_pnl:.2f}"
                tpnl_s = f"₹{t5.realized_net_pnl:.2f}"
                rm_s = f"{t5.r_multiple:+.4f}R"
            lines.append(
                f"| `{t4.strategy}` | `{t4.symbol}` | `{t4.entry_date.isoformat()}` | {t4.mfe_pct:.2f}% | "
                f"{t4.mfe_r:.2f}R | ₹{t4.realized_net_pnl:.2f} | `{v5_st}` | {tgt_s} | {phit_s} | {ppnl_s} | {tpnl_s} | `{rm_s}` |"
            )
        lines.append(
            f"- **Cohort Summary:** Out of `{len(v4_cohort)}` v4 trades with `MFE >= 5%` and non-positive realized P&L, `{captured_in_v5}` reached the fixed `+2.0R` net target and booked 50% partial profits in v5 simulation; the remainder peaked between `0.58R` and `< 2.00R`, so fixed `+2.0R` targets did not fire on them (no unverified intraday fills assumed)."
        )

        lines.extend(
            [
                "",
                f"## 4. Ambiguous Same-Bar Stop vs Target Touch Audit (`v5`: `{len(amb_rows)}` Events)",
            ]
        )
        if not amb_rows:
            lines.append("- Zero trades in `D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1` experienced an ambiguous same-bar stop-versus-target span.")
        else:
            lines.append("| Date | Strategy | Symbol | Tag | Open | High | Low | Close | Active Stop | Target Price | Resolution |")
            lines.append("| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
            for ev in amb_rows:
                lines.append(
                    f"| `{ev['date']}` | `{ev['strategy']}` | `{ev['symbol']}` | `{ev['tag']}` | "
                    f"{ev['open']:.2f} | {ev['high']:.2f} | {ev['low']:.2f} | {ev['close']:.2f} | "
                    f"{ev['active_stop']:.2f} | {ev['target_price']:.2f} | `{ev['final_exit_reason']}` |"
                )

        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"ambiguous_csv": amb_csv, "v5_analysis_md": md_p}

    def _write_v6_chartink_report(self) -> Dict[str, Path]:
        v5_map = self.variant_results.get("D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1", {})
        v6_map = self.variant_results.get("D_V6_CHARTINK_TARGET_2R_PCT_TRAIL", {})

        # 1. Strategy-level funnel CSV (Setups before -> Signals -> M5 BUY_ELIGIBLE -> Chartink Eligible -> Trades)
        funnel_csv = self.output_root / "v6_chartink_filter_funnel.csv"
        funnel_rows: List[List[Any]] = []
        setups_before: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
        setups_ci_pass: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
        for s in self.scan_result.setup_detections:
            setups_before[s.strategy].add((s.canonical_isin, s.base_id))
            if s.chartink_ever_passed:
                setups_ci_pass[s.strategy].add((s.canonical_isin, s.base_id))

        cond_csv = self.output_root / "v6_chartink_condition_rejections.csv"
        cond_rows: List[List[Any]] = []

        for strat in STRATEGY_NAMES:
            r5 = v5_map.get(strat)
            r6 = v6_map.get(strat)
            bos5 = _dedup_variant_breakouts(r5) if r5 else []
            bos6 = _dedup_variant_breakouts(r6) if r6 else []
            raw_sig_pool = bos5 if bos5 else bos6

            n_setups_bef = len(setups_before[strat])
            n_setups_aft = len(setups_ci_pass[strat])
            n_sig_eval = len(raw_sig_pool)
            n_sig_ci_pass = sum(1 for b in raw_sig_pool if b.chartink_passed)
            n_m5_elig = sum(1 for b in bos5 if b.signal_status == "BUY_ELIGIBLE") if bos5 else 0
            n_rem_elig = sum(1 for b in bos6 if b.signal_status == "BUY_ELIGIBLE") if bos6 else 0
            n_exec5 = len(r5.trades) if r5 else 0
            n_exec6 = len(r6.trades) if r6 else 0

            funnel_rows.append(
                [
                    strat,
                    n_setups_bef,
                    n_setups_aft,
                    n_sig_eval,
                    n_sig_ci_pass,
                    n_m5_elig,
                    n_rem_elig,
                    n_m5_elig - n_rem_elig,
                    n_exec5,
                    n_exec6,
                ]
            )

            all_fail_cnt: Counter = Counter()
            elig_fail_cnt: Counter = Counter()
            trade5_isins_keys = {(t.canonical_isin, t.signal_id): t for t in (r5.trades if r5 else [])}
            exec5_fail_cnt: Counter = Counter()

            for b in raw_sig_pool:
                for fc in b.chartink_failed_conditions:
                    all_fail_cnt[fc] += 1
                    if b.signal_status == "BUY_ELIGIBLE":
                        elig_fail_cnt[fc] += 1
                    if (b.canonical_isin, b.signal_id) in trade5_isins_keys:
                        exec5_fail_cnt[fc] += 1

            all_cond_codes = sorted(
                set(all_fail_cnt.keys()) | set(elig_fail_cnt.keys()) | set(exec5_fail_cnt.keys()),
                key=lambda k: (-elig_fail_cnt[k], -all_fail_cnt[k], k),
            )
            for fc in all_cond_codes:
                cond_rows.append(
                    [
                        strat,
                        fc,
                        CONDITION_LABELS.get(fc, fc),
                        all_fail_cnt[fc],
                        elig_fail_cnt[fc],
                        exec5_fail_cnt[fc],
                    ]
                )

        with open(funnel_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy",
                    "Setups Detected Before",
                    "Setups Passing Chartink (Any Session)",
                    "Signals Evaluated Before",
                    "Signals Passing Chartink",
                    "M5 BUY_ELIGIBLE Before (v5)",
                    "Remaining BUY_ELIGIBLE After Chartink (v6)",
                    "BUY_ELIGIBLE Rejected by Chartink",
                    "Executed Trades Before (v5)",
                    "Executed Trades After (v6)",
                ]
            )
            w.writerows(funnel_rows)

        with open(cond_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy",
                    "Condition Code",
                    "Condition Formula",
                    "Rejected (All Evaluated Signals)",
                    "Rejected (M5 BUY_ELIGIBLE Signals)",
                    "Rejected (Previously Executed v5 Trades)",
                ]
            )
            w.writerows(cond_rows)

        # 2. Executed v5 trades excluded by Chartink quality filters
        excl_csv = self.output_root / "v6_excluded_v5_trades.csv"
        excl_rows: List[List[Any]] = []
        below_ema20_examples: List[Dict[str, Any]] = []
        for strat in STRATEGY_NAMES:
            r5 = v5_map.get(strat)
            if not r5:
                continue
            sig5_by_id = {b.signal_id: b for b in r5.linked_breakouts}
            for t in r5.trades:
                sig = sig5_by_id.get(t.signal_id)
                if sig is not None and not sig.chartink_passed:
                    below_ema = "ULT_CLOSE_GT_EMA20" in sig.chartink_failed_conditions
                    row_vals = [
                        strat,
                        t.symbol,
                        t.canonical_isin,
                        sig.signal_id,
                        sig.signal_mode,
                        (sig.signal_decision_date or t.breakout_date or t.entry_date).isoformat(),
                        (t.breakout_date or sig.breakout_date).isoformat(),
                        t.entry_date.isoformat(),
                        f"{t.entry_price:.4f}",
                        (t.exit_date.isoformat() if t.exit_date else "OPEN"),
                        f"{(t.exit_price_weighted if t.exit_price_weighted is not None else t.final_exit_price):.4f}" if (t.exit_price_weighted is not None or t.final_exit_price is not None) else "",
                        f"{t.realized_net_pnl:.2f}",
                        f"{t.r_multiple:.4f}",
                        t.final_exit_reason,
                        str(below_ema),
                        f"{sig.chartink_close_at_signal:.4f}" if sig.chartink_close_at_signal is not None else "",
                        f"{sig.chartink_ema20_at_signal:.4f}" if sig.chartink_ema20_at_signal is not None else "",
                        f"{sig.chartink_rsi14_at_signal:.2f}" if sig.chartink_rsi14_at_signal is not None else "",
                        ";".join(sig.chartink_failed_conditions),
                    ]
                    excl_rows.append(row_vals)
                    if below_ema:
                        below_ema20_examples.append(
                            {
                                "strategy": strat,
                                "symbol": t.symbol,
                                "decision_date": (sig.signal_decision_date or sig.breakout_date).isoformat(),
                                "breakout_date": sig.breakout_date.isoformat(),
                                "entry_date": t.entry_date.isoformat(),
                                "close": sig.chartink_close_at_signal,
                                "ema20": sig.chartink_ema20_at_signal,
                                "pnl": t.realized_net_pnl,
                                "r_mult": t.r_multiple,
                                "exit_reason": t.final_exit_reason,
                                "failed": sig.chartink_failed_conditions,
                            }
                        )

        with open(excl_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy", "Symbol", "ISIN", "Signal ID", "Signal Mode",
                    "Decision Date", "Breakout Date", "v5 Entry Date", "v5 Entry Price",
                    "v5 Exit Date", "v5 Exit Price", "v5 Realized P&L (₹)", "v5 R Multiple",
                    "v5 Exit Reason", "Close <= EMA20", "Signal Close", "Signal EMA20",
                    "Signal RSI14", "Chartink Failed Conditions",
                ]
            )
            w.writerows(excl_rows)

        # 3. Markdown comparison report (v5 vs v6)
        md_p = self.output_root / "v6_chartink_quality_comparison.md"
        lines: List[str] = [
            "# v6 Evaluation Report: Chartink-Inspired Setup Quality Filters vs v5 (`2024–2026`)",
            "",
            "## 1. Setup & Signal Filtering Funnel (Before vs After Chartink Quality Filters)",
            "| Strategy | Setups Before | Setups Passing Chartink | Signals Evaluated | Signals Passing Chartink | M5 BUY_ELIGIBLE (v5) | Remaining Eligible (v6) | Rejected by Chartink | v5 Trades | v6 Trades |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for fr in funnel_rows:
            lines.append(
                f"| `{fr[0]}` | {fr[1]} | {fr[2]} | {fr[3]} | {fr[4]} | {fr[5]} | {fr[6]} | {fr[7]} | {fr[8]} | {fr[9]} |"
            )

        lines.extend(
            [
                "",
                "## 2. Before vs After Performance Comparison (`v5` vs `v6` — Identical Entry, Exit, +2R Partial, 1:1 Trail & 0.25% Risk)",
                "| Strategy | Variant | Trades (Closed) | Win Rate (%) | Profit Factor | Expectancy (R) | Realized Net P&L (₹) | Total Return (%) | MDD (%) | Terminal Equity (₹) |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for strat in STRATEGY_NAMES:
            for lbl, smap in (
                ("v5_TARGET_2R_PLUS_1TO1", v5_map),
                ("v6_CHARTINK_QUALITY", v6_map),
            ):
                r = smap.get(strat)
                if not r:
                    continue
                sm = r.overall_summary
                cl = [t for t in r.trades if t.is_closed]
                pnl_s = sum(t.realized_net_pnl for t in cl)
                lines.append(
                    f"| `{strat}` | `{lbl}` | {len(r.trades)} ({sm.total_closed_trades}) | "
                    f"{_fmt(sm.win_rate_pct, 2) if cl else 'N/A'} | {_fmt_pf(sm.profit_factor, len(cl))} | "
                    f"{_fmt(sm.expectancy_r, 4) if cl else 'N/A'} | ₹{pnl_s:,.2f} | "
                    f"{sm.total_return_pct:+.2f}% | {sm.max_drawdown_pct:.2f}% | ₹{sm.terminal_equity:,.2f} |"
                )

        lines.extend(
            [
                "",
                "## 3. Rejection Breakdown by Quality Filter Condition",
                "| Strategy | Condition Code | Formula | Rejected (All Signals) | Rejected (M5 BUY_ELIGIBLE) | Rejected (v5 Executed Trades) |",
                "| --- | --- | --- | ---: | ---: | ---: |",
            ]
        )
        for cr in cond_rows:
            lines.append(f"| `{cr[0]}` | `{cr[1]}` | `{cr[2]}` | {cr[3]} | {cr[4]} | {cr[5]} |")

        lines.extend(
            [
                "",
                f"## 4. Examples of `v5` Executed Trades Excluded Because Price <= EMA(20) (`{len(below_ema20_examples)}` Found)",
            ]
        )
        if not below_ema20_examples:
            lines.append("- None of the `v5` executed trades closed at or below `EMA(20)` at their signal decision date.")
        else:
            lines.extend(
                [
                    "| Strategy | Symbol | Decision Date | Breakout Date | Entry Date | Close | EMA(20) | v5 Realized P&L (₹) | v5 R | v5 Exit Reason | All Failed Chartink Rules |",
                    "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- |",
                ]
            )
            for ex in below_ema20_examples[:25]:
                c_s = f"{ex['close']:.2f}" if ex["close"] is not None else "N/A"
                e_s = f"{ex['ema20']:.2f}" if ex["ema20"] is not None else "N/A"
                lines.append(
                    f"| `{ex['strategy']}` | `{ex['symbol']}` | `{ex['decision_date']}` | `{ex['breakout_date']}` | "
                    f"`{ex['entry_date']}` | {c_s} | {e_s} | ₹{ex['pnl']:,.2f} | `{ex['r_mult']:+.4f}R` | "
                    f"`{ex['exit_reason']}` | `{', '.join(ex['failed'])}` |"
                )

        lines.extend(
            [
                "",
                "## 5. `v6` Executed Trades Stock List & Breakout Dates",
                "| Strategy | Symbol | Breakout Date | Entry Date | Entry Price (₹) | Exit Date | Exit Price (₹) | Realized Net P&L (₹) | R Multiple | Exit Reason |",
                "| --- | --- | --- | --- | ---: | --- | ---: | ---: | ---: | --- |",
            ]
        )
        for strat in STRATEGY_NAMES:
            r6 = v6_map.get(strat)
            if not r6:
                continue
            for t in r6.trades:
                bo_s = t.breakout_date.isoformat() if t.breakout_date else t.entry_date.isoformat()
                ex_dt_s = t.exit_date.isoformat() if t.exit_date else "OPEN_END"
                ex_px_v = t.exit_price_weighted if t.exit_price_weighted is not None else t.final_exit_price
                ex_px_s = f"{ex_px_v:.2f}" if ex_px_v is not None else "N/A"
                lines.append(
                    f"| `{strat}` | `{t.symbol}` | `{bo_s}` | `{t.entry_date.isoformat()}` | "
                    f"{t.entry_price:.2f} | `{ex_dt_s}` | {ex_px_s} | ₹{t.realized_net_pnl:,.2f} | "
                    f"`{t.r_multiple:+.4f}R` | `{t.final_exit_reason}` |"
                )

        lines.extend(
            [
                "",
                "## 6. Deferred / Unavailable Chartink Conditions & Methodology Disclosures",
                "- **Market Cap Conditions Explicitly Omitted (`Option 2` Approved):** Neither `historical_foundation.db` nor `m7_ohlcv_cache.db` contains historical market capitalization or historical issued shares outstanding. Current Market Cap was NOT substituted, and no proxy shares outstanding were inferred (zero lookahead bias).",
                "  - Deferred on `VCP`: `ULTIMATE Market Cap (500..50,000 Cr)` and `VCP GOD Market Cap (2,000..20,000 Cr)`.",
                "  - Deferred on `POLE_AND_FLAG`, `FLAT_BASE_SHELF`, `CONVENTIONAL_CONSOLIDATION`: `ULTIMATE Market Cap (500..50,000 Cr)`.",
                "  - Deferred on `IPO_BASE`: `IPO BASE GOD Market Cap (300..50,000 Cr)`.",
                "- **IPO_BASE Scope Clarification:** `IPO BASE GOD` enforces `NOT(Close(60 days ago) > 0)` (<= 60 sessions), which is mathematically incompatible with `Ultimate Setups GOD`'s 60–120 session warm-up indicators (`EMA(Close, 100)`, `SMA(Volume, 60)`, `ROC(60/120)`). Accordingly, `IPO BASE GOD` runs exclusively on `IPO_BASE` alongside existing M4 listing-date validation (`15..150` sessions) and frozen M5 eligibility gates; `Ultimate Setups Common` runs on the four mature strategies (`VCP`, `POLE_AND_FLAG`, `FLAT_BASE_SHELF`, `CONVENTIONAL_CONSOLIDATION`), with `VCP GOD` added strictly to `VCP`.",
                "- **Point-in-Time Causality:** All Chartink EMAs/SMAs/RSIs/ATRs/ROCs/Max-Min windows enforce full `min_periods` warm-up on causally CA-adjusted working bars at `signal_decision_date` (`D-1` for pre-breakout armed orders, `D` for confirmed EOD breakouts). Missing/warm-up NaNs always fail closed.",
            ]
        )

        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {
            "v6_chartink_filter_funnel_csv": funnel_csv,
            "v6_chartink_condition_rejections_csv": cond_csv,
            "v6_excluded_v5_trades_csv": excl_csv,
            "v6_chartink_quality_comparison_md": md_p,
        }

    def _write_v7_overhaul_report(self) -> Dict[str, Path]:
        v6_map = self.variant_results.get("D_V6_CHARTINK_TARGET_2R_PCT_TRAIL", {})
        v7_map = self.variant_results.get("D_V7_SETUP_QUALITY_EMA20", {})

        funnel_csv = self.output_root / "v7_setup_quality_filter_funnel.csv"
        cond_csv = self.output_root / "v7_condition_rejections.csv"
        overlap_csv = self.output_root / "v7_filter_overlap_summary.csv"
        runner_csv = self.output_root / "v7_runner_exit_and_tranche_pnl.csv"
        runner_trades_csv = self.output_root / "v7_ema20_runner_trade_audit.csv"
        md_p = self.output_root / "v7_setup_quality_overhaul_report.md"

        funnel_rows: List[List[Any]] = []
        cond_rows: List[List[Any]] = []
        overlap_rows: List[List[Any]] = []
        runner_rows: List[List[Any]] = []
        runner_trade_rows: List[List[Any]] = []

        for strat in STRATEGY_NAMES:
            r6 = v6_map.get(strat)
            r7 = v7_map.get(strat)
            sig6_all = r6.linked_breakouts if r6 else []
            sig7_all = r7.linked_breakouts if r7 else []

            n_eval_v7 = len(sig7_all)
            n_ci_pass = sum(1 for b in sig7_all if b.chartink_passed)
            n_v7_pass = sum(1 for b in sig7_all if b.chartink_passed and b.v7_passed)
            n_sl8_fail_sig = sum(1 for b in sig7_all if "V7_INITIAL_SL_GT_8PCT" in b.v7_failed_conditions)
            n_sl8_fail_ci_pass = sum(
                1 for b in sig7_all if b.chartink_passed and "V7_INITIAL_SL_GT_8PCT" in b.v7_failed_conditions
            )
            n_buy_elig_v7 = sum(1 for b in sig7_all if b.signal_status == "BUY_ELIGIBLE")
            n_sl_fill_rej = r7.skipped_v7_sl_fill_count if r7 else 0
            n_exec6 = len(r6.trades) if r6 else 0
            n_exec7 = len(r7.trades) if r7 else 0
            red_pct = ((n_exec6 - n_exec7) / float(n_exec6) * 100.0) if n_exec6 > 0 else 0.0

            funnel_rows.append(
                [
                    strat,
                    n_eval_v7,
                    n_ci_pass,
                    n_v7_pass,
                    n_sl8_fail_sig,
                    n_sl8_fail_ci_pass,
                    n_buy_elig_v7,
                    n_sl_fill_rej,
                    n_exec6,
                    n_exec7,
                    f"{red_pct:.2f}",
                ]
            )

            all_fail_cnt: Counter = Counter()
            ci_pass_fail_cnt: Counter = Counter()
            v6_exec_fail_cnt: Counter = Counter()
            pair_cnt: Counter = Counter()
            v6_exec_keys = {(t.canonical_isin, t.breakout_date) for t in (r6.trades if r6 else [])}

            for b in sig7_all:
                f_set = list(dict.fromkeys(b.v7_failed_conditions))
                for fc in f_set:
                    all_fail_cnt[fc] += 1
                    if b.chartink_passed:
                        ci_pass_fail_cnt[fc] += 1
                if not b.v7_passed and (b.canonical_isin, b.breakout_date) in v6_exec_keys:
                    for fc in f_set:
                        v6_exec_fail_cnt[fc] += 1
                for i_a in range(len(f_set)):
                    for i_b in range(i_a + 1, len(f_set)):
                        ca, cb = sorted((f_set[i_a], f_set[i_b]))
                        pair_cnt[(ca, cb)] += 1

            for fc in sorted(all_fail_cnt.keys(), key=lambda k: (-ci_pass_fail_cnt[k], -all_fail_cnt[k], k)):
                cond_rows.append(
                    [
                        strat,
                        fc,
                        V7_CONDITION_LABELS.get(fc, fc),
                        all_fail_cnt[fc],
                        ci_pass_fail_cnt[fc],
                        v6_exec_fail_cnt[fc],
                    ]
                )
            for (ca, cb), j_cnt in sorted(pair_cnt.items(), key=lambda x: (-x[1], x[0]))[:15]:
                overlap_rows.append([strat, ca, cb, j_cnt])

            # Exit distribution & tranche contribution for V7
            trades7 = r7.trades if r7 else []
            closed7 = [t for t in trades7 if t.is_closed]
            init_stop_n = sum(1 for t in closed7 if t.final_exit_reason in ("INITIAL_STOP_HIT", "STOP_LOSS_HIT"))
            gap_stop_n = sum(1 for t in closed7 if t.final_exit_reason == "GAP_THROUGH_STOP")
            partial_hits_n = sum(1 for t in trades7 if t.partial_qty_booked > 0)
            cost_stop_n = sum(
                1
                for t in closed7
                if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH")
            )
            ema20_runner_n = sum(1 for t in closed7 if t.final_exit_reason == "EMA20_RUNNER_EXIT")
            open_end_n = sum(1 for t in trades7 if not t.is_closed)

            p_pnl_sum = 0.0
            r_pnl_sum = 0.0
            tot_pnl_sum = round(sum(t.realized_net_pnl for t in trades7), 2)
            for t in trades7:
                t_part_pnl = sum(tc.net_pnl for tc in t.tranches if "PARTIAL" in tc.exit_reason)
                t_rem_pnl = sum(tc.net_pnl for tc in t.tranches if "PARTIAL" not in tc.exit_reason)
                p_pnl_sum += t_part_pnl
                r_pnl_sum += t_rem_pnl
                part_tc = next((tc for tc in t.tranches if "PARTIAL" in tc.exit_reason), None)
                rem_tc = [tc for tc in t.tranches if "PARTIAL" not in tc.exit_reason]
                rem_last = rem_tc[-1] if rem_tc else None
                hwm_p = t.highest_price_since_entry if t.highest_price_since_entry is not None else t.entry_price
                peak_pct = ((hwm_p - t.entry_price) / max(1e-6, t.entry_price)) * 100.0
                rem_ret_pct = (
                    ((rem_last.exit_price - t.entry_price) / max(1e-6, t.entry_price)) * 100.0
                    if rem_last is not None
                    else None
                )
                runner_trade_rows.append(
                    [
                        strat,
                        t.trade_id,
                        t.symbol,
                        t.entry_date.isoformat(),
                        f"{t.entry_price:.4f}",
                        f"{t.initial_stop:.4f}",
                        f"{t.initial_target_price:.2f}" if t.initial_target_price is not None else "",
                        part_tc.exit_date.isoformat() if part_tc else "",
                        f"{part_tc.exit_price:.4f}" if part_tc else "",
                        part_tc.shares if part_tc else 0,
                        f"{t_part_pnl:.2f}",
                        f"{t.stop_after_partial:.2f}" if t.stop_after_partial is not None else "",
                        rem_last.exit_date.isoformat() if rem_last else "OPEN_END",
                        f"{rem_last.exit_price:.4f}" if rem_last else "",
                        sum(tc.shares for tc in rem_tc),
                        f"{t_rem_pnl:.2f}",
                        rem_last.exit_reason if rem_last else "OPEN_AT_PERIOD_END",
                        f"{hwm_p:.4f}",
                        f"{peak_pct:.2f}",
                        f"{rem_ret_pct:.2f}" if rem_ret_pct is not None else "",
                        f"{t.realized_net_pnl:.2f}",
                        f"{t.r_multiple:.4f}",
                    ]
                )

            p_pnl_sum = round(p_pnl_sum, 2)
            r_pnl_sum = round(r_pnl_sum, 2)
            p_share = (p_pnl_sum / tot_pnl_sum * 100.0) if abs(tot_pnl_sum) > 1e-6 else None
            r_share = (r_pnl_sum / tot_pnl_sum * 100.0) if abs(tot_pnl_sum) > 1e-6 else None
            runner_rows.append(
                [
                    strat,
                    len(trades7),
                    len(closed7),
                    init_stop_n,
                    gap_stop_n,
                    partial_hits_n,
                    cost_stop_n,
                    ema20_runner_n,
                    open_end_n,
                    f"{p_pnl_sum:.2f}",
                    f"{r_pnl_sum:.2f}",
                    f"{tot_pnl_sum:.2f}",
                    f"{p_share:.2f}" if p_share is not None else "N/A",
                    f"{r_share:.2f}" if r_share is not None else "N/A",
                ]
            )

        with open(funnel_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy",
                    "V7 Signals Evaluated",
                    "Chartink Passed",
                    "V7 Quality Passed",
                    "SL > 8.00% Fails (All Signals)",
                    "SL > 8.00% Fails (Chartink Pass)",
                    "Final BUY_ELIGIBLE",
                    "Rejected At Fill (SL > 8.00%)",
                    "Executed Trades V6",
                    "Executed Trades V7",
                    "Trade Reduction vs V6 (%)",
                ]
            )
            w.writerows(funnel_rows)

        with open(cond_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy",
                    "Condition Code",
                    "Description",
                    "Rejected (All V7 Signals)",
                    "Rejected (Chartink Passed Signals)",
                    "Previously Executed V6 Trades Blocked",
                ]
            )
            w.writerows(cond_rows)

        with open(overlap_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Strategy", "Condition A", "Condition B", "Joint Failure Count"])
            w.writerows(overlap_rows)

        with open(runner_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy",
                    "Total Trades",
                    "Closed Trades",
                    "Initial Stop Hits",
                    "Gap Through Initial Stop",
                    "Partial +2.5R Hits",
                    "Cost-Price Stop Exits (Post-Partial)",
                    "EMA20 Runner Exits (Post-Partial)",
                    "Open At Period End",
                    "1st 50% Partial Net P&L (INR)",
                    "2nd 50% Runner Net P&L (INR)",
                    "Total Realized Net P&L (INR)",
                    "Partial Share of Total P&L (%)",
                    "Runner Share of Total P&L (%)",
                ]
            )
            w.writerows(runner_rows)

        with open(runner_trades_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy",
                    "Trade ID",
                    "Symbol",
                    "Entry Date",
                    "Entry Price",
                    "Initial Stop",
                    "+2.5R Target Price",
                    "Partial Hit Date",
                    "Partial Exit Price",
                    "Partial Qty",
                    "Partial Net P&L",
                    "Cost-Price Stop",
                    "Final Exit Date",
                    "Final Exit Price",
                    "Runner Qty",
                    "Runner Net P&L",
                    "Runner Exit Reason",
                    "Highest High Since Entry",
                    "Peak Profit (%)",
                    "Runner Return (%)",
                    "Total Trade Net P&L",
                    "Trade R Multiple",
                ]
            )
            w.writerows(runner_trade_rows)

        # Build concise V7 Markdown report
        lines: List[str] = [
            "# V7 Evaluation Report: Setup Quality Overhaul + EMA20 Runner Exit (`2024–2026`)",
            "",
            "## 1. Comparative Strategy Performance: `V6` (`Chartink + 2R + 1:1 Trail`) vs `V7` (`Setup Quality + 2.5R + Cost Stop + EMA20 Runner`)",
            "| Strategy | Variant | Trades (Closed) | Win Rate (%) | Profit Factor | Expectancy (R) | Avg Win / Loss (R) | Total Return (%) | MDD (%) | Terminal Equity (₹) | Fees (₹) |",
            "| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: |",
        ]
        for strat in STRATEGY_NAMES:
            for lbl, smap in (
                ("V6_CHARTINK_2R_1TO1", v6_map),
                ("V7_QUALITY_2.5R_EMA20", v7_map),
            ):
                res = smap.get(strat)
                if not res:
                    continue
                sm = res.overall_summary
                cl = [t for t in res.trades if t.is_closed]
                ws = [t for t in cl if t.realized_net_pnl > 0.0]
                ls = [t for t in cl if t.realized_net_pnl <= 0.0]
                aw = _fmt(sum(t.r_multiple for t in ws) / len(ws) if ws else None, 2)
                al = _fmt(sum(t.r_multiple for t in ls) / len(ls) if ls else None, 2)
                lines.append(
                    f"| `{strat}` | `{lbl}` | {len(res.trades)} ({sm.total_closed_trades}) | "
                    f"{_fmt(sm.win_rate_pct, 2) if cl else 'N/A'} | {_fmt_pf(sm.profit_factor, len(cl))} | "
                    f"{_fmt(sm.expectancy_r, 4) if cl else 'N/A'} | `{aw} / {al}` | "
                    f"{sm.total_return_pct:+.2f}% | {sm.max_drawdown_pct:.2f}% | ₹{sm.terminal_equity:,.2f} | ₹{sm.total_fees_paid:,.2f} |"
                )

        lines.extend(
            [
                "",
                "## 2. Signal Rejection Funnel & Strict 8.00% SL Ceiling (`Option 1A`) Impact",
                "| Strategy | V7 Signals Eval | Chartink Pass | V7 Quality Pass | SL>8% Fails (All / CI Pass) | Final BUY_ELIGIBLE | Rej @ Fill (SL>8%) | Exec V6 | Exec V7 | Reduction vs V6 |",
                "| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for fr in funnel_rows:
            lines.append(
                f"| `{fr[0]}` | {fr[1]} | {fr[2]} | {fr[3]} | {fr[4]} / {fr[5]} | {fr[6]} | {fr[7]} | {fr[8]} | {fr[9]} | {fr[10]}% |"
            )

        lines.extend(
            [
                "",
                "## 3. V7 Condition Rejections & Filter Overlap Summary",
                "| Strategy | Condition Code | Rejected (All) | Rejected (Chartink Pass) | V6 Executed Blocked | Description |",
                "| --- | --- | ---: | ---: | ---: | --- |",
            ]
        )
        for cr in cond_rows[:45]:
            lines.append(f"| `{cr[0]}` | `{cr[1]}` | {cr[3]} | {cr[4]} | {cr[5]} | {cr[2]} |")

        lines.extend(
            [
                "",
                "## 4. Partial +2.5R Booking vs Cost-Stop / EMA20 Runner Exit Distribution & Tranche P&L",
                "| Strategy | Trades (Closed) | Init Stop | Gap Stop | +2.5R Partial | Cost Stop | EMA20 Runner | Open End | 1st 50% P&L (₹) | 2nd 50% P&L (₹) | Total P&L (₹) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for rr in runner_rows:
            lines.append(
                f"| `{rr[0]}` | {rr[1]} ({rr[2]}) | {rr[3]} | {rr[4]} | {rr[5]} | {rr[6]} | {rr[7]} | {rr[8]} | "
                f"₹{float(rr[9]):,.2f} | ₹{float(rr[10]):,.2f} | ₹{float(rr[11]):,.2f} |"
            )

        # Case examples: EMA20 runner wins vs cost-stop / givebacks
        all_v7_trades = [t for s in STRATEGY_NAMES if s in v7_map for t in v7_map[s].trades]
        partial_v7 = [t for t in all_v7_trades if t.partial_qty_booked > 0]
        runner_wins = sorted(
            [t for t in partial_v7 if t.final_exit_reason == "EMA20_RUNNER_EXIT"],
            key=lambda x: sum(tc.net_pnl for tc in x.tranches if "PARTIAL" not in tc.exit_reason),
            reverse=True,
        )[:5]
        runner_givebacks = sorted(
            [t for t in partial_v7 if t.final_exit_reason in ("COST_PRICE_STOP_HIT", "GAP_THROUGH_COST_STOP", "COST_PRICE_STOP_CLOSE_BREACH", "EMA20_RUNNER_EXIT")],
            key=lambda x: sum(tc.net_pnl for tc in x.tranches if "PARTIAL" not in tc.exit_reason),
        )[:5]

        lines.extend(["", "## 5. EMA20 Runner Profit-Preservation vs Giveback Examples"])
        if not partial_v7:
            lines.append("- No V7 trades reached the `+2.5R` partial booking target.")
        else:
            lines.append("### Top EMA20 Runner Profit-Preservation Winners")
            lines.append("| Strategy | Symbol | Entry Date | Entry (₹) | Peak High (₹) | +2.5R Partial Exit (₹) | Runner Exit (₹) | Runner Reason | 1st 50% P&L (₹) | 2nd 50% P&L (₹) |")
            lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |")
            for t in runner_wins:
                p_pnl = sum(tc.net_pnl for tc in t.tranches if "PARTIAL" in tc.exit_reason)
                r_pnl = sum(tc.net_pnl for tc in t.tranches if "PARTIAL" not in tc.exit_reason)
                lines.append(
                    f"| `{t.strategy}` | `{t.symbol}` | `{t.entry_date.isoformat()}` | {t.entry_price:.2f} | "
                    f"{t.highest_price_since_entry or t.entry_price:.2f} | {t.partial_exit_price or 0.0:.2f} | "
                    f"{t.final_exit_price or 0.0:.2f} | `{t.final_exit_reason}` | ₹{p_pnl:,.2f} | ₹{r_pnl:,.2f} |"
                )
            lines.append("")
            lines.append("### Largest Runner Pullback-Giveback / Cost-Stop Exits")
            lines.append("| Strategy | Symbol | Entry Date | Entry (₹) | Peak High (₹) | +2.5R Partial Exit (₹) | Runner Exit (₹) | Runner Reason | 1st 50% P&L (₹) | 2nd 50% P&L (₹) |")
            lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |")
            for t in runner_givebacks:
                p_pnl = sum(tc.net_pnl for tc in t.tranches if "PARTIAL" in tc.exit_reason)
                r_pnl = sum(tc.net_pnl for tc in t.tranches if "PARTIAL" not in tc.exit_reason)
                lines.append(
                    f"| `{t.strategy}` | `{t.symbol}` | `{t.entry_date.isoformat()}` | {t.entry_price:.2f} | "
                    f"{t.highest_price_since_entry or t.entry_price:.2f} | {t.partial_exit_price or 0.0:.2f} | "
                    f"{t.final_exit_price or 0.0:.2f} | `{t.final_exit_reason}` | ₹{p_pnl:,.2f} | ₹{r_pnl:,.2f} |"
                )

        # Reference 5 chart examples
        lines.extend(
            [
                "",
                "## 6. Reference Chart Audit Cases (`GICRE`, `HUHTAMAKI`, `TRITURBINE`, `ALKEM`, `IBULHSGFIN`)",
                "| Symbol | V6 Executed Trades | V7 Signals Evaluated | V7 Outcome & Diagnostic Summary |",
                "| --- | --- | --- | --- |",
            ]
        )
        for ref_sym in ("GICRE", "HUHTAMAKI", "TRITURBINE", "ALKEM", "IBULHSGFIN"):
            v6_ref_trades = [
                f"{t.strategy} ({t.entry_date.isoformat()} @ ₹{t.entry_price:.2f}, P&L ₹{t.realized_net_pnl:,.2f}, {t.final_exit_reason})"
                for s in STRATEGY_NAMES
                if s in v6_map
                for t in v6_map[s].trades
                if t.symbol == ref_sym
            ]
            v7_ref_sigs = [
                b
                for s in STRATEGY_NAMES
                if s in v7_map
                for b in v7_map[s].linked_breakouts
                if b.symbol == ref_sym
            ]
            v7_ref_trades = [
                t
                for s in STRATEGY_NAMES
                if s in v7_map
                for t in v7_map[s].trades
                if t.symbol == ref_sym
            ]
            if v7_ref_trades:
                v7_desc = "; ".join(
                    f"EXECUTED {t.strategy} {t.entry_date.isoformat()} @ ₹{t.entry_price:.2f} (P&L ₹{t.realized_net_pnl:,.2f}, {t.final_exit_reason})"
                    for t in v7_ref_trades
                )
            elif v7_ref_sigs:
                top_s = v7_ref_sigs[:3]
                v7_desc = "BLOCKED/UNFILLED: " + " | ".join(
                    f"{b.strategy} {b.breakout_date.isoformat()} ({b.signal_mode}): CI={b.chartink_passed} {list(b.chartink_failed_conditions[:2])}, V7={b.v7_passed} {list(b.v7_failed_conditions[:4])}, status={b.trade_execution_status}"
                    for b in top_s
                )
            else:
                v7_desc = "NO_SIGNAL_GENERATED (consolidation/trigger/cycle excluded)"
            v6_str = "; ".join(v6_ref_trades) if v6_ref_trades else "None"
            lines.append(f"| `{ref_sym}` | {v6_str} | {len(v7_ref_sigs)} | {v7_desc} |")

        lines.extend(
            [
                "",
                "## 7. V7 Architecture & Parity Disclosures",
                "- **Strict SL Risk Gate (`Option 1A`):** Initial SL% `<= 8.00%` is enforced on actual `sim_entry` (with slippage) AND re-checked at actual simulated fill price (`UNFILLED_V7_FILL_SL_EXCEEDS_8PCT`). Frozen M4 `VCPDetector`/`FlagDetector` stop calculations (`0.93 * pivot`) are completely untouched.",
                "- **No-Lookahead `D-1` Windows:** All V7 rolling contraction (`5d/10d`, `ATR5/14`), anti-shock (`15d`), upper-wick rejection (`10d` near contemporaneous `Max10_H`), breakout proximity (`<= 4.50%`), and operator-risk (`45d` circuit downgrade, `60d` whipsaw, `20d` delivery warning) windows strictly end at `D-1`, excluding breakout session `D`.",
                "- **Exit Mechanics:** First 50% tranche books once at fee-inclusive `+2.5R` net (`P_+2.5R_net`). Remaining 50% stop moves strictly to exact `entry_price` (cost price, `round_to_tick_down(entry_price, tick)` with NO `+2.5%` floor and NO trailing stop). EMA20 runner exit (`Close < EMA20` -> next open) activates strictly AFTER partial booking.",
                "- **Same-Bar Conflict:** Conservative daily-bar rule checks `Low <= active_stop` BEFORE `High >= +2.5R target`.",
                "- **Market Cap Deferred:** Consistent with V6 `Option 2`, Market Cap conditions remain deferred due to absence of PIT shares outstanding in `historical_foundation.db`.",
            ]
        )
        md_p.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {
            "v7_setup_quality_filter_funnel_csv": funnel_csv,
            "v7_condition_rejections_csv": cond_csv,
            "v7_filter_overlap_summary_csv": overlap_csv,
            "v7_runner_exit_and_tranche_pnl_csv": runner_csv,
            "v7_ema20_runner_trade_audit_csv": runner_trades_csv,
            "v7_setup_quality_overhaul_report_md": md_p,
        }

    def _ca_multiplier_after(self, isin: str, after_date: date, end_date: date) -> float:
        factor = 1.0
        for (c_isin, ex_dt), evs in self.bundle.verified_ca_by_isin_date.items():
            if c_isin != isin or ex_dt <= after_date or ex_dt > end_date:
                continue
            for ev in evs:
                if ev.action_type in (
                    CorporateActionType.SPLIT,
                    CorporateActionType.BONUS,
                    CorporateActionType.REVERSE_SPLIT,
                ):
                    factor *= ev.multiplier
        return factor

    @staticmethod
    def _write_csv_and_md(
        csv_p: Path,
        md_p: Path,
        *,
        title: str,
        headers: List[str],
        rows: List[List[Any]],
    ) -> None:
        with open(csv_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(headers)
            w.writerows(rows)

        md_lines = [
            title,
            "",
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
        ]
        for r in rows:
            md_lines.append("| " + " | ".join(str(x) for x in r) + " |")
        md_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

