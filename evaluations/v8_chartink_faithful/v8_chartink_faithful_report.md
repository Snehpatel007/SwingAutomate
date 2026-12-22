# V8 Chartink-Faithful Backtest System Report (`2024–2026`, `version = V8_CHARTINK_FAITHFUL`)

## 1. V8 System Identity & Rule Scope
- **System Version:** `V8_CHARTINK_FAITHFUL` (isolated configuration, runner, evaluator, and report directory; zero mutation of historical V6/V7 outputs).
- **Entry Anchor:** Original M4/M5 actionable pivot pre-breakout stop-limit (`+1%` trigger, `<= +2%` chase) + confirmed EOD fallback (V7 consolidation-high anchor override `max(pivot, MAX10H)` **REMOVED**).
- **Approved Additional Checks ONLY (`D-1` causal):** `ATR5/ATR14 <= 1.00`, `Range5 <= 8.00%`, `Range10 <= 11.50%`, `Upper-Wick Single <= 4% & Repeated < 4`, `Anti-Shock 15d return >= -5.5% & bar range <= 12%`.
- **Removed V7 Restrictions (Confirmed Inactive):** Initial SL <= 8% setup/fill rejection, Breakout proximity <= 4.5%, and all three V7 operator sub-rules (45d circuit-band downgrade, 60d chronic whipsaw, 20d <42% delivery combo).
- **Universe Filter (Retrospective Snapshot `2026-12-18`):** NSE individual `INE*` common equities `<= ₹70,000 Cr` (`2716` / `3679` securities eligible; excludes `INF*`, `IN9*`, ETFs, MFs, DVRs, and missing MCap; zero lower MCap floors).
- **Unified Exit Strategy (Mandatory for ALL V8 Strategies):** Frozen M4 structural stop -> `50%` partial at fee-inclusive `+2.0R` net -> remaining stop moves to fee-inclusive `S_net_be` -> `Close < EMA20` runner exit at next Open (zero trailing stops, zero 2nd target).

## 2. V8 vs V6 vs V7 Historical Comparison (`ALL_5_STRATEGIES_COMBINED`)
| Variant | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Avg R | Max DD (%) | CAGR (%) | Cap Util (%) | Avg SL (%) | SL > 8% Trades | Partial +2R Hits | EMA20 Exits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V8_CHARTINK_FAITHFUL` | 58 (55) | 20.00 | ₹-18,374.44 | 0.56 | -0.3327 | 2.11 | -0.24 | 0.73 | 7.36 | 31 | 11 | 11 |
| `V6_CHARTINK_2R_1TO1` | 121 (118) | 28.81 | ₹-17,556.97 | 0.67 | -0.1293 | 2.15 | -0.23 | 0.89 | 7.20 | 59 | 17 | 0 |
| `V7_ORIG_2_5R` | 27 (24) | 20.83 | ₹-7,220.56 | 0.61 | -0.3139 | 1.31 | -0.08 | 1.09 | 6.58 | 0 | 5 | 4 |
| `V7_UNIVERSE_CLEANUP_2_0R` | 23 (22) | 22.73 | ₹-3,156.21 | 0.81 | -0.1300 | 1.62 | -0.05 | 0.34 | 6.52 | 0 | 5 | 4 |

## 3. V8 Strategy-Wise Performance (`2024–2026`)
| Strategy | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Avg R | Max DD (%) | Avg Hold (d) | Cap Util (%) | Avg SL (%) | Trades SL>8% |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 1 (1) | 0.00 | ₹-1,073.90 | 0.00 | -1.0000 | 0.21 | 11.0 | 0.03 | 8.59 | 1 |
| `POLE_AND_FLAG` | 20 (19) | 21.05 | ₹-7,532.08 | 0.48 | -0.4172 | 2.11 | 17.2 | 0.89 | 8.11 | 20 |
| `IPO_BASE` | 0 (0) | N/A | ₹0.00 | N/A | N/A | 0.00 | N/A | 0.00 | N/A | 0 |
| `FLAT_BASE_SHELF` | 18 (17) | 17.65 | ₹-3,639.95 | 0.71 | -0.2441 | 1.81 | 25.0 | 1.35 | 6.78 | 4 |
| `CONVENTIONAL_CONSOLIDATION` | 19 (18) | 22.22 | ₹-6,128.51 | 0.56 | -0.2901 | 2.00 | 23.8 | 1.39 | 7.04 | 6 |
| `ALL_5_STRATEGIES_COMBINED` | 58 (55) | 20.00 | ₹-18,374.44 | 0.56 | -0.3327 | 2.11 | 21.7 | 0.73 | 7.36 | 31 |

## 4. V8 Scanner & Additional Check Attrition Funnel
| Strategy | Raw Deduped | Pass Universe | Pass Chartink | Scanner-Pass Rej by V8 Addl | Pass V8 Addl | M5 Rej (Arch) | M6 Slot Blocked | Final Executed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 250 | 221 | 5 | 3 | 2 | 1 | 0 | 1 |
| `POLE_AND_FLAG` | 799 | 738 | 195 | 94 | 101 | 73 | 6 | 20 |
| `IPO_BASE` | 279 | 265 | 21 | 18 | 3 | 3 | 0 | 0 |
| `FLAT_BASE_SHELF` | 1251 | 686 | 218 | 111 | 107 | 82 | 7 | 18 |
| `CONVENTIONAL_CONSOLIDATION` | 9449 | 7935 | 476 | 303 | 173 | 141 | 8 | 19 |
