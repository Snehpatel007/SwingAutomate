"""Reproducible CLI runner for the isolated V9 Index-Regime & Capital-Aware Backtest System."""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import shutil
import time
from typing import Optional, Sequence

from swing_automate.research_backtest.config import BacktestVariant, ControlledRiskEnvelope
from swing_automate.research_backtest.data_loader import HistoricalFoundationDataLoader
from swing_automate.research_backtest.signal_scanner import STRATEGY_NAMES, CausalSignalScanner
from swing_automate.research_backtest.simulator import IsolatedStrategySimulator
from swing_automate.research_backtest.universe_cleanup import CommonEquityUniverseEvaluator
from swing_automate.research_backtest.v8_quality import V8_SYSTEM_VERSION
from swing_automate.research_backtest.v9_quality import (
    V9QualityConfig,
    V9SizingConfig,
    V9_SYSTEM_VERSION,
)
from swing_automate.research_backtest.v9_regime import (
    Index20DMARegimeConfig,
    TierIndexRegimeTable,
)
from swing_automate.research_backtest.v9_reporting import V9Reporter


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run isolated V9 Index-Regime & Capital-Aware backtest evaluation.")
    p.add_argument(
        "--db-path",
        type=Path,
        default=Path("evaluations") / "historical_foundation_2019_2026.db",
    )
    p.add_argument(
        "--vault-root",
        type=Path,
        default=Path("evaluations") / "historical_vault_2019_2026",
    )
    p.add_argument("--warmup-start", type=str, default="2019-11-01")
    p.add_argument("--eval-start", type=str, default="2021-01-01")
    p.add_argument("--eval-end", type=str, default="2026-12-08")
    p.add_argument("--capital", type=float, default=1_000_000.0)
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path("evaluations") / "v9_regime_capital_aware_2021_2026",
    )
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = parse_args(argv)
    db_path = Path(args.db_path)
    vault_root = Path(args.vault_root)
    warmup_start = date.fromisoformat(args.warmup_start)
    eval_start = date.fromisoformat(args.eval_start)
    eval_end = date.fromisoformat(args.eval_end)
    init_cap = float(args.capital)
    out_dir = Path(args.output_dir)
    tmp_dir = out_dir.parent / f".tmp_{out_dir.name}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)

    reg_cfg = Index20DMARegimeConfig()
    q_cfg = V9QualityConfig()
    s_cfg = V9SizingConfig(fixed_capital_inr=init_cap)

    pre_audit = V9Reporter.write_pre_backtest_rule_audit(
        tmp_dir,
        regime_config=reg_cfg,
        v9_quality_config=q_cfg,
        v9_sizing_config=s_cfg,
    )
    print(f"[v9] Pre-backtest rule audit written: {pre_audit['v9_rule_audit_md']}", flush=True)

    t0 = time.perf_counter()
    print(f"[v9] Loading tier index 20DMA series from {vault_root} ({warmup_start}..{eval_end})...", flush=True)
    tier_table = TierIndexRegimeTable.from_vault(
        vault_root,
        start_date=warmup_start,
        end_date=eval_end,
        config=reg_cfg,
    )
    print(
        f"[v9] Tier indices loaded ({len(list(tier_table.all_snapshots()))} daily snapshots) | "
        f"Loading {db_path}...",
        flush=True,
    )
    bundle = HistoricalFoundationDataLoader(db_path).load(
        warmup_start=warmup_start,
        eval_start=eval_start,
        eval_end=eval_end,
    )
    print(f"[v9] Loaded {len(bundle.securities)} securities in {time.perf_counter() - t0:.1f}s", flush=True)

    evaluator = CommonEquityUniverseEvaluator()
    u_class, u_audit = evaluator.evaluate_all(bundle.securities.values())
    print(
        f"[v9] Universe ({u_audit.snapshot_date}): total={u_audit.total_securities_before_filter}, "
        f"Eligible={u_audit.securities_remaining}",
        flush=True,
    )

    t1 = time.perf_counter()
    scan = CausalSignalScanner(bundle).scan(
        eval_start=eval_start,
        eval_end=eval_end,
        progress_every=250,
    )
    print(
        f"[v9] Scan complete in {time.perf_counter() - t1:.1f}s | "
        f"setups={len(scan.setup_detections)}, post_bos={len(scan.breakout_signals)}, "
        f"orig_early={len(scan.early_breakout_signals)}",
        flush=True,
    )

    env = ControlledRiskEnvelope()

    # Primary V9 run
    v9_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=init_cap,
        variant=BacktestVariant.MODE_V9_INDEX_REGIME_ADAPTIVE,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
        v9_tier_regime_table=tier_table,
        v9_quality_config=q_cfg,
        v9_sizing_config=s_cfg,
    ).run_all_strategies()

    # Equal-capital comparison baselines
    v8_base = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=init_cap,
        variant=BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
    ).run_all_strategies()

    v6_base = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=init_cap,
        variant=BacktestVariant.MODE_D_V6_CHARTINK_TARGET_2R_PCT_TRAIL,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v7_orig_base = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=init_cap,
        variant=BacktestVariant.MODE_D_V7_SETUP_QUALITY_EMA20,
        controlled_risk_envelope=env,
    ).run_all_strategies()

    v7_clean_2r_base = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=init_cap,
        variant=BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
        controlled_risk_envelope=env,
        universe_cleanup_evaluator=evaluator,
    ).run_all_strategies()

    paths = V9Reporter(
        bundle=bundle,
        scan_result=scan,
        v9_results=v9_res,
        comparison_results={
            V9_SYSTEM_VERSION: v9_res,
            V8_SYSTEM_VERSION: v8_base,
            "V6_CHARTINK_2R_1TO1": v6_base,
            "V7_ORIG_2_5R": v7_orig_base,
            "V7_UNIVERSE_CLEANUP_2_0R": v7_clean_2r_base,
        },
        controlled_envelope=env,
        output_root=tmp_dir,
        universe_classifications=u_class,
        universe_audit=u_audit,
        tier_regime_table=tier_table,
        regime_config=reg_cfg,
        v9_quality_config=q_cfg,
        v9_sizing_config=s_cfg,
        hf_db_path=db_path,
    ).generate_all()

    audit_data = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    rec = audit_data["reconciliation"]
    assert rec["passed"] is True and rec["mismatches"] == 0, f"Reconciliation failed: {rec}"

    univ_sum = json.loads(paths["v9_universe_cleanup_summary_json"].read_text(encoding="utf-8"))
    assert univ_sum["executed_universe_violations_in_v9"] == [], (
        f"Universe violations found in V9: {univ_sum['executed_universe_violations_in_v9']}"
    )

    if out_dir.exists():
        shutil.rmtree(out_dir)
    tmp_dir.rename(out_dir)

    print(
        f"[v9] Complete. Reports written to {out_dir} | "
        f"reconciliation mismatches={rec['mismatches']}",
        flush=True,
    )
    for strat in STRATEGY_NAMES:
        s9 = v9_res[strat].overall_summary
        s8 = v8_base[strat].overall_summary
        print(
            f"  {strat:26s} | "
            f"V9: {len(v9_res[strat].trades):3d} tr, {s9.total_return_pct:+6.2f}%, "
            f"Util={s9.avg_capital_utilization_pct:5.2f}%, MDD={s9.max_drawdown_pct:5.2f}%, ExpR={s9.expectancy_r} | "
            f"V8(@10L): {len(v8_base[strat].trades):3d} tr, {s8.total_return_pct:+6.2f}%, "
            f"Util={s8.avg_capital_utilization_pct:5.2f}%",
            flush=True,
        )


if __name__ == "__main__":
    main()
