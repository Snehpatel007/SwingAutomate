# Phase 4 — Historical Circuit Band Ingestion & M4 Gate 10 Replay Report

- **Report ID:** `p4_qr_df1cba647e514238`
- **Generated At (UTC):** `2026-12-12T15:06:37.637647+00:00`
- **Coverage Window:** `2022-01-01` .. `2026-12-31`
- **Overall Status:** **PASS**
- **Vault SHA-256 Verification:** `2428` / `2428` verified (`0` failed)

## 1. Historical Circuit Band Ledger (`daily_circuit_bands`)
- Total circuit rows: **3,216,027**
- Distinct trading dates: **1221** (`2022-01-03` .. `2026-12-08`)
- Distinct resolved canonical ISINs: **4,410**
- Core equity OHLCV (`EQ`/`BE`/`SM`/`BZ`) circuit match rate: **3,009,301** / **3,028,728** (**99.36%**)
- Missing confirmed trading dates for `SEC_LIST`: **2** `['2022-05-10', '2022-07-12']`

| Year | Dates | Total Rows | `FIXED_BAND` | `EXPLICIT_NO_BAND` | Unresolved/Ambiguous ID | Conflicting/Corrupted |
|---:|---:|---:|---:|---:|---:|---:|
| 2022 | 246 | 518,888 | 469,984 | 48,896 | 4,310 | 8 |
| 2023 | 246 | 561,920 | 515,332 | 46,585 | 3,682 | 3 |
| 2024 | 249 | 641,414 | 591,755 | 45,841 | 3,256 | 3,818 |
| 2025 | 249 | 722,865 | 668,684 | 54,180 | 2,820 | 1 |
| 2026 | 231 | 770,940 | 700,705 | 70,223 | 2,255 | 4 |

## 2. Daily Coverage Breakdown (`circuit_daily_coverage`)

| Dataset Family | Expected Day Status | Source Status | Days | Total Rows | Fixed Band | No Band | Unresolved ID | Conflicting | Reconciled Changes |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `EQ_BAND_CHANGES` | `CONFIRMED_HOLIDAY` | `HOLIDAY_SKIPPED` | 552 | 0 | 0 | 0 | 0 | 0 | 0 |
| `EQ_BAND_CHANGES` | `CONFIRMED_TRADING` | `EMPTY_0_ROWS` | 7 | 0 | 0 | 0 | 0 | 0 | 0 |
| `EQ_BAND_CHANGES` | `CONFIRMED_TRADING` | `INGESTED` | 1184 | 23,017 | 0 | 0 | 36 | 31 | 22,778 |
| `EQ_BAND_CHANGES` | `EXCEPTIONAL_TRADING` | `INGESTED` | 9 | 3,966 | 0 | 0 | 15 | 3,803 | 162 |
| `EQ_BAND_CHANGES` | `UNCONFIRMED_UNKNOWN` | `INGESTED` | 7 | 305 | 0 | 0 | 0 | 0 | 304 |
| `EQ_BAND_CHANGES` | `UNCONFIRMED_UNKNOWN` | `MISSING_SOURCE_404` | 28 | 0 | 0 | 0 | 0 | 0 | 0 |
| `SEC_LIST` | `CONFIRMED_HOLIDAY` | `HOLIDAY_SKIPPED` | 552 | 0 | 0 | 0 | 0 | 0 | 0 |
| `SEC_LIST` | `CONFIRMED_TRADING` | `INGESTED` | 1205 | 3,165,454 | 2,905,439 | 260,014 | 16,159 | 0 | 0 |
| `SEC_LIST` | `CONFIRMED_TRADING` | `MISSING_SOURCE_404` | 1 | 0 | 0 | 0 | 0 | 0 | 0 |
| `SEC_LIST` | `CONFIRMED_TRADING` | `REJECTED_SCHEMA` | 1 | 0 | 0 | 0 | 0 | 0 | 0 |
| `SEC_LIST` | `EXCEPTIONAL_TRADING` | `INGESTED` | 9 | 25,186 | 23,063 | 2,123 | 103 | 0 | 0 |
| `SEC_LIST` | `UNCONFIRMED_UNKNOWN` | `INGESTED` | 7 | 25,387 | 21,423 | 3,957 | 53 | 0 | 0 |
| `SEC_LIST` | `UNCONFIRMED_UNKNOWN` | `MISSING_SOURCE_404` | 28 | 0 | 0 | 0 | 0 | 0 | 0 |

## 3. `eq_band_changes` Reconciliation & Circuit Exceptions

| Reconciliation Status | Count |
|---|---:|
| `MATCHED_SEC_LIST` | 23,244 |
| `CONFLICTING_WITH_SEC_LIST` | 3,834 |
| `ABSENT_FROM_SEC_LIST` | 204 |
| `PENDING_SEC_LIST` | 6 |

