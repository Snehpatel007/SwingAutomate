# v5 Evaluation Report: Restored +2.0R Partial Profit + 1:1 Percentage Trailing (`2024–2026`)

## 1. Comparative Performance: v3 Mode D vs v4 (1:1 Trail Only) vs v5 (+2R Partial + 1:1 Trail)
| Strategy | Variant | Trades (Closed) | Win Rate (%) | Profit Factor | Expectancy (R) | Avg Win / Loss (R) | Total Return (%) | MDD (%) | Terminal Equity (₹) |
| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| `VCP` | `v5_TARGET_2R_PLUS_1TO1` | 29 (29) | 34.48 | 0.7658 | -0.1082 | `0.92 / -0.65` | -0.55% | 1.03% | ₹497,269.44 |
| `POLE_AND_FLAG` | `v5_TARGET_2R_PLUS_1TO1` | 53 (51) | 33.33 | 0.7822 | -0.0774 | `1.08 / -0.65` | -0.80% | 2.30% | ₹496,014.21 |
| `IPO_BASE` | `v5_TARGET_2R_PLUS_1TO1` | 0 (0) | N/A | N/A | N/A | `N/A / N/A` | +0.00% | 0.00% | ₹500,000.00 |
| `FLAT_BASE_SHELF` | `v5_TARGET_2R_PLUS_1TO1` | 53 (51) | 41.18 | 1.0182 | 0.0098 | `0.95 / -0.65` | -0.02% | 1.20% | ₹499,900.04 |
| `CONVENTIONAL_CONSOLIDATION` | `v5_TARGET_2R_PLUS_1TO1` | 96 (94) | 31.91 | 0.8107 | -0.0856 | `1.02 / -0.61` | -0.76% | 1.99% | ₹496,189.63 |

## 2. Target-Hit & 50% Partial-Booking Statistics (`v5_TARGET_2R_PLUS_1TO1`)
| Strategy | Executed Trades | Partial Target Hits | Gap-Open Hits | Intraday Hits | Partial Qty Booked | Partial Realized P&L (₹) | Post-Partial Closed Winners | Post-Partial Open End |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `VCP` | 29 | 4 | 0 | 4 | 25 | ₹4,616.69 | 4 | 0 |
| `POLE_AND_FLAG` | 53 | 7 | 0 | 7 | 55 | ₹6,479.19 | 7 | 0 |
| `IPO_BASE` | 0 | 0 | 0 | 0 | 0 | ₹0.00 | 0 | 0 |
| `FLAT_BASE_SHELF` | 53 | 8 | 1 | 7 | 62 | ₹7,920.36 | 8 | 0 |
| `CONVENTIONAL_CONSOLIDATION` | 96 | 13 | 1 | 12 | 175 | ₹12,403.23 | 12 | 1 |

## 3. Audit of Previously Identified v4 Cohort (`MFE >= 5%` & `Realized Net P&L <= ₹0.00`: `0` Trades)
| Strategy | Symbol | Entry Date | v4 MFE (%) | v4 MFE (R) | v4 Realized P&L (₹) | v5 Status | v5 Initial +2R Target | v5 Partial Hit Date | v5 Partial P&L (₹) | v5 Total Realized P&L (₹) | v5 R Multiple |
| --- | --- | --- | ---: | ---: | ---: | --- | ---: | --- | ---: | ---: | ---: |
- **Cohort Summary:** Out of `0` v4 trades with `MFE >= 5%` and non-positive realized P&L, `0` reached the fixed `+2.0R` net target and booked 50% partial profits in v5 simulation; the remainder peaked between `0.58R` and `< 2.00R`, so fixed `+2.0R` targets did not fire on them (no unverified intraday fills assumed).

## 4. Ambiguous Same-Bar Stop vs Target Touch Audit (`v5`: `0` Events)
- Zero trades in `D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1` experienced an ambiguous same-bar stop-versus-target span.
