# V7 Evaluation Report: Setup Quality Overhaul + EMA20 Runner Exit (`2024–2026`)

## 1. Comparative Strategy Performance: `V6` (`Chartink + 2R + 1:1 Trail`) vs `V7` (`Setup Quality + 2.5R + Cost Stop + EMA20 Runner`)
| Strategy | Variant | Trades (Closed) | Win Rate (%) | Profit Factor | Expectancy (R) | Avg Win / Loss (R) | Total Return (%) | MDD (%) | Terminal Equity (₹) | Fees (₹) |
| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| `VCP` | `V6_CHARTINK_2R_1TO1` | 3 (3) | 0.00 | 0.0000 | -0.8501 | `N/A / -0.85` | -0.52% | 0.52% | ₹497,377.63 | ₹123.02 |
| `VCP` | `V7_QUALITY_2.5R_EMA20` | 0 (0) | N/A | N/A | N/A | `N/A / N/A` | +0.00% | 0.00% | ₹500,000.00 | ₹0.00 |
| `POLE_AND_FLAG` | `V6_CHARTINK_2R_1TO1` | 38 (37) | 27.03 | 0.6576 | -0.1424 | `1.21 / -0.64` | -1.16% | 2.15% | ₹494,175.58 | ₹1,573.78 |
| `POLE_AND_FLAG` | `V7_QUALITY_2.5R_EMA20` | 2 (2) | 50.00 | 2.1014 | 0.6143 | `2.50 / -1.27` | +0.29% | 0.54% | ₹501,459.36 | ₹97.14 |
| `IPO_BASE` | `V6_CHARTINK_2R_1TO1` | 0 (0) | N/A | N/A | N/A | `N/A / N/A` | +0.00% | 0.00% | ₹500,000.00 | ₹0.00 |
| `IPO_BASE` | `V7_QUALITY_2.5R_EMA20` | 0 (0) | N/A | N/A | N/A | `N/A / N/A` | +0.00% | 0.00% | ₹500,000.00 | ₹0.00 |
| `FLAT_BASE_SHELF` | `V6_CHARTINK_2R_1TO1` | 43 (42) | 33.33 | 0.7956 | -0.0438 | `1.14 / -0.63` | -0.67% | 1.80% | ₹496,630.19 | ₹1,980.94 |
| `FLAT_BASE_SHELF` | `V7_QUALITY_2.5R_EMA20` | 13 (11) | 18.18 | 0.5712 | -0.3783 | `2.42 / -1.00` | -0.59% | 1.31% | ₹497,069.05 | ₹576.36 |
| `CONVENTIONAL_CONSOLIDATION` | `V6_CHARTINK_2R_1TO1` | 37 (36) | 27.78 | 0.6496 | -0.1556 | `1.19 / -0.67` | -0.91% | 2.10% | ₹495,460.40 | ₹1,734.63 |
| `CONVENTIONAL_CONSOLIDATION` | `V7_QUALITY_2.5R_EMA20` | 12 (11) | 18.18 | 0.4365 | -0.4182 | `2.20 / -1.00` | -0.82% | 1.26% | ₹495,892.11 | ₹559.79 |

## 2. Signal Rejection Funnel & Strict 8.00% SL Ceiling (`Option 1A`) Impact
| Strategy | V7 Signals Eval | Chartink Pass | V7 Quality Pass | SL>8% Fails (All / CI Pass) | Final BUY_ELIGIBLE | Rej @ Fill (SL>8%) | Exec V6 | Exec V7 | Reduction vs V6 |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 202 | 6 | 0 | 191 / 6 | 0 | 0 | 3 | 0 | 100.00% |
| `POLE_AND_FLAG` | 846 | 235 | 3 | 809 / 229 | 2 | 0 | 38 | 2 | 94.74% |
| `IPO_BASE` | 277 | 20 | 1 | 174 / 13 | 0 | 0 | 0 | 0 | 0.00% |
| `FLAT_BASE_SHELF` | 1387 | 426 | 145 | 405 / 118 | 41 | 0 | 43 | 13 | 69.77% |
| `CONVENTIONAL_CONSOLIDATION` | 13253 | 762 | 57 | 12138 / 622 | 16 | 0 | 37 | 12 | 67.57% |

