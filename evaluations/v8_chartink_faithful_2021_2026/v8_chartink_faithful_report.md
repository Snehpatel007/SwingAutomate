# V8 Chartink-Faithful Backtest System Report (`2021–2026`, `version = V8_CHARTINK_FAITHFUL`)

## 1. V8 System Identity & Rule Scope
- **System Version:** `V8_CHARTINK_FAITHFUL` (isolated configuration, runner, evaluator, and report directory; zero mutation of historical V6/V7 outputs).
- **Entry Anchor:** Original M4/M5 actionable pivot pre-breakout stop-limit (`+1%` trigger, `<= +2%` chase) + confirmed EOD fallback (V7 consolidation-high anchor override `max(pivot, MAX10H)` **REMOVED**).
- **Approved Additional Checks ONLY (`D-1` causal):** `ATR5/ATR14 <= 1.00`, `Range5 <= 8.00%`, `Range10 <= 11.50%`, `Upper-Wick Single <= 4% & Repeated < 4`, `Anti-Shock 15d return >= -5.5% & bar range <= 12%`.
- **Removed V7 Restrictions (Confirmed Inactive):** Initial SL <= 8% setup/fill rejection, Breakout proximity <= 4.5%, and all three V7 operator sub-rules (45d circuit-band downgrade, 60d chronic whipsaw, 20d <42% delivery combo).
- **Universe Filter (Retrospective Snapshot `2026-12-18`):** NSE individual `INE*` common equities `<= ₹70,000 Cr` (`2755` / `3891` securities eligible; excludes `INF*`, `IN9*`, ETFs, MFs, DVRs, and missing MCap; zero lower MCap floors).
- **Unified Exit Strategy (Mandatory for ALL V8 Strategies):** Frozen M4 structural stop -> `50%` partial at fee-inclusive `+2.0R` net -> remaining stop moves to fee-inclusive `S_net_be` -> `Close < EMA20` runner exit at next Open (zero trailing stops, zero 2nd target).

## 2. V8 vs V6 vs V7 Historical Comparison (`ALL_5_STRATEGIES_COMBINED`)
| Variant | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Avg R | Max DD (%) | CAGR (%) | Cap Util (%) | Avg SL (%) | SL > 8% Trades | Partial +2R Hits | EMA20 Exits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V8_CHARTINK_FAITHFUL` | 103 (100) | 29.00 | ₹-2,998.35 | 0.96 | -0.0439 | 2.65 | -0.01 | 0.84 | 7.23 | 48 | 29 | 26 |
| `V6_CHARTINK_2R_1TO1` | 235 (232) | 31.90 | ₹-89.94 | 1.00 | 0.0061 | 2.46 | 0.01 | 0.94 | 7.32 | 117 | 38 | 0 |
| `V7_ORIG_2_5R` | 68 (66) | 27.27 | ₹6,299.88 | 1.14 | 0.0791 | 2.04 | 0.05 | 0.89 | 6.49 | 0 | 18 | 15 |
| `V7_UNIVERSE_CLEANUP_2_0R` | 49 (48) | 25.00 | ₹1,006.43 | 1.03 | -0.0052 | 1.93 | 0.01 | 0.43 | 6.66 | 0 | 12 | 10 |

## 3. V8 Strategy-Wise Performance (`2021–2026`)
| Strategy | Trades (Closed) | Win Rate (%) | Net P&L (INR) | Profit Factor | Avg R | Max DD (%) | Avg Hold (d) | Cap Util (%) | Avg SL (%) | Trades SL>8% |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 1 (1) | 0.00 | ₹-1,073.90 | 0.00 | -1.0000 | 0.21 | 11.0 | 0.02 | 8.59 | 1 |
| `POLE_AND_FLAG` | 31 (30) | 36.67 | ₹707.67 | 1.04 | 0.0369 | 1.93 | 23.4 | 0.98 | 8.12 | 31 |
| `IPO_BASE` | 0 (0) | N/A | ₹0.00 | N/A | N/A | 0.00 | N/A | 0.00 | N/A | 0 |
| `FLAT_BASE_SHELF` | 36 (35) | 22.86 | ₹-4,453.64 | 0.82 | -0.1465 | 2.65 | 27.3 | 1.51 | 6.83 | 8 |
| `CONVENTIONAL_CONSOLIDATION` | 35 (34) | 29.41 | ₹1,821.52 | 1.08 | 0.0186 | 2.34 | 30.2 | 1.68 | 6.82 | 8 |
| `ALL_5_STRATEGIES_COMBINED` | 103 (100) | 29.00 | ₹-2,998.35 | 0.96 | -0.0439 | 2.65 | 26.9 | 0.84 | 7.23 | 48 |

## 4. V8 Scanner & Additional Check Attrition Funnel
| Strategy | Raw Deduped | Pass Universe | Pass Chartink | Scanner-Pass Rej by V8 Addl | Pass V8 Addl | M5 Rej (Arch) | M6 Slot Blocked | Final Executed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 560 | 492 | 10 | 7 | 3 | 2 | 0 | 1 |
| `POLE_AND_FLAG` | 1830 | 1662 | 470 | 240 | 230 | 176 | 21 | 31 |
| `IPO_BASE` | 515 | 491 | 38 | 30 | 8 | 8 | 0 | 0 |
| `FLAT_BASE_SHELF` | 2695 | 1628 | 509 | 260 | 249 | 190 | 22 | 36 |
| `CONVENTIONAL_CONSOLIDATION` | 20498 | 17192 | 1075 | 664 | 411 | 333 | 29 | 35 |
