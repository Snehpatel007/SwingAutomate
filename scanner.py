import requests
import json
import schedule
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlencode
import yfinance as yf
import numpy as np

# ============================================
# CONFIG — UPDATE THESE WHEN TOKENS EXPIRE
# ============================================

CHARTINK_COOKIES = {
    "XSRF-TOKEN" : "eyJpdiI6IjlYck9sYzNCMTRleEVqRmo4a3dGTUE9PSIsInZhbHVlIjoiMWlxUzRsV1hXNmZ2ZUlEbW1wUjJzWjM4WEUvVDd6KzR5YzhyTkRBeWo3V1JHU3FJRE1JYlNGVlU4WEZRWUtPS0FTSVp6RFRVN09DTnVBRk9BRUdGbUxIWkxkUUxnTXJxNGRoTzBJMWg0VHpCU0hlQ3FFdFdXZGtGQkFIRTNHNDMiLCJtYWMiOiIzMGJmZmI1YTI3MzBjNTU1OWY4NTkyM2IzYzM4OGQ5YTkwMGViMDdhMzIwYmU4MDdhOWE3MjlkZjAyNGRmNGQwIiwidGFnIjoiIn0%3D",
    "ci_session"  : "eyJpdiI6Imp5R1NpUlMzbzhwU0UwZTl4aEJpb1E9PSIsInZhbHVlIjoiaGR5bEJiSTZ5ZURjUXRNZy9Wa2ZwM1ZvdGdJMFprTDAzK01xY3JTOHhqU1BXcStEL0JzazVLNUlpNHl0TVN0ZXp5b0xxWk81SlBrZ2d5NCtLTXgrTGR0QnhrS1VpdTVQSnNSVVc3SmhUU2xiMm1VbXptRk1OeFhvWFV5dXVWWWciLCJtYWMiOiJkYjgyNWUyMDNmOWE2NjIxOTA4MzVkOGU3ZWU2MDgzYzYyOGZiNDJhYTU0Yzk3YTgyMGVjNjBiYmZhMWMxZDMyIiwidGFnIjoiIn0%3D"
}
XSRF_TOKEN = unquote(CHARTINK_COOKIES["XSRF-TOKEN"])

KITE_ENCTOKEN = "uSjTG7phhcXEmolX1E5oweYUWf3ChaYBUtrr5nTwUeBKr1EzeIkNmZQtlnMD7osJg1slYh4rSXFV3CMZvTIWywvTjQiifKijVmV1VEBOqL96HPZo6wts2g=="
KITE_USER_ID  = "UCU501"
KITE_COOKIES  = {
    "kf_session"   : "FbomgGeyarS1B6o8Omm2t8ksXb2UIMDP",
    "user_id"      : "UCU501",
    "public_token" : "tw4hCsWXkJx8tWgagL6gsrNuEtSK6djC",
    "enctoken"     : "uSjTG7phhcXEmolX1E5oweYUWf3ChaYBUtrr5nTwUeBKr1EzeIkNmZQtlnMD7osJg1slYh4rSXFV3CMZvTIWywvTjQiifKijVmV1VEBOqL96HPZo6wts2g=="
}

TELEGRAM_TOKEN   = "8635631936:AAGA4EGNNqxetJUBCAm0VYiLULVyh6yNZ2s"
TELEGRAM_CHAT_ID = "6506538137"

# Anthropic API key for AI scoring
ANTHROPIC_API_KEY = "YOUR_ANTHROPIC_API_KEY_HERE"

# ============================================
# UPDATED SCAN CLAUSE — matches screenshot
# ============================================
# Long-term Poll & Flag GOD scanner:
# Close > SMA(50), RSI 55-90, Volume > 10000, MCap 500-50000
# Max(30,Vol) > SMA(Vol,60)*2, Max(10,H)-Min(10,L) < Max(10,H)*0.1
# Max(30,H)-Close < Max(30,H)*0.1, SMA(Vol,5) < SMA(Vol,20)
# ROC(60) > 25

