# V9 Index-Regime & Capital-Aware Backtest Report (`2021-2026`, `version = V9_INDEX_REGIME_ADAPTIVE`)

## 1. V9 Architecture & User-Approved Rules
- **Fixed Capital Base:** ₹1,000,000 per independent strategy simulation (no compounding runaway; cash-clamped so free cash never goes negative).
- **Cap-Tier Index 20DMA Routing (`D-1` causal):**
  - `0 <= MCap <= ₹5,000 Cr` -> `CNX_SMALLCAP` (`NIFTY SMALLCAP 100`)
  - `₹5,000 < MCap <= ₹20,000 Cr` -> `CNX_MIDCAP` (`NIFTY MIDCAP 100`)
  - `₹20,000 < MCap <= ₹70,000 Cr` -> `NIFTY_500` (`Nifty 500`)
- **Regime Definitions & Capital Deployment:**
  - `UPTREND` (`Close > SMA20` and 5d `SMA20` slope `> 0`): `10%-15%` fixed-capital size per trade, up to `10` open / `100%` gross deployed; relaxed minor V8 checks (`ATR5/ATR14<=1.25`, `Range5<=12%`, `Range10<=16%`, etc.), confirmed chase up to `+4%`, and SL <= `18%` (`v9_relaxed_adapted_candidate`).
  - `SIDEWAYS` (transition): Strict V8+M5 rules; starts in `5%` Probe (`3`-session cooldown, max `3` open / `20%` exposure), steps up to `8%` Moderate (max `5` open / `45%` exposure) only when last `<=4` closed trades have `>=2` wins and net R `> 0`, reverting back to `5%` if rolling net R `<= 0`.
  - `DOWNTREND` (`Close < SMA20` and 5d `SMA20` slope `< 0`): `0` new entries (100% cash preservation on new entries).
- **Exit Preservation:** Uses exact V8 unified exit (`M4` structural SL -> `50%` partial at `+2.0R` net -> `S_net_be` floor -> EOD `Close < EMA20` next Open, zero trailing stops).
- **Universe Filter (Retrospective Snapshot `2026-12-18`):** 2755 / 3891 eligible NSE `INE*` equities `<= ₹70,000 Cr`.

