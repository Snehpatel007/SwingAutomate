"""Historical NSE Nifty 500 + Equity Data Fetcher and End-to-End 2024–2026 YTD Backtest Runner."""

from __future__ import annotations

import argparse
import csv
from datetime import date
import io
import json
import logging
import os
from pathlib import Path
import time as pytime
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd
import requests

from swing_automate.backtest_engine.data_universe import (
    DEFAULT_BACKTEST_EQUITIES,
    HistoricalBacktestDataLoader,
    PITConstituentMetadata,
    PITUniverseManager,
)
from swing_automate.backtest_engine.models import (
    AblationMode,
    BacktestConfig,
    BacktestResult,
    CorporateActionEvent,
    PriceBasisMode,
    SimulationMode,
    UniverseScope,
)
from swing_automate.backtest_engine.pipeline import BacktestEngine, export_backtest_artifacts

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

ARTIFACTS_DIR = Path(__file__).resolve().parent.parent.parent / "evaluations" / "m7_backtest"
CONSTITUENTS_CSV = ARTIFACTS_DIR / "nifty500_constituents.csv"


def fetch_nifty500_constituents() -> List[Tuple[str, str, str]]:
    """Fetch current Nifty 500 constituents (Symbol, Industry, Series) from NiftyIndices, caching locally."""
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    if CONSTITUENTS_CSV.exists():
        rows: List[Tuple[str, str, str]] = []
        with open(CONSTITUENTS_CSV, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for r in reader:
                sym = (r.get("Symbol") or "").strip().upper()
                ind = (r.get("Industry") or "General").strip()
                if sym:
                    rows.append((sym, ind, ind))
        if len(rows) >= 450:
            return rows

    urls = [
        "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
        "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
    ]
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
        "Accept": "text/csv,application/xhtml+xml,*/*",
    }
    for url in urls:
        try:
            resp = requests.get(url, headers=headers, timeout=20)
            if resp.status_code == 200 and "Symbol" in resp.text:
                CONSTITUENTS_CSV.write_text(resp.text, encoding="utf-8")
                rows = []
                reader = csv.DictReader(io.StringIO(resp.text))
                for r in reader:
                    sym = (r.get("Symbol") or "").strip().upper()
                    ind = (r.get("Industry") or "General").strip()
                    if sym:
                        rows.append((sym, ind, ind))
                if len(rows) >= 450:
                    logger.info("Downloaded %d Nifty 500 constituents from %s", len(rows), url)
                    return rows
        except Exception as exc:
            logger.warning("Failed fetching Nifty 500 list from %s: %s", url, exc)

    # Fallback: DEFAULT_BACKTEST_EQUITIES (disclosed explicitly as incomplete quorum < 450)
    return [(sym, sec, ind) for sym, (sec, ind) in DEFAULT_BACKTEST_EQUITIES.items()]


DEFAULT_PIT_LISTING_CSV = ARTIFACTS_DIR / "pit_listing_delisting.csv"
DEFAULT_PIT_INTERVALS_CSV = ARTIFACTS_DIR / "pit_index_intervals.csv"


