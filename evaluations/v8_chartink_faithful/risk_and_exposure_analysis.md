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
| `V8_CHARTINK_FAITHFUL` | `VCP` | 1 | 1032.80 | 1 | 158.18 | 0.03 | 0 | 0 | 0 | 0 | 0 |
| `V8_CHARTINK_FAITHFUL` | `POLE_AND_FLAG` | 20 | 918.90 | 2 | 4405.42 | 0.88 | 0 | 0 | 0 | 7 | 1 |
| `V8_CHARTINK_FAITHFUL` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V8_CHARTINK_FAITHFUL` | `FLAT_BASE_SHELF` | 18 | 868.01 | 2 | 6572.78 | 1.33 | 0 | 0 | 0 | 7 | 0 |
| `V8_CHARTINK_FAITHFUL` | `CONVENTIONAL_CONSOLIDATION` | 19 | 930.64 | 2 | 6931.34 | 1.39 | 0 | 4 | 0 | 9 | 0 |
| `V6_CHARTINK_2R_1TO1` | `VCP` | 3 | 985.30 | 1 | 238.65 | 0.05 | 0 | 0 | 0 | 0 | 0 |
| `V6_CHARTINK_2R_1TO1` | `POLE_AND_FLAG` | 38 | 917.94 | 2 | 4596.00 | 0.92 | 0 | 0 | 0 | 13 | 2 |
| `V6_CHARTINK_2R_1TO1` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V6_CHARTINK_2R_1TO1` | `FLAT_BASE_SHELF` | 43 | 856.75 | 2 | 9023.31 | 1.80 | 0 | 0 | 0 | 33 | 0 |
| `V6_CHARTINK_2R_1TO1` | `CONVENTIONAL_CONSOLIDATION` | 37 | 901.10 | 2 | 8145.92 | 1.63 | 0 | 6 | 0 | 32 | 0 |
| `V7_ORIG_2_5R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `POLE_AND_FLAG` | 2 | 1031.12 | 1 | 1145.97 | 0.23 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `FLAT_BASE_SHELF` | 13 | 848.97 | 2 | 16193.96 | 3.24 | 0 | 0 | 0 | 28 | 0 |
| `V7_ORIG_2_5R` | `CONVENTIONAL_CONSOLIDATION` | 12 | 953.42 | 2 | 9691.64 | 1.95 | 0 | 0 | 0 | 4 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `POLE_AND_FLAG` | 1 | 1066.00 | 1 | 640.22 | 0.13 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `FLAT_BASE_SHELF` | 12 | 875.44 | 2 | 4039.68 | 0.81 | 0 | 0 | 0 | 4 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `CONVENTIONAL_CONSOLIDATION` | 10 | 956.41 | 2 | 3731.64 | 0.75 | 0 | 0 | 0 | 1 | 0 |

## 3. Empirical Hypothesis Findings (Under Equal 0.25% Risk)
- **Q1. Do earlier entries (`B` vs `A`) improve expectancy?**
- **Q2. Do adaptive targets (`C` vs `B`) reduce profit giveback & improve return?**
- **Q3. Do trailing stops (`D` vs `B`, fixed 2R target) prematurely cut winners vs protecting capital?**
- **Q4. Do rolling defensive risk controls (`E` vs `D`) help during losing sequences?**

## 4. Programmatic Reconciliation Status
- **Reconciliation Status:** `PASS` (Mismatches: `0`, Monthly Breakout List Mismatches: `0`)
