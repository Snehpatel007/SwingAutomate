"""Comparative A/B/C/D, Trailing-Method, Case Study (L&T & Bharti Hexacom), and Kite GTT Reporting."""

from __future__ import annotations

import calendar as stdcal
import csv
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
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
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    SimulatedOrder,
)
from swing_automate.research_backtest.config import TrailingStopConfig, TrailingStopMethod
from swing_automate.research_backtest.data_loader import LoadedHistoricalBundle
from swing_automate.research_backtest.kite_gtt import KiteGTTReconciler
from swing_automate.research_backtest.signal_scanner import (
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


class ComparativeResearchReporter:
    """
    Writes comparative A / B / C / D backtest reports, trailing-method comparison,
    enriched trade logs, L&T & Bharti Hexacom case studies, and Kite GTT readiness logs.
    """

    def __init__(
        self,
        *,
        bundle: LoadedHistoricalBundle,
        scan_result: SignalScanResult,
        variant_results: Dict[str, Dict[str, StrategySimulationResult]],
        trailing_comparison_results: Dict[str, Dict[str, StrategySimulationResult]],
        output_root: Optional[Path] = None,
    ) -> None:
        self.bundle = bundle
        self.scan_result = scan_result
        self.variant_results = variant_results
        self.trailing_comparison_results = trailing_comparison_results
        self.output_root = output_root or (
            Path(__file__).resolve().parent.parent.parent / "evaluations" / "historical_backtest_2024_2026_v2"
        )

    def generate_all(self) -> Dict[str, Path]:
        self.output_root.mkdir(parents=True, exist_ok=True)
        out: Dict[str, Path] = {}
        out.update(self._write_overall_abcd())
        out.update(self._write_yearly_abcd())
        out.update(self._write_monthly_abcd())
        out.update(self._write_trailing_comparison())
        out["comparative_trades_csv"] = self._write_comparative_trades_csv()
        out["gtt_audit_csv"] = self._write_gtt_audit_csv()
        out["case_studies_md"] = self._write_case_studies()
        out["kite_gtt_readiness_md"] = self._write_gtt_readiness_md()
        reconciliation = self._compute_reconciliation(out)
        out["comparative_analysis_md"] = self._write_analysis_and_reconciliation_md(reconciliation)
        out["comparative_audit_json"] = self._write_summary_json(reconciliation)
        return out

    def _write_overall_abcd(self) -> Dict[str, Path]:
        headers = [
            "Variant",
            "Strategy",
            "Unique Setups",
            "Signals Evaluated",
            "BUY_ELIGIBLE",
            "Executed Trades",
            "Closed Trades",
            "Open Trades",
            "Skipped Max Chase",
            "Skipped Defensive Risk",
            "Skipped Ambiguous Bar",
            "Daily Approx Close>Chase",
            "Avg Entry Delay (Sess)",
            "Avg Chase Above Pivot (%)",
            "Avg Exposure (%)",
            "Terminal Equity",
            "Total Return (%)",
            "CAGR (%)",
            "Max DD (%)",
            "Win Rate (%)",
            "Profit Factor",
            "Expectancy (R)",
            "Avg MFE (R)",
            "Avg MAE (R)",
            "Total Fees",
            "DP Charges",
        ]
        rows: List[List[Any]] = []
        setup_counts: Dict[str, int] = defaultdict(int)
        seen_bases = {(s.canonical_isin, s.base_id, s.strategy) for s in self.scan_result.setup_detections}
        for _, _, strat in seen_bases:
            setup_counts[strat] += 1

        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                sm = res.overall_summary
                closed = [t for t in res.trades if t.is_closed]
                n_cl = len(closed)
                mfe_avg = round(sum(t.mfe_r for t in closed) / float(n_cl), 4) if n_cl > 0 else None
                mae_avg = round(sum(t.mae_r for t in closed) / float(n_cl), 4) if n_cl > 0 else None
                buy_elig = sum(1 for b in res.linked_breakouts if b.signal_status == "BUY_ELIGIBLE")
                rows.append(
                    [
                        var_name,
                        strat,
                        setup_counts.get(strat, 0),
                        len(res.linked_breakouts),
                        buy_elig,
                        len(res.trades),
                        n_cl,
                        sm.open_trades_at_period_end,
                        res.skipped_max_chase_count,
                        res.skipped_defensive_risk_count,
                        res.skipped_ambiguous_daily_bar_count,
                        res.daily_bar_close_exceeded_chase_fills,
                        _fmt(res.avg_entry_delay_sessions, 2),
                        _fmt(res.avg_chase_above_pivot_pct, 2),
                        _fmt(res.avg_exposure_pct, 2),
                        f"{sm.terminal_equity:.2f}",
                        f"{sm.total_return_pct:.2f}",
                        f"{sm.cagr_pct:.2f}",
                        f"{sm.max_drawdown_pct:.2f}",
                        _fmt(sm.win_rate_pct, 2) if n_cl > 0 else "N/A",
                        _fmt_pf(sm.profit_factor, n_cl),
                        _fmt(sm.expectancy_r, 4) if n_cl > 0 else "N/A",
                        _fmt(mfe_avg, 2),
                        _fmt(mae_avg, 2),
                        f"{sm.total_fees_paid:.2f}",
                        f"{sm.total_dp_charges:.2f}",
                    ]
                )

        csv_p = self.output_root / "comparative_abcd_overall.csv"
        md_p = self.output_root / "comparative_abcd_overall.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title="# Comparative Backtest Results: Modes A / B / C / D (`2024-01-01 .. 2026-12-08`, ₹500,000 Isolated Portfolios)",
            headers=headers,
            rows=rows,
        )
        return {"overall_abcd_csv": csv_p, "overall_abcd_md": md_p}

    def _write_yearly_abcd(self) -> Dict[str, Path]:
        headers = [
            "Variant",
            "Year",
            "Strategy",
            "Initial Equity",
            "Terminal Equity",
            "Return (%)",
            "Max DD (%)",
            "Closed Trades",
            "Open End",
            "Win Rate (%)",
            "Profit Factor",
            "Expectancy (R)",
            "Total Fees",
        ]
        rows: List[List[Any]] = []
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                for yr_str, sm in sorted(res.yearly_summaries.items()):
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
                            f"{sm.total_fees_paid:.2f}",
                        ]
                    )

        csv_p = self.output_root / "comparative_abcd_yearly.csv"
        md_p = self.output_root / "comparative_abcd_yearly.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title="# Year-Wise Comparison (`2024`, `2025`, `2026 YTD`) Across Modes A / B / C / D",
            headers=headers,
            rows=rows,
        )
        return {"yearly_abcd_csv": csv_p, "yearly_abcd_md": md_p}

    def _write_monthly_abcd(self) -> Dict[str, Path]:
        headers = [
            "Variant",
            "Year",
            "Month",
            "Strategy",
            "Executed Trades",
            "Closed Trades",
            "Wins",
            "Losses",
            "Net Realized P&L",
            "Monthly Return (%)",
        ]
        rows: List[List[Any]] = []
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                eq_by_ym: Dict[Tuple[int, int], List[float]] = defaultdict(list)
                for r in res.equity_curve:
                    eq_by_ym[(r.session_date.year, r.session_date.month)].append(r.e_net_liquidation)
                closed_by_ym: Dict[Tuple[int, int], List[EvaluatedTradeRecord]] = defaultdict(list)
                for t in res.trades:
                    if t.is_closed and t.exit_date is not None:
                        closed_by_ym[(t.exit_date.year, t.exit_date.month)].append(t)
                entered_by_ym: Dict[Tuple[int, int], int] = defaultdict(int)
                for t in res.trades:
                    entered_by_ym[(t.entry_date.year, t.entry_date.month)] += 1

                prev_eq = res.config.initial_equity
                for yr in (2024, 2025, 2026):
                    for m in range(1, 13):
                        eqs = eq_by_ym.get((yr, m), [])
                        end_eq = eqs[-1] if eqs else prev_eq
                        m_ret = ((end_eq - prev_eq) / prev_eq) * 100.0 if prev_eq > 0 else 0.0
                        prev_eq = end_eq
                        cls_list = closed_by_ym.get((yr, m), [])
                        wins = sum(1 for t in cls_list if t.realized_net_pnl > 0)
                        losses = sum(1 for t in cls_list if t.realized_net_pnl <= 0)
                        net_p = sum(t.realized_net_pnl for t in cls_list)
                        if entered_by_ym.get((yr, m), 0) > 0 or cls_list or abs(m_ret) > 1e-6:
                            rows.append(
                                [
                                    var_name,
                                    yr,
                                    stdcal.month_abbr[m],
                                    strat,
                                    entered_by_ym.get((yr, m), 0),
                                    len(cls_list),
                                    wins,
                                    losses,
                                    f"{net_p:.2f}",
                                    f"{m_ret:.2f}",
                                ]
                            )

        csv_p = self.output_root / "comparative_abcd_monthly.csv"
        md_p = self.output_root / "comparative_abcd_monthly.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title="# Active Monthly Comparison Across Modes A / B / C / D (Months With Trades or Equity Movement)",
            headers=headers,
            rows=rows,
        )
        return {"monthly_abcd_csv": csv_p, "monthly_abcd_md": md_p}

    def _write_trailing_comparison(self) -> Dict[str, Path]:
        headers = [
            "Trailing Method",
            "Strategy",
            "Executed",
            "Closed",
            "Terminal Equity",
            "Return (%)",
            "Max DD (%)",
            "Win Rate (%)",
            "Profit Factor",
            "Expectancy (R)",
            "Avg MFE (R)",
            "Avg MAE (R)",
            "Stop Ratchets Total",
            "Total Fees",
        ]
        rows: List[List[Any]] = []
        for method_lbl, strat_map in self.trailing_comparison_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                sm = res.overall_summary
                closed = [t for t in res.trades if t.is_closed]
                n_cl = len(closed)
                mfe_avg = round(sum(t.mfe_r for t in closed) / float(n_cl), 4) if n_cl > 0 else None
                mae_avg = round(sum(t.mae_r for t in closed) / float(n_cl), 4) if n_cl > 0 else None
                tot_ratchets = sum(len(t.stop_adjustments) for t in res.trades)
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
                        _fmt(mfe_avg, 2),
                        _fmt(mae_avg, 2),
                        tot_ratchets,
                        f"{sm.total_fees_paid:.2f}",
                    ]
                )

        csv_p = self.output_root / "trailing_method_comparison.csv"
        md_p = self.output_root / "trailing_method_comparison.md"
        self._write_csv_and_md(
            csv_p,
            md_p,
            title="# Alternative Trailing-Stop Method Comparison (Variant D Framework, Non-Cherry-Picked)",
            headers=headers,
            rows=rows,
        )
        return {"trailing_comp_csv": csv_p, "trailing_comp_md": md_p}

    def _write_comparative_trades_csv(self) -> Path:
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
        ]
        out_p = self.output_root / "comparative_trades_abcd_2024_2026.csv"
        with open(out_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(headers)
            for var_name, strat_map in self.variant_results.items():
                for strat in STRATEGY_NAMES:
                    for t in strat_map[strat].trades:
                        stop_detail = " | ".join(
                            f"{a.timestamp}: {a.previous_stop:.2f}->{a.new_stop:.2f} ({a.reason})"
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
                            ]
                        )
        return out_p

    def _write_gtt_audit_csv(self) -> Path:
        out_p = self.output_root / "gtt_audit_log_mode_d.csv"
        mode_d = self.variant_results.get("D_FULL_TRAILING", {})
        with open(out_p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "Strategy",
                    "Timestamp",
                    "Trade ID",
                    "TradingSymbol",
                    "Action",
                    "Request ID",
                    "Prev Confirmed Stop",
                    "Desired Stop",
                    "Broker Confirmed Stop",
                    "Sync State",
                    "Trigger ID",
                    "Reason",
                    "Error Detail",
                ]
            )
            for strat in STRATEGY_NAMES:
                res = mode_d.get(strat)
                if not res:
                    continue
                for g in res.gtt_audit_log:
                    w.writerow(
                        [
                            strat,
                            g.timestamp,
                            g.trade_id,
                            g.tradingsymbol,
                            g.action,
                            g.request_id,
                            g.previous_confirmed_stop if g.previous_confirmed_stop is not None else "",
                            f"{g.desired_stop:.2f}",
                            f"{g.broker_confirmed_stop:.2f}" if g.broker_confirmed_stop is not None else "",
                            g.sync_state,
                            g.broker_trigger_id if g.broker_trigger_id is not None else "",
                            g.reason,
                            g.error_detail or "",
                        ]
                    )
        return out_p

    def _replay_bhartihexa_four_methods(self) -> List[str]:
        """
        Isolated single-trade causal replay on BHARTIHEXA historical OHLCV for both:
        (a) Mode A's actual entry (2025-05-29 @ ₹1,785.00, stop ₹1,648.50, qty=7), and
        (b) Mode B/C's earlier POLE_AND_FLAG entry (2025-06-24 @ ₹1,867.30, stop ₹1,715.80, qty=10),
        testing all 4 trailing methods (ATR_TRAIL, SWING_LOW_TRAIL, EMA20_TRAIL, HYBRID_STRUCTURAL)
        side-by-side cleanly (bypassing portfolio-level defensive/chase gates purely for profit-protection comparison).
        """
        bh_isin = "INE343G01021"
        raw_df = self.bundle.raw_bars_by_isin.get(bh_isin)
        if raw_df is None or raw_df.empty:
            return ["- Isolated 4-method `BHARTIHEXA` trace: `[INE343G01021 not present in bundle]`"]

        ind = _precompute_indicators(raw_df)
        out_lines: List[str] = [
            "- **Isolated 4-Method Profit-Protection Replay (`BHARTIHEXA`, Causal EOD Trailing on Actual Raw OHLCV, No Portfolio Suspension Gate):**",
        ]
        scenarios = [
            ("2025-05-29 Breakout Entry (`₹1,785.00`, Stop `₹1,648.50`, Qty `7`, +15% peak ₹2,052.90)", date(2025, 5, 29), 1785.0, 1648.50, 7),
            ("2025-06-24 POLE_AND_FLAG Entry (`₹1,867.30`, Stop `₹1,715.80`, Qty `10`, peak ₹2,052.90)", date(2025, 6, 24), 1867.30, 1715.80, 10),
        ]
        cal = HistoricalFoundationCalendar(self.bundle.all_trading_dates)
        fe = FourEraFeeEngine()

        for sc_label, ent_dt, ent_p, init_stp, qty in scenarios:
            out_lines.append(f"  - **Scenario: {sc_label}**")
            out_lines.append("    | Trailing Method | Exit Date | Exit Price (Weighted) | Realized Net P&L | R Multiple | Peak HWM (MFE R) | Profit Protected vs Mode A (-₹997.65) | Ratchet Count & Path |")
            out_lines.append("    | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |")
            for tm in (
                TrailingStopMethod.ATR_TRAIL,
                TrailingStopMethod.SWING_LOW_TRAIL,
                TrailingStopMethod.EMA20_TRAIL,
                TrailingStopMethod.HYBRID_STRUCTURAL,
            ):
                ledger = M7PortfolioLedger(BacktestConfig(initial_equity=500_000.0), fe)
                ord_in = SimulatedOrder(
                    order_id=f"ISO_BH_{tm.value}_{ent_dt.isoformat()}",
                    symbol="BHARTIHEXA",
                    setup_id="ISO_BH",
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
                    target_price=round(ent_p * 1.15, 2),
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
                w_exit = (sum(tr.exit_price * tr.shares for tr in trd.exit_tranches) / sum(tr.shares for tr in trd.exit_tranches)) if trd.exit_tranches else ent_p
                ex_dt_str = trd.exit_tranches[-1].exit_date.isoformat() if trd.exit_tranches else "OPEN"
                ratch_str = "; ".join(f"{a.timestamp}: ₹{a.previous_stop:.2f}->₹{a.new_stop:.2f}" for a in tstate.stop_adjustments) or "NONE"
                delta_vs_a = trd.realized_net_pnl - (-997.65)
                out_lines.append(
                    f"    | `{tm.value}` | `{ex_dt_str}` | ₹{w_exit:.2f} | ₹{trd.realized_net_pnl:+.2f} | `{real_r:+.2f}R` | ₹{hwm:.2f} (`{mfe_r:+.2f}R`) | `₹{delta_vs_a:+.2f}` | `{len(tstate.stop_adjustments)}` ({ratch_str}) |"
                )
        return out_lines

    def _write_case_studies(self) -> Path:
        out_p = self.output_root / "case_studies_lt_and_bhartihexa.md"
        lines: List[str] = [
            "# Empirical Case Studies: `LT` (L&T) & `BHARTIHEXA` (Bharti Hexacom)",
            "",
            "## 1. Larsen & Toubro (`LT`, `INE018A01030`)",
            "- **Frozen M2–M4 Audit (May–June 2024):** Under frozen M2 weekly cycle rules, `LT` was in `CyclePhase.TRANSITION` (not `MARKUP`) during May–June 2024 after consolidating below March highs. Base `LT_2024-04-02` broke out on `2024-06-03` (exit-poll spike, Close ₹3,897.15 > Pivot ₹3,695.00) and collapsed on `2024-06-04` (`Close ₹3,403.20` -> `POST_BREAKOUT_COLLAPSE`). The recovery base `LT_2024-06-03` anchored `BaseHigh / Pivot = ₹3,919.90` until `2024-06-18` (when Shelf tightened to `₹3,720.00`). On `2024-06-13/14`, `LT` closed `₹3,703.65` / `₹3,687.80` (High `₹3,720.00`), never crossing frozen M4 pivots while M2 remained `TRANSITION`.",
            "- **Root Diagnosis (Base ID vs Invalid Breakout):** This was **NOT a missed valid breakout**. Under strict forward-causal rules, taking an early `13/14 June` entry would violate both the `₹3,919.90` left-side election-spike overhang (only `7` sessions post-collapse, prior to Shelf tightening on `2024-06-18`) and M2 `TRANSITION` stage eligibility. No entry was forced.",
        ]
        lt_df = self.bundle.raw_bars_by_isin.get("INE018A01030")
        if lt_df is not None and not lt_df.empty:
            lines.append("- **Actual Raw OHLCV Telemetry (`2024-05-31 .. 2024-06-20`, `historical_foundation.db`):**")
            lines.append("  | Date | Open | High | Low | Close | Volume |")
            lines.append("  | --- | ---: | ---: | ---: | ---: | ---: |")
            for ts, row in lt_df.iterrows():
                d_s = ts.date() if hasattr(ts, "date") else ts
                if date(2024, 5, 31) <= d_s <= date(2024, 6, 20):
                    lines.append(
                        f"  | `{d_s.isoformat()}` | {float(row['Open']):.2f} | {float(row['High']):.2f} | {float(row['Low']):.2f} | {float(row['Close']):.2f} | {int(row['Volume']):,} |"
                    )

        lines.append("- **All `LT` Signals & Executed Trades Observed Across A / B / C / D (`2024–2026`):**")
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                lt_sigs = [b for b in res.linked_breakouts if b.symbol == "LT"]
                lt_trds = [t for t in res.trades if t.symbol == "LT"]
                for b in lt_sigs:
                    lines.append(
                        f"  - `[{var_name} | {strat}] Signal`: mode=`{b.signal_mode}`, decision=`{b.signal_decision_date or b.breakout_date}`, breakout=`{b.breakout_date}`, pivot=`₹{b.pivot_price:.2f}`, trigger=`₹{b.trigger_price or b.entry_reference:.2f}`, status=`{b.signal_status}`, exec=`{b.trade_execution_status}`, failed=`{list(b.failed_gates)}`"
                    )
                for t in lt_trds:
                    lines.append(
                        f"  - `[{var_name} | {strat}] Trade`: entry=`{t.entry_date}` @ `₹{t.entry_price:.2f}` (delay={t.entry_delay_sessions}d, chase=`{t.chase_above_pivot_pct:+.2f}%`), exit=`{t.exit_date}` @ `{_fmt(t.exit_price_weighted, 2)}`, P&L=`₹{t.realized_net_pnl:.2f}` (`{t.r_multiple:+.2f}R`), exit_reason=`{t.exit_reason}`"
                    )

        lines.extend(
            [
                "",
                "## 2. Bharti Hexacom (`BHARTIHEXA`, `INE343G01021`)",
                "- **Baseline Problem Observed in Mode A:** On `2025-05-28`, `BHARTIHEXA` triggered `POST_EOD_CONFIRMED` with `Pivot = ₹1,716.60`, `Close = ₹1,785.00` (**+3.98% chase above pivot**), entering on `2025-05-29` at `₹1,785.00` with initial stop `₹1,648.50` (`-7.65%`). The stock rallied to **`₹2,052.90` on `2025-07-01` (`+15.0%`, `+1.96R`)**, falling **`0.04R` (`₹5.10`) shy of M7's rigid `+2.00R` threshold (`₹2,058.00`)**, so NO breakeven ratchet ever armed and it exited on `2025-09-29` at `₹1,648.50` (`-1.0R`, `-₹997.65`).",
                "- **Portfolio Handling Across Modes A / B / C / D & Trailing Sensitivity Runs:**",
            ]
        )
        for var_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                bh_sigs = [b for b in res.linked_breakouts if b.symbol == "BHARTIHEXA"]
                bh_trds = [t for t in res.trades if t.symbol == "BHARTIHEXA"]
                for b in bh_sigs:
                    if b.breakout_date.year == 2025 and b.breakout_date.month in (5, 6):
                        lines.append(
                            f"  - `[{var_name} | {strat}] Signal`: mode=`{b.signal_mode}`, decision=`{b.signal_decision_date or b.breakout_date}`, breakout=`{b.breakout_date}`, pivot=`₹{b.pivot_price:.2f}`, trigger=`₹{b.trigger_price or b.entry_reference:.2f}`, chase_limit=`{b.max_chase_limit}`, status=`{b.signal_status}`, exec=`{b.trade_execution_status}`"
                        )
                for t in bh_trds:
                    ratchets = "; ".join(f"{a.timestamp}: {a.previous_stop:.2f}->{a.new_stop:.2f} ({a.reason})" for a in t.stop_adjustments)
                    lines.append(
                        f"  - `[{var_name} | {strat}] Trade`: entry=`{t.entry_date}` @ `₹{t.entry_price:.2f}` (delay={t.entry_delay_sessions}d, chase=`{t.chase_above_pivot_pct:+.2f}%`), qty={t.initial_shares}, target=`{_fmt(t.initial_target_price,2)}` (`{_fmt(t.initial_target_pct,2)}%` / `{_fmt(t.initial_target_r,2)}R`), MFE=`+{t.mfe_pct:.2f}%` (`+{t.mfe_r:.2f}R`), exit=`{t.exit_date}` @ `{_fmt(t.exit_price_weighted,2)}`, P&L=`₹{t.realized_net_pnl:.2f}` (`{t.r_multiple:+.2f}R`), exit_reason=`{t.exit_reason}`, stop_ratchets=`[{ratchets or 'NONE'}]`"
                    )

        for tm_lbl, strat_map in self.trailing_comparison_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                for b in res.linked_breakouts:
                    if b.symbol == "BHARTIHEXA" and b.breakout_date.year == 2025 and b.breakout_date.month in (5, 6):
                        lines.append(
                            f"  - `[TRAIL={tm_lbl} | {strat}] Signal`: mode=`{b.signal_mode}`, breakout=`{b.breakout_date}`, status=`{b.signal_status}`, exec=`{b.trade_execution_status}`"
                        )
                for t in res.trades:
                    if t.symbol == "BHARTIHEXA":
                        lines.append(
                            f"  - `[TRAIL={tm_lbl} | {strat}] Trade`: entry=`{t.entry_date}` @ `₹{t.entry_price:.2f}`, exit=`{t.exit_date}` @ `{_fmt(t.exit_price_weighted,2)}`, P&L=`₹{t.realized_net_pnl:.2f}` (`{t.r_multiple:+.2f}R`), reason=`{t.exit_reason}`"
                        )

        lines.extend(self._replay_bhartihexa_four_methods())
        out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_p

    def _write_gtt_readiness_md(self) -> Path:
        out_p = self.output_root / "kite_gtt_readiness_audit.md"
        mode_d = self.variant_results.get("D_FULL_TRAILING", {})
        tot_events = sum(len(res.gtt_audit_log) for res in mode_d.values())
        confirmed_syncs = sum(
            1 for res in mode_d.values() for b in res.trades if b.gtt_sync_status == "SYNCED"
        )
        action_counts = Counter(g.action for res in mode_d.values() for g in res.gtt_audit_log)
        sync_counts = Counter(g.sync_state for res in mode_d.values() for g in res.gtt_audit_log)
        lines = [
            "# Kite GTT Integration Readiness & Simulation Audit (`dry_run=True`)",
            "",
            "- **Execution Mode:** Strictly dry-run (`SimulatedBrokerGTTClient`); zero live brokerage requests issued.",
            f"- **Mode D Broker-Reconciled GTT Audit Events Logged:** `{tot_events}`",
            f"- **Mode D Trades Confirmed SYNCED at Broker Simulator:** `{confirmed_syncs}`",
            f"- **Action Breakdown:** `{dict(sorted(action_counts.items()))}`",
            f"- **Sync State Breakdown:** `{dict(sorted(sync_counts.items()))}`",
            "",
            "## Remaining Live Integration Prerequisites",
        ]
        for req in KiteGTTReconciler.get_live_integration_requirements():
            lines.append(f"- {req}")
        out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_p

    @staticmethod
    def _collect_code_provenance() -> Dict[str, Any]:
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
            "hf_db_path": str(repo_root / "evaluations" / "historical_foundation.db"),
            "hf_db_readonly_enforced": True,
        }

    def _compute_reconciliation(self, out_paths: Dict[str, Path]) -> Dict[str, Any]:
        trades_csv = out_paths["comparative_trades_csv"]
        overall_csv = out_paths["overall_abcd_csv"]
        yearly_csv = out_paths["yearly_abcd_csv"]
        monthly_csv = out_paths["monthly_abcd_csv"]
        gtt_csv = out_paths["gtt_audit_csv"]

        with open(trades_csv, "r", encoding="utf-8") as fh:
            trd_rows = list(csv.DictReader(fh))
        with open(overall_csv, "r", encoding="utf-8") as fh:
            ov_rows = list(csv.DictReader(fh))
        with open(yearly_csv, "r", encoding="utf-8") as fh:
            yr_rows = list(csv.DictReader(fh))
        with open(monthly_csv, "r", encoding="utf-8") as fh:
            mo_rows = list(csv.DictReader(fh))
        with open(gtt_csv, "r", encoding="utf-8") as fh:
            gtt_rows = list(csv.DictReader(fh))

        checks: List[Dict[str, Any]] = []
        mismatches = 0

        for r in ov_rows:
            v, s = r["Variant"], r["Strategy"]
            sub_t = [t for t in trd_rows if t["Variant"] == v and t["Strategy"] == s]
            sub_y = [y for y in yr_rows if y["Variant"] == v and y["Strategy"] == s]
            sub_m = [m for m in mo_rows if m["Variant"] == v and m["Strategy"] == s]

            ov_exec = int(r["Executed Trades"])
            ov_closed = int(r["Closed Trades"])
            ov_fees = round(float(r["Total Fees"]), 2)
            ov_dp = round(float(r["DP Charges"]), 2)

            tr_exec = len(sub_t)
            tr_closed = sum(1 for t in sub_t if t.get("Is Closed") == "True")
            tr_closed_by_exit_dt = sum(1 for t in sub_t if str(t["Exit Date"]).strip() != "")
            yr_closed = sum(int(y["Closed Trades"]) for y in sub_y)
            mo_exec = sum(int(m["Executed Trades"]) for m in sub_m)
            mo_closed = sum(int(m["Closed Trades"]) for m in sub_m)
            yr_fees = round(sum(float(y["Total Fees"]) for y in sub_y), 2)
            tr_dp = round(sum(float(t["DP Charges"]) for t in sub_t), 2)

            ok = (
                ov_exec == tr_exec == mo_exec
                and ov_closed == tr_closed == tr_closed_by_exit_dt == yr_closed == mo_closed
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
                    "fees": {"overall": ov_fees, "yearly_sum": yr_fees},
                    "dp": {"overall": ov_dp, "trades_csv": tr_dp},
                }
            )

        expected_gtt = sum(len(res.gtt_audit_log) for res in self.variant_results.get("D_FULL_TRAILING", {}).values())
        gtt_ok = len(gtt_rows) == expected_gtt
        if not gtt_ok:
            mismatches += 1

        return {
            "passed": mismatches == 0,
            "mismatches": mismatches,
            "trades_csv_rows": len(trd_rows),
            "gtt_csv_rows": len(gtt_rows),
            "gtt_expected_rows": expected_gtt,
            "pair_checks": checks,
        }

    def _write_analysis_and_reconciliation_md(self, reconciliation: Dict[str, Any]) -> Path:
        out_p = self.output_root / "comparative_analysis_and_reconciliation.md"
        prov = self._collect_code_provenance()
        lines: List[str] = [
            "# Comparative Backtest Extended Analysis, Skip Attribution & Reconciliation Audit",
            "",
            "## 1. Code, Config & Safety Provenance",
            f"- **Frozen M1–M7 Latest File MTime:** `{prov['frozen_m1_m7_latest_mtime']}` (must predate research edits)",
            f"- **Database Access:** Strictly read-only `?mode=ro` on `{prov['hf_db_path']}`",
            "- **Active Module SHA-256 Digests (`swing_automate/research_backtest/`):**",
        ]
        for fname, meta in prov["research_backtest_modules"].items():
            lines.append(f"  - `{fname}`: sha256=`{meta['sha256'][:16]}...`, size={meta['bytes']}B, mtime=`{meta['mtime_iso']}`")

        lines.extend(
            [
                "",
                "## 2. Losing Configurations & Win-Rate Illusion Warnings",
                "| Variant | Strategy | Total Return (%) | Profit Factor | Expectancy (R) | Win Rate (%) | Avg MFE (R) | Avg Realized (R) | Giveback (MFE-Real R) | Classification |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for v_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                sm = res.overall_summary
                closed = [t for t in res.trades if t.is_closed]
                if not closed:
                    lines.append(f"| `{v_name}` | `{strat}` | 0.00% | N/A | N/A | N/A | N/A | N/A | N/A | NO_CLOSED_TRADES |")
                    continue
                mfe_avg = sum(t.mfe_r for t in closed) / len(closed)
                real_avg = sum(t.r_multiple for t in closed) / len(closed)
                giveback = mfe_avg - real_avg
                cls = "NET_POSITIVE"
                if sm.total_return_pct < 0.0 or (sm.expectancy_r is not None and sm.expectancy_r < 0.0):
                    if sm.win_rate_pct is not None and sm.win_rate_pct >= 45.0:
                        cls = "LOSING_HIGH_WINRATE_NEGATIVE_EXPECTANCY"
                    else:
                        cls = "LOSING"
                lines.append(
                    f"| `{v_name}` | `{strat}` | {sm.total_return_pct:+.2f}% | {_fmt_pf(sm.profit_factor, len(closed))} | {_fmt(sm.expectancy_r, 4)} | {_fmt(sm.win_rate_pct, 2)}% | {mfe_avg:+.2f} | {real_avg:+.2f} | {giveback:+.2f} | `{cls}` |"
                )

        lines.extend(
            [
                "",
                "## 3. Adaptive Sizing, Target Evolution, Trailing Activity & Skip Attribution",
                "| Variant | Strategy | Executed | Avg Qty | Avg Risk (₹) | Avg Target (%) | Target Adj | Stop Adj | Tier Switches | Skip Chase | Skip Def/Susp | Skip Ambig Bar | Portfolio Cap/Cash Skips |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for v_name, strat_map in self.variant_results.items():
            for strat in STRATEGY_NAMES:
                res = strat_map[strat]
                trds = res.trades
                n_t = len(trds)
                avg_qty = (sum(t.initial_shares for t in trds) / n_t) if n_t else None
                avg_risk = (sum(t.rupee_risk for t in trds) / n_t) if n_t else None
                tgt_vals = [t.initial_target_pct for t in trds if t.initial_target_pct is not None]
                avg_tgt = (sum(tgt_vals) / len(tgt_vals)) if tgt_vals else None
                tot_tadj = sum(len(t.target_adjustments) for t in trds)
                tot_sadj = sum(len(t.stop_adjustments) for t in trds)
                cap_skips = sum(
                    1
                    for b in res.linked_breakouts
                    if b.signal_status == "BUY_ELIGIBLE"
                    and ("PORTFOLIO" in b.trade_execution_status or "CASH" in b.trade_execution_status or "EXPOSURE" in b.trade_execution_status or "CAP" in b.trade_execution_status)
                )
                lines.append(
                    f"| `{v_name}` | `{strat}` | {n_t} | {_fmt(avg_qty, 1)} | {_fmt(avg_risk, 0)} | {_fmt(avg_tgt, 2)} | {tot_tadj} | {tot_sadj} | {len(res.rolling_tier_transitions)} | {res.skipped_max_chase_count} | {res.skipped_defensive_risk_count} | {res.skipped_ambiguous_daily_bar_count} | {cap_skips} |"
                )

        lines.extend(
            [
                "",
                "## 4. Programmatic Reconciliation Audit (`overall` vs `yearly` vs `monthly` vs `trades_csv` vs `gtt_csv`)",
                f"- **Reconciliation Status:** `{'PASS' if reconciliation['passed'] else 'FAIL'}` (Mismatches: `{reconciliation['mismatches']}`)",
                f"- **Trades CSV Row Count:** `{reconciliation['trades_csv_rows']}`",
                f"- **GTT Audit CSV Row Count:** `{reconciliation['gtt_csv_rows']}` (Expected: `{reconciliation['gtt_expected_rows']}`)",
            ]
        )
        out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_p

    def _write_summary_json(self, reconciliation: Optional[Dict[str, Any]] = None) -> Path:
        out_p = self.output_root / "comparative_audit_summary.json"
        payload = {
            "evaluation_window": {"start": "2024-01-01", "end": "2026-12-08"},
            "code_provenance": self._collect_code_provenance(),
            "reconciliation": reconciliation or {},
            "daily_bar_earlier_entry_limitations": [
                "Historical daily OHLCV cannot confirm whether intraday volume surge met 1.5x ADV20 at the exact moment price touched pivot * 1.01.",
                "If Open_D < trigger <= High_D and Close_D > max_chase_limit, daily OHLCV cannot prove whether a stop-limit resting order filled inside [trigger, max_chase] before breaking higher or gapped/spiked straight past limit.",
                "Same-bar spanning where High >= trigger and Low <= stop_loss is failed closed (SKIPPED_AMBIGUOUS_DAILY_BAR_STOP).",
            ],
            "variants_summary": {
                v: {
                    s: {
                        "terminal_equity": round(r.overall_summary.terminal_equity, 2),
                        "return_pct": round(r.overall_summary.total_return_pct, 2),
                        "cagr_pct": round(r.overall_summary.cagr_pct, 2),
                        "max_dd_pct": round(r.overall_summary.max_drawdown_pct, 2),
                        "executed": len(r.trades),
                        "closed": r.overall_summary.total_closed_trades,
                        "skipped_max_chase": r.skipped_max_chase_count,
                        "skipped_defensive_risk": r.skipped_defensive_risk_count,
                        "skipped_ambiguous_bar": r.skipped_ambiguous_daily_bar_count,
                        "daily_approx_close_over_chase_fills": r.daily_bar_close_exceeded_chase_fills,
                        "avg_delay_sessions": r.avg_entry_delay_sessions,
                        "avg_chase_pct": r.avg_chase_above_pivot_pct,
                        "avg_exposure_pct": r.avg_exposure_pct,
                        "rolling_tier_transitions": r.rolling_tier_transitions,
                    }
                    for s, r in smap.items()
                }
                for v, smap in self.variant_results.items()
            },
        }
        out_p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return out_p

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

