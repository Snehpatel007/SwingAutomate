# V8 Mandatory Pre-Backtest Rule Audit (`system_version = V8_CHARTINK_FAITHFUL`)

Confirms exact Chartink scanner rules, the approved Section 2 additional checks ONLY, removal of all Section 3 V7 filters (including operator sub-rules per explicit user clarification), preserved frozen M1-M7 architecture constraints, and unified +2.0R -> S_net_be -> EMA20 runner exit.

## Strategy: `VCP`
| Rule | Source | Applied? | Threshold / Formula | Classification |
| --- | --- | --- | --- | --- |
| Ultimate Setups GOD: Close > EMA20 | Chartink Screenshot | Yes | Close > EMA(Close, 20) | Scanner |
| Ultimate Setups GOD: 50 < RSI(14) < 90 | Chartink Screenshot | Yes | 50 < Wilder RSI(14) < 90 | Scanner |
| Ultimate Setups GOD: Daily Volume > 10,000 | Chartink Screenshot | Yes | Volume > 10,000 | Scanner |
| Ultimate Setups GOD: Volume Spike | Chartink Screenshot | Yes | Max(30, Vol) > SMA(Vol, 60) * 2 | Scanner |
| Ultimate Setups GOD: Volume Contraction | Chartink Screenshot | Yes | SMA(Vol, 5) < SMA(Vol, 20) | Scanner |
| Ultimate Setups GOD: EMA Alignment | Chartink Screenshot | Yes | EMA(20) > EMA(50) > EMA(100) | Scanner |
| Ultimate Setups GOD: Contraction/Momentum OR Groups (1|2|3) | Chartink Screenshot | Yes | G1(Rng10<10%,Prox30<10%,ROC60>25) OR G2(Rng20<12%,Prox40<10%,ROC60>20) OR G3(Rng40<15%,Prox60<10%,ROC120>15) | Scanner |
| Ultimate Setups GOD: Market Cap 500..50,000 Cr floor | Chartink Screenshot | No | Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor | Removed |
| VCP GOD: ATR(7) < ATR(14) | Chartink Screenshot | Yes | Wilder ATR(7) < Wilder ATR(14) | Scanner |
| VCP GOD: Range10 < Range30 | Chartink Screenshot | Yes | (Max10H - Min10L) < (Max30H - Min30L) | Scanner |
| VCP GOD: Volume < SMA(Vol, 20) | Chartink Screenshot | Yes | Volume < SMA(Volume, 20) | Scanner |
| VCP GOD: SMA(Vol, 5) < SMA(Vol, 10) | Chartink Screenshot | Yes | SMA(Volume, 5) < SMA(Volume, 10) | Scanner |
| VCP GOD: Close > SMA50 | Chartink Screenshot | Yes | Close > SMA(Close, 50) | Scanner |
| VCP GOD: SMA50 > SMA150 > SMA200 | Chartink Screenshot | Yes | SMA(50) > SMA(150) AND SMA(150) > SMA(200) | Scanner |
| VCP GOD: Close >= 0.80 * Max(260, High) | Chartink Screenshot | Yes | Close >= Max(260, High) * 0.80 | Scanner |
| VCP GOD: Daily Volume > 50,000 | Chartink Screenshot | Yes | Volume > 50,000 | Scanner |
| VCP GOD: 55 < RSI(14) < 85 | Chartink Screenshot | Yes | 55 < Wilder RSI(14) < 85 | Scanner |
| VCP GOD: ROC(63) > 10 | Chartink Screenshot | Yes | ROC(63) > 10 | Scanner |
| VCP GOD: SMA200 > SMA220 | Chartink Screenshot | Yes | SMA(Close, 200) > SMA(Close, 220) | Scanner |
| VCP GOD: Market Cap 2,000..20,000 Cr | Chartink Screenshot | No | Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor | Removed |
| ATR5 < ATR14 Volatility Contraction | Approved user check (2.A) | Yes | Wilder ATR(5) / ATR(14) <= 1.00 (at D-1) | Additional approved |
| 5-day Range Contraction | Approved user check (2.B) | Yes | (Max5H - Min5L) / Max5H * 100 <= 8.00% | Additional approved |
| 10-day Range Contraction | Approved user check (2.B) | Yes | (Max10H - Min10L) / Max10H * 100 <= 11.50% | Additional approved |
| Upper-Wick Rejection (Single Severe & >=4 Repeated) | Approved user check (2.C) | Yes | Near Max10H (>=0.97): single (H-max(O,C))/C > 4.0% OR >=4 bars with range>=1.5% & wick/rng>=0.40 | Additional approved |
| Anti-Shock Filter (15d Return & 15d Bar Range) | Approved user check (2.D) | Yes | 15d min 1d return >= -5.50% AND 15d max (H-L)/C <= 12.00% | Additional approved |
| Initial Stop-Loss <= 8.00% Setup & Fill Gate | Legacy V7 (Section 3) | No | N/A (removed as setup/fill filter; M4 structural SL still used for sizing) | Removed |
| Breakout Proximity <= 4.50% | Legacy V7 (Section 3) | No | N/A (removed) | Removed |
| Operator: Historical 45d Circuit-Band Downgrade | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed; frozen M5 Gate 10 circuit filter retained) | Removed |
| Operator: Chronic 60d Volatility / Whipsaw | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Operator: 20d Low-Delivery < 42% Combo | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Consolidation-High Anchor Override max(pivot, MAX10H) | Legacy V7 (Section 4) | No | N/A (uses original Chartink/M4/M5 actionable pivot) | Removed |
| Legacy V6/V7 Exit Configs (+2.5R / Trailing Stops / Profit Lock) | Legacy V6/V7 (Section 6) | No | N/A (V8 universal exit: 50% @ +2.0R net -> S_net_be -> EMA20 runner) | Removed |
| Universe Cleanup (NSE EQ Common Equities, <= 70k Cr, Excl INF*/IN9*/ETFs/Missing MCap) | Approved Section 5 | Yes | Snapshot 2026-12-18 (PR181226.zip), Market Cap <= 70,000 Cr retrospective | Universe/Architecture |
| Frozen M2/M4 Lifecycle, Setup & Structural SL + M5 11-Gate Eligibility + M6 Max Positions = 2 | Frozen M1-M7 (Section 7) | Yes | Exact M2/M4/M5/M6 pipeline; 0.25% fixed risk, max_open_positions=2 | Architecture |
| V8 Universal Exit Strategy | Finalized Section 6 | Yes | 50% @ +2.0R net -> S_net_be breakeven stop -> Close < EMA20 next Open | Exit |