SCAN_CLAUSE = "( {cash} (daily ema( daily close ,20) > daily ema( daily close ,50) and daily ema( daily close ,50) > daily ema( daily close ,100) and daily close > daily ema( daily close ,20) and daily rsi(14) < 75 and daily rsi(14) > 45 and daily volume > 10000 and market cap > 500 and market cap < 50000 and daily max(30, daily volume) > daily sma( daily volume ,60) * 2 and daily max(10, daily high) - daily min(10, daily low) < daily max(10, daily high) * 0.1 and daily max(30, daily high) - daily close < daily max(30, daily high) * 0.1 and daily sma( daily volume ,5) < daily sma( daily volume ,20) and daily ^8016('length'='60','output'='val')^ > 25 ) )"

# How many top stocks to forward to Kite alerts
TOP_N = 40


# ============================================
# STEP 1 — CHARTINK SESSION
# ============================================

def get_chartink_session():
    session = requests.Session()
    session.headers.update({
        "User-Agent"      : "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
        "Accept"          : "*/*",
        "Accept-Language" : "en-IN,en-GB;q=0.9,en-US;q=0.8,en;q=0.7",
    })
    for key, value in CHARTINK_COOKIES.items():
        session.cookies.set(key, value, domain="chartink.com")
    print("✅ ChartInk session ready")
    return session


# ============================================
# STEP 2 — RUN CHARTINK SCAN
# ============================================

def run_scan(session):
    print(f"\n🔍 Running scan at {datetime.now().strftime('%H:%M:%S')}...")
    try:
        payload = {
            "scan_clause"  : SCAN_CLAUSE,
            "debug_clause" : "",
            "column_clause": " Daily Close as 'scan-column-default-close',  Daily \"close - 1 candle ago close / 1 candle ago close * 100\" as 'scan-column-default-percent-change', filternumber( daily close >  1 day ago close,1) as 'default-percent-change-conditional-filters-color',  Daily Volume as 'scan-column-default-volume'"
        }
        response = session.post(
            "https://chartink.com/screener/process",
            json=payload,
            headers={
                "Content-Type"     : "application/json",
                "X-Requested-With" : "XMLHttpRequest",
                "X-XSRF-TOKEN"     : XSRF_TOKEN,
                "Referer"          : "https://chartink.com/screener/poll-and-flag-god",
                "Origin"           : "https://chartink.com",
                "Sec-Fetch-Site"   : "same-origin",
                "Sec-Fetch-Mode"   : "cors",
                "Sec-Fetch-Dest"   : "empty",
            }
        )
        if response.status_code == 200:
            stocks = response.json().get("data", [])
            print(f"✅ Chartink returned {len(stocks)} stocks")
            return stocks
        else:
            print(f"❌ Scan failed: {response.status_code}")
            return []
    except Exception as e:
        print(f"❌ Scan error: {e}")
        return []


# ============================================
# STEP 3 — FETCH OHLCV DATA FROM YFINANCE
# ============================================

def fetch_ohlcv(symbol):
    """
    Fetch 300 days of daily OHLCV for a symbol.
    Drops NaN rows — yfinance appends today's incomplete
    candle as NaN which breaks all score calculations.
    """
    try:
        ticker = yf.Ticker(f"{symbol}.NS")
        hist   = ticker.history(period="300d")
        if hist.empty:
            return None
        # Drop incomplete candles (today's NaN row)
        hist = hist.dropna(subset=["Close", "High", "Low", "Open", "Volume"])
        if len(hist) < 30:
            return None
        return hist
    except Exception as e:
        print(f"   ⚠️  yfinance failed for {symbol}: {e}")
        return None


# ============================================
# STEP 4 — SCORE A SINGLE STOCK (Pure Python)
# ============================================

