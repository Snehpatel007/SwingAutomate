# V10 Yearly PIT Market-Cap Backtest Report (`2021-2026`, `version = V10_PIT_MCAP_2STRAT_REGIME`)

## 1. Scope & PIT Universe Design
- **Strategies Included Only:** `POLE_AND_FLAG` and `CONVENTIONAL_CONSOLIDATION` (**Capital Mode:** COMPOUNDED on current EOD equity (starting ₹1,000,000/strategy = ₹2,000,000 total)).
- **Annual Point-in-Time Universe:** All SEBI/AMFI Mid Cap (`Rank 101–250`) and Small Cap (`Rank 251+`) common equities (Large Cap `Rank 1–100` excluded; **no upper market-cap ceiling**) filtered by progressive yearly minimum market-cap floor `X[Year]`: `2021 >= ₹1,000 Cr`, `2022 >= ₹2,000 Cr`, `2023 >= ₹3,000 Cr`, `2024 >= ₹4,000 Cr`, `2025 >= ₹5,000 Cr`, `2026 >= ₹6,000 Cr`.
- **Dynamic Yearly Index Tier Routing (SEBI Circular Ranks):** `Rank 101–250 (Mid Cap) -> CNX_MIDCAP` (`NIFTY MIDCAP 100`), `Rank 251+ (Small Cap) -> CNX_SMALLCAP` (`NIFTY SMALLCAP 100`), re-evaluated every trading year from AMFI PIT rank.
- **V9 Regime & Capital Allocation Rules Preserved:** Uptrend `10–15%` fixed size (up to `10` open / `100%` deployed, relaxed M5 G6/G7 up to 18% SL, +4% chase), Sideways strict `5%` Probe (`3d` cooldown) stepping up to `8%` Moderate on winning probes, Downtrend `0` new entries, unified `+2.0R -> S_net_be -> EMA20` exit.

## 2. Yearly Eligible NSE Midcap & Smallcap Companies (`>= X[Year]`, No Upper Cap)
| Year | AMFI Baseline Period | Floor `X` (Cr) | Excl. Large Cap (`1–100`) | Below `X` | Eligible (`Mid+Small`) | Smallcap (`251+ -> CNX_SMALLCAP`) | Midcap (`101–250 -> CNX_MIDCAP`) | AMFI Midcap Range (Cr) | AMFI Smallcap Range (Cr) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| 2021 | Jul - Dec 2020 | ₹1,000 | 98 | 1019 | **547** | 398 | 149 | ₹8,389–₹28,141 | ₹1–₹8,354 |
| 2022 | Jul - Dec 2021 | ₹2,000 | 99 | 1072 | **608** | 460 | 148 | ₹16,165–₹47,297 | ₹1–₹16,088 |
| 2023 | Jul - Dec 2022 | ₹3,000 | 99 | 1239 | **522** | 374 | 148 | ₹16,814–₹48,687 | ₹2–₹16,474 |
| 2024 | Jul - Dec 2023 | ₹4,000 | 100 | 1289 | **569** | 421 | 148 | ₹21,994–₹64,425 | ₹2–₹21,976 |
| 2025 | Jul - Dec 2024 | ₹5,000 | 100 | 1339 | **645** | 496 | 149 | ₹33,220–₹99,489 | ₹3–₹32,799 |
| 2026 | Jul - Dec 2025 | ₹6,000 | 100 | 1515 | **623** | 475 | 148 | ₹34,758–₹104,516 | ₹2–₹34,699 |

