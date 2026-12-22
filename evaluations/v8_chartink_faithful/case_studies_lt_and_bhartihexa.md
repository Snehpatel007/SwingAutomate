# Controlled-Risk Case Studies: `LT` (L&T) & `BHARTIHEXA` (Bharti Hexacom)

## 1. Larsen & Toubro (`LT`, `INE018A01030`)
- **Frozen M2–M4 Audit (May–June 2024):** `LT` stayed in `CyclePhase.TRANSITION` during May–June 2024. Base `LT_2024-04-02` spiked on `2024-06-03` (`High ₹3,919.90`, `Close ₹3,897.15`) and collapsed on `2024-06-04` (`Close ₹3,403.20` -> `POST_BREAKOUT_COLLAPSE`). Recovery base `LT_2024-06-03` anchored consolidation high `₹3,919.90` until `2024-06-18` (Shelf tightening to `₹3,720.00`). On `2024-06-13/14`, `LT` traded only up to `High ₹3,720.00` (`Close ₹3,703.65 / ₹3,687.80`). Under strict forward-causal logic, `13/14 June` was a **genuinely invalid breakout** (neither the ₹3,919.90 left-side election overhang nor M2 `MARKUP` was satisfied).
- **Actual Raw Exchange OHLCV (`2024-05-31 .. 2024-06-20`, `historical_foundation.db`):**
  | Date | Open | High | Low | Close | Volume |
  | --- | ---: | ---: | ---: | ---: | ---: |
  | `2024-05-31` | 3636.40 | 3744.80 | 3636.40 | 3669.30 | 6,432,341 |
  | `2024-06-03` | 3855.40 | 3919.90 | 3801.10 | 3897.15 | 5,767,666 |
  | `2024-06-04` | 3852.00 | 3898.00 | 3320.00 | 3403.20 | 9,920,882 |
  | `2024-06-05` | 3441.50 | 3441.50 | 3175.05 | 3409.00 | 10,372,458 |
  | `2024-06-06` | 3438.00 | 3538.20 | 3385.30 | 3482.55 | 8,374,602 |
  | `2024-06-07` | 3465.05 | 3548.00 | 3446.00 | 3532.50 | 5,879,660 |
  | `2024-06-10` | 3521.05 | 3585.00 | 3521.05 | 3543.75 | 3,151,257 |
  | `2024-06-11` | 3570.00 | 3639.00 | 3551.20 | 3598.70 | 2,548,176 |
  | `2024-06-12` | 3615.00 | 3648.95 | 3578.00 | 3630.30 | 2,242,274 |
  | `2024-06-13` | 3665.50 | 3715.90 | 3635.00 | 3703.65 | 2,965,500 |
  | `2024-06-14` | 3718.00 | 3720.00 | 3675.00 | 3687.80 | 1,746,508 |
  | `2024-06-18` | 3708.00 | 3710.00 | 3675.00 | 3689.20 | 1,936,792 |
  | `2024-06-19` | 3690.00 | 3699.00 | 3575.00 | 3589.95 | 2,936,151 |
  | `2024-06-20` | 3584.95 | 3613.30 | 3564.60 | 3594.45 | 2,618,715 |
