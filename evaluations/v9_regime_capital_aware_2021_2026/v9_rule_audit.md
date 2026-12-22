# V9 Index-Regime & Capital-Aware Rule Audit (`system_version = V9_INDEX_REGIME_ADAPTIVE`)

| Component | Condition | Value |
| --- | --- | --- |
| Tier Routing (Small Cap) | MCap <= ₹5,000 Cr -> CNX Smallcap (`NIFTY SMALLCAP 100`) | 20DMA causal regime at D-1/D |
| Tier Routing (Mid Cap) | ₹5,000 Cr < MCap <= ₹20,000 Cr -> CNX Midcap (`NIFTY MIDCAP 100`) | 20DMA causal regime at D-1/D |
| Tier Routing (Large / >20k Cr) | ₹20,000 Cr < MCap <= ₹70,000 Cr -> `NIFTY 500` | 20DMA causal regime at D-1/D |
| Regime Classification | UPTREND: Close > SMA20 & SMA20 5d slope > 0; DOWNTREND: Close < SMA20 & slope < 0; else SIDEWAYS | Zero lookahead |
| Capital & Sizing Base | Fixed capital notional sizing | ₹1,000,000 |
| UPTREND Allocation | Position size 10–15% per trade, max gross exposure 100%, max 10 positions | 10%–15% / 100% |
| UPTREND Quality Relaxation | Relax ATR5/14, Range5/10, Wicks; bypass M5 G6/G7 up to SL<=18%, chase<=4% | SL<=18%, ATR5/14<=1.25, R5<=12%, R10<=16% |
| SIDEWAYS Probe -> Moderate | Full strict V8 + M5 checks; 5% probe (3d cooldown) -> 8% moderate when last 4 closed trades >=2 wins & net R>0 | 5% (max 20%) -> 8% (max 45%) |
| DOWNTREND Rule | Stay 100% in cash on new capital (0 new entries when tier index is in Downtrend) | 0 new trades |
| Exit Strategy | Preserved V8 unified exit: M4 initial stop -> 50% @ +2.0R net -> S_net_be -> EOD Close<EMA20 next Open | 0 trailing stops |