def load_historical_execution_bundle(
    start_date: date = date(2023, 1, 1),
    end_date: date = date(2026, 12, 2),
    offline_cache_only: bool = True,
    pit_listing_csv: Optional[Path] = None,
    pit_index_intervals_csv: Optional[Path] = None,
    prefer_raw_and_ca: bool = True,
    allow_static_csv_breadth_proxy: bool = False,
    cache_db_path: Optional[Path] = None,
    universe_scope: UniverseScope = UniverseScope.CONSTRUCTED_RESEARCH_UNIVERSE,
) -> Tuple[
    Dict[str, pd.DataFrame],
    Optional[Dict[str, pd.DataFrame]],
    Dict[Tuple[str, date], List[CorporateActionEvent]],
    pd.DataFrame,
    pd.DataFrame,
    PITUniverseManager,
    PriceBasisMode,
]:
    """
    Load historical dataset for M7 with strict separation of:
    1) Verified PIT membership archives (from_effective_dated_csvs) vs non-PIT constructed sample
       (never fabricates Nifty 500 membership intervals or pairs Microcap 250 substitutes).
    2) Raw unadjusted OHLCV + CA tables (when cached/fetched with actions=True) vs
       legacy retrospectively adjusted OHLCV cache (explicitly marked exploratory proxy).
    """
    loader = HistoricalBacktestDataLoader(db_path=cache_db_path)
    constituents = fetch_nifty500_constituents()
    constituent_symbols = [sym for sym, _, _ in constituents]
    symbols: List[str] = list(constituent_symbols)
    seen_syms: Set[str] = set(symbols)
    for sym in DEFAULT_BACKTEST_EQUITIES:
        if sym not in seen_syms:
            symbols.append(sym)
            seen_syms.add(sym)

    use_raw_ca = prefer_raw_and_ca and loader.has_raw_and_ca_cache()
    raw_data: Optional[Dict[str, pd.DataFrame]] = None
    ca_map: Dict[Tuple[str, date], List[CorporateActionEvent]] = {}

    if not offline_cache_only:
        logger.info("Fetching benchmarks + %d equities (adjusted cache + raw/CA yfinance)...", len(symbols))
        all_needed_syms = ["NIFTY50", "NIFTY500"] + symbols
        loader.fetch_and_cache_yfinance(all_needed_syms, start_date=start_date, end_date=end_date)
        if prefer_raw_and_ca:
            raw_fetched, ca_fetched = loader.fetch_raw_and_ca_yfinance(
                symbols, start_date=start_date, end_date=end_date
            )
            use_raw_ca = bool(raw_fetched) and loader.has_raw_and_ca_cache()
            if use_raw_ca:
                raw_data = raw_fetched
                ca_map = ca_fetched

    cached_adj = set(loader.list_cached_symbols())
    cached_raw = set(loader.list_raw_cached_symbols()) if use_raw_ca else set()

    if use_raw_ca:
        if raw_data is None:
            raw_data = {}
            for s in symbols:
                if s in cached_raw:
                    df_r = loader.load_raw_symbol_df(s, start_date=start_date, end_date=end_date)
                    if not df_r.empty:
                        raw_data[s] = df_r
        if not ca_map:
            ca_map = loader.load_corporate_actions(start_date=start_date, end_date=end_date)
        n50_df = loader.load_symbol_df("NIFTY50", start_date=start_date, end_date=end_date)
        n500_df = loader.load_symbol_df("NIFTY500", start_date=start_date, end_date=end_date)
        analytical_data = {s: df.copy() for s, df in raw_data.items()}
        price_basis = PriceBasisMode.RAW_UNADJUSTED_WITH_PIT_CA
    else:
        analytical_data = {}
        for s in symbols:
            if s in cached_adj:
                df_a = loader.load_symbol_df(s, start_date=start_date, end_date=end_date)
                if not df_a.empty:
                    analytical_data[s] = df_a
        n50_df = loader.load_symbol_df("NIFTY50", start_date=start_date, end_date=end_date) if "NIFTY50" in cached_adj else pd.DataFrame()
        n500_df = loader.load_symbol_df("NIFTY500", start_date=start_date, end_date=end_date) if "NIFTY500" in cached_adj else pd.DataFrame()
        price_basis = PriceBasisMode.RETROSPECTIVELY_ADJUSTED_OHLCV_EXPLORATORY

    # Universe construction: genuine effective-dated PIT CSVs if present; else honest constructed research sample
    listing_path = pit_listing_csv if pit_listing_csv is not None else (DEFAULT_PIT_LISTING_CSV if DEFAULT_PIT_LISTING_CSV.exists() else None)
    intervals_path = pit_index_intervals_csv if pit_index_intervals_csv is not None else (DEFAULT_PIT_INTERVALS_CSV if DEFAULT_PIT_INTERVALS_CSV.exists() else None)

    if listing_path is not None and listing_path.exists() and intervals_path is not None and intervals_path.exists():
        uni = PITUniverseManager.from_effective_dated_csvs(
            listing_delisting_csv=listing_path,
            index_intervals_csv=intervals_path,
            universe_scope=universe_scope,
        )
    else:
        meta: Dict[str, PITConstituentMetadata] = {}
        constituent_set = set(constituent_symbols)
        for sym, sec, ind in constituents:
            df_m = analytical_data.get(sym)
            first_d = df_m.index.min().date() if (df_m is not None and not df_m.empty) else None
            intervals = [(first_d, None)] if (allow_static_csv_breadth_proxy and first_d is not None) else []
            meta[sym] = PITConstituentMetadata(
                symbol=sym,
                sector=sec,
                industry=ind,
                listing_date=first_d,
                nifty500_intervals=intervals,
            )
        for sym, (sec, ind) in DEFAULT_BACKTEST_EQUITIES.items():
            if sym not in meta:
                df_m = analytical_data.get(sym)
                first_d = df_m.index.min().date() if (df_m is not None and not df_m.empty) else None
                meta[sym] = PITConstituentMetadata(
                    symbol=sym,
                    sector=sec,
                    industry=ind,
                    listing_date=first_d,
                    nifty500_intervals=[],
                )
        n500_src = (
            "STATIC_2026_CSV_EXPLORATORY_PROXY_ONLY"
            if allow_static_csv_breadth_proxy
            else "NONE_MISSING_PIT_REBALANCE_ARCHIVE"
        )
        uni = PITUniverseManager(
            metadata=meta,
            universe_scope=universe_scope,
            has_pit_rebalance_logs=False,
            has_delisted_securities=False,
            has_listing_dates=False,
            nifty500_source=n500_src,
        )
        if not allow_static_csv_breadth_proxy:
            uni.warnings.append(
                "M6_BREADTH_NO_PIT_INDEX_INTERVALS: is_in_nifty500 returns False without effective-dated PIT rebalance CSVs; frozen M6 fails closed to DEFENSIVE_PRESERVATION."
            )
        if not constituent_set:
            uni.warnings.append("MISSING_CONSTITUENTS_CSV: Loaded fallback DEFAULT_BACKTEST_EQUITIES only.")

    return analytical_data, raw_data, ca_map, n50_df, n500_df, uni, price_basis