- **All `LT` Signals Observed Across Controlled Variants A / B / C / D / E (`2024–2026`):**
  - `[V8_CHARTINK_FAITHFUL | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-18`, breakout=`2024-01-19`, pivot=`₹3616.95`, trigger=`₹3653.15`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V8_CHARTINK_FAITHFUL | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-25`, breakout=`2024-01-29`, pivot=`₹3670.00`, trigger=`₹3706.70`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V8_CHARTINK_FAITHFUL | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-09-25`, breakout=`2025-09-26`, pivot=`₹3731.40`, trigger=`₹3768.80`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V8_CHARTINK_FAITHFUL | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-11-26`, breakout=`2025-11-27`, pivot=`₹4074.60`, trigger=`₹4115.40`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V8_CHARTINK_FAITHFUL | CONVENTIONAL_CONSOLIDATION]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2026-02-09`, breakout=`2026-02-10`, pivot=`₹4122.00`, trigger=`₹4163.30`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V8_CHARTINK_FAITHFUL | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-01`, breakout=`2024-03-01`, pivot=`₹3513.00`, trigger=`₹3516.55`, status=`REJECTED`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`['G10:CIRCUIT_BAND_TOO_NARROW']`
  - `[V8_CHARTINK_FAITHFUL | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-28`, breakout=`2024-03-28`, pivot=`₹3705.15`, trigger=`₹3708.90`, status=`REJECTED`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`['G6:TECHNICAL_RISK_EXCEEDS_12PCT']`
  - `[V6_CHARTINK_2R_1TO1 | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-18`, breakout=`2024-01-19`, pivot=`₹3616.95`, trigger=`₹3653.15`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_MAXVOL30_GT_2X_SMAVOL60`, failed=`[]`
  - `[V6_CHARTINK_2R_1TO1 | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-25`, breakout=`2024-01-29`, pivot=`₹3670.00`, trigger=`₹3706.70`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`, failed=`[]`
  - `[V6_CHARTINK_2R_1TO1 | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-09-25`, breakout=`2025-09-26`, pivot=`₹3731.40`, trigger=`₹3768.80`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_MAXVOL30_GT_2X_SMAVOL60`, failed=`[]`
  - `[V6_CHARTINK_2R_1TO1 | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-11-26`, breakout=`2025-11-27`, pivot=`₹4074.60`, trigger=`₹4115.40`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS`, failed=`[]`
  - `[V6_CHARTINK_2R_1TO1 | CONVENTIONAL_CONSOLIDATION]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2026-02-09`, breakout=`2026-02-10`, pivot=`₹4122.00`, trigger=`₹4163.30`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS`, failed=`[]`
  - `[V6_CHARTINK_2R_1TO1 | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-01`, breakout=`2024-03-01`, pivot=`₹3513.00`, trigger=`₹3516.55`, status=`REJECTED`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`, failed=`['G10:CIRCUIT_BAND_TOO_NARROW']`
  - `[V6_CHARTINK_2R_1TO1 | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-28`, breakout=`2024-03-28`, pivot=`₹3705.15`, trigger=`₹3708.90`, status=`REJECTED`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_MAXVOL30_GT_2X_SMAVOL60`, failed=`['G6:TECHNICAL_RISK_EXCEEDS_12PCT']`
  - `[V7_ORIG_2_5R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-18`, breakout=`2024-01-19`, pivot=`₹3616.95`, trigger=`₹3653.15`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_MAXVOL30_GT_2X_SMAVOL60`, failed=`[]`
  - `[V7_ORIG_2_5R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-25`, breakout=`2024-01-29`, pivot=`₹3670.00`, trigger=`₹3706.70`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`, failed=`[]`
  - `[V7_ORIG_2_5R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-09-25`, breakout=`2025-09-26`, pivot=`₹3731.40`, trigger=`₹3768.80`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_MAXVOL30_GT_2X_SMAVOL60`, failed=`[]`
  - `[V7_ORIG_2_5R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-11-26`, breakout=`2025-11-27`, pivot=`₹4074.60`, trigger=`₹4115.40`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS`, failed=`[]`
  - `[V7_ORIG_2_5R | CONVENTIONAL_CONSOLIDATION]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2026-02-09`, breakout=`2026-02-10`, pivot=`₹4124.70`, trigger=`₹4166.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS`, failed=`[]`
  - `[V7_ORIG_2_5R | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-01`, breakout=`2024-03-01`, pivot=`₹3513.00`, trigger=`₹3516.55`, status=`REJECTED`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`, failed=`['G10:CIRCUIT_BAND_TOO_NARROW']`
  - `[V7_ORIG_2_5R | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-28`, breakout=`2024-03-28`, pivot=`₹3705.15`, trigger=`₹3708.90`, status=`REJECTED`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_MAXVOL30_GT_2X_SMAVOL60`, failed=`['G6:TECHNICAL_RISK_EXCEEDS_12PCT']`
  - `[V7_UNIVERSE_CLEANUP_2_0R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-18`, breakout=`2024-01-19`, pivot=`₹3616.95`, trigger=`₹3653.15`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V7_UNIVERSE_CLEANUP_2_0R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2024-01-25`, breakout=`2024-01-29`, pivot=`₹3670.00`, trigger=`₹3706.70`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V7_UNIVERSE_CLEANUP_2_0R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-09-25`, breakout=`2025-09-26`, pivot=`₹3731.40`, trigger=`₹3768.80`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V7_UNIVERSE_CLEANUP_2_0R | FLAT_BASE_SHELF]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2025-11-26`, breakout=`2025-11-27`, pivot=`₹4074.60`, trigger=`₹4115.40`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V7_UNIVERSE_CLEANUP_2_0R | CONVENTIONAL_CONSOLIDATION]`: mode=`PRE_BREAKOUT_STOP_LIMIT`, decision=`2026-02-09`, breakout=`2026-02-10`, pivot=`₹4124.70`, trigger=`₹4166.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`[]`
  - `[V7_UNIVERSE_CLEANUP_2_0R | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-01`, breakout=`2024-03-01`, pivot=`₹3513.00`, trigger=`₹3516.55`, status=`REJECTED`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`['G10:CIRCUIT_BAND_TOO_NARROW']`
  - `[V7_UNIVERSE_CLEANUP_2_0R | CONVENTIONAL_CONSOLIDATION]`: mode=`POST_EOD_CONFIRMED`, decision=`2024-03-28`, breakout=`2024-03-28`, pivot=`₹3705.15`, trigger=`₹3708.90`, status=`REJECTED`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`, failed=`['G6:TECHNICAL_RISK_EXCEEDS_12PCT']`

## 2. Bharti Hexacom (`BHARTIHEXA`, `INE343G01021`)
- **Why Mode A Never Raised the Stop After +15%:** Mode A entered `2025-05-29 @ ₹1,785.00` (`+3.98%` above `₹1,716.60` pivot, stop `₹1,648.50`), rallied to `₹2,052.90` on `2025-07-01` (`+15.01%`, `+1.96R`), falling `0.04R` (`₹5.10`) below M7's rigid `+2.00R` (`₹2,058.00`) ratchet trigger before stopping out at `₹1,648.50` (`-1.00R`).
- **Controlled Portfolio Outcomes Across A / B / C / D / E & All 4 Trailing Methods:**
  - `[V8_CHARTINK_FAITHFUL | POLE_AND_FLAG] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-06-24`, pivot=`₹1845.00`, status=`UNIVERSE_REJECTED`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V8_CHARTINK_FAITHFUL | FLAT_BASE_SHELF] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-28`, pivot=`₹1789.90`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V8_CHARTINK_FAITHFUL | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-08`, pivot=`₹1732.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V8_CHARTINK_FAITHFUL | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-05-28`, pivot=`₹1716.60`, status=`UNIVERSE_REJECTED`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V8_CHARTINK_FAITHFUL | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-06-27`, pivot=`₹1890.90`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V6_CHARTINK_2R_1TO1 | POLE_AND_FLAG] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-06-24`, pivot=`₹1845.00`, status=`BUY_ELIGIBLE`, exec=`CLOSED_TRADE`
  - `[V6_CHARTINK_2R_1TO1 | POLE_AND_FLAG] Trade`: entry=`2025-06-24` @ `₹1867.30` (qty=6, risk=₹909, chase=`+1.21%`), MFE=`+9.94%` (`+1.23R`), exit=`2025-07-07` @ `1886.30`, P&L=`₹73.62` (`+0.08R`), reason=`PERCENTAGE_TRAIL_STOP_HIT`, ratchets=`[2025-06-25: 1715.80->1737.40; 2025-06-27: 1737.40->1861.60; 2025-07-01: 1861.60->1886.30]`
  - `[V6_CHARTINK_2R_1TO1 | FLAT_BASE_SHELF] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-28`, pivot=`₹1789.90`, status=`WATCHLIST_ONLY`, exec=`NOT_SUBMITTED_WATCHLIST_ONLY`
  - `[V6_CHARTINK_2R_1TO1 | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-08`, pivot=`₹1732.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS`
  - `[V6_CHARTINK_2R_1TO1 | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-05-28`, pivot=`₹1716.60`, status=`CHARTINK_REJECTED`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`
  - `[V6_CHARTINK_2R_1TO1 | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-06-27`, pivot=`₹1890.90`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`
  - `[V7_ORIG_2_5R | POLE_AND_FLAG] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-06-25`, pivot=`₹1867.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_V7_QUALITY:V7_INITIAL_SL_GT_8PCT`
  - `[V7_ORIG_2_5R | FLAT_BASE_SHELF] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-28`, pivot=`₹1789.90`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_V7_QUALITY:V7_INITIAL_SL_GT_8PCT`
  - `[V7_ORIG_2_5R | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-08`, pivot=`₹1732.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_CONTRACTION_MOMENTUM_OR_GROUPS`
  - `[V7_ORIG_2_5R | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-05-28`, pivot=`₹1716.60`, status=`CHARTINK_REJECTED`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`
  - `[V7_ORIG_2_5R | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-06-27`, pivot=`₹1890.90`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_CHARTINK_QUALITY:ULT_SMAVOL5_LT_SMAVOL20`
  - `[V7_UNIVERSE_CLEANUP_2_0R | POLE_AND_FLAG] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-06-25`, pivot=`₹1867.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V7_UNIVERSE_CLEANUP_2_0R | FLAT_BASE_SHELF] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-28`, pivot=`₹1789.90`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V7_UNIVERSE_CLEANUP_2_0R | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`PRE_BREAKOUT_STOP_LIMIT`, breakout=`2025-05-08`, pivot=`₹1732.00`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V7_UNIVERSE_CLEANUP_2_0R | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-05-28`, pivot=`₹1716.60`, status=`UNIVERSE_REJECTED`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
  - `[V7_UNIVERSE_CLEANUP_2_0R | CONVENTIONAL_CONSOLIDATION] Signal`: mode=`POST_EOD_CONFIRMED`, breakout=`2025-06-27`, pivot=`₹1890.90`, status=`WATCHLIST_ONLY`, exec=`SKIPPED_UNIVERSE:EXCL_MCAP_GT_70000CR`
- **Isolated 4-Method Profit-Protection Replay (`BHARTIHEXA`, Controlled 0.25% Risk Sizing = ₹1,250 Risk Budget):**
  - **Scenario: 2025-05-29 Breakout Entry (`₹1,785.00`, Stop `₹1,648.50`, Risk ₹136.50/sh -> Qty `9`)**
    | Trailing Method | Exit Date | Exit Price (Weighted) | Realized Net P&L | R Multiple | Peak HWM (MFE R) | Stop Ratchet Count & Path |
    | --- | --- | ---: | ---: | ---: | ---: | --- |
    | `ATR_TRAIL` | `2025-06-06` | ₹1853.25 | ₹+562.53 | `+0.46R` | ₹1938.50 (`+1.12R`) | `2` (2025-06-02: ₹1648.50->₹1790.70; 2025-06-03: ₹1790.70->₹1853.25) |
    | `SWING_LOW_TRAIL` | `2025-06-06` | ₹1853.25 | ₹+577.87 | `+0.47R` | ₹1938.50 (`+1.12R`) | `2` (2025-06-02: ₹1648.50->₹1790.70; 2025-06-03: ₹1790.70->₹1853.25) |
    | `EMA20_TRAIL` | `2025-06-06` | ₹1853.25 | ₹+577.87 | `+0.47R` | ₹1938.50 (`+1.12R`) | `2` (2025-06-02: ₹1648.50->₹1790.70; 2025-06-03: ₹1790.70->₹1853.25) |
    | `HYBRID_STRUCTURAL` | `2025-06-06` | ₹1853.25 | ₹+577.87 | `+0.47R` | ₹1938.50 (`+1.12R`) | `2` (2025-06-02: ₹1648.50->₹1790.70; 2025-06-03: ₹1790.70->₹1853.25) |
  - **Scenario: 2025-06-24 POLE_AND_FLAG Entry (`₹1,867.30`, Stop `₹1,715.80`, Risk ₹151.50/sh -> Qty `8`)**
    | Trailing Method | Exit Date | Exit Price (Weighted) | Realized Net P&L | R Multiple | Peak HWM (MFE R) | Stop Ratchet Count & Path |
    | --- | --- | ---: | ---: | ---: | ---: | --- |
    | `ATR_TRAIL` | `2025-06-30` | ₹1909.10 | ₹+285.48 | `+0.24R` | ₹2026.00 (`+1.05R`) | `1` (2025-06-27: ₹1715.80->₹1943.05) |
    | `SWING_LOW_TRAIL` | `2025-06-30` | ₹1909.10 | ₹+300.82 | `+0.25R` | ₹2026.00 (`+1.05R`) | `1` (2025-06-27: ₹1715.80->₹1943.05) |
    | `EMA20_TRAIL` | `2025-06-30` | ₹1909.10 | ₹+300.82 | `+0.25R` | ₹2026.00 (`+1.05R`) | `1` (2025-06-27: ₹1715.80->₹1943.05) |
    | `HYBRID_STRUCTURAL` | `2025-06-30` | ₹1909.10 | ₹+300.82 | `+0.25R` | ₹2026.00 (`+1.05R`) | `1` (2025-06-27: ₹1715.80->₹1943.05) |
