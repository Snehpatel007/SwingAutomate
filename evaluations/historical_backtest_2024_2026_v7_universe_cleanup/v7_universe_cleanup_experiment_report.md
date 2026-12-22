# V7 Universe Cleanup + 2.0R Partial Profit Reversion Experiment (`2024–2026`)

## 1. Universe Cleanup Audit (`snapshot_date = 2026-12-18`)
- **Total Securities Before Filtering (`security_master` EQ/BE/BZ scope):** `3679`
- **Removed — ETFs:** `371`
- **Removed — Mutual Funds / Non-Equities (`INF*` / non-`INE*`):** `47`
- **Removed — DVR / Non-Standard Equity (`IN9*`):** `3`
- **Removed — Non-Common-Equity Snapshot Series:** `0`
- **Removed — Missing Market Cap:** `362`
- **Removed — Market Cap > ₹70,000 Cr:** `180`
- **Securities Remaining (Eligible Individual Common Equities <= ₹70,000 Cr):** `2716`
- **Classification Inconsistencies Found:** `{"EXCHANGE_ETF_NOT_FLAGGED_IS_ETF_IN_DB": 248, "IN9_DVR_IN_SECURITY_MASTER_WITH_IS_ETF_0": 3, "INF_ISIN_NOT_FLAGGED_IS_ETF_IN_DB": 298, "SYMBOL_RENAMED": 1}`

- Snapshot Source: Official NSE PR181226.zip (mcap18122026.csv, etf18122026.csv) + EQUITY_L_latest.csv, snapshot_date=2026-12-18.
- Intentional Lookahead & Survivorship Bias Disclosure: Current market capitalization from 2026-12-18 is applied retrospectively across 2024-01-01..2026-12-08; merged/delisted securities absent from the 2026-12-18 snapshot are excluded under missing-MCap exclusion.
- No Paid-Up/Face Value Substitution: Nominal face/paid-up values were never substituted for Market Cap(Rs.).
- Prefix Safeguards: INF* and IN9* ISINs are excluded independently of incomplete security_master.is_etf flags.

## 2. Ablation Attribution Comparison (`ALL_5_STRATEGIES_COMBINED`)
| Variant | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Max DD (%) | Avg Initial SL (%) | Partial Hits (%) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V7_ORIG_2_5R` | 27 (24) | 20.83 | ₹-7,220.56 | 0.61 | 1.31 | 6.58% | 18.52% |
| `V7_ETF_DVR_CLEANUP_2_5R` | 27 (24) | 16.67 | ₹-11,212.89 | 0.43 | 2.04 | 6.72% | 14.81% |
| `V7_UNIVERSE_CLEANUP_2_5R` | 23 (22) | 18.18 | ₹-3,849.93 | 0.78 | 1.58 | 6.52% | 17.39% |
| `V7_UNIVERSE_CLEANUP_2_0R` | 23 (22) | 22.73 | ₹-3,156.21 | 0.81 | 1.62 | 6.52% | 21.74% |

## 3. Strategy Breakdown (`V7_UNIVERSE_CLEANUP_2_0R`)
| Strategy | Signals | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Avg R | Profit Factor | MDD (%) | Avg SL (%) | Partial Hits (%) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 195 | 0 (0) | N/A | ₹0.00 | N/A | N/A | 0.00 | N/A% | N/A% |
| `POLE_AND_FLAG` | 716 | 1 (1) | 100.00 | ₹2,227.89 | 2.0005 | INF | 0.29 | 7.10% | 100.00% |
| `IPO_BASE` | 277 | 0 (0) | N/A | ₹0.00 | N/A | N/A | 0.00 | N/A% | N/A% |
| `FLAT_BASE_SHELF` | 1387 | 12 (11) | 27.27 | ₹2,009.77 | 0.1976 | 1.27 | 1.16 | 6.17% | 25.00% |
| `CONVENTIONAL_CONSOLIDATION` | 9269 | 10 (10) | 10.00 | ₹-7,393.87 | -0.7034 | 0.19 | 1.62 | 6.87% | 10.00% |
| `ALL_5_STRATEGIES_COMBINED` | 11844 | 23 (22) | 22.73 | ₹-3,156.21 | -0.1300 | 0.81 | 1.62 | 6.52% | 21.74% |