## Strategy: `POLE_AND_FLAG`
| Rule | Source | Applied? | Threshold / Formula | Classification |
| --- | --- | --- | --- | --- |
| Ultimate Setups GOD: Close > EMA20 | Chartink Screenshot | Yes | Close > EMA(Close, 20) | Scanner |
| Ultimate Setups GOD: 50 < RSI(14) < 90 | Chartink Screenshot | Yes | 50 < Wilder RSI(14) < 90 | Scanner |
| Ultimate Setups GOD: Daily Volume > 10,000 | Chartink Screenshot | Yes | Volume > 10,000 | Scanner |
| Ultimate Setups GOD: Volume Spike | Chartink Screenshot | Yes | Max(30, Vol) > SMA(Vol, 60) * 2 | Scanner |
| Ultimate Setups GOD: Volume Contraction | Chartink Screenshot | Yes | SMA(Vol, 5) < SMA(Vol, 20) | Scanner |
| Ultimate Setups GOD: EMA Alignment | Chartink Screenshot | Yes | EMA(20) > EMA(50) > EMA(100) | Scanner |
| Ultimate Setups GOD: Contraction/Momentum OR Groups (1|2|3) | Chartink Screenshot | Yes | G1(Rng10<10%,Prox30<10%,ROC60>25) OR G2(Rng20<12%,Prox40<10%,ROC60>20) OR G3(Rng40<15%,Prox60<10%,ROC120>15) | Scanner |
| Ultimate Setups GOD: Market Cap 500..50,000 Cr floor | Chartink Screenshot | No | Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor | Removed |
| ATR5 < ATR14 Volatility Contraction | Approved user check (2.A) | Yes | Wilder ATR(5) / ATR(14) <= 1.00 (at D-1) | Additional approved |
| 5-day Range Contraction | Approved user check (2.B) | Yes | (Max5H - Min5L) / Max5H * 100 <= 8.00% | Additional approved |
| 10-day Range Contraction | Approved user check (2.B) | Yes | (Max10H - Min10L) / Max10H * 100 <= 11.50% | Additional approved |
| Upper-Wick Rejection (Single Severe & >=4 Repeated) | Approved user check (2.C) | Yes | Near Max10H (>=0.97): single (H-max(O,C))/C > 4.0% OR >=4 bars with range>=1.5% & wick/rng>=0.40 | Additional approved |
| Anti-Shock Filter (15d Return & 15d Bar Range) | Approved user check (2.D) | Yes | 15d min 1d return >= -5.50% AND 15d max (H-L)/C <= 12.00% | Additional approved |
| Initial Stop-Loss <= 8.00% Setup & Fill Gate | Legacy V7 (Section 3) | No | N/A (removed as setup/fill filter; M4 structural SL still used for sizing) | Removed |
| Breakout Proximity <= 4.50% | Legacy V7 (Section 3) | No | N/A (removed) | Removed |
| Operator: Historical 45d Circuit-Band Downgrade | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed; frozen M5 Gate 10 circuit filter retained) | Removed |
| Operator: Chronic 60d Volatility / Whipsaw | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Operator: 20d Low-Delivery < 42% Combo | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Consolidation-High Anchor Override max(pivot, MAX10H) | Legacy V7 (Section 4) | No | N/A (uses original Chartink/M4/M5 actionable pivot) | Removed |
| Legacy V6/V7 Exit Configs (+2.5R / Trailing Stops / Profit Lock) | Legacy V6/V7 (Section 6) | No | N/A (V8 universal exit: 50% @ +2.0R net -> S_net_be -> EMA20 runner) | Removed |
| Universe Cleanup (NSE EQ Common Equities, <= 70k Cr, Excl INF*/IN9*/ETFs/Missing MCap) | Approved Section 5 | Yes | Snapshot 2026-12-18 (PR181226.zip), Market Cap <= 70,000 Cr retrospective | Universe/Architecture |
| Frozen M2/M4 Lifecycle, Setup & Structural SL + M5 11-Gate Eligibility + M6 Max Positions = 2 | Frozen M1-M7 (Section 7) | Yes | Exact M2/M4/M5/M6 pipeline; 0.25% fixed risk, max_open_positions=2 | Architecture |
| V8 Universal Exit Strategy | Finalized Section 6 | Yes | 50% @ +2.0R net -> S_net_be breakeven stop -> Close < EMA20 next Open | Exit |

