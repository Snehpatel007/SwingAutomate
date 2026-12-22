"""Reproducible CLI runner for isolated V10 Yearly PIT Market-Cap (10k-70k Cr) 2-Strategy Evaluation."""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import shutil
import time
from typing import Optional, Sequence, Set

from swing_automate.research_backtest.config import BacktestVariant, ControlledRiskEnvelope
from swing_automate.research_backtest.data_loader import HistoricalFoundationDataLoader
from swing_automate.research_backtest.pit_mcap_provider import (
    DEFAULT_AMFI_PIT_DIR,
    DEFAULT_YEARLY_MIN_MCAP_CR,
    PitAnnualMarketCapProvider,
    V10_STRATEGIES,
)
from swing_automate.research_backtest.signal_scanner import CausalSignalScanner
from swing_automate.research_backtest.simulator import IsolatedStrategySimulator
from swing_automate.research_backtest.v10_reporting import V10Reporter
from swing_automate.research_backtest.v9_quality import V9QualityConfig, V9SizingConfig
from swing_automate.research_backtest.v9_regime import (
    CapTier,
    Index20DMARegimeConfig,
    TierIndexRegimeTable,
)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run isolated V10 yearly PIT Mid+Small (X-floor) 2-strategy evaluation.")
    p.add_argument("--db-path", type=Path, default=Path("evaluations") / "historical_foundation_2019_2026.db")
    p.add_argument("--vault-root", type=Path, default=Path("evaluations") / "historical_vault_2019_2026")
    p.add_argument("--amfi-dir", type=Path, default=DEFAULT_AMFI_PIT_DIR)
    p.add_argument("--min-mcap-cr", type=float, default=None, help="Override yearly X floors with a single flat floor.")
    p.add_argument("--max-mcap-cr", type=float, default=None, help="Optional upper MCap cap (default: none).")
    p.add_argument("--sebi-tiers", choices=["MID_AND_SMALL", "ALL"], default="MID_AND_SMALL")
    p.add_argument("--warmup-start", type=str, default="2019-11-01")
    p.add_argument("--eval-start", type=str, default="2021-01-01")
    p.add_argument("--eval-end", type=str, default="2026-12-08")
    p.add_argument("--capital", type=float, default=1_000_000.0)
    p.add_argument("--compound-capital", action="store_true", help="Size positions off current EOD equity instead of fixed capital.")
    p.add_argument("--output-dir", type=Path, default=Path("evaluations") / "v10_mid_small_pit_2021_2026")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = parse_args(argv)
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
    s_cfg = V9SizingConfig(fixed_capital_inr=init_cap, compound_capital=bool(args.compound_capital))
    years = list(range(eval_start.year, eval_end.year + 1))

    allowed_tiers = (CapTier.MIDCAP, CapTier.SMALLCAP) if args.sebi_tiers == "MID_AND_SMALL" else None
    yearly_floors = None if args.min_mcap_cr is not None else dict(DEFAULT_YEARLY_MIN_MCAP_CR)
    flat_min = float(args.min_mcap_cr) if args.min_mcap_cr is not None else 0.0
    t0 = time.perf_counter()
    print(
        f"[v10] Loading AMFI PIT market cap archives ({years[0]}..{years[-1]}, "
        f"floors={yearly_floors or flat_min}, max={args.max_mcap_cr or 'NONE'}, tiers={args.sebi_tiers})...",
        flush=True,
    )
    pit_provider = PitAnnualMarketCapProvider.from_amfi_vault(
        args.amfi_dir,
        min_market_cap_cr=flat_min,
        min_market_cap_cr_by_year=yearly_floors,
        max_market_cap_cr=args.max_mcap_cr,
        allowed_sebi_tiers=allowed_tiers,
        regime_config=reg_cfg,
        years=years,
    )
    tier_table = TierIndexRegimeTable.from_vault(
        args.vault_root,
        start_date=warmup_start,
        end_date=eval_end,
        config=reg_cfg,
    )
    bundle = HistoricalFoundationDataLoader(args.db_path).load(
        warmup_start=warmup_start,
        eval_start=eval_start,
        eval_end=eval_end,
    )
    summaries = pit_provider.build_yearly_summaries(securities=bundle.securities)
    pit_union_isins: Set[str] = set()
    for yr in years:
        recs = pit_provider.eligible_records_for_year(yr, securities=bundle.securities)
        pit_union_isins.update(r.canonical_isin for r in recs)
    for sm in summaries:
        print(
            f"  [v10-PIT] {sm.effective_year} ({sm.amfi_period}): eligible={sm.eligible_count} "
            f"(Smallcap251+={sm.smallcap_eligible_count}->CNX_SMALLCAP, "
            f"Midcap101-250={sm.midcap_eligible_count}->CNX_MIDCAP, "
            f"Largecap1-100={sm.largecap_eligible_count}->NIFTY_500)",
            flush=True,
        )
    print(
        f"[v10] Loaded DB ({len(bundle.securities)} securities) in {time.perf_counter() - t0:.1f}s | "
        f"unique PIT-eligible ISINs (2021..2026)={len(pit_union_isins)}",
        flush=True,
    )

    t1 = time.perf_counter()
    scan = CausalSignalScanner(bundle).scan(
        eval_start=eval_start,
        eval_end=eval_end,
        progress_every=100,
        allowed_isins=pit_union_isins,
    )
    print(
        f"[v10] Scan complete in {time.perf_counter() - t1:.1f}s | "
        f"setups={len(scan.setup_detections)}, post_bos={len(scan.breakout_signals)}, orig_early={len(scan.early_breakout_signals)}",
        flush=True,
    )

    env = ControlledRiskEnvelope()
    v10_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=init_cap,
        variant=BacktestVariant.MODE_V10_PIT_MCAP_REGIME,
        controlled_risk_envelope=env,
        v9_tier_regime_table=tier_table,
        v9_quality_config=q_cfg,
        v9_sizing_config=s_cfg,
        v10_pit_mcap_provider=pit_provider,
    ).run_all_strategies(strategies=V10_STRATEGIES)

    v8_same_res = IsolatedStrategySimulator(
        bundle,
        scan,
        initial_equity=init_cap,
        variant=BacktestVariant.MODE_V8_CHARTINK_FAITHFUL,
        controlled_risk_envelope=env,
        universe_filter_mode="PIT_ANNUAL_AMFI_UNIVERSE",
        v10_pit_mcap_provider=pit_provider,
    ).run_all_strategies(strategies=V10_STRATEGIES)

    paths = V10Reporter(
        bundle=bundle,
        scan_result=scan,
        v10_results=v10_res,
        v8_same_universe_results=v8_same_res,
        pit_provider=pit_provider,
        tier_regime_table=tier_table,
        controlled_envelope=env,
        output_root=tmp_dir,
        regime_config=reg_cfg,
        v9_quality_config=q_cfg,
        v9_sizing_config=s_cfg,
        hf_db_path=args.db_path,
    ).generate_all()

    audit_data = json.loads(paths["audit_summary_json"].read_text(encoding="utf-8"))
    rec = audit_data["reconciliation"]
    assert rec["passed"] is True and rec["mismatches"] == 0, f"V10 reconciliation failed: {rec}"

    if out_dir.exists():
        shutil.rmtree(out_dir)
    tmp_dir.rename(out_dir)

    print(f"[v10] Complete. Reports written to {out_dir} | reconciliation mismatches={rec['mismatches']}", flush=True)
    for strat in V10_STRATEGIES:
        s10 = v10_res[strat].overall_summary
        print(
            f"  {strat:26s} | V10: {len(v10_res[strat].trades):3d} tr, Ret={s10.total_return_pct:+6.2f}%, "
            f"CAGR={s10.cagr_pct:+5.2f}%, Util={s10.avg_capital_utilization_pct:5.2f}%, MDD={s10.max_drawdown_pct:5.2f}%",
            flush=True,
        )


if __name__ == "__main__":
    main()
