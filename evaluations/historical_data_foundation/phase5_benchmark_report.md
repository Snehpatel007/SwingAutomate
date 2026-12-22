# Phase 5A — Historical Benchmark OHLC & TRI/NTR Ingestion Report

- **Report ID:** `p5a_qr_71cc85e769044a08`
- **Generated At (UTC):** `2026-12-13T14:09:58.522983+00:00`
- **Coverage Window:** `2022-01-01` .. `2026-12-08`
- **Confirmed Trading Days (Calendar):** `1216`
- **Phase 2 Equity OHLCV Distinct Dates:** `1223`
- **Overall Status:** **PASS** (Quality Score: `100.0`)

## Index Coverage & TRI/NTR Completeness

| Index ID | Rows | Date Span | Coverage % | TRI Rows | NTR Rows | `ind_close_all` Enriched (Turnover) | Max OHLC Diff vs `ind_close_all` | Bad OHLC Geometry |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `NIFTY_50` | 1223 | `2022-01-03..2026-12-08` | 100.58% | 1223 | 1223 | 1220 | 0.0000 | 0 |
| `NIFTY_500` | 1223 | `2022-01-03..2026-12-08` | 100.58% | 1223 | 1223 | 1220 | 0.0000 | 0 |

## Reconciliation Breakdown

### `NIFTY_50`
- `RECONCILED_NO_IND_CLOSE_ALL`: `3`
- `RECONCILED_OK`: `1220`
- Anomalous/Missing Dates: `0` ([])

### `NIFTY_500`
- `RECONCILED_NO_IND_CLOSE_ALL`: `3`
- `RECONCILED_OK`: `1220`
- Anomalous/Missing Dates: `0` ([])

## Artifact SHA-256 Verification

- Checked: `1228`
- Verified OK: `1228`
- Failed: `0`
