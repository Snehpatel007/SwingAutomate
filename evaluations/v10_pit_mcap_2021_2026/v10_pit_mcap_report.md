# V10 Yearly PIT Market-Cap Backtest Report (`2021-2026`, `version = V10_PIT_MCAP_2STRAT_REGIME`)

## 1. Scope & PIT Universe Design
- **Strategies Included Only:** `POLE_AND_FLAG` and `CONVENTIONAL_CONSOLIDATION` (₹1,000,000 fixed capital per strategy = ₹2,000,000 total).
- **Annual Point-in-Time Market Cap Range:** `₹10,000 Cr` to `₹70,000 Cr` using official AMFI 6-month Average Market Cap Excel archives for December of `(Year - 1)` (zero lookahead; delisted/merged stocks retained for their active years).
- **Dynamic Yearly Index Tier Routing:** `₹10k–₹20k Cr -> CNX_MIDCAP` (`NIFTY MIDCAP 100`), `₹20k–₹70k Cr -> NIFTY_500` (`Nifty 500`), re-evaluated every trading year from that year's PIT AMFI market cap.
- **V9 Regime & Capital Allocation Rules Preserved:** Uptrend `10–15%` fixed size (up to `10` open / `100%` deployed, relaxed M5 G6/G7 up to 18% SL, +4% chase), Sideways strict `5%` Probe (`3d` cooldown) stepping up to `8%` Moderate on winning probes, Downtrend `0` new entries, unified `+2.0R -> S_net_be -> EMA20` exit.

## 2. Yearly Eligible NSE Companies (`₹10,000 Cr – ₹70,000 Cr` PIT)
| Year | AMFI Baseline Period | Eligible Companies | Midcap (`10k–20k Cr`) | Largecap (`20k–70k Cr`) | Below `10k Cr` | Above `70k Cr` |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 2021 | Jul - Dec 2020 | **180** | 85 | 95 | 1438 | 46 |
| 2022 | Jul - Dec 2021 | **257** | 115 | 142 | 1450 | 72 |
| 2023 | Jul - Dec 2022 | **263** | 111 | 152 | 1524 | 73 |
| 2024 | Jul - Dec 2023 | **308** | 134 | 174 | 1558 | 92 |
| 2025 | Jul - Dec 2024 | **395** | 187 | 208 | 1549 | 140 |
| 2026 | Jul - Dec 2025 | **403** | 202 | 201 | 1687 | 148 |

## 3. V10 Strategy & 2-Strategy Combined Performance (`2021-2026`)
| Variant | Scope | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Total Ret (%) | CAGR (%) | Max DD (%) | PF | Avg R | Cap Util (%) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V10_PIT_MCAP_2STRAT_REGIME` | `POLE_AND_FLAG` | 25 (23) | 17.39 | ₹-130,197.01 | -13.48 | -2.45 | 15.50 | 0.39 | -0.3987 | 3.97 |
| `V10_PIT_MCAP_2STRAT_REGIME` | `CONVENTIONAL_CONSOLIDATION` | 65 (65) | 33.85 | ₹-1,742.43 | 0.37 | 0.06 | 11.47 | 1.00 | -0.0145 | 22.35 |
| `V10_PIT_MCAP_2STRAT_REGIME` | `COMBINED_2_STRATEGIES` | 90 (88) | 29.55 | ₹-131,939.44 | -6.56 | -1.15 | 15.50 | 0.80 | -0.1149 | 13.16 |
| `V8_ON_SAME_PIT_10K_70K` | `POLE_AND_FLAG` | 17 (17) | 23.53 | ₹-5,217.33 | -0.48 | -0.08 | 1.31 | 0.80 | -0.1861 | 0.60 |
| `V8_ON_SAME_PIT_10K_70K` | `CONVENTIONAL_CONSOLIDATION` | 26 (25) | 24.00 | ₹-13,868.71 | -1.09 | -0.19 | 1.83 | 0.62 | -0.1977 | 1.55 |
| `V8_ON_SAME_PIT_10K_70K` | `COMBINED_2_STRATEGIES` | 43 (42) | 23.81 | ₹-19,086.04 | -0.79 | -0.14 | 1.83 | 0.70 | -0.1930 | 1.07 |
| `V9_STATIC_2026_0_TO_70K_2STRAT` | `POLE_AND_FLAG` | 81 (77) | 33.77 | ₹73,251.41 | 6.95 | 1.16 | 18.04 | 1.13 | 0.0896 | 10.70 |
| `V9_STATIC_2026_0_TO_70K_2STRAT` | `CONVENTIONAL_CONSOLIDATION` | 109 (108) | 35.19 | ₹252,551.52 | 26.78 | 4.15 | 15.74 | 1.33 | 0.1791 | 26.47 |

## 4. V10 Yearly Combined & Per-Strategy CAGR (`2021–2026`)
| Year | Days | Opening Equity (₹) | Closing Equity (₹) | Annual Ret (%) | Combined CAGR (%) | Closed | Realized Net P&L (₹) | Cap Util (%) | `POLE_AND_FLAG` CAGR | `CONVENTIONAL_CONSOLIDATION` CAGR |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 | 248 | ₹2,000,000.00 | ₹1,949,940.22 | -2.50% | **-2.54%** | 20 | ₹-50,760.28 | 11.62% | 0.23% | -5.32% |
| 2022 | 248 | ₹1,949,940.22 | ₹1,916,191.18 | -1.73% | **-1.76%** | 3 | ₹-33,749.04 | 3.26% | 0.00% | -3.62% |
| 2023 | 246 | ₹1,916,191.18 | ₹1,966,474.59 | 2.62% | **2.69%** | 13 | ₹15,411.86 | 21.42% | -0.40% | 6.08% |
| 2024 | 249 | ₹1,966,474.59 | ₹1,984,702.27 | 0.93% | **0.94%** | 27 | ₹29,053.95 | 23.91% | -5.01% | 7.08% |
| 2025 | 249 | ₹1,984,702.27 | ₹1,938,696.75 | -2.32% | **-2.35%** | 12 | ₹-24,439.50 | 6.69% | -2.79% | -1.94% |
| 2026 | 231 | ₹1,938,696.75 | ₹1,868,897.88 | -3.60% | **-3.92%** | 13 | ₹-67,456.43 | 12.05% | -6.79% | -1.31% |

## 5. V10 Index Regime & Cap Tier Breakdown
| Breakdown | Bucket | Executed (Closed) | Win Rate (%) | Net P&L (INR) | PF | Avg R | Avg Pos (%) | Relaxed G6/G7 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `BY_REGIME` | `UPTREND` | 84 (82) | 29.27 | ₹-129,538.43 | 0.80 | -0.1290 | 13.18 | 29 |
| `BY_REGIME` | `SIDEWAYS` | 6 (6) | 33.33 | ₹-2,401.01 | 0.87 | 0.0772 | 5.38 | 0 |
| `BY_REGIME` | `DOWNTREND` | 0 (0) | N/A | ₹0.00 | N/A | N/A | N/A | 0 |
| `BY_CAP_TIER` | `MIDCAP_5000_20000CR` | 39 (38) | 26.32 | ₹-154,386.81 | 0.52 | -0.2571 | 12.28 | 14 |
| `BY_CAP_TIER` | `ABOVE_20000CR` | 51 (50) | 32.00 | ₹22,447.37 | 1.07 | -0.0069 | 12.95 | 15 |
