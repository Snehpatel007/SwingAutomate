# Kite GTT Dry-Run Readiness Audit (`D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1`, `dry_run=True`)

- **Broker Mode:** Strictly dry-run (`SimulatedBrokerGTTClient`); zero live Kite orders placed.
- **Primary Variant Audited:** `D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1`
- **Broker-Reconciled GTT Audit Events Logged:** `1190`
- **Trades Confirmed `SYNCED` at Broker Simulator:** `225`
- **Action Breakdown:** `{'MODIFY_GTT': 959, 'PLACE_GTT': 231}`
- **Sync State Breakdown:** `{'MODIFY_REJECTED_LOCAL_DIVERGENCE': 6, 'SYNCED': 1184}`

## Remaining Live Integration Requirements
- 1. Bind concrete `kiteconnect.KiteConnect` client implementing `BrokerGTTClientProtocol` (`place_gtt`, `modify_gtt`, `get_gtts`) using daily rotated `KITE_ACCESS_TOKEN` / OAuth session flow.
- 2. Map NSE canonical ISIN + active series (EQ/BE) to Kite `instrument_token` & `tradingsymbol` from daily `/instruments/NSE` master dump before pre-market session.
- 3. Handle Kite single-leg vs two-leg (OCO) GTT conversion when partial profit booking target + trailing stop coexist on remaining shares.
- 4. Add pre-market corporate-action hook to cancel & re-arm GTTs cleanly on split/bonus ex-dates (`ex_date - 1` EOD vs `ex_date` pre-open) since NSE purges/adjusts pending orders while broker GTTs may disable or trigger on unadjusted price.
- 5. Persist `LocalGTTPositionBinding` and `GTTAuditEntry` into SQLite so process restarts reconcile against live `get_gtts()` without duplicate placement or orphaned stops.
- 6. Add rate-limit backoff (<= 3 requests/sec) and Telegram alerting on `MODIFY_REJECTED_LOCAL_DIVERGENCE` or `INVALID_STOP_ABOVE_LTP` (gap-down through stop).
