# Phase 2 — Historical Raw OHLCV & Delivery Quality Report

- **Report ID:** `p2_qr_5ac5c1a0f6c7444f`
- **Generated At (UTC):** `2026-12-12T06:26:42.023406+00:00`
- **Coverage Window:** `2022-01-01` .. `2026-12-31`
- **Overall Status:** **PASS**
- **SHA-256 Artifact Verification:** `2450` / `2450` verified (`0` failed)

## 1. Raw Daily OHLCV (`raw_daily_ohlcv`)
- Total immutable bars: **3,421,844**
- Distinct trading dates: **1223** (`2022-01-03` .. `2026-12-08`)
- Distinct canonical ISINs: **7,191**
- Post-Phase 2 `security_master`: **7,191** ISINs, **11,403** `symbol_history` intervals

| Year | Trading Days | Total Bars | Distinct ISINs | `TRADED_PRESENT` | `VERIFIED_ZERO_TRADE_OR_HALT` |
|---:|---:|---:|---:|---:|---:|
| 2022 | 248 | 557,031 | 3,030 | 557,031 | 0 |
| 2023 | 246 | 605,228 | 3,594 | 605,228 | 0 |
| 2024 | 249 | 693,111 | 4,080 | 693,111 | 0 |
| 2025 | 249 | 763,610 | 4,536 | 763,610 | 0 |
| 2026 | 231 | 802,864 | 5,463 | 802,864 | 0 |

## 2. Raw Daily Delivery (`raw_daily_delivery` from `sec_bhavdata_full`)
- Total immutable delivery rows: **3,296,402**
- Distinct dates: **1222** (`2022-01-03` .. `2026-12-08`)
- Distinct canonical ISINs: **5,191**

| Year | Trading Days | Delivery Rows | `DELIVERY_AVAILABLE` | `NOT_APPLICABLE_T2T_DASH` | `MISSING_DELIVERY_FIELDS` |
|---:|---:|---:|---:|---:|---:|
| 2022 | 247 | 550,996 | 508,564 | 42,432 | 0 |
| 2023 | 246 | 595,429 | 538,370 | 57,059 | 0 |
| 2024 | 249 | 660,303 | 580,409 | 79,894 | 0 |
| 2025 | 249 | 725,290 | 662,365 | 62,925 | 0 |
| 2026 | 231 | 764,384 | 712,974 | 51,410 | 0 |

## 3. Daily Source Coverage Breakdown (`daily_ingestion_coverage`)

| Dataset Family | Expected Calendar Status | Source Status | Days | Total Rows | Accepted | Rejected | Unresolved ID | New ISINs |
|---|---|---|---:|---:|---:|---:|---:|---:|
| `CM_BHAVCOPY` | `CONFIRMED_HOLIDAY` | `HOLIDAY_SKIPPED` | 552 | 0 | 0 | 0 | 0 | 0 |
| `CM_BHAVCOPY` | `CONFIRMED_TRADING` | `INGESTED` | 1207 | 3,370,388 | 3,370,171 | 217 | 0 | 2,124 |
| `CM_BHAVCOPY` | `EXCEPTIONAL_TRADING` | `INGESTED` | 9 | 25,435 | 25,435 | 0 | 0 | 4 |
| `CM_BHAVCOPY` | `UNCONFIRMED_UNKNOWN` | `INGESTED` | 7 | 26,238 | 26,238 | 0 | 0 | 296 |
| `CM_BHAVCOPY` | `UNCONFIRMED_UNKNOWN` | `MISSING_SOURCE_404` | 28 | 0 | 0 | 0 | 0 | 0 |
| `SEC_BHAVDATA_FULL` | `CONFIRMED_HOLIDAY` | `HOLIDAY_SKIPPED` | 552 | 0 | 0 | 0 | 0 | 0 |
| `SEC_BHAVDATA_FULL` | `CONFIRMED_TRADING` | `INGESTED` | 1206 | 3,246,588 | 3,246,588 | 0 | 0 | 0 |
| `SEC_BHAVDATA_FULL` | `CONFIRMED_TRADING` | `REJECTED_SCHEMA` | 1 | 0 | 0 | 0 | 0 | 0 |
| `SEC_BHAVDATA_FULL` | `EXCEPTIONAL_TRADING` | `INGESTED` | 9 | 24,775 | 24,775 | 0 | 0 | 0 |
| `SEC_BHAVDATA_FULL` | `UNCONFIRMED_UNKNOWN` | `INGESTED` | 7 | 25,039 | 25,039 | 0 | 0 | 0 |
| `SEC_BHAVDATA_FULL` | `UNCONFIRMED_UNKNOWN` | `MISSING_SOURCE_404` | 1 | 0 | 0 | 0 | 0 | 0 |
| `SEC_BHAVDATA_FULL` | `UNCONFIRMED_UNKNOWN` | `REJECTED_STALE_DATE` | 27 | 0 | 0 | 0 | 0 | 0 |

## 4. Quarantined Payloads & Stale-Date Rejections
- Quarantined count: **1**
  - `quar_24968c459d3945b0b5532ca68b3c451f` | `NSE_SEC_BHAVDATA_FULL` | `2022-08-08` | HTTP `200` | SCHEMA_OR_PARSE_ERROR: Expected exactly 1 CSV member in Bhavcopy ZIP 'sec_bhavdata_full_08082022.csv', found []

## 5. Missing Confirmed Sessions & Identity Exception Counts
- Confirmed/exceptional dates missing CM Bhavcopy: **0** `[]`
- Confirmed/exceptional dates missing `sec_bhavdata_full`: **1** `['2022-08-08']`
- Phase 1 `UNCONFIRMED_UNKNOWN` weekdays with Bhavcopy INGESTED: **7** `['2026-11-30', '2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04', '2026-12-07', '2026-12-08']`
- Phase 1 `UNCONFIRMED_UNKNOWN` weekdays returning 404 (not fabricated): **28**

| Exception Kind | Resolution Status | Count |
|---|---|---:|
| `CALENDAR_SOURCE_DISCREPANCY` | `INFORMATIONAL` | 1 |
| `CALENDAR_UNCONFIRMED_WEEKDAY` | `UNRESOLVED` | 51 |
| `DELISTED_OUTSIDE_BHAVCOPY_COVERAGE` | `INFORMATIONAL` | 327 |
| `MISSING_EXCHANGE_SESSION_SOURCE` | `UNRESOLVED` | 1 |
| `SYMBOLCHANGE_AMBIGUOUS` | `AMBIGUOUS` | 84 |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | 462 |
| `UNCONFIRMED_EXIT_MISSING_CIRCULAR` | `UNRESOLVED` | 341 |