def score_stock(symbol, chartink_data, hist):
    """
    Scores a stock across 5 dimensions. Max raw = 110 (allows penalties),
    final score clamped to 0–100.

    Dimension weights (max positive points):
      1. Proximity to breakout   — 25 pts  (uses 10d high, not 5d)
      2. Volume contraction      — 25 pts  (SMA5/SMA20 ratio, no spike bias)
      3. EMA stack quality       — 25 pts  (all 5 EMAs + hard penalty if broken)
      4. Range tightness         — 15 pts  (10d range %)
      5. Wick quality            — 10 pts  (can go negative to -10 for 3+ wicks)

    Total max positive = 100. Hard penalties can push below 0, clamped at 0.
    """
    scores  = {}
    reasons = []

    try:
        closes  = hist["Close"].values
        highs   = hist["High"].values
        lows    = hist["Low"].values
        opens   = hist["Open"].values
        volumes = hist["Volume"].values

        # ── Helper: EMA ──────────────────────────────
        def ema(arr, period):
            if len(arr) < period:
                return np.full(len(arr), arr[-1])
            k   = 2 / (period + 1)
            out = [arr[0]]
            for v in arr[1:]:
                out.append(v * k + out[-1] * (1 - k))
            return np.array(out)

        close  = closes[-1]
        # Use 10d high as resistance — more reliable than 5d for longer consolidations
        high10 = highs[-10:].max()
        low10  = lows[-10:].min()

        # ── 1. PROXIMITY TO BREAKOUT (25 pts) ────────
        # % gap between close and 10-day high
        # Bands loosened so clean setups with 2-4% gap score 20+
        proximity_pct = (high10 - close) / high10 * 100
        if proximity_pct <= 3.0:
            prox_score = 25
        elif proximity_pct <= 5.0:
            prox_score = 16
        elif proximity_pct <= 7.0:
            prox_score = 5
        else:
            prox_score = -10
        scores["proximity"] = prox_score
        reasons.append(f"Proximity: {proximity_pct:.1f}% below 10d high ({prox_score}/25)")

        # ── 2. VOLUME CONTRACTION (25 pts) ───────────
        # SMA(Vol,5) / SMA(Vol,20) ratio
        # No spike bias — steady grinders and spike setups score equally
        # if recent volume is genuinely quieter than the 20d average
        # Bands loosened so ratio ~0.7 scores 16 not 14
        vol_sma10  = float(volumes[-10:].mean())
        vol_sma30 = float(volumes[-30:].mean()) if len(volumes) >= 30 else vol_sma10
        ratio     = vol_sma10 / vol_sma30 if vol_sma30 > 0 else 1.0
        if ratio <= 0.50:
            vol_score = 25
        elif ratio <= 0.65:
            vol_score = 21
        elif ratio <= 0.80:
            vol_score = 16
        elif ratio <= 0.92:
            vol_score = 5
        elif ratio <= 1.00:
            vol_score = 0
        else:
            vol_score = -5   # volume expanding
        scores["volume_contraction"] = vol_score
        reasons.append(f"Vol contraction: SMA5/SMA20={ratio:.2f} ({vol_score}/25)")

        # ── 3. EMA STACK QUALITY (15 pts) ────────────
        # Checks all 5 EMAs: 10, 20, 50, 100, 200
        # Each correct ordering = points
        # If EMA10 < EMA20 (broken short-term): hard -15 penalty applied at end
        # If EMA100 < EMA200 (long-term not yet aligned): -5 pts deducted
        ema10  = ema(closes, 10)[-1]
        ema20  = ema(closes, 20)[-1]
        ema50  = ema(closes, 50)[-1]
        ema100 = ema(closes, 100)[-1] if len(closes) >= 100 else None
        ema200 = ema(closes, 200)[-1] if len(closes) >= 200 else None

        stack_score = 0
        broken_short_term = False

        if ema10 > ema20:
            stack_score += 5
        else:
            stack_score -= 5

        if close > ema10:
            stack_score += 5

        # EMA100/200 check — only if enough history
        if ema100 is not None and ema200 is not None and ema100<ema200:
            stack_score -= 8   # EMA100 < EMA200 = recovery not complete
            reasons.append(f"⚠️  EMA100({ema100:.1f}) < EMA200({ema200:.1f}) — long-term recovery incomplete")     
        else:
            stack_score += 5

        scores["ema_stack"] = stack_score

        ema100_str = f"{ema100:.1f}" if ema100 else "N/A"
        ema200_str = f"{ema200:.1f}" if ema200 else "N/A"
        reasons.append(
            f"EMA stack: 10={ema10:.1f} 20={ema20:.1f} 50={ema50:.1f} "
            f"100={ema100_str} 200={ema200_str} ({stack_score}/25)"
        )

        # ── 4. RANGE TIGHTNESS (15 pts) ──────────────
        # Use 5-day window only — avoids including pole candle in range
        # which inflated 10d range and killed scores for good setups like THANGAMAYL
        high5_range = highs[-5:].max()
        low5_range  = lows[-5:].min()
        range_pct   = (high5_range - low5_range) / high5_range * 100
        if range_pct <= 2.0:
            range_score = 15
        elif range_pct <= 4.0:
            range_score = 10
        elif range_pct <= 5.0:
            range_score = 5
        else:
            range_score = 0
        scores["range_tightness"] = range_score
        reasons.append(f"Range tightness (5d): {range_pct:.1f}% ({range_score}/15)")

        # ── 5. WICK QUALITY (20 pts, min -5) ─────────
        # Upper wick ratio = (High - max(Open,Close)) / (High - Low)
        # Threshold 0.50 — only flags clear long-wick rejections
        # 0.35 was too tight, flagging normal healthy consolidation candles
        recent_highs  = highs[-10:]
        recent_opens  = opens[-10:]
        recent_closes = closes[-10:]
        recent_lows   = lows[-10:]

        long_wick_count = 0
        for i in range(len(recent_highs)):
            candle_range = ((recent_highs[i] - recent_lows[i])/recent_lows[i])*100

            if candle_range < 3:
                continue
            body_top   = max(recent_opens[i], recent_closes[i])
            upper_wick_per = ((recent_highs[i] - body_top)/body_top)*100
            wick_ratio = upper_wick_per / candle_range
            if candle_range>6 and wick_ratio > 0.35:   # only clear rejection wicks
                long_wick_count += 1
            elif candle_range>3 and wick_ratio > 0.50:
                long_wick_count +=1

        if long_wick_count == 0:
            wick_score = 20
        elif long_wick_count <= 2:
            wick_score = 15
        elif long_wick_count <= 4:
            wick_score = 8
        else:
            wick_score = -5   # 3+ clear rejections, capped at -5 not -10
            reasons.append(f"⚠️  {long_wick_count} clear rejection wicks in 7 days")

        scores["wick_quality"] = wick_score
        reasons.append(f"Wick quality: {long_wick_count} rejection wick(s) in last 7 days ({wick_score}/10)")

        # ── FINAL SCORE ───────────────────────────────
        raw_total = (
            scores["proximity"] +
            scores["volume_contraction"] +
            scores["ema_stack"] +
            scores["range_tightness"] +
            scores["wick_quality"]
        )
        total = max(0, min(100, raw_total))  # clamp 0–100

        scores["total"]   = total
        scores["reasons"] = reasons
        return scores

    except Exception as e:
        print(f"   ⚠️  Scoring failed for {symbol}: {e}")
        return None