## 3. V7 Condition Rejections & Filter Overlap Summary
| Strategy | Condition Code | Rejected (All) | Rejected (Chartink Pass) | V6 Executed Blocked | Description |
| --- | --- | ---: | ---: | ---: | --- |
| `VCP` | `V7_INITIAL_SL_GT_8PCT` | 191 | 6 | 2 | Initial SL% <= 8.00% at actual sim_entry (Option 1A) |
| `VCP` | `V7_OP_CIRCUIT_DOWNGRADE` | 47 | 4 | 1 | No downward circuit-band change in trailing 45 sessions |
| `VCP` | `V7_OP_LOW_DELIVERY_COMBO` | 54 | 3 | 2 | Delivery < 42% paired with wick rejection / circuit downgrade / whipsaw |
| `VCP` | `V7_OP_CHRONIC_WHIPSAW` | 98 | 2 | 0 | No chronic volatility/whipsaw in trailing 60 sessions |
| `VCP` | `V7_ANTISHOCK_BAR_RNG_GT_12PCT` | 78 | 2 | 2 | Max (High-Low)/Close (15d ending D-1) <= 12.00% |
| `VCP` | `V7_ANTISHOCK_DROP_LT_NEG5_5PCT` | 78 | 2 | 1 | Min 1d return (15d ending D-1) >= -5.50% |
| `VCP` | `V7_UPPER_WICK_REPEATED_4PLUS` | 23 | 2 | 2 | < 4 qualifying upper-wick rejection candles in 10d near high |
| `VCP` | `V7_RANGE10_GT_11_5PCT` | 106 | 1 | 0 | 10-day range contraction <= 11.50% |
| `VCP` | `V7_RANGE5_GT_8PCT` | 75 | 1 | 0 | 5-day range contraction <= 8.00% |
| `VCP` | `V7_ATR5_GT_ATR14` | 61 | 0 | 0 | Wilder ATR(5) / ATR(14) <= 1.00 |
| `VCP` | `V7_BREAKOUT_PROXIMITY_GT_4_5PCT` | 54 | 0 | 0 | Breakout proximity <= 4.50% vs 10d consolidation high |
| `VCP` | `V7_UPPER_WICK_SINGLE_GT_4PCT` | 32 | 0 | 0 | No single upper wick > 4.00% near 10d high (ending D-1) |
| `POLE_AND_FLAG` | `V7_INITIAL_SL_GT_8PCT` | 809 | 229 | 25 | Initial SL% <= 8.00% at actual sim_entry (Option 1A) |
| `POLE_AND_FLAG` | `V7_OP_CHRONIC_WHIPSAW` | 365 | 66 | 5 | No chronic volatility/whipsaw in trailing 60 sessions |
| `POLE_AND_FLAG` | `V7_OP_CIRCUIT_DOWNGRADE` | 193 | 52 | 6 | No downward circuit-band change in trailing 45 sessions |
| `POLE_AND_FLAG` | `V7_OP_LOW_DELIVERY_COMBO` | 203 | 47 | 8 | Delivery < 42% paired with wick rejection / circuit downgrade / whipsaw |
| `POLE_AND_FLAG` | `V7_ATR5_GT_ATR14` | 246 | 46 | 7 | Wilder ATR(5) / ATR(14) <= 1.00 |
| `POLE_AND_FLAG` | `V7_UPPER_WICK_REPEATED_4PLUS` | 121 | 42 | 4 | < 4 qualifying upper-wick rejection candles in 10d near high |
| `POLE_AND_FLAG` | `V7_BREAKOUT_PROXIMITY_GT_4_5PCT` | 193 | 39 | 0 | Breakout proximity <= 4.50% vs 10d consolidation high |
| `POLE_AND_FLAG` | `V7_RANGE5_GT_8PCT` | 293 | 35 | 3 | 5-day range contraction <= 8.00% |
| `POLE_AND_FLAG` | `V7_UPPER_WICK_SINGLE_GT_4PCT` | 104 | 19 | 1 | No single upper wick > 4.00% near 10d high (ending D-1) |
| `POLE_AND_FLAG` | `V7_ANTISHOCK_DROP_LT_NEG5_5PCT` | 115 | 18 | 0 | Min 1d return (15d ending D-1) >= -5.50% |
| `POLE_AND_FLAG` | `V7_ANTISHOCK_BAR_RNG_GT_12PCT` | 76 | 8 | 0 | Max (High-Low)/Close (15d ending D-1) <= 12.00% |
| `POLE_AND_FLAG` | `V7_RANGE10_GT_11_5PCT` | 218 | 0 | 0 | 10-day range contraction <= 11.50% |
| `IPO_BASE` | `V7_INITIAL_SL_GT_8PCT` | 174 | 13 | 0 | Initial SL% <= 8.00% at actual sim_entry (Option 1A) |
| `IPO_BASE` | `V7_RANGE5_GT_8PCT` | 219 | 12 | 0 | 5-day range contraction <= 8.00% |
| `IPO_BASE` | `V7_RANGE10_GT_11_5PCT` | 215 | 12 | 0 | 10-day range contraction <= 11.50% |
| `IPO_BASE` | `V7_ATR5_GT_ATR14` | 179 | 8 | 0 | Wilder ATR(5) / ATR(14) <= 1.00 |
| `IPO_BASE` | `V7_OP_CHRONIC_WHIPSAW` | 142 | 6 | 0 | No chronic volatility/whipsaw in trailing 60 sessions |
| `IPO_BASE` | `V7_ANTISHOCK_BAR_RNG_GT_12PCT` | 86 | 4 | 0 | Max (High-Low)/Close (15d ending D-1) <= 12.00% |
| `IPO_BASE` | `V7_OP_LOW_DELIVERY_COMBO` | 59 | 4 | 0 | Delivery < 42% paired with wick rejection / circuit downgrade / whipsaw |
| `IPO_BASE` | `V7_UPPER_WICK_SINGLE_GT_4PCT` | 45 | 4 | 0 | No single upper wick > 4.00% near 10d high (ending D-1) |
| `IPO_BASE` | `V7_BREAKOUT_PROXIMITY_GT_4_5PCT` | 26 | 1 | 0 | Breakout proximity <= 4.50% vs 10d consolidation high |
| `IPO_BASE` | `V7_ANTISHOCK_DROP_LT_NEG5_5PCT` | 60 | 0 | 0 | Min 1d return (15d ending D-1) >= -5.50% |
| `IPO_BASE` | `V7_OP_CIRCUIT_DOWNGRADE` | 46 | 0 | 0 | No downward circuit-band change in trailing 45 sessions |
| `IPO_BASE` | `V7_UPPER_WICK_REPEATED_4PLUS` | 3 | 0 | 0 | < 4 qualifying upper-wick rejection candles in 10d near high |
| `FLAT_BASE_SHELF` | `V7_ATR5_GT_ATR14` | 543 | 134 | 12 | Wilder ATR(5) / ATR(14) <= 1.00 |
| `FLAT_BASE_SHELF` | `V7_INITIAL_SL_GT_8PCT` | 405 | 118 | 8 | Initial SL% <= 8.00% at actual sim_entry (Option 1A) |
| `FLAT_BASE_SHELF` | `V7_OP_CIRCUIT_DOWNGRADE` | 219 | 67 | 8 | No downward circuit-band change in trailing 45 sessions |
| `FLAT_BASE_SHELF` | `V7_UPPER_WICK_REPEATED_4PLUS` | 195 | 66 | 4 | < 4 qualifying upper-wick rejection candles in 10d near high |
| `FLAT_BASE_SHELF` | `V7_OP_LOW_DELIVERY_COMBO` | 115 | 33 | 4 | Delivery < 42% paired with wick rejection / circuit downgrade / whipsaw |
| `FLAT_BASE_SHELF` | `V7_OP_CHRONIC_WHIPSAW` | 101 | 31 | 2 | No chronic volatility/whipsaw in trailing 60 sessions |
| `FLAT_BASE_SHELF` | `V7_UPPER_WICK_SINGLE_GT_4PCT` | 53 | 15 | 1 | No single upper wick > 4.00% near 10d high (ending D-1) |
| `FLAT_BASE_SHELF` | `V7_BREAKOUT_PROXIMITY_GT_4_5PCT` | 44 | 14 | 0 | Breakout proximity <= 4.50% vs 10d consolidation high |
| `FLAT_BASE_SHELF` | `V7_ANTISHOCK_BAR_RNG_GT_12PCT` | 40 | 8 | 0 | Max (High-Low)/Close (15d ending D-1) <= 12.00% |