def download_historical_dataset(
    start_date: date = date(2023, 1, 1),
    end_date: date = date(2026, 12, 2),
    offline_cache_only: bool = True,
    pit_listing_csv: Optional[Path] = None,
    pit_index_intervals_csv: Optional[Path] = None,
    prefer_raw_and_ca: bool = True,
    allow_static_csv_breadth_proxy: bool = False,
    cache_db_path: Optional[Path] = None,
) -> Tuple[Dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame, PITUniverseManager]:
    """Backward-compatible wrapper returning (analytical_data, n50_df, n500_df, universe_manager)."""
    analytical_data, _, _, n50_df, n500_df, uni, _ = load_historical_execution_bundle(
        start_date=start_date,
        end_date=end_date,
        offline_cache_only=offline_cache_only,
        pit_listing_csv=pit_listing_csv,
        pit_index_intervals_csv=pit_index_intervals_csv,
        prefer_raw_and_ca=prefer_raw_and_ca,
        allow_static_csv_breadth_proxy=allow_static_csv_breadth_proxy,
        cache_db_path=cache_db_path,
    )
    return analytical_data, n50_df, n500_df, uni


def _run_single_ablation_worker(args: Tuple[str, date, date, bool, Optional[str], Optional[str]]) -> BacktestResult:
    """Isolated worker executing a single backtest/ablation mode from local SQLite cache."""
    ab_value, start_date, end_date, allow_static_proxy, pit_list_str, pit_int_str = args
    logging.getLogger("swing_automate.cycle_engine").setLevel(logging.WARNING)
    logging.getLogger("swing_automate.setup_engine").setLevel(logging.WARNING)
    logging.getLogger("swing_automate.scoring_engine").setLevel(logging.WARNING)
    logging.getLogger("swing_automate.risk_engine").setLevel(logging.WARNING)

    ab = AblationMode(ab_value)
    t0 = pytime.time()
    analytical_data, raw_data, ca_map, n50_df, n500_df, uni, price_basis = load_historical_execution_bundle(
        start_date=date(2023, 1, 1),
        end_date=end_date,
        offline_cache_only=True,
        pit_listing_csv=Path(pit_list_str) if pit_list_str else None,
        pit_index_intervals_csv=Path(pit_int_str) if pit_int_str else None,
        prefer_raw_and_ca=True,
        allow_static_csv_breadth_proxy=allow_static_proxy,
    )
    sim_mode = (
        SimulationMode.MODE_B_FORWARD_CAUSAL
        if price_basis == PriceBasisMode.RAW_UNADJUSTED_WITH_PIT_CA
        else SimulationMode.MODE_A_EXPLORATORY
    )
    cfg = BacktestConfig(
        initial_equity=500000.0,
        simulation_mode=sim_mode,
        ablation_mode=ab,
        universe_scope=uni.effective_universe_scope,
        price_basis_mode=price_basis,
    )
    engine = BacktestEngine(config=cfg, universe=uni)
    res = engine.run(
        market_data=analytical_data,
        benchmark_n50_df=n50_df,
        benchmark_n500_df=n500_df,
        start_date=start_date,
        end_date=end_date,
        corporate_actions=ca_map or None,
        raw_market_data=raw_data,
    )
    export_backtest_artifacts(res, ARTIFACTS_DIR)
    dt = pytime.time() - t0
    s = res.overall_summary
    logger.info(
        "Completed [%s] in %.1fs | Basis=%s | Scope=%s | Equity %.2f -> %.2f | CAGR=%s%% MDD=%.2f%% Trades=%d WR=%s PF=%s AvgR=%s Sortino=%s",
        ab.value, dt, price_basis.value, uni.effective_universe_scope.value,
        s.initial_equity, s.terminal_equity, s.cagr_pct, s.max_drawdown_pct,
        s.total_closed_trades, s.win_rate_pct, s.profit_factor, s.avg_r_multiple, s.sortino_ratio,
    )
    return res


