"""Reproducible CLI runner for isolated V7 Setup Quality Overhaul + EMA20 Runner Exit vs V6."""

from __future__ import annotations

import csv
from datetime import date
import json
from pathlib import Path
import shutil
import time

from swing_automate.research_backtest import (
    BacktestVariant,
    CausalSignalScanner,
    ControlledRiskEnvelope,
    ControlledRiskReporter,
    HistoricalFoundationDataLoader,
    IsolatedStrategySimulator,
)
from swing_automate.research_backtest.signal_scanner import STRATEGY_NAMES


def main() -> None:
    t0 = time.perf_counter()
    print("[v7] Loading historical_foundation.db (mode=ro)...", flush=True)
    bundle = HistoricalFoundationDataLoader().load(
        warmup_start=date(2022, 1, 1),
        eval_start=date(2024, 1, 1),
        eval_end=date(2026, 12, 8),
    )
    print(f"[v7] Loaded {len(bundle.securities)} securities in {time.perf_counter() - t0:.1f}s", flush=True)

    t1 = time.perf_counter()
    scan = CausalSignalScanner(bundle).scan(
        eval_start=date(2024, 1, 1),
        eval_end=date(2026, 12, 8),
        progress_every=250,
    )
    print(
        f"[v7] Scan complete in {time.perf_counter() - t1:.1f}s | "
        f"setups={len(scan.setup_detections)}, post_bos={len(scan.breakout_signals)}, "
        f"v6_early={len(scan.early_breakout_signals)}, v7_early={len(scan.v7_early_breakout_signals)}",
        flush=True,
    )

    env = ControlledRiskEnvelope()
    v6_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v7_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v6_ref_csv = (
        Path("evaluations")
        / "historical_backtest_2024_2026_v6_chartink_quality_filters"
        / "overall_comparison.csv"
    )
    if v6_ref_csv.is_file():
        with open(v6_ref_csv, "r", encoding="utf-8") as fh:
            ref_rows = {
                (r["Variant"], r["Strategy"]): r
                for r in csv.DictReader(fh)
                if r["Variant"] == BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL.value
            }
        for strat in STRATEGY_NAMES:
            rr = ref_rows.get((BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL.value, strat))
            cur = v6_res[strat]
            if rr:
                assert int(rr["Total Trades"]) == len(cur.trades), (
                    f"v6 trade count mismatch {strat}: {rr['Total Trades']} vs {len(cur.trades)}"
                )
                assert abs(float(rr["Terminal Equity (₹)"]) - cur.overall_summary.terminal_equity) <= 0.02, (
                    f"v6 equity mismatch {strat}: {rr['Terminal Equity (₹)']} vs {cur.overall_summary.terminal_equity:.2f}"
                )
        print("[v7] Exact v6 baseline parity verified (0 trade/equity drift).", flush=True)

    out_dir = Path("evaluations") / "historical_backtest_2024_2026_v7_setup_quality_overhaul"
    tmp_dir = Path("evaluations") / ".tmp_v7_setup_quality_overhaul"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    paths = ControlledRiskReporter(
        bundle=bundle,
        scan_result=scan,
        variant_results={
            BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL.value: v6_res,
            BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20.value: v7_res,
        },
        trailing_comparison_results={
            "v6_CHARTINK_2R_1TO1": v6_res,
            "v7_QUALITY_2.5R_COST_EMA20": v7_res,
        },
        controlled_envelope=env,
        output_root=tmp_dir,
    ).generate_all()

    audit_data = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    rec = audit_data["reconciliation"]
    assert rec["passed"] is True, f"Reconciliation failed: {rec}"
    assert rec["mismatches"] == 0, f"Mismatches found: {rec}"

    if out_dir.exists():
        shutil.rmtree(out_dir)
    tmp_dir.rename(out_dir)

    print(
        f"[v7] Complete. Reports written to {out_dir} | reconciliation passed={rec['passed']} | mismatches={rec['mismatches']}",
        flush=True,
    )
    for strat in STRATEGY_NAMES:
        s6 = v6_res[strat].overall_summary
        s7 = v7_res[strat].overall_summary
        print(
            f"  {strat:26s} | "
            f"v6: {len(v6_res[strat].trades):2d} tr, {s6.total_return_pct:+6.2f}%, ExpR={s6.expectancy_r} | "
            f"v7: {len(v7_res[strat].trades):2d} tr, {s7.total_return_pct:+6.2f}%, ExpR={s7.expectancy_r} "
            f"(SL_fill_rej={v7_res[strat].skipped_v7_sl_fill_count})"
        )


if __name__ == "__main__":
    main()

