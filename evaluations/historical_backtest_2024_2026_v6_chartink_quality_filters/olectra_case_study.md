# `OLECTRA` (`INE260D01016`) Trailing-Stop Investigation (`19-Aug-2025` VCP & Sep-2025 Re-Entry)

## 1. Portfolio Outcomes Observed Across All Variants & Trailing Methods (`0.25%` Controlled Risk)
- `[D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1 | VCP]`: entry=`2025-08-20` @ `₹1507.80`, init_stop=`₹1409.40`, qty=12, target=`1718.60`, MFE=`+12.08%` (`+1.85R`), exit=`2025-08-26` @ `1579.70`, net_pnl=`₹+806.31` (`+0.6528R`), reason=`PERCENTAGE_TRAIL_STOP_HIT`, ratchets=`[2025-08-20: 1409.40->1452.50; 2025-08-22: 1452.50->1491.50; 2025-08-25: 1491.50->1579.70]`
- `[D_TARGET_2R_PERCENTAGE_TRAIL_1_TO_1 | CONVENTIONAL_CONSOLIDATION]`: entry=`2025-09-11` @ `₹1634.50`, init_stop=`₹1491.20`, qty=6, target=`1939.70`, MFE=`+4.88%` (`+0.56R`), exit=`2025-09-26` @ `1563.90`, net_pnl=`₹-460.31` (`-0.5137R`), reason=`PERCENTAGE_TRAIL_STOP_HIT`, ratchets=`[2025-09-11: 1491.20->1522.20; 2025-09-15: 1522.20->1523.40; 2025-09-17: 1523.40->1536.30; 2025-09-18: 1536.30->1540.30; 2025-09-22: 1540.30->1546.30; 2025-09-23: 1546.30->1563.90]`
- `[D_V6_CHARTINK_TARGET_2R_PCT_TRAIL | CONVENTIONAL_CONSOLIDATION]`: entry=`2025-09-11` @ `₹1634.50`, init_stop=`₹1491.20`, qty=6, target=`1939.70`, MFE=`+4.88%` (`+0.56R`), exit=`2025-09-26` @ `1563.90`, net_pnl=`₹-460.31` (`-0.5137R`), reason=`PERCENTAGE_TRAIL_STOP_HIT`, ratchets=`[2025-09-11: 1491.20->1522.20; 2025-09-15: 1522.20->1523.40; 2025-09-17: 1523.40->1536.30; 2025-09-18: 1536.30->1540.30; 2025-09-22: 1540.30->1546.30; 2025-09-23: 1546.30->1563.90]`
- `[TRAIL=v5_TARGET_2R_PLUS_1TO1 | VCP]`: entry=`2025-08-20` @ `₹1507.80`, exit=`2025-08-26` @ `1579.70`, net_pnl=`₹+806.31` (`+0.6528R`), reason=`PERCENTAGE_TRAIL_STOP_HIT`, ratchets=3
- `[TRAIL=v5_TARGET_2R_PLUS_1TO1 | CONVENTIONAL_CONSOLIDATION]`: entry=`2025-09-11` @ `₹1634.50`, exit=`2025-09-26` @ `1563.90`, net_pnl=`₹-460.31` (`-0.5137R`), reason=`PERCENTAGE_TRAIL_STOP_HIT`, ratchets=6
- `[TRAIL=v6_CHARTINK_TARGET_2R_PLUS_1TO1 | CONVENTIONAL_CONSOLIDATION]`: entry=`2025-09-11` @ `₹1634.50`, exit=`2025-09-26` @ `1563.90`, net_pnl=`₹-460.31` (`-0.5137R`), reason=`PERCENTAGE_TRAIL_STOP_HIT`, ratchets=6

## 2. Historical Raw OHLCV & Exact `PERCENTAGE_TRAIL_1_TO_1` Path (`2025-08-20` VCP Entry @ ₹1,507.80, Stop ₹1,409.40)
| Session Date | Open | High | Low | Close | HWM Since Entry | Stock % Move | Active Stop Used Today | EOD Computed 1:1 Stop (Next Session) | Status |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `2025-08-19` | 1458.20 | 1555.00 | 1444.00 | 1507.80 | — | — | — | — | BREAKOUT_SIGNAL_DAY |
| `2025-08-20` | 1518.70 | 1554.00 | 1497.20 | 1528.80 | 1554.00 | +3.06% | 1409.40 | 1452.55 | HOLD |
| `2025-08-21` | 1532.20 | 1550.80 | 1521.00 | 1530.30 | 1554.00 | +3.06% | 1452.55 | 1452.55 | HOLD |
| `2025-08-22` | 1527.00 | 1595.70 | 1526.00 | 1553.50 | 1595.70 | +5.83% | 1452.55 | 1491.55 | HOLD |
| `2025-08-25` | 1565.00 | 1690.00 | 1558.40 | 1600.60 | 1690.00 | +12.08% | 1491.55 | 1579.70 | HOLD |
| `2025-08-26` | 1602.00 | 1625.00 | 1578.90 | 1592.70 | 1690.00 | +12.08% | 1579.70 | 1579.70 | STOP_HIT @ ₹1579.70 |
- **Max High Observed Over `2025-08-20 .. 2025-10-24`:** `₹1714.20` (`+13.69%` above entry; theoretical 1:1 stop at peak = `₹1602.30`).