## 4. Partial +2.5R Booking vs Cost-Stop / EMA20 Runner Exit Distribution & Tranche P&L
| Strategy | Trades (Closed) | Init Stop | Gap Stop | +2.5R Partial | Cost Stop | EMA20 Runner | Open End | 1st 50% P&L (₹) | 2nd 50% P&L (₹) | Total P&L (₹) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 0 (0) | 0 | 0 | 0 | 0 | 0 | 0 | ₹0.00 | ₹0.00 | ₹0.00 |
| `POLE_AND_FLAG` | 2 (2) | 0 | 1 | 1 | 0 | 0 | 0 | ₹2,784.31 | ₹-1,324.95 | ₹1,459.36 |
| `IPO_BASE` | 0 (0) | 0 | 0 | 0 | 0 | 0 | 0 | ₹0.00 | ₹0.00 | ₹0.00 |
| `FLAT_BASE_SHELF` | 13 (11) | 9 | 0 | 2 | 0 | 2 | 2 | ₹2,440.58 | ₹-5,970.50 | ₹-3,529.92 |
| `CONVENTIONAL_CONSOLIDATION` | 12 (11) | 9 | 0 | 2 | 0 | 2 | 1 | ₹2,252.02 | ₹-7,402.02 | ₹-5,150.00 |