def run_all_backtests(
    start_date: date = date(2024, 1, 1),
    end_date: date = date(2026, 12, 2),
    allow_static_csv_breadth_proxy: bool = False,
    pit_listing_csv: Optional[Path] = None,
    pit_index_intervals_csv: Optional[Path] = None,
) -> Dict[str, BacktestResult]:
    from concurrent.futures import ProcessPoolExecutor
    import multiprocessing

    for env_k in ("VECLIB_MAXIMUM_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(env_k, "1")

    analytical_data, _, _, n50_df, n500_df, uni, price_basis = load_historical_execution_bundle(
        start_date=date(2023, 1, 1),
        end_date=end_date,
        offline_cache_only=True,
        pit_listing_csv=pit_listing_csv,
        pit_index_intervals_csv=pit_index_intervals_csv,
        prefer_raw_and_ca=True,
        allow_static_csv_breadth_proxy=allow_static_csv_breadth_proxy,
    )
    if n50_df.empty or n500_df.empty or len(analytical_data) < 50:
        raise RuntimeError(
            f"Insufficient historical data: NSEI={len(n50_df)}, CRSLDX={len(n500_df)}, equities={len(analytical_data)}"
        )

    logger.info(
        "Dataset ready: %d equities (%s, scope=%s), NSEI %d rows (%s..%s), CRSLDX %d rows (%s..%s)",
        len(analytical_data),
        price_basis.value,
        uni.effective_universe_scope.value,
        len(n50_df), n50_df.index.min().date(), n50_df.index.max().date(),
        len(n500_df), n500_df.index.min().date(), n500_df.index.max().date(),
    )

    modes = [
        AblationMode.NONE,
        AblationMode.CAPITAL_THROTTLE_DISABLED,
        AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING,
        AblationMode.UPTREND_LOCKED_BENCHMARK,
        AblationMode.REGIME_GATE_DISABLED_ZERO_SIZING,
    ]
    pit_l = str(pit_listing_csv) if pit_listing_csv else None
    pit_i = str(pit_index_intervals_csv) if pit_index_intervals_csv else None
    tasks = [(ab.value, start_date, end_date, allow_static_csv_breadth_proxy, pit_l, pit_i) for ab in modes]
    results: Dict[str, BacktestResult] = {}
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=min(5, len(tasks)), mp_context=ctx) as pool:
        for res in pool.map(_run_single_ablation_worker, tasks):
            results[res.ablation_label] = res

    comp = {
        mode: {
            "run_config": {
                "initial_equity": res.config.initial_equity,
                "simulation_mode": res.config.simulation_mode.value,
                "ablation_mode": res.config.ablation_mode.value,
                "universe_scope": res.config.universe_scope.value,
                "price_basis_mode": res.config.price_basis_mode.value if res.config.price_basis_mode else None,
                "fee_slab_mode": res.config.fee_slab_mode.value,
                "dp_charge_total": res.config.dp_charge_total,
                "risk_free_rate_annual": res.config.risk_free_rate_annual,
                "annualization_days": res.config.annualization_days,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
            },
            "overall": res.overall_summary.__dict__,
            "periods": {p: ps.__dict__ for p, ps in res.period_summaries.items()},
            "setup_attribution": res.setup_attribution,
            "regime_attribution": res.regime_attribution,
            "universe_quality": res.universe_quality,
            "price_integrity": res.price_integrity,
            "execution_quality": res.execution_quality,
            "event_path_coverage": res.event_path_coverage,
            "disclosures": res.disclosures,
            "warnings": res.warnings,
        }
        for mode, res in results.items()
    }
    with open(ARTIFACTS_DIR / "comparison_report.json", "w", encoding="utf-8") as f:
        json.dump(comp, f, indent=2, default=str)

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="M7 Historical Dataset Loader & 5-Mode Ablation Runner")
    parser.add_argument("action", nargs="?", default="run", choices=["run", "download"])
    parser.add_argument("--allow-static-breadth-proxy", action="store_true", help="Exploratory only: use static constituent CSV for M6 breadth (survivorship biased)")
    parser.add_argument("--pit-listing-csv", type=Path, default=None, help="Effective-dated listing/delisting CSV path")
    parser.add_argument("--pit-index-intervals-csv", type=Path, default=None, help="Effective-dated Nifty500/50 intervals CSV path")
    args = parser.parse_args()
    if args.action == "download":
        load_historical_execution_bundle(
            offline_cache_only=False,
            pit_listing_csv=args.pit_listing_csv,
            pit_index_intervals_csv=args.pit_index_intervals_csv,
            allow_static_csv_breadth_proxy=args.allow_static_breadth_proxy,
        )
    else:
        run_all_backtests(
            allow_static_csv_breadth_proxy=args.allow_static_breadth_proxy,
            pit_listing_csv=args.pit_listing_csv,
            pit_index_intervals_csv=args.pit_index_intervals_csv,
        )
