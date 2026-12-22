# Controlled Risk, Exposure & Empirical Hypothesis Verification (`v3`)

## 1. Standardized Controlled Risk Envelope (Identical Across A / B / C / D & E Initial Ceiling)
```json
{
  "fixed_risk_per_trade_pct": 0.25,
  "daily_new_risk_budget_pct": 0.75,
  "max_portfolio_heat_pct": 0.75,
  "max_open_positions": 2,
  "max_gross_exposure_pct": 25.0,
  "min_cash_reserve_pct": 75.0,
  "max_single_stock_capital_pct": 15.0,
  "max_single_stock_exceptional_pct": 20.0,
  "max_sector_capital_pct": 25.0,
  "max_industry_cluster_positions": 2,
  "max_adto_participation_pct": 1.0,
  "disable_tier_and_stage_haircuts": true
}
```
- **Parity Note:** Because `historical_foundation.db` lacks GICS/NIC industry classification, all securities map to `sector='General', industry='General'`. M6's `max_industry_cluster_positions = 2` and `max_sector_capital_pct = 25.0%` enforce an identical ceiling across **A, B, C, D, and E** (`Max Simult Pos <= 2`).

## 2. Deployed Capital, Max Simultaneous Positions, Risk Per Trade & Skip Breakdown
| Variant | Strategy | Executed | Avg Rupee Risk (₹) | Max Simult Pos | Avg Deployed (₹) | Avg Exposure (%) | Adaptive Tier Transitions | Skip Chase | Skip Def/Susp | Skip M6/Portfolio Cap | Skip Ambig Bar |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V8_CHARTINK_FAITHFUL` | `VCP` | 1 | 1032.80 | 1 | 78.39 | 0.02 | 0 | 0 | 0 | 0 | 0 |
| `V8_CHARTINK_FAITHFUL` | `POLE_AND_FLAG` | 31 | 929.05 | 2 | 4724.03 | 0.93 | 0 | 0 | 0 | 22 | 1 |
| `V8_CHARTINK_FAITHFUL` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V8_CHARTINK_FAITHFUL` | `FLAT_BASE_SHELF` | 36 | 869.35 | 2 | 7237.62 | 1.45 | 0 | 0 | 0 | 22 | 0 |
| `V8_CHARTINK_FAITHFUL` | `CONVENTIONAL_CONSOLIDATION` | 35 | 933.85 | 2 | 8498.61 | 1.68 | 0 | 13 | 0 | 30 | 0 |
| `V6_CHARTINK_2R_1TO1` | `VCP` | 6 | 923.48 | 2 | 597.04 | 0.12 | 0 | 0 | 0 | 0 | 0 |
| `V6_CHARTINK_2R_1TO1` | `POLE_AND_FLAG` | 76 | 960.48 | 2 | 5307.80 | 1.04 | 0 | 0 | 0 | 44 | 3 |
| `V6_CHARTINK_2R_1TO1` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V6_CHARTINK_2R_1TO1` | `FLAT_BASE_SHELF` | 70 | 872.79 | 2 | 9086.28 | 1.81 | 0 | 0 | 0 | 109 | 0 |
| `V6_CHARTINK_2R_1TO1` | `CONVENTIONAL_CONSOLIDATION` | 83 | 926.72 | 2 | 8328.55 | 1.66 | 0 | 22 | 0 | 84 | 0 |
| `V7_ORIG_2_5R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `POLE_AND_FLAG` | 3 | 1099.95 | 1 | 785.85 | 0.16 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `FLAT_BASE_SHELF` | 43 | 854.22 | 2 | 12442.71 | 2.48 | 0 | 0 | 0 | 56 | 0 |
| `V7_ORIG_2_5R` | `CONVENTIONAL_CONSOLIDATION` | 22 | 1008.02 | 2 | 8749.87 | 1.73 | 0 | 9 | 0 | 14 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `POLE_AND_FLAG` | 2 | 1151.80 | 1 | 535.21 | 0.11 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `FLAT_BASE_SHELF` | 30 | 854.84 | 2 | 5710.04 | 1.15 | 0 | 0 | 0 | 14 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `CONVENTIONAL_CONSOLIDATION` | 17 | 1001.58 | 2 | 4379.92 | 0.87 | 0 | 9 | 0 | 7 | 0 |

## 3. Empirical Hypothesis Findings (Under Equal 0.25% Risk)
- **Q1. Do earlier entries (`B` vs `A`) improve expectancy?**
- **Q2. Do adaptive targets (`C` vs `B`) reduce profit giveback & improve return?**
- **Q3. Do trailing stops (`D` vs `B`, fixed 2R target) prematurely cut winners vs protecting capital?**
- **Q4. Do rolling defensive risk controls (`E` vs `D`) help during losing sequences?**

## 4. Programmatic Reconciliation Status
- **Reconciliation Status:** `PASS` (Mismatches: `0`, Monthly Breakout List Mismatches: `0`)