# ============================================
# STEP 5 — AI AGENT: RANK ALL STOCKS
# ============================================

def ai_rank_stocks(stocks):
    """
    Fetches OHLCV for each stock, scores them,
    ranks by total score, returns top TOP_N.
    """
    print(f"\n🤖 AI Agent scoring {len(stocks)} stocks...")
    print("="*55)

    scored = []

    for stock in stocks:
        symbol = stock.get("nsecode", "")
        name   = stock.get("name", "")
        close  = float(stock.get("scan-column-default-close", 0))
        chg    = float(stock.get("scan-column-default-percent-change", 0))
        volume = int(stock.get("scan-column-default-volume", 0))

        print(f"   Scoring {symbol}...", end=" ")

        hist = fetch_ohlcv(symbol)
        if hist is None:
            print("❌ No data")
            continue

        result = score_stock(symbol, stock, hist)
        if result is None:
            print("❌ Score failed")
            continue

        total = result["total"]
        print(
            f"Score: {total}/100  "
            f"[Prox:{result.get('proximity',0)} "
            f"Vol:{result.get('volume_contraction',0)} "
            f"EMA:{result.get('ema_stack',0)} "
            f"Range:{result.get('range_tightness',0)} "
            f"Wick:{result.get('wick_quality',0)}]"
        )

        scored.append({
            "symbol"  : symbol,
            "name"    : name,
            "close"   : close,
            "chg"     : chg,
            "volume"  : volume,
            "scores"  : result,
            "total"   : total,
            "reasons" : result["reasons"]
        })

        time.sleep(0.3)  # be gentle with yfinance

    # Sort by total score descending
    scored.sort(key=lambda x: x["total"], reverse=True)

    print(f"\n{'='*55}")
    print(f"📊 SCORING COMPLETE — Top {min(TOP_N, len(scored))} of {len(scored)} scored")
    print(f"{'='*55}")

    for i, s in enumerate(scored[:TOP_N], 1):
        sc = s['scores']
        print(f"\n#{i} {s['symbol']} — {s['name']}")
        print(f"   Close: ₹{s['close']} ({s['chg']:+.2f}%)")
        print(f"   Total Score: {s['total']}/100  "
              f"[Prox:{sc.get('proximity',0)} "
              f"Vol:{sc.get('volume_contraction',0)} "
              f"EMA:{sc.get('ema_stack',0)} "
              f"Range:{sc.get('range_tightness',0)} "
              f"Wick:{sc.get('wick_quality',0)}]")
        for r in s["reasons"]:
            print(f"   • {r}")

    # Stocks that didn't make the cut
    if len(scored) > TOP_N:
        print(f"\n⛔ Filtered out ({len(scored) - TOP_N} stocks below threshold):")
        for s in scored[TOP_N:]:
            print(f"   {s['symbol']} — {s['total']}/100")

    return scored[:TOP_N]


