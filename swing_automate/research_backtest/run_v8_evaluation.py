"""Reproducible CLI runner for the independent V8 Chartink-Faithful Backtest System."""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import shutil
import time
from typing import Optional, Sequence

from swing_automate.research_backtest.config import BacktestVariant, ControlledRiskEnvelope
from swing_automate.research_backtest.data_loader import (
    DEFAULT_HF_DB_PATH,
    HistoricalFoundationDataLoader,
)
from swing_automate.research_backtest.signal_scanner import STRATEGY_NAMES, CausalSignalScanner
from swing_automate.research_backtest.simulator import IsolatedStrategySimulator
from swing_automate.research_backtest.universe_cleanup import CommonEquityUniverseEvaluator
from swing_automate.research_backtest.v8_quality import V8QualityConfig, V8_SYSTEM_VERSION
from swing_automate.research_backtest.v8_reporting import V8Reporter


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run isolated V8 Chartink-Faithful backtest evaluation.")
    p.add_argument("--db-path", type=Path, default=DEFAULT_HF_DB_PATH)
    p.add_argument("--warmup-start", type=str, default="2022-01-01")
    p.add_argument("--eval-start", type=str, default="2024-01-01")
    p.add_argument("--eval-end", type=str, default="2026-12-08")
    p.add_argument("--output-dir", type=Path, default=Path("evaluations") / "v8_chartink_faithful")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = parse_args(argv)
    db_path = Path(args.db_path)
    warmup_start = date.fromisoformat(args.warmup_start)
    eval_start = date.fromisoformat(args.eval_start)
    eval_end = date.fromisoformat(args.eval_end)
    out_dir = Path(args.output_dir)
    tmp_dir = out_dir.parent / f".tmp_{out_dir.name}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)

    # Mandatory Step (Section 9): write rule-level audit BEFORE running backtest
    pre_audit = V8Reporter.write_pre_backtest_rule_audit(tmp_dir)
    print(f"[v8] Pre-backtest rule audit generated: {pre_audit['v8_rule_audit_md']}", flush=True)

    t0 = time.perf_counter()
    print(f"[v8] Loading {db_path} (mode=ro) for {warmup_start}..{eval_end}...", flush=True)
    bundle = HistoricalFoundationDataLoader(db_path).load(
        warmup_start=warmup_start,
        eval_start=eval_start,
        eval_end=eval_end,
    )
    print(f"[v8] Loaded {len(bundle.securities)} securities in {time.perf_counter() - t0:.1f}s", flush=True)

    evaluator = CommonEquityUniverseEvaluator()
    u_class, u_audit = evaluator.evaluate_all(bundle.securities.values())
    print(
        f"[v8] Universe ({u_audit.snapshot_date}): total={u_audit.total_securities_before_filter}, "
        f"ETF={u_audit.removed_etf_count}, MF/NonEq={u_audit.removed_mf_non_equity_count}, "
        f"DVR={u_audit.removed_dvr_non_standard_count}, MissingMCap={u_audit.removed_missing_mcap_count}, "
        f">70kCr={u_audit.removed_mcap_above_ceiling_count}, Eligible={u_audit.securities_remaining}",
        flush=True,
    )

    t1 = time.perf_counter()
    scan = CausalSignalScanner(bundle).scan(
        eval_start=eval_start,
        eval_end=eval_end,
        progress_every=250,
    )
    print(
        f"[v8] Scan complete in {time.perf_counter() - t1:.1f}s | "
        f"setups={len(scan.setup_detections)}, post_bos={len(scan.breakout_signals)}, "
        f"orig_early={len(scan.early_breakout_signals)}",
        flush=True,
    )

    env = ControlledRiskEnvelope()

    # Primary V8 run (strictly isolated Chartink + 5 approved checks + common-equity universe + 2.0R/S_net_be/EMA20 exit)
    v8_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
    ).run_all_strategies()

    # Diagnostic historical baselines ONLY (never used to run or configure V8)
    v6_base = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v7_orig_base = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v7_clean_2r_base = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=500_000.0,
        variant=BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
    ).run_all_strategies()

    paths = V8Reporter(
        bundle=bundle,
        scan_result=scan,
        v8_results=v8_res,
        comparison_results={
            V8_SYSTEM_VERSION: v8_res,
            "V6_CHARTINK_2R_1TO1": v6_base,
            "V7_ORIG_2_5R": v7_orig_base,
            "V7_UNIVERSE_CLEANUP_2_0R": v7_clean_2r_base,
        },
        controlled_envelope=env,
        output_root=tmp_dir,
        universe_classifications=u_class,
        universe_audit=u_audit,
        v8_quality_config=V8QualityConfig(),
        hf_db_path=db_path,
    ).generate_all()

    audit_data = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    rec = audit_data["reconciliation"]
    assert rec["passed"] is True and rec["mismatches"] == 0, f"Reconciliation failed: {rec}"

    univ_sum = json.loads(paths["v8_universe_cleanup_summary_json"].read_text(encoding="utf-8"))
    assert univ_sum["executed_universe_violations_in_v8"] == [], (
        f"Universe violations found in V8: {univ_sum['executed_universe_violations_in_v8']}"
    )

    if out_dir.exists():
        shutil.rmtree(out_dir)
    tmp_dir.rename(out_dir)

    print(f"[v8] Complete. Reports written to {out_dir} | reconciliation mismatches={rec['mismatches']}", flush=True)
    for strat in STRATEGY_NAMES:
        s8 = v8_res[strat].overall_summary
        s6 = v6_base[strat].overall_summary
        s7 = v7_orig_base[strat].overall_summary
        print(
            f"  {strat:26s} | "
            f"V8: {len(v8_res[strat].trades):2d} tr, {s8.total_return_pct:+6.2f}%, ExpR={s8.expectancy_r} | "
            f"V6: {len(v6_base[strat].trades):2d} tr, {s6.total_return_pct:+6.2f}% | "
            f"V7: {len(v7_orig_base[strat].trades):2d} tr, {s7.total_return_pct:+6.2f}%",
            flush=True,
        )


if __name__ == "__main__":
    main()