## Strategy: `IPO_BASE`
| Rule | Source | Applied? | Threshold / Formula | Classification |
| --- | --- | --- | --- | --- |
| Ultimate Setups GOD Common Stacking | N/A (Do Not Stack) | No | IPO BASE GOD runs standalone per Section 1 (no Common rules stacked) | Removed |
| IPO BASE GOD: Close(10d ago) > 0 | Chartink Screenshot | Yes | Close.shift(10) > 0 | Scanner |
| IPO BASE GOD: NOT (Close(60d ago) > 0) | Chartink Screenshot | Yes | NOT (Close.shift(60) > 0) | Scanner |
| IPO BASE GOD: Daily Volume > 50,000 | Chartink Screenshot | Yes | Volume > 50,000 | Scanner |
| IPO BASE GOD: 10d Range Contraction | Chartink Screenshot | Yes | Max(10, High) - Min(10, Low) < Max(10, High) * 0.20 | Scanner |
| IPO BASE GOD: Close > 0.90 * Max(10, High) | Chartink Screenshot | Yes | Close > Max(10, High) * 0.90 | Scanner |
| IPO BASE GOD: SMA(Vol, 5) < SMA(Vol, 10) | Chartink Screenshot | Yes | SMA(Volume, 5) < SMA(Volume, 10) | Scanner |
| IPO BASE GOD: Market Cap 300..50,000 Cr | Chartink Screenshot | No | Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor | Removed |
| ATR5 < ATR14 Volatility Contraction | Approved user check (2.A) | Yes | Wilder ATR(5) / ATR(14) <= 1.00 (at D-1) | Additional approved |
| 5-day Range Contraction | Approved user check (2.B) | Yes | (Max5H - Min5L) / Max5H * 100 <= 8.00% | Additional approved |
| 10-day Range Contraction | Approved user check (2.B) | Yes | (Max10H - Min10L) / Max10H * 100 <= 11.50% | Additional approved |
| Upper-Wick Rejection (Single Severe & >=4 Repeated) | Approved user check (2.C) | Yes | Near Max10H (>=0.97): single (H-max(O,C))/C > 4.0% OR >=4 bars with range>=1.5% & wick/rng>=0.40 | Additional approved |
| Anti-Shock Filter (15d Return & 15d Bar Range) | Approved user check (2.D) | Yes | 15d min 1d return >= -5.50% AND 15d max (H-L)/C <= 12.00% | Additional approved |
| Initial Stop-Loss <= 8.00% Setup & Fill Gate | Legacy V7 (Section 3) | No | N/A (removed as setup/fill filter; M4 structural SL still used for sizing) | Removed |
| Breakout Proximity <= 4.50% | Legacy V7 (Section 3) | No | N/A (removed) | Removed |
| Operator: Historical 45d Circuit-Band Downgrade | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed; frozen M5 Gate 10 circuit filter retained) | Removed |
| Operator: Chronic 60d Volatility / Whipsaw | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Operator: 20d Low-Delivery < 42% Combo | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Consolidation-High Anchor Override max(pivot, MAX10H) | Legacy V7 (Section 4) | No | N/A (uses original Chartink/M4/M5 actionable pivot) | Removed |
| Legacy V6/V7 Exit Configs (+2.5R / Trailing Stops / Profit Lock) | Legacy V6/V7 (Section 6) | No | N/A (V8 universal exit: 50% @ +2.0R net -> S_net_be -> EMA20 runner) | Removed |
| Universe Cleanup (NSE EQ Common Equities, <= 70k Cr, Excl INF*/IN9*/ETFs/Missing MCap) | Approved Section 5 | Yes | Snapshot 2026-12-18 (PR181226.zip), Market Cap <= 70,000 Cr retrospective | Universe/Architecture |
| Frozen M2/M4 Lifecycle, Setup & Structural SL + M5 11-Gate Eligibility + M6 Max Positions = 2 | Frozen M1-M7 (Section 7) | Yes | Exact M2/M4/M5/M6 pipeline; 0.25% fixed risk, max_open_positions=2 | Architecture |
| V8 Universal Exit Strategy | Finalized Section 6 | Yes | 50% @ +2.0R net -> S_net_be breakeven stop -> Close < EMA20 next Open | Exit |