# ============================================
# STEP 6 — CALCULATE BREAKOUT PRICE
# ============================================

def calculate_breakout(symbol, close):
    print(f"   📈 Calculating breakout for {symbol}...")
    try:
        ticker   = yf.Ticker(f"{symbol}.NS")
        hist     = ticker.history(period="10d")
        if hist.empty:
            raise Exception("No data")
        last5    = hist.tail(5)
        max_high = last5["High"].max()
        breakout = round(max_high * 1.005, 2)
        stoploss = round(last5["Low"].min() * 0.99, 2)
        print(f"   ✅ {symbol}: Flag High=₹{max_high:.2f} → Breakout=₹{breakout} SL=₹{stoploss}")
        return breakout, stoploss
    except Exception as e:
        print(f"   ⚠️  {symbol}: fallback used ({e})")
        return round(close * 1.02, 2), round(close * 0.95, 2)


# ============================================
# STEP 7 — CREATE KITE ALERT
# ============================================

def create_kite_alert(symbol, name, breakout_price):
    print(f"   🔔 Creating Kite alert for {symbol} at ₹{breakout_price}...")
    try:
        session = requests.Session()
        for key, value in KITE_COOKIES.items():
            session.cookies.set(key, value, domain="kite.zerodha.com")

        headers = {
            "accept"          : "application/json, text/plain, */*",
            "accept-language" : "en-IN,en-GB;q=0.9,en-US;q=0.8,en;q=0.7",
            "authorization"   : f"enctoken {KITE_ENCTOKEN}",
            "content-type"    : "application/x-www-form-urlencoded",
            "origin"          : "https://kite.zerodha.com",
            "referer"         : "https://kite.zerodha.com/orders/alerts",
            "x-kite-app-uuid" : "2cf680b5-7505-41a8-8f7b-7f3fa986f513",
            "x-kite-userid"   : KITE_USER_ID,
            "x-kite-version"  : "3.0.0",
            "user-agent"      : "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
        }

        payload = {
            "name"              : f"{symbol} - Pole & Flag Breakout",
            "lhs_exchange"      : "NSE",
            "lhs_tradingsymbol" : symbol,
            "lhs_attribute"     : "LastTradedPrice",
            "operator"          : ">=",
            "rhs_type"          : "constant",
            "type"              : "simple",
            "rhs_constant"      : str(breakout_price)
        }

        response = session.post(
            "https://kite.zerodha.com/oms/alerts",
            data=urlencode(payload),
            headers=headers
        )

        if response.status_code == 200:
            alert_id = response.json().get("data", {}).get("alert_id", "unknown")
            print(f"   ✅ Alert created! ID: {alert_id}")
            return True
        else:
            print(f"   ❌ Kite failed: {response.status_code} — {response.text[:200]}")
            return False
    except Exception as e:
        print(f"   ❌ Kite error: {e}")
        return False