## 5. EMA20 Runner Profit-Preservation vs Giveback Examples
### Top EMA20 Runner Profit-Preservation Winners
| Strategy | Symbol | Entry Date | Entry (₹) | Peak High (₹) | +2.5R Partial Exit (₹) | Runner Exit (₹) | Runner Reason | 1st 50% P&L (₹) | 2nd 50% P&L (₹) |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `FLAT_BASE_SHELF` | `MASPTOP50` | `2025-09-03` | 66.51 | 82.78 | 78.02 | 79.99 | `EMA20_RUNNER_EXIT` | ₹1,346.67 | ₹1,582.83 |
| `CONVENTIONAL_CONSOLIDATION` | `HDFCBANK` | `2024-09-18` | 1698.20 | 1996.30 | 1993.60 | 1924.00 | `EMA20_RUNNER_EXIT` | ₹1,149.90 | ₹871.80 |
| `CONVENTIONAL_CONSOLIDATION` | `ANANDRATHI` | `2026-06-18` | 1815.70 | 2176.20 | 2099.40 | 2040.00 | `EMA20_RUNNER_EXIT` | ₹1,102.12 | ₹864.77 |
| `FLAT_BASE_SHELF` | `SHRIRAMFIN` | `2024-01-04` | 2155.65 | 2535.00 | 2530.60 | 2392.00 | `EMA20_RUNNER_EXIT` | ₹1,093.91 | ₹678.54 |