## 3. V10 Strategy & 2-Strategy Combined Performance (`2021-2026`)
| Variant | Scope | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Total Ret (%) | CAGR (%) | Max DD (%) | PF | Avg R | Cap Util (%) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V10_PIT_MCAP_2STRAT_REGIME` | `POLE_AND_FLAG` | 64 (61) | 39.34 | ₹240,952.96 | 27.51 | 4.25 | 16.53 | 1.47 | 0.3582 | 14.11 |
| `V10_PIT_MCAP_2STRAT_REGIME` | `CONVENTIONAL_CONSOLIDATION` | 99 (99) | 38.38 | ₹305,609.80 | 32.07 | 4.88 | 15.21 | 1.34 | 0.2415 | 32.69 |
| `V10_PIT_MCAP_2STRAT_REGIME` | `COMBINED_2_STRATEGIES` | 163 (160) | 38.75 | ₹546,562.76 | 29.79 | 4.57 | 16.53 | 1.39 | 0.2860 | 23.40 |
| `V8_ON_SAME_PIT_UNIVERSE` | `POLE_AND_FLAG` | 30 (30) | 30.00 | ₹-8,359.66 | -0.79 | -0.14 | 2.46 | 0.80 | -0.1423 | 1.03 |
| `V8_ON_SAME_PIT_UNIVERSE` | `CONVENTIONAL_CONSOLIDATION` | 34 (33) | 36.36 | ₹4,354.56 | 0.72 | 0.12 | 1.46 | 1.10 | 0.0915 | 1.69 |
| `V8_ON_SAME_PIT_UNIVERSE` | `COMBINED_2_STRATEGIES` | 64 (63) | 33.33 | ₹-4,005.10 | -0.04 | -0.01 | 2.46 | 0.95 | -0.0198 | 1.36 |
| `V9_STATIC_2026_0_TO_70K_2STRAT` | `POLE_AND_FLAG` | 81 (77) | 33.77 | ₹73,251.41 | 6.95 | 1.16 | 18.04 | 1.13 | 0.0896 | 10.70 |
| `V9_STATIC_2026_0_TO_70K_2STRAT` | `CONVENTIONAL_CONSOLIDATION` | 109 (108) | 35.19 | ₹252,551.52 | 26.78 | 4.15 | 15.74 | 1.33 | 0.1791 | 26.47 |

## 4. V10 Yearly Combined & Per-Strategy CAGR (`2021–2026`)
| Year | Days | Opening Equity (₹) | Closing Equity (₹) | Annual Ret (%) | Combined CAGR (%) | Closed | Realized Net P&L (₹) | Cap Util (%) | `POLE_AND_FLAG` CAGR | `CONVENTIONAL_CONSOLIDATION` CAGR |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 | 248 | ₹2,000,000.00 | ₹2,431,451.87 | 21.57% | **21.96%** | 42 | ₹413,087.42 | 35.35% | 16.79% | 27.13% |
| 2022 | 248 | ₹2,431,451.87 | ₹2,387,469.29 | -1.81% | **-1.84%** | 7 | ₹-37,917.63 | 8.21% | -1.16% | -2.47% |
| 2023 | 246 | ₹2,387,469.29 | ₹2,748,722.65 | 15.13% | **15.53%** | 35 | ₹249,828.24 | 38.36% | 16.13% | 14.97% |
| 2024 | 249 | ₹2,748,722.65 | ₹2,781,366.57 | 1.19% | **1.20%** | 33 | ₹102,273.15 | 27.27% | -2.25% | 4.45% |
| 2025 | 249 | ₹2,781,366.57 | ₹2,573,725.37 | -7.47% | **-7.55%** | 19 | ₹-165,689.04 | 10.71% | -4.44% | -10.30% |
| 2026 | 231 | ₹2,573,725.37 | ₹2,595,766.96 | 0.86% | **0.93%** | 24 | ₹-15,019.38 | 20.47% | 2.55% | -0.58% |

## 5. V10 Index Regime & Cap Tier Breakdown
| Breakdown | Bucket | Executed (Closed) | Win Rate (%) | Net P&L (INR) | PF | Avg R | Avg Pos (%) | Relaxed G6/G7 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `BY_REGIME` | `UPTREND` | 155 (153) | 38.56 | ₹540,185.90 | 1.39 | 0.2902 | 12.96 | 50 |
| `BY_REGIME` | `SIDEWAYS` | 8 (7) | 42.86 | ₹6,376.86 | 1.26 | 0.1926 | 6.43 | 0 |
| `BY_REGIME` | `DOWNTREND` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | 0 |
| `BY_SEBI_TIER` | `SEBI_SMALLCAP_251PLUS` | 113 (110) | 41.82 | ₹541,406.71 | 1.59 | 0.3773 | 12.66 | 36 |
| `BY_SEBI_TIER` | `SEBI_MIDCAP_101_250` | 50 (50) | 32.00 | ₹5,156.05 | 1.01 | 0.0850 | 12.57 | 14 |
| `BY_SEBI_TIER` | `SEBI_LARGECAP_1_100` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | 0 |
| `BY_TIER_INDEX` | `CNX_SMALLCAP` | 113 (110) | 41.82 | ₹541,406.71 | 1.59 | 0.3773 | 12.66 | 36 |
| `BY_TIER_INDEX` | `CNX_MIDCAP` | 50 (50) | 32.00 | ₹5,156.05 | 1.01 | 0.0850 | 12.57 | 14 |
| `BY_TIER_INDEX` | `NIFTY_500` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | 0 |