# ============================================
# STEP 8 — PROCESS & SAVE
# ============================================

def process_stocks(scored_stocks):
    if not scored_stocks:
        print("📭 No setups passed the AI filter today")
        return []

    print(f"\n{'='*55}")
    print(f"  🚀 TOP SETUPS — {datetime.now().strftime('%d %b %Y')}")
    print(f"{'='*55}")

    results = []
    for stock in scored_stocks:
        symbol           = stock["symbol"]
        breakout, sl     = calculate_breakout(symbol, stock["close"])
        stock["breakout"] = breakout
        stock["sl"]       = sl

        print(f"""
#{stock.get('rank','')} {symbol} — {stock['name']}
   Close    : ₹{stock['close']} ({stock['chg']:+.2f}%)
   Score    : {stock['total']}/100
   Breakout : ₹{breakout}
   Stop Loss: ₹{sl}
{"─"*40}""")
        results.append(stock)

    return results


def save_results(results):
    if not results:
        return
    filename = f"setups_{datetime.now().strftime('%Y%m%d')}.json"
    # Convert numpy types for JSON serialisation
    def convert(o):
        if isinstance(o, (np.integer,)):  return int(o)
        if isinstance(o, (np.floating,)): return float(o)
        if isinstance(o, (np.ndarray,)):  return o.tolist()
        return str(o)
    with open(filename, "w") as f:
        json.dump(results, f, indent=2, default=convert)
    print(f"💾 Saved to {filename}")


# ============================================
# MAIN JOB
# ============================================

def morning_job():
    print(f"\n{'='*55}")
    print(f"  ⏰ SwingAutomate — {datetime.now().strftime('%d %b %Y %H:%M')}")
    print(f"{'='*55}")

    # 1 — Chartink scan
    session       = get_chartink_session()
    raw_stocks    = run_scan(session)

    if not raw_stocks:
        print("📭 Chartink returned 0 stocks")
        return

    # 2 — AI scoring & ranking (NEW STEP)
    top_stocks    = ai_rank_stocks(raw_stocks)

    # 3 — Calculate breakout + save
    results       = process_stocks(top_stocks)
    save_results(results)

    if not results:
        return

    # 4 — Kite alerts for top stocks only
    print(f"\n🔔 Creating Kite alerts for top {len(results)} stocks...")
    kite_success = 0
    for stock in results:
        ok = create_kite_alert(stock["symbol"], stock["name"], stock["breakout"])
        if ok:
            kite_success += 1
        time.sleep(0.5)

    print(f"\n{'='*55}")
    print(f"  ✅ Done! {kite_success}/{len(results)} Kite alerts created")
    print(f"  📊 Scored {len(raw_stocks)} → kept top {len(results)}")
    print(f"{'='*55}")


# ============================================
# RUN
# ============================================

if __name__ == "__main__":
    print("🤖 SwingAutomate Bot Started")
    print(f"⏰ Scheduled daily at 09:15 AM")
    print(f"🎯 Top {TOP_N} stocks will get Kite alerts\n")

    morning_job()

    schedule.every().day.at("09:15").do(morning_job)
    while True:
        schedule.run_pending()
        time.sleep(60)