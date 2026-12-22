# Phase 5B — Point-in-Time Nifty 50 & Nifty 500 Constituent Readiness Report

- **Report ID:** `p5b_qr_5bde890b5f7741dd`
- **Generated At (UTC):** `2026-12-13T14:10:04.978667+00:00`
- **Coverage Window:** `2022-01-01` .. `2026-12-08`
- **PIT Membership Complete:** `False`
- **Overall Status:** **PARTIAL** (Quality Score: `15.0`)

## Commercial EOD Procurement Inspection

- **Directory Inspected:** `/Users/snehpatel/Desktop/SwingAutomate/evaluations/historical_vault/pit_universe/vendor_eod`
- **Status:** `UNAVAILABLE_PROCUREMENT_REQUIRED` (`available=False`)
- **Notes:** No commercial NSE/Nifty Indices historical EOD constituent history found locally; official reconstruction requires either vendor procurement or manual download of Jan-2022 baseline + all 2022-2026 semi-annual/ad-hoc reconstitution circulars.

## Index PIT Validation Summary

| Index | Status | Anchor Rows | Jan-2022 Baseline | Verified Events | Intervals | Dates Matching Exact Count | Anchor Parity | Blockers |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| `NIFTY_50` | `INCOMPLETE_PROCUREMENT_OR_MANUAL_AUDIT_REQUIRED` | 50/50 | 0 | 0 | 0 | 0/1216 | False | 1 |
| `NIFTY_500` | `INCOMPLETE_PROCUREMENT_OR_MANUAL_AUDIT_REQUIRED` | 500/500 | 0 | 0 | 0 | 0/1216 | False | 1 |

## Historical Merger Watchlist Audit (`HDFC`, `IDFC`, `MINDTREE`)

- **HDFC:** ISIN=INE001A01036, status=ACTIVE, delist_date=None, raw_ohlcv_bars=383 (2022-01-03..2023-07-12), pit_merger_exit_events=0
- **IDFC:** ISIN=INE043D01016, status=ACTIVE, delist_date=None, raw_ohlcv_bars=688 (2022-01-03..2024-10-09), pit_merger_exit_events=0
- **MINDTREE:** ISIN=INE018I01017, status=ACTIVE, delist_date=None, raw_ohlcv_bars=224 (2022-01-03..2022-11-22), pit_merger_exit_events=0

## Blocking Exceptions (2)

- `[BLOCKER]` `NIFTY_50` `MISSING_PROCURED_EOD_AND_JAN2022_BASELINE`: Neither commercial historical EOD constituent history (/Users/snehpatel/Desktop/SwingAutomate/evaluations/historical_vault/pit_universe/vendor_eod) nor audited Jan-2022 baseline exists for NIFTY_50. Zero synthetic intervals created.
- `[BLOCKER]` `NIFTY_500` `MISSING_PROCURED_EOD_AND_JAN2022_BASELINE`: Neither commercial historical EOD constituent history (/Users/snehpatel/Desktop/SwingAutomate/evaluations/historical_vault/pit_universe/vendor_eod) nor audited Jan-2022 baseline exists for NIFTY_500. Zero synthetic intervals created.

## PIT Artifact SHA-256 Verification

- Checked: `2`
- Verified OK: `2`
- Failed: `0`