## Strategy: `FLAT_BASE_SHELF`
| Rule | Source | Applied? | Threshold / Formula | Classification |
| --- | --- | --- | --- | --- |
| Ultimate Setups GOD: Close > EMA20 | Chartink Screenshot | Yes | Close > EMA(Close, 20) | Scanner |
| Ultimate Setups GOD: 50 < RSI(14) < 90 | Chartink Screenshot | Yes | 50 < Wilder RSI(14) < 90 | Scanner |
| Ultimate Setups GOD: Daily Volume > 10,000 | Chartink Screenshot | Yes | Volume > 10,000 | Scanner |
| Ultimate Setups GOD: Volume Spike | Chartink Screenshot | Yes | Max(30, Vol) > SMA(Vol, 60) * 2 | Scanner |
| Ultimate Setups GOD: Volume Contraction | Chartink Screenshot | Yes | SMA(Vol, 5) < SMA(Vol, 20) | Scanner |
| Ultimate Setups GOD: EMA Alignment | Chartink Screenshot | Yes | EMA(20) > EMA(50) > EMA(100) | Scanner |
| Ultimate Setups GOD: Contraction/Momentum OR Groups (1|2|3) | Chartink Screenshot | Yes | G1(Rng10<10%,Prox30<10%,ROC60>25) OR G2(Rng20<12%,Prox40<10%,ROC60>20) OR G3(Rng40<15%,Prox60<10%,ROC120>15) | Scanner |
| Ultimate Setups GOD: Market Cap 500..50,000 Cr floor | Chartink Screenshot | No | Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor | Removed |
| ATR5 < ATR14 Volatility Contraction | Approved user check (2.A) | Yes | Wilder ATR(5) / ATR(14) <= 1.00 (at D-1) | Additional approved |
| 5-day Range Contraction | Approved user check (2.B) | Yes | (Max5H - Min5L) / Max5H * 100 <= 8.00% | Additional approved |
| 10-day Range Contraction | Approved user check (2.B) | Yes | (Max10H - Min10L) / Max10H * 100 <= 11.50% | Additional approved |
| Upper-Wick Rejection (Single Severe & >=4 Repeated) | Approved user check (2.C) | Yes | Near Max10H (>=0.97): single (H-max(O,C))/C > 4.0% OR >=4 bars with range>=1.5% & wick/rng>=0.40 | Additional approved |
| Anti-Shock Filter (15d Return & 15d Bar Range) | Approved user check (2.D) | Yes | 15d min 1d return >= -5.50% AND 15d max (H-L)/C <= 12.00% | Additional approved |
| Initial Stop-Loss <= 8.00% Setup & Fill Gate | Legacy V7 (Section 3) | No | N/A (removed as setup/fill filter; M4 structural SL still used for sizing) | Removed |
| Breakout Proximity <= 4.50% | Legacy V7 (Section 3) | No | N/A (removed) | Removed |
| Operator: Historical 45d Circuit-Band Downgrade | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed; frozen M5 Gate 10 circuit filter retained) | Removed |
| Operator: Chronic 60d Volatility / Whipsaw | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Operator: 20d Low-Delivery < 42% Combo | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Consolidation-High Anchor Override max(pivot, MAX10H) | Legacy V7 (Section 4) | No | N/A (uses original Chartink/M4/M5 actionable pivot) | Removed |
| Legacy V6/V7 Exit Configs (+2.5R / Trailing Stops / Profit Lock) | Legacy V6/V7 (Section 6) | No | N/A (V8 universal exit: 50% @ +2.0R net -> S_net_be -> EMA20 runner) | Removed |
| Universe Cleanup (NSE EQ Common Equities, <= 70k Cr, Excl INF*/IN9*/ETFs/Missing MCap) | Approved Section 5 | Yes | Snapshot 2026-12-18 (PR181226.zip), Market Cap <= 70,000 Cr retrospective | Universe/Architecture |
| Frozen M2/M4 Lifecycle, Setup & Structural SL + M5 11-Gate Eligibility + M6 Max Positions = 2 | Frozen M1-M7 (Section 7) | Yes | Exact M2/M4/M5/M6 pipeline; 0.25% fixed risk, max_open_positions=2 | Architecture |
| V8 Universal Exit Strategy | Finalized Section 6 | Yes | 50% @ +2.0R net -> S_net_be breakeven stop -> Close < EMA20 next Open | Exit |