### Largest Runner Pullback-Giveback / Cost-Stop Exits
| Strategy | Symbol | Entry Date | Entry (₹) | Peak High (₹) | +2.5R Partial Exit (₹) | Runner Exit (₹) | Runner Reason | 1st 50% P&L (₹) | 2nd 50% P&L (₹) |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `FLAT_BASE_SHELF` | `SHRIRAMFIN` | `2024-01-04` | 2155.65 | 2535.00 | 2530.60 | 2392.00 | `EMA20_RUNNER_EXIT` | ₹1,093.91 | ₹678.54 |
| `CONVENTIONAL_CONSOLIDATION` | `ANANDRATHI` | `2026-06-18` | 1815.70 | 2176.20 | 2099.40 | 2040.00 | `EMA20_RUNNER_EXIT` | ₹1,102.12 | ₹864.77 |
| `CONVENTIONAL_CONSOLIDATION` | `HDFCBANK` | `2024-09-18` | 1698.20 | 1996.30 | 1993.60 | 1924.00 | `EMA20_RUNNER_EXIT` | ₹1,149.90 | ₹871.80 |
| `FLAT_BASE_SHELF` | `MASPTOP50` | `2025-09-03` | 66.51 | 82.78 | 78.02 | 79.99 | `EMA20_RUNNER_EXIT` | ₹1,346.67 | ₹1,582.83 |

## 6. Reference Chart Audit Cases (`GICRE`, `HUHTAMAKI`, `TRITURBINE`, `ALKEM`, `IBULHSGFIN`)
| Symbol | V6 Executed Trades | V7 Signals Evaluated | V7 Outcome & Diagnostic Summary |
| --- | --- | --- | --- |
| `GICRE` | None | 9 | BLOCKED/UNFILLED: POLE_AND_FLAG 2024-01-19 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_CLOSE_GT_EMA20', 'ULT_SMAVOL5_LT_SMAVOL20'], V7=False ['V7_RANGE5_GT_8PCT', 'V7_ATR5_GT_ATR14', 'V7_UPPER_WICK_SINGLE_GT_4PCT', 'V7_BREAKOUT_PROXIMITY_GT_4_5PCT'], status=SKIPPED_CHARTINK_QUALITY:ULT_CLOSE_GT_EMA20 | POLE_AND_FLAG 2024-08-21 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_RANGE5_GT_8PCT', 'V7_ANTISHOCK_DROP_LT_NEG5_5PCT', 'V7_UPPER_WICK_SINGLE_GT_4PCT', 'V7_INITIAL_SL_GT_8PCT'], status=SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS | CONVENTIONAL_CONSOLIDATION 2024-02-08 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_SMAVOL5_LT_SMAVOL20', 'ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_RANGE5_GT_8PCT', 'V7_RANGE10_GT_11_5PCT', 'V7_ATR5_GT_ATR14', 'V7_ANTISHOCK_DROP_LT_NEG5_5PCT'], status=SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20 |
| `HUHTAMAKI` | None | 6 | BLOCKED/UNFILLED: CONVENTIONAL_CONSOLIDATION 2024-01-15 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_SMAVOL5_LT_SMAVOL20', 'ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_RANGE5_GT_8PCT', 'V7_RANGE10_GT_11_5PCT', 'V7_ATR5_GT_ATR14', 'V7_INITIAL_SL_GT_8PCT'], status=SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20 | CONVENTIONAL_CONSOLIDATION 2024-07-09 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_RANGE5_GT_8PCT', 'V7_ATR5_GT_ATR14', 'V7_UPPER_WICK_SINGLE_GT_4PCT', 'V7_INITIAL_SL_GT_8PCT'], status=SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS | CONVENTIONAL_CONSOLIDATION 2024-01-15 (POST_EOD_CONFIRMED): CI=False ['ULT_SMAVOL5_LT_SMAVOL20', 'ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_RANGE5_GT_8PCT', 'V7_RANGE10_GT_11_5PCT', 'V7_ATR5_GT_ATR14', 'V7_INITIAL_SL_GT_8PCT'], status=SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20 |
| `TRITURBINE` | None | 13 | BLOCKED/UNFILLED: VCP 2024-02-28 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_CONTRACTION_MOMENTUM_OR_GROUPS', 'VCP_ATR7_LT_ATR14'], V7=False ['V7_ANTISHOCK_DROP_LT_NEG5_5PCT', 'V7_ANTISHOCK_BAR_RNG_GT_12PCT', 'V7_INITIAL_SL_GT_8PCT'], status=SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS | POLE_AND_FLAG 2024-05-02 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_UPPER_WICK_SINGLE_GT_4PCT', 'V7_BREAKOUT_PROXIMITY_GT_4_5PCT', 'V7_INITIAL_SL_GT_8PCT', 'V7_OP_CIRCUIT_DOWNGRADE'], status=SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS | POLE_AND_FLAG 2024-05-02 (POST_EOD_CONFIRMED): CI=False ['ULT_SMAVOL5_LT_SMAVOL20', 'ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_UPPER_WICK_SINGLE_GT_4PCT', 'V7_BREAKOUT_PROXIMITY_GT_4_5PCT', 'V7_INITIAL_SL_GT_8PCT', 'V7_OP_CIRCUIT_DOWNGRADE'], status=SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20 |
| `ALKEM` | None | 10 | BLOCKED/UNFILLED: FLAT_BASE_SHELF 2024-08-27 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=True [], status=SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS | FLAT_BASE_SHELF 2025-11-04 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_SMAVOL5_LT_SMAVOL20', 'ULT_CONTRACTION_MOMENTUM_OR_GROUPS'], V7=False ['V7_ATR5_GT_ATR14'], status=SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20 | CONVENTIONAL_CONSOLIDATION 2024-02-05 (PRE_BREAKOUT_STOP_LIMIT): CI=False ['ULT_CLOSE_GT_EMA20', 'ULT_RSI14_50_90'], V7=False ['V7_ATR5_GT_ATR14'], status=SKIPPED_CHARTINK_QUALITY:ULT_CLOSE_GT_EMA20 |
| `IBULHSGFIN` | VCP (2024-01-11 @ ₹224.95, P&L ₹-865.24, PERCENTAGE_TRAIL_STOP_HIT) | 1 | BLOCKED/UNFILLED: VCP 2024-01-11 (PRE_BREAKOUT_STOP_LIMIT): CI=True [], V7=False ['V7_ANTISHOCK_DROP_LT_NEG5_5PCT', 'V7_ANTISHOCK_BAR_RNG_GT_12PCT', 'V7_UPPER_WICK_REPEATED_4PLUS', 'V7_INITIAL_SL_GT_8PCT'], status=SKIPPED_V7_QUALITY:V7_ANTISHOCK_DROP_LT_NEG5_5PCT |

