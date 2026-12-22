"""Reproducible CLI runner for isolated v6 Chartink-Inspired Setup Quality Filters evaluation vs v5."""

from __future__ import annotations

import csv
from datetime import date
import json
from pathlib import Path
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
    print("[v6] Loading historical_foundation.db (mode=ro)...", flush=True)
    bundle = HistoricalFoundationDataLoader().load(
        warmup_start=date(2022, 1, 1),
        eval_start=date(2024, 1, 1),
        eval_end=date(2026, 12, 8),
    )
    print(f"[v6] Loaded {len(bundle.securities)} securities in {time.perf_counter() - t0:.1f}s", flush=True)

    t1 = time.perf_counter()
    scan = CausalSignalScanner(bundle).scan(
        eval_start=date(2024, 1, 1),
        eval_end=date(2026, 12, 8),
        progress_every=250,
    )
    print(
        f"[v6] Scan complete in {time.perf_counter() - t1:.1f}s | "
        f"setups={len(scan.setup_detections)}, post_bos={len(scan.breakout_signals)}, "
        f"early_bos={len(scan.early_breakout_signals)}",
        flush=True,
    )

    env = ControlledRiskEnvelope()
    v5_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v6_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v5_ref_csv = (
        Path("evaluations")
        / "historical_backtest_2024_2026_v5_target_plus_percentage_trail"
        / "overall_comparison.csv"
    )
    if v5_ref_csv.is_file():
        with open(v5_ref_csv, "r", encoding="utf-8") as fh:
            ref_rows = {
                (r["Variant"], r["Strategy"]): r
                for r in csv.DictReader(fh)
                if r["Variant"] == BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1.value
            }
        for strat in STRATEGY_NAMES:
            rr = ref_rows.get((BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1.value, strat))
            cur = v5_res[strat]
            if rr:
                assert int(rr["Total Trades"]) == len(cur.trades), (
                    f"v5 trade count mismatch {strat}: {rr['Total Trades']} vs {len(cur.trades)}"
                )
                assert abs(float(rr["Terminal Equity (₹)"]) - cur.overall_summary.terminal_equity) <= 0.02, (
                    f"v5 equity mismatch {strat}: {rr['Terminal Equity (₹)']} vs {cur.overall_summary.terminal_equity:.2f}"
                )
        print("[v6] Exact v5 baseline parity verified (0 trade/equity drift).", flush=True)

    out_dir = Path("evaluations") / "historical_backtest_2024_2026_v6_chartink_quality_filters"
    paths = ControlledRiskReporter(
        bundle=bundle,
        scan_result=scan,
        variant_results={
            BacktestVariant.MODE_D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1.value: v5_res,
            BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL.value: v6_res,
        },
        trailing_comparison_results={
            "v5_TARGET_2R_PLUS_1TO1": v5_res,
            "v6_CHARTINK_TARGET_2R_PLUS_1TO1": v6_res,
        },
        controlled_envelope=env,
        output_root=out_dir,
    ).generate_all()

    audit = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    print(
        f"[v6] Reports generated at {out_dir} in {time.perf_counter() - t0:.1f}s total | "
        f"reconciliation_passed={audit['reconciliation']['passed']} mismatches={audit['reconciliation']['mismatches']}",
        flush=True,
    )


if __name__ == "__main__":
    main()

