"""Reproducible CLI runner for isolated V7 Universe Cleanup + 2.0R Partial Profit Reversion."""

from __future__ import annotations

import csv
from datetime import date
import json
from pathlib import Path
import shutil
import time

from swing_automate.research_backtest.config import BacktestVariant, ControlledRiskEnvelope, TrailingStopMethod
from swing_automate.research_backtest.data_loader import HistoricalFoundationDataLoader
from swing_automate.research_backtest.signal_scanner import STRATEGY_NAMES, CausalSignalScanner
from swing_automate.research_backtest.simulator import IsolatedStrategySimulator
from swing_automate.research_backtest.universe_cleanup import CommonEquityUniverseEvaluator
from swing_automate.research_backtest.v7_universe_cleanup_reporting import V7UniverseCleanupReporter


def main() -> None:
    t0 = time.perf_counter()
    print("[v7_cleanup] Loading historical_foundation.db (mode=ro)...", flush=True)
    bundle = HistoricalFoundationDataLoader().load(
        warmup_start=date(2022, 1, 1),
        eval_start=date(2024, 1, 1),
        eval_end=date(2026, 12, 8),
    )
    print(f"[v7_cleanup] Loaded {len(bundle.securities)} securities in {time.perf_counter() - t0:.1f}s", flush=True)

    evaluator = CommonEquityUniverseEvaluator()
    u_class, u_audit = evaluator.evaluate_all(bundle.securities.values())
    print(
        f"[v7_cleanup] Universe Audit ({u_audit.snapshot_date}): total={u_audit.total_securities_before_filter}, "
        f"ETF={u_audit.removed_etf_count}, MF/NonEq={u_audit.removed_mf_non_equity_count}, "
        f"DVR={u_audit.removed_dvr_non_standard_count}, MissingMCap={u_audit.removed_missing_mcap_count}, "
        f">70kCr={u_audit.removed_mcap_above_ceiling_count}, Eligible={u_audit.securities_remaining}",
        flush=True,
    )

    t1 = time.perf_counter()
    scan = CausalSignalScanner(bundle).scan(
        eval_start=date(2024, 1, 1),
        eval_end=date(2026, 12, 8),
        progress_every=250,
    )
    print(
        f"[v7_cleanup] Scan complete in {time.perf_counter() - t1:.1f}s | "
        f"setups={len(scan.setup_detections)}, post_bos={len(scan.breakout_signals)}, "
        f"v7_early={len(scan.v7_early_breakout_signals)}",
        flush=True,
    )

    env = ControlledRiskEnvelope()

    # 1. Original V7 (+2.5R, uncleaned universe) — verify bit-identical parity with frozen v7 reference
    v7_orig = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v7_ref_csv = (
        Path("evaluations")
        / "historical_backtest_2024_2026_v7_setup_quality_overhaul"
        / "overall_comparison.csv"
    )
    if v7_ref_csv.is_file():
        with open(v7_ref_csv, "r", encoding="utf-8") as fh:
            ref_rows = {
                (r["Variant"], r["Strategy"]): r
                for r in csv.DictReader(fh)
                if r["Variant"] == BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20.value
            }
        for strat in STRATEGY_NAMES:
            rr = ref_rows.get((BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20.value, strat))
            cur = v7_orig[strat]
            if rr:
                assert int(rr["Total Trades"]) == len(cur.trades), (
                    f"v7 trade mismatch {strat}: {rr['Total Trades']} vs {len(cur.trades)}"
                )
                assert abs(float(rr["Terminal Equity (₹)"]) - cur.overall_summary.terminal_equity) <= 0.02, (
                    f"v7 equity mismatch {strat}: {rr['Terminal Equity (₹)']} vs {cur.overall_summary.terminal_equity:.2f}"
                )
        print("[v7_cleanup] Exact original V7 parity verified (0 trade/equity drift).", flush=True)

    # 2. Pure ETF/MF/DVR cleanup bridge (+2.5R, no MCap ceiling) — isolates ETF/DVR exclusion effect
    v7_etf_dvr_2_5r = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
        universe_filter_mode="ETF_DVR_ONLY",
    ).run_all_strategies()

    # 3. Full common-equity + MCap <= 70k Cr universe cleanup with original +2.5R partial booking
    v7_cleanup_2_5r = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
        universe_filter_mode="FULL_COMMON_EQUITY_70K",
    ).run_all_strategies()

    # 4. Primary Experiment: Full common-equity + MCap <= 70k Cr + +2.0R partial booking + S_net_be cost stop + EMA20 runner
    v7_cleanup_2_0r = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
        universe_filter_mode="FULL_COMMON_EQUITY_70K",
        partial_target_r_override=2.0,
    ).run_all_strategies()

    out_dir = Path("evaluations") / "historical_backtest_2024_2026_v7_universe_cleanup"
    tmp_dir = Path("evaluations") / ".tmp_v7_universe_cleanup"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)

    paths = V7UniverseCleanupReporter(
        bundle=bundle,
        scan_result=scan,
        variant_results={
            "V7_ORIG_2_5R": v7_orig,
            "V7_ETF_DVR_CLEANUP_2_5R": v7_etf_dvr_2_5r,
            "V7_UNIVERSE_CLEANUP_2_5R": v7_cleanup_2_5r,
            "V7_UNIVERSE_CLEANUP_2_0R": v7_cleanup_2_0r,
        },
        trailing_comparison_results={
            "V7_ORIG_2.5R": v7_orig,
            "V7_CLEANUP_2.5R": v7_cleanup_2_5r,
            "V7_CLEANUP_2.0R_S_NET_BE": v7_cleanup_2_0r,
        },
        controlled_envelope=env,
        output_root=tmp_dir,
        universe_classifications=u_class,
        universe_audit=u_audit,
    ).generate_all()

    audit_data = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    rec = audit_data["reconciliation"]
    assert rec["passed"] is True and rec["mismatches"] == 0, f"Reconciliation failed: {rec}"

    univ_sum = json.loads(paths["universe_cleanup_summary_json"].read_text(encoding="utf-8"))
    assert univ_sum["executed_universe_violations_in_primary_variant"] == [], (
        f"Universe violations found: {univ_sum['executed_universe_violations_in_primary_variant']}"
    )

    if out_dir.exists():
        shutil.rmtree(out_dir)
    tmp_dir.rename(out_dir)

    print(
        f"[v7_cleanup] Complete. Output written to {out_dir} | reconciliation mismatches={rec['mismatches']}",
        flush=True,
    )
    for strat in STRATEGY_NAMES:
        s0 = v7_orig[strat].overall_summary
        s25 = v7_cleanup_2_5r[strat].overall_summary
        s20 = v7_cleanup_2_0r[strat].overall_summary
        print(
            f"  {strat:26s} | "
            f"orig2.5R: {len(v7_orig[strat].trades):2d} tr, {s0.total_return_pct:+6.2f}% | "
            f"clean2.5R: {len(v7_cleanup_2_5r[strat].trades):2d} tr, {s25.total_return_pct:+6.2f}% | "
            f"clean2.0R: {len(v7_cleanup_2_0r[strat].trades):2d} tr, {s20.total_return_pct:+6.2f}%",
            flush=True,
        )


if __name__ == "__main__":
    main()