## 7. V7 Architecture & Parity Disclosures
- **Strict SL Risk Gate (`Option 1A`):** Initial SL% `<= 8.00%` is enforced on actual `sim_entry` (with slippage) AND re-checked at actual simulated fill price (`UNFILLED_V7_FILL_SL_EXCEEDS_8PCT`). Frozen M4 `VCPDetector`/`FlagDetector` stop calculations (`0.93 * pivot`) are completely untouched.
- **No-Lookahead `D-1` Windows:** All V7 rolling contraction (`5d/10d`, `ATR5/14`), anti-shock (`15d`), upper-wick rejection (`10d` near contemporaneous `Max10_H`), breakout proximity (`<= 4.50%`), and operator-risk (`45d` circuit downgrade, `60d` whipsaw, `20d` delivery warning) windows strictly end at `D-1`, excluding breakout session `D`.
- **Exit Mechanics:** First 50% tranche books once at fee-inclusive `+2.5R` net (`P_+2.5R_net`). Remaining 50% stop moves strictly to exact `entry_price` (cost price, `round_to_tick_down(entry_price, tick)` with NO `+2.5%` floor and NO trailing stop). EMA20 runner exit (`Close < EMA20` -> next open) activates strictly AFTER partial booking.
- **Same-Bar Conflict:** Conservative daily-bar rule checks `Low <= active_stop` BEFORE `High >= +2.5R target`.
- **Market Cap Deferred:** Consistent with V6 `Option 2`, Market Cap conditions remain deferred due to absence of PIT shares outstanding in `historical_foundation.db`.