## 2. V9 vs V8 vs V6 vs V7 Comparison (`ALL_5_STRATEGIES_COMBINED`, ₹1,000,000/strategy)
| Variant | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Total Ret (%) | CAGR (%) | Max DD (%) | PF | Avg R | Cap Util (%) | Avg SL (%) | SL>8% |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V9_INDEX_REGIME_ADAPTIVE` | 267 (261) | 33.72 | ₹340,310.40 | 7.27 | 1.21 | 18.04 | 1.19 | 0.0986 | 10.85 | 8.23 | 145 |
| `V8_CHARTINK_FAITHFUL` | 104 (101) | 29.70 | ₹-2,891.42 | 0.02 | 0.00 | 2.78 | 0.98 | -0.0192 | 0.88 | 7.23 | 48 |
| `V6_CHARTINK_2R_1TO1` | 237 (234) | 32.05 | ₹9,263.50 | 0.26 | 0.04 | 2.16 | 1.05 | 0.0253 | 1.00 | 7.33 | 118 |
| `V7_ORIG_2_5R` | 68 (66) | 27.27 | ₹12,636.70 | 0.33 | 0.06 | 1.99 | 1.13 | 0.0679 | 0.94 | 6.52 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | 50 (49) | 26.53 | ₹4,382.49 | 0.10 | 0.02 | 2.00 | 1.06 | 0.0303 | 0.46 | 6.68 | 0 |

## 3. V9 Strategy-Wise Performance (`2021-2026`)
| Strategy | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Total Ret (%) | CAGR (%) | Max DD (%) | PF | Avg R | Cap Util (%) | Avg SL (%) | SL>8% |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 2 (2) | 0.00 | ₹-23,385.12 | -2.34 | -0.40 | 3.19 | 0.00 | -1.0000 | 0.32 | 8.35 | 2 |
| `POLE_AND_FLAG` | 81 (77) | 33.77 | ₹73,251.41 | 6.95 | 1.16 | 18.04 | 1.13 | 0.0896 | 10.70 | 8.09 | 78 |
| `IPO_BASE` | 0 (0) | N/A | ₹0.00 | 0.00 | 0.00 | 0.00 | N/A | N/A | 0.00 | N/A | 0 |
| `FLAT_BASE_SHELF` | 75 (74) | 32.43 | ₹37,892.59 | 4.98 | 0.84 | 10.25 | 1.08 | 0.0200 | 16.74 | 7.09 | 22 |
| `CONVENTIONAL_CONSOLIDATION` | 109 (108) | 35.19 | ₹252,551.52 | 26.78 | 4.15 | 15.74 | 1.33 | 0.1791 | 26.47 | 9.13 | 43 |
| `ALL_5_STRATEGIES_COMBINED` | 267 (261) | 33.72 | ₹340,310.40 | 7.27 | 1.21 | 18.04 | 1.19 | 0.0986 | 10.85 | 8.23 | 145 |

## 4. V9 Index Regime & Market-Cap Tier Breakdown
| Breakdown Type | Bucket | Executed (Closed) | Win Rate (%) | Net P&L (INR) | PF | Avg R | Avg Pos (%) | Avg Notional (INR) | Relaxed G6/G7 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `BY_REGIME` | `UPTREND` | 253 (247) | 33.60 | ₹325,698.42 | 1.18 | 0.0989 | 13.25 | ₹131,643.93 | 65 |
| `BY_REGIME` | `SIDEWAYS` | 14 (14) | 35.71 | ₹14,611.98 | 1.37 | 0.0919 | 6.21 | ₹61,624.14 | 0 |
| `BY_REGIME` | `DOWNTREND` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | ₹0.00 | 0 |
| `BY_CAP_TIER` | `SMALLCAP_0_5000CR` | 79 (76) | 27.63 | ₹-113,740.06 | 0.81 | -0.1566 | 12.99 | ₹129,076.86 | 19 |
| `BY_CAP_TIER` | `MIDCAP_5000_20000CR` | 110 (109) | 33.94 | ₹304,942.57 | 1.39 | 0.1854 | 13.01 | ₹129,197.25 | 30 |
| `BY_CAP_TIER` | `ABOVE_20000CR` | 78 (76) | 39.47 | ₹149,107.89 | 1.32 | 0.2292 | 12.60 | ₹125,126.70 | 16 |
| `BY_TIER_AND_REGIME` | `SMALLCAP_0_5000CR | UPTREND` | 77 (74) | 28.38 | ₹-106,247.07 | 0.82 | -0.1338 | 13.20 | ₹131,151.20 | 19 |
| `BY_TIER_AND_REGIME` | `SMALLCAP_0_5000CR | SIDEWAYS` | 2 (2) | 0.00 | ₹-7,492.99 | 0.00 | -1.0000 | 4.96 | ₹49,214.68 | 0 |
| `BY_TIER_AND_REGIME` | `SMALLCAP_0_5000CR | DOWNTREND` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | ₹0.00 | 0 |
| `BY_TIER_AND_REGIME` | `MIDCAP_5000_20000CR | UPTREND` | 107 (106) | 33.02 | ₹288,831.31 | 1.37 | 0.1678 | 13.18 | ₹130,881.20 | 30 |
| `BY_TIER_AND_REGIME` | `MIDCAP_5000_20000CR | SIDEWAYS` | 3 (3) | 66.67 | ₹16,111.26 | 4.92 | 0.8080 | 6.95 | ₹69,136.17 | 0 |
| `BY_TIER_AND_REGIME` | `MIDCAP_5000_20000CR | DOWNTREND` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | ₹0.00 | 0 |
| `BY_TIER_AND_REGIME` | `ABOVE_20000CR | UPTREND` | 69 (67) | 40.30 | ₹143,114.18 | 1.33 | 0.2472 | 13.43 | ₹133,376.56 | 16 |
| `BY_TIER_AND_REGIME` | `ABOVE_20000CR | SIDEWAYS` | 9 (9) | 33.33 | ₹5,993.71 | 1.21 | 0.0958 | 6.24 | ₹61,877.78 | 0 |
| `BY_TIER_AND_REGIME` | `ABOVE_20000CR | DOWNTREND` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | ₹0.00 | 0 |

## 5. Evaluation Period Tier Index Regime Distribution
| Tier Index | Uptrend Days | Sideways Days | Downtrend Days | Total |
| --- | ---: | ---: | ---: | ---: |
| `CNX_SMALLCAP` | 760 | 318 | 393 | 1471 |
| `CNX_MIDCAP` | 818 | 278 | 375 | 1471 |
| `NIFTY_500` | 773 | 294 | 404 | 1471 |