## Strategy: `CONVENTIONAL_CONSOLIDATION`
| Rule | Source | Applied? | Threshold / Formula | Classification |
| --- | --- | --- | --- | --- |
| Ultimate Setups GOD: Close > EMA20 | Chartink Screenshot | Yes | Close > EMA(Close, 20) | Scanner |
| Ultimate Setups GOD: 50 < RSI(14) < 90 | Chartink Screenshot | Yes | 50 < Wilder RSI(14) < 90 | Scanner |
| Ultimate Setups GOD: Daily Volume > 10,000 | Chartink Screenshot | Yes | Volume > 10,000 | Scanner |
| Ultimate Setups GOD: Volume Spike | Chartink Screenshot | Yes | Max(30, Vol) > SMA(Vol, 60) * 2 | Scanner |
| Ultimate Setups GOD: Volume Contraction | Chartink Screenshot | Yes | SMA(Vol, 5) < SMA(Vol, 20) | Scanner |
| Ultimate Setups GOD: EMA Alignment | Chartink Screenshot | Yes | EMA(20) > EMA(50) > EMA(100) | Scanner |
| Ultimate Setups GOD: Contraction/Momentum OR Groups (1|2|3) | Chartink Screenshot | Yes | G1(Rng10<10%,Prox30<10%,ROC60>25) OR G2(Rng20<12%,Prox40<10%,ROC60>20) OR G3(Rng40<15%,Prox60<10%,ROC120>15) | Scanner |
| Ultimate Setups GOD: Market Cap 500..50,000 Cr floor | Chartink Screenshot | No | Replaced per Section 5: universal current MCap <= 70,000 Cr ceiling only; no lower MCap floor | Removed |
| ATR5 < ATR14 Volatility Contraction | Approved user check (2.A) | Yes | Wilder ATR(5) / ATR(14) <= 1.00 (at D-1) | Additional approved |
| 5-day Range Contraction | Approved user check (2.B) | Yes | (Max5H - Min5L) / Max5H * 100 <= 8.00% | Additional approved |
| 10-day Range Contraction | Approved user check (2.B) | Yes | (Max10H - Min10L) / Max10H * 100 <= 11.50% | Additional approved |
| Upper-Wick Rejection (Single Severe & >=4 Repeated) | Approved user check (2.C) | Yes | Near Max10H (>=0.97): single (H-max(O,C))/C > 4.0% OR >=4 bars with range>=1.5% & wick/rng>=0.40 | Additional approved |
| Anti-Shock Filter (15d Return & 15d Bar Range) | Approved user check (2.D) | Yes | 15d min 1d return >= -5.50% AND 15d max (H-L)/C <= 12.00% | Additional approved |
| Initial Stop-Loss <= 8.00% Setup & Fill Gate | Legacy V7 (Section 3) | No | N/A (removed as setup/fill filter; M4 structural SL still used for sizing) | Removed |
| Breakout Proximity <= 4.50% | Legacy V7 (Section 3) | No | N/A (removed) | Removed |
| Operator: Historical 45d Circuit-Band Downgrade | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed; frozen M5 Gate 10 circuit filter retained) | Removed |
| Operator: Chronic 60d Volatility / Whipsaw | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Operator: 20d Low-Delivery < 42% Combo | Legacy V7 (Section 3 + User Confirm) | No | N/A (removed) | Removed |
| Consolidation-High Anchor Override max(pivot, MAX10H) | Legacy V7 (Section 4) | No | N/A (uses original Chartink/M4/M5 actionable pivot) | Removed |
| Legacy V6/V7 Exit Configs (+2.5R / Trailing Stops / Profit Lock) | Legacy V6/V7 (Section 6) | No | N/A (V8 universal exit: 50% @ +2.0R net -> S_net_be -> EMA20 runner) | Removed |
| Universe Cleanup (NSE EQ Common Equities, <= 70k Cr, Excl INF*/IN9*/ETFs/Missing MCap) | Approved Section 5 | Yes | Snapshot 2026-12-18 (PR181226.zip), Market Cap <= 70,000 Cr retrospective | Universe/Architecture |
| Frozen M2/M4 Lifecycle, Setup & Structural SL + M5 11-Gate Eligibility + M6 Max Positions = 2 | Frozen M1-M7 (Section 7) | Yes | Exact M2/M4/M5/M6 pipeline; 0.25% fixed risk, max_open_positions=2 | Architecture |
| V8 Universal Exit Strategy | Finalized Section 6 | Yes | 50% @ +2.0R net -> S_net_be breakeven stop -> Close < EMA20 next Open | Exit |

