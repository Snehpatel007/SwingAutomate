"""Isolated 2019-11-01..2021-12-31 NSE historical backfill runner.

Clones the frozen `evaluations/historical_foundation.db` into an isolated
database (`evaluations/historical_foundation_2019_2026.db`) with an isolated
hardlink-mirrored vault (`evaluations/historical_vault_2019_2026/`) so the
existing baseline database and vault remain 100% unmodified.
"""

from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import time

from swing_automate.data_foundation.benchmark_ingestor import (
    NiftyAndNseBenchmarkHttpFetcher,
    Phase5BenchmarkBackfillRunner,
)
from swing_automate.data_foundation.ca_ingestor import (
    CorporateActionsIngestor,
    NseCorporateActionsHttpFetcher,
)
from swing_automate.data_foundation.calendar_builder import TradingCalendarBuilder
from swing_automate.data_foundation.circuit_ingestor import (
    NseCircuitHttpFetcher,
    Phase4BackfillRunner,
)
from swing_automate.data_foundation.config import DataFoundationConfig
from swing_automate.data_foundation.nse_http_fetcher import (
    NseArchiveHttpFetcher,
    Phase2BackfillRunner,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository


def clone_foundation_db_and_vault(
    src_db: Path,
    src_vault: Path,
    dst_db: Path,
    dst_vault: Path,
) -> None:
    """Safely clone SQLite DB via online backup and hardlink immutable vault files."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    if not dst_db.exists():
        print(f"[backfill] Cloning DB {src_db} -> {dst_db}...", flush=True)
        src_conn = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(str(dst_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
    else:
        print(f"[backfill] Resuming existing isolated DB {dst_db}", flush=True)

    cfg = DataFoundationConfig(vault_root=dst_vault, db_path=dst_db)
    cfg.ensure_layout()

    if src_vault.exists():
        linked = 0
        for root, _, files in os.walk(src_vault):
            rel_root = Path(root).relative_to(src_vault)
            target_dir = dst_vault / rel_root
            target_dir.mkdir(parents=True, exist_ok=True)
            for fname in files:
                src_f = Path(root) / fname
                dst_f = target_dir / fname
                if not dst_f.exists():
                    os.link(src_f, dst_f)
                    linked += 1
        print(f"[backfill] Hardlink-mirrored {linked} existing vault artifacts into {dst_vault}", flush=True)


def main() -> None:
    t0 = time.perf_counter()
    repo_root = Path(__file__).resolve().parent.parent.parent
    src_db = repo_root / "evaluations" / "historical_foundation.db"
    src_vault = repo_root / "evaluations" / "historical_vault"
    dst_db = repo_root / "evaluations" / "historical_foundation_2019_2026.db"
    dst_vault = repo_root / "evaluations" / "historical_vault_2019_2026"

    clone_foundation_db_and_vault(src_db, src_vault, dst_db, dst_vault)

    cfg = DataFoundationConfig(vault_root=dst_vault, db_path=dst_db)
    repo = HistoricalFoundationRepository(cfg)

    # 1. Stage A: Benchmarks (NIFTY_50 / NIFTY_500 OHLC + TRI) for 2019-11-01..2021-12-31 + initial calendar
    print("[backfill] Stage A: Downloading 2019-11-01..2021-12-31 Nifty 50 / Nifty 500 OHLC + TRI...", flush=True)
    bench_fetcher = NiftyAndNseBenchmarkHttpFetcher()
    bench_runner = Phase5BenchmarkBackfillRunner(repo, bench_fetcher)
    bench_summary = bench_runner.run_backfill(
        start_date="2019-11-01",
        end_date="2021-12-31",
        include_ind_close_all=False,
    )
    print(
        f"[backfill] Stage A benchmarks: NIFTY_50={bench_summary.ohlc_results['NIFTY_50'].total_rows} rows, "
        f"NIFTY_500={bench_summary.ohlc_results['NIFTY_500'].total_rows} rows",
        flush=True,
    )

    # Build initial calendar using stored Nifty 50 historical JSON so weekends are marked WEEKEND
    cal_builder = TradingCalendarBuilder(repo)
    with repo.db.connect() as conn:
        n50_art = conn.execute(
            """
            SELECT local_relpath, logical_date, source_url
              FROM raw_artifact_manifest
             WHERE source_name = 'NIFTY_INDICES_HISTORICAL_API'
               AND logical_date = '2021-12-31'
               AND local_relpath LIKE '%nifty_50%'
             ORDER BY download_timestamp_utc DESC LIMIT 1
            """
        ).fetchone()
    if n50_art is not None:
        raw_n50 = (dst_vault / str(n50_art["local_relpath"])).read_bytes()
        cal_builder.ingest_nifty_index_sessions_json(
            raw_bytes=raw_n50,
            logical_date=str(n50_art["logical_date"]),
            filename=Path(str(n50_art["local_relpath"])).name,
            source_url=str(n50_art["source_url"]),
        )
    cal_init = cal_builder.build_calendar(start_date="2019-11-01", end_date="2021-12-31")
    print(
        f"[backfill] Initial calendar 2019-11-01..2021-12-31: trading={cal_init.confirmed_trading}, "
        f"exceptional={cal_init.exceptional_trading}, weekends={cal_init.weekends}, "
        f"unconfirmed_weekdays={cal_init.unconfirmed_unknown_weekdays}",
        flush=True,
    )

    # 2. Stage B: NSE CM Bhavcopy & sec_bhavdata_full delivery for 2019-11-01..2021-12-31
    print("[backfill] Stage B: Ingesting CM Bhavcopy & sec_bhavdata_full (2019-11-01..2021-12-31)...", flush=True)
    archive_fetcher = NseArchiveHttpFetcher(request_delay_seconds=0.02, timeout_seconds=25.0)
    try:
        p2_runner = Phase2BackfillRunner(repo, archive_fetcher)
        p2_sum = p2_runner.run(
            date(2019, 11, 1),
            date(2021, 12, 31),
            allow_new_security_discovery=True,
            partition_key="2019_2021_backfill",
            checkpoint_every=25,
        )
    finally:
        archive_fetcher.close()
    print(
        f"[backfill] Stage B complete: bhav_ingested={p2_sum.bhavcopy_ingested_dates}, "
        f"bhav_404={p2_sum.bhavcopy_missing_404_dates}, deliv_ingested={p2_sum.delivery_ingested_dates}, "
        f"ohlcv_rows={p2_sum.total_ohlcv_rows_inserted}, missing_confirmed={len(p2_sum.missing_confirmed_trading_dates)}",
        flush=True,
    )

    # Rebuild calendar with Bhavcopy evidence now populated
    cal_final = cal_builder.build_calendar(start_date="2019-11-01", end_date="2021-12-31")
    print(
        f"[backfill] Rebuilt calendar: trading={cal_final.confirmed_trading}, "
        f"exceptional={cal_final.exceptional_trading}, weekends={cal_final.weekends}",
        flush=True,
    )

    # 3. Stage C: Corporate Actions 2019-01-01..2021-12-31
    print("[backfill] Stage C: Fetching & ingesting NSE Corporate Actions (2019-01-01..2021-12-31)...", flush=True)
    ca_fetcher = NseCorporateActionsHttpFetcher(request_delay_seconds=0.1)
    try:
        url_ca, status_ca, raw_ca = ca_fetcher.fetch_range(date(2019, 1, 1), date(2021, 12, 31))
    finally:
        ca_fetcher.close()
    ca_res = CorporateActionsIngestor(repo).ingest_corporate_actions_bytes(
        raw_ca,
        logical_date="2021-12-31",
        filename="nse_corporate_actions_2019_01_01_to_2021_12_31.json",
        source_url=url_ca,
        http_status=status_ca,
    )
    print(
        f"[backfill] Stage C CA complete: total_rows={ca_res.total_source_rows}, "
        f"inserted={ca_res.inserted_events}, pending_review={ca_res.pending_manual_review_events}, "
        f"unresolved_id={ca_res.unresolved_identity_events}",
        flush=True,
    )

    # 4. Stage D: Circuit Bands (2020-01-01..2021-12-31) & ind_close_all reconciliation (2019-11-01..2021-12-31)
    print("[backfill] Stage D1: Ingesting sec_list & eq_band_changes (2020-01-01..2021-12-31)...", flush=True)
    circ_fetcher = NseCircuitHttpFetcher(request_delay_seconds=0.02, timeout_seconds=25.0)
    try:
        p4_runner = Phase4BackfillRunner(repo, circ_fetcher)
        p4_sum = p4_runner.run(
            date(2020, 1, 1),
            date(2021, 12, 31),
            partition_key="circuit_2020_2021",
            checkpoint_every=25,
        )
    finally:
        circ_fetcher.close()
    print(
        f"[backfill] Stage D1 circuit complete: sec_list_ingested={p4_sum.sec_list_ingested_dates}, "
        f"rows={p4_sum.total_circuit_rows_inserted}, missing_confirmed={len(p4_sum.missing_confirmed_sec_list_dates)}",
        flush=True,
    )

    print("[backfill] Stage D2: Ingesting ind_close_all for benchmark reconciliation...", flush=True)
    bench_full = bench_runner.run_backfill(
        start_date="2019-11-01",
        end_date="2021-12-31",
        include_ind_close_all=True,
        sleep_seconds=0.02,
    )
    print(
        f"[backfill] Stage D2 complete: ind_close_ingested={bench_full.ind_close_ingested_dates}, "
        f"missing_404={len(bench_full.ind_close_missing_404_dates)}, elapsed={time.perf_counter() - t0:.1f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
