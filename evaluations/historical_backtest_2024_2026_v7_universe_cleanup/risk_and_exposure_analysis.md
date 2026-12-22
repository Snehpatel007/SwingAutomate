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
| `V7_ORIG_2_5R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `POLE_AND_FLAG` | 2 | 1031.12 | 1 | 1145.97 | 0.23 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ORIG_2_5R` | `FLAT_BASE_SHELF` | 13 | 848.97 | 2 | 16193.96 | 3.24 | 0 | 0 | 0 | 28 | 0 |
| `V7_ORIG_2_5R` | `CONVENTIONAL_CONSOLIDATION` | 12 | 953.42 | 2 | 9691.64 | 1.95 | 0 | 0 | 0 | 4 | 0 |
| `V7_ETF_DVR_CLEANUP_2_5R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ETF_DVR_CLEANUP_2_5R` | `POLE_AND_FLAG` | 2 | 1031.12 | 1 | 1145.97 | 0.23 | 0 | 0 | 0 | 0 | 0 |
| `V7_ETF_DVR_CLEANUP_2_5R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_ETF_DVR_CLEANUP_2_5R` | `FLAT_BASE_SHELF` | 13 | 852.56 | 2 | 13568.71 | 2.72 | 0 | 0 | 0 | 18 | 0 |
| `V7_ETF_DVR_CLEANUP_2_5R` | `CONVENTIONAL_CONSOLIDATION` | 12 | 953.42 | 2 | 9691.64 | 1.95 | 0 | 0 | 0 | 4 | 0 |
| `V7_UNIVERSE_CLEANUP_2_5R` | `VCP` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_5R` | `POLE_AND_FLAG` | 1 | 1066.00 | 1 | 664.25 | 0.13 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_5R` | `IPO_BASE` | 0 | N/A | 0 | 0.00 | 0.00 | 0 | 0 | 0 | 0 | 0 |
| `V7_UNIVERSE_CLEANUP_2_5R` | `FLAT_BASE_SHELF` | 12 | 875.44 | 2 | 4631.82 | 0.93 | 0 | 0 | 0 | 4 | 0 |
| `V7_UNIVERSE_CLEANUP_2_5R` | `CONVENTIONAL_CONSOLIDATION` | 10 | 956.41 | 2 | 3742.95 | 0.75 | 0 | 0 | 0 | 1 | 0 |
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
