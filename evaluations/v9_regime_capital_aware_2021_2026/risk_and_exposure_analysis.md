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
| `V9_INDEX_REGIME_ADAPTIVE` | `VCP` | 2 | 11384.85 | 1 | 3177.27 | 0.32 | 0 | 0 | 0 | 0 | 0 |
| `V9_INDEX_REGIME_ADAPTIVE` | `POLE_AND_FLAG` | 81 | 10351.46 | 9 | 116474.96 | 10.32 | 0 | 0 | 0 | 0 | 4 |
| `V9_INDEX_REGIME_ADAPTIVE` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V9_INDEX_REGIME_ADAPTIVE` | `FLAT_BASE_SHELF` | 75 | 9460.04 | 8 | 164092.46 | 15.90 | 0 | 1 | 0 | 0 | 0 |
| `V9_INDEX_REGIME_ADAPTIVE` | `CONVENTIONAL_CONSOLIDATION` | 109 | 10754.54 | 10 | 333516.83 | 25.47 | 0 | 2 | 0 | 0 | 0 |
| `V8_CHARTINK_FAITHFUL` | `VCP` | 1 | 2065.60 | 1 | 156.78 | 0.02 | 0 | 0 | 0 | 0 | 0 |
| `V8_CHARTINK_FAITHFUL` | `POLE_AND_FLAG` | 31 | 1907.98 | 2 | 9745.86 | 0.96 | 0 | 0 | 0 | 22 | 1 |
| `V8_CHARTINK_FAITHFUL` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V8_CHARTINK_FAITHFUL` | `FLAT_BASE_SHELF` | 36 | 1801.45 | 2 | 15438.03 | 1.55 | 0 | 0 | 0 | 22 | 0 |
| `V8_CHARTINK_FAITHFUL` | `CONVENTIONAL_CONSOLIDATION` | 36 | 1922.85 | 2 | 17670.50 | 1.75 | 0 | 13 | 0 | 29 | 0 |
| `V6_CHARTINK_2R_1TO1` | `VCP` | 6 | 1943.08 | 2 | 1281.28 | 0.13 | 0 | 0 | 0 | 0 | 0 |
| `V6_CHARTINK_2R_1TO1` | `POLE_AND_FLAG` | 76 | 1977.44 | 2 | 11017.18 | 1.07 | 0 | 0 | 0 | 44 | 3 |
| `V6_CHARTINK_2R_1TO1` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V6_CHARTINK_2R_1TO1` | `FLAT_BASE_SHELF` | 70 | 1800.63 | 2 | 19424.19 | 1.93 | 0 | 0 | 0 | 109 | 0 |
| `V6_CHARTINK_2R_1TO1` | `CONVENTIONAL_CONSOLIDATION` | 85 | 1912.47 | 2 | 17610.53 | 1.76 | 0 | 22 | 0 | 82 | 0 |
| `V7_ORIG_2_5R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `POLE_AND_FLAG` | 3 | 2199.90 | 1 | 1764.77 | 0.18 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `FLAT_BASE_SHELF` | 42 | 1781.25 | 2 | 25954.11 | 2.58 | 0 | 0 | 0 | 57 | 0 |
| `V7_ORIG_2_5R` | `CONVENTIONAL_CONSOLIDATION` | 23 | 2061.35 | 2 | 18457.83 | 1.83 | 0 | 9 | 0 | 13 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `POLE_AND_FLAG` | 2 | 2303.60 | 1 | 1275.41 | 0.13 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `FLAT_BASE_SHELF` | 30 | 1767.40 | 2 | 12026.37 | 1.21 | 0 | 0 | 0 | 14 | 0 |
| `V7_UNIVERSE_CLEANUP_2_0R` | `CONVENTIONAL_CONSOLIDATION` | 18 | 2042.32 | 2 | 9068.37 | 0.90 | 0 | 9 | 0 | 6 | 0 |

## 3. Empirical Hypothesis Findings (Under Equal 0.25% Risk)
- **Q1. Do earlier entries (`B` vs `A`) improve expectancy?**
- **Q2. Do adaptive targets (`C` vs `B`) reduce profit giveback & improve return?**
- **Q3. Do trailing stops (`D` vs `B`, fixed 2R target) prematurely cut winners vs protecting capital?**
- **Q4. Do rolling defensive risk controls (`E` vs `D`) help during losing sequences?**

## 4. Programmatic Reconciliation Status
- **Reconciliation Status:** `PASS` (Mismatches: `0`, Monthly Breakout List Mismatches: `0`)