| Exception Kind | Resolution Status | Count |
|---|---|---:|
| `CIRCUIT_AMBIGUOUS_SYMBOL` | `AMBIGUOUS` | 8 |
| `CIRCUIT_CHANGE_ABSENT_IN_SEC_LIST` | `INFORMATIONAL` | 204 |
| `CIRCUIT_CONFLICTING_EVIDENCE` | `AMBIGUOUS` | 3,834 |
| `CIRCUIT_UNRESOLVED_SYMBOL` | `UNRESOLVED` | 16,315 |
| `MISSING_CIRCUIT_SESSION_SOURCE` | `UNRESOLVED` | 1 |

## 4. Historical Identity & Band Transition Spot Checks

### HDFCBANK (`1221` daily rows)
| First Date of State | Symbol@Date | Series | Band Kind | Band % | No Band |
|---|---|---|---|---:|---|
| `2022-01-03` | `HDFCBANK` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2024-03-01` | `HDFCBANK` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2024-03-02` | `HDFCBANK` | `EQ` | `CORRUPTED_SOURCE` | None | False |
| `2024-03-04` | `HDFCBANK` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2024-05-17` | `HDFCBANK` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2024-05-18` | `HDFCBANK` | `EQ` | `CORRUPTED_SOURCE` | None | False |
| `2024-05-21` | `HDFCBANK` | `EQ` | `EXPLICIT_NO_BAND` | None | True |

### HDFC (`375` daily rows)
| First Date of State | Symbol@Date | Series | Band Kind | Band % | No Band |
|---|---|---|---|---:|---|
| `2022-01-03` | `HDFC` | `EQ` | `EXPLICIT_NO_BAND` | None | True |

### IDFC (`684` daily rows)
| First Date of State | Symbol@Date | Series | Band Kind | Band % | No Band |
|---|---|---|---|---:|---|
| `2022-01-03` | `IDFC` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2024-03-01` | `IDFC` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2024-03-02` | `IDFC` | `EQ` | `CORRUPTED_SOURCE` | None | False |
| `2024-03-04` | `IDFC` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2024-05-17` | `IDFC` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2024-05-18` | `IDFC` | `EQ` | `CORRUPTED_SOURCE` | None | False |
| `2024-05-21` | `IDFC` | `EQ` | `EXPLICIT_NO_BAND` | None | True |

### MINDTREE (`217` daily rows)
| First Date of State | Symbol@Date | Series | Band Kind | Band % | No Band |
|---|---|---|---|---:|---|
| `2022-01-03` | `MINDTREE` | `EQ` | `EXPLICIT_NO_BAND` | None | True |

### LTI->LTIM->LTM (`1219` daily rows)
| First Date of State | Symbol@Date | Series | Band Kind | Band % | No Band |
|---|---|---|---|---:|---|
| `2022-01-03` | `LTI` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2022-12-05` | `LTIM` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2024-03-01` | `LTIM` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2024-03-02` | `LTIM` | `EQ` | `CORRUPTED_SOURCE` | None | False |
| `2024-03-04` | `LTIM` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2024-05-17` | `LTIM` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2024-05-18` | `LTIM` | `EQ` | `CORRUPTED_SOURCE` | None | False |
| `2024-05-21` | `LTIM` | `EQ` | `EXPLICIT_NO_BAND` | None | True |
| `2026-02-27` | `LTM` | `EQ` | `EXPLICIT_NO_BAND` | None | True |

### VERTOZ (`619` daily rows)
| First Date of State | Symbol@Date | Series | Band Kind | Band % | No Band |
|---|---|---|---|---:|---|
| `2022-01-03` | `VERTOZ` | `EQ` | `FIXED_BAND` | 20.0 | False |
| `2022-01-07` | `VERTOZ` | `EQ` | `FIXED_BAND` | 10.0 | False |
| `2022-02-04` | `VERTOZ` | `EQ` | `FIXED_BAND` | 20.0 | False |
| `2022-09-08` | `VERTOZ` | `EQ` | `FIXED_BAND` | 10.0 | False |
| `2022-11-11` | `VERTOZ` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2022-12-06` | `VERTOZ` | `BE` | `FIXED_BAND` | 5.0 | False |
| `2023-02-27` | `VERTOZ` | `EQ` | `FIXED_BAND` | 5.0 | False |
| `2023-04-10` | `VERTOZ` | `EQ` | `FIXED_BAND` | 10.0 | False |
| `2023-06-07` | `VERTOZ` | `BE` | `FIXED_BAND` | 5.0 | False |
| `2023-08-03` | `VERTOZ` | `BE` | `FIXED_BAND` | 2.0 | False |

## 5. Frozen M4/M5 Gate 10 Adapter Limitations
- Frozen M4/M5 CircuitFilter.evaluate requires numeric circuit_band_pct > 0 or limits for status='AVAILABLE_VALID'; it has no native EXPLICIT_NO_BAND branch. Under no_band_policy='STRICT_FROZEN_M4', NSE 'No Band' rows emit circuit_band_pct=None and fail with CIRCUIT_STATUS_DATA_CONTRADICTION; under 'MAPPED_NO_BAND_100PCT', confirmed EXPLICIT_NO_BAND rows map to 100.0% without mutating M4/M5 source.
