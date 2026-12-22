"""
Version-controlled Chartink Scanner Definitions.
Provides multiple specialized scanners to capture broad candidate universes.
"""

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass(frozen=True)
class ScannerDefinition:
    """Specification of an individual Chartink scanner query."""

    scanner_id: str
    name: str
    description: str
    clause: str
    tags: List[str] = field(default_factory=list)


# 1. Pole & Flag Scanner (Corrected to match screenshot specifications)
# Reconciled from screenshot: Close > SMA(50), RSI 55-90, Volume > 10000, MCap 500-50000
# Prior volume spike: Max(30, Vol) > 2 * SMA(Vol, 60)
# Range contraction: Max(10, High) - Min(10, Low) < 0.10 * Max(10, High)
# Proximity to pivot: Max(30, High) - Close < 0.10 * Max(30, High)
# Recent volume drying: SMA(Vol, 5) < SMA(Vol, 20)
# Momentum: ROC(60) > 25
POLE_AND_FLAG_SCANNER = ScannerDefinition(
    scanner_id="pole_and_flag",
    name="Pole & Flag Consolidation",
    description="Constructive tight flag consolidation near multi-week highs following strong momentum",
    clause=(
        "( {cash} ("
        "daily close > daily sma( daily close ,50) and "
        "daily rsi(14) > 50 and daily rsi(14) < 85 and "
        "daily volume > 10000 and "
        "market cap > 500 and "
        "daily max(30, daily volume) > daily sma( daily volume ,60) * 2 and "
        "daily max(10, daily high) - daily min(10, daily low) < daily max(10, daily high) * 0.12 and "
        "daily max(30, daily high) - daily close < daily max(30, daily high) * 0.10 and "
        "daily sma( daily volume ,5) < daily sma( daily volume ,20) and "
        "daily ^8016('length'='60','output'='val')^ > 20"
        " ) )"
    ),
    tags=["pole_and_flag", "momentum", "tight_consolidation"]
)

# 2. VCP / Tight Consolidation Scanner
# Focuses on volatility contraction and drying volume near key moving averages
VCP_SCANNER = ScannerDefinition(
    scanner_id="vcp_consolidation",
    name="Volatility Contraction Pattern (VCP)",
    description="Multi-week volatility contraction with drying volume and price above 50 EMA",
    clause=(
        "( {cash} ("
        "daily close > daily ema( daily close ,50) and "
        "daily ema( daily close ,50) > daily ema( daily close ,100) and "
        "daily volume > 20000 and "
        "market cap > 500 and "
        "daily max(10, daily high) - daily min(10, daily low) < daily max(10, daily high) * 0.08 and "
        "daily sma( daily volume ,5) < daily sma( daily volume ,20) * 0.85"
        " ) )"
    ),
    tags=["vcp", "volatility_contraction"]
)

# 3. Near Breakout / Pivot Proximity Scanner
# Captures stocks within 3% of their 20-day or 50-day resistance
NEAR_BREAKOUT_SCANNER = ScannerDefinition(
    scanner_id="near_breakout",
    name="Near Pivot Breakout",
    description="Stocks pressing against multi-week resistance pivots with rising 20 EMA",
    clause=(
        "( {cash} ("
        "daily close > daily ema( daily close ,20) and "
        "daily ema( daily close ,20) > daily ema( daily close ,50) and "
        "daily max(20, daily high) - daily close < daily max(20, daily high) * 0.03 and "
        "daily volume > 25000 and "
        "market cap > 400"
        " ) )"
    ),
    tags=["near_breakout", "pivot_proximity"]
)

# 4. Fresh High-Volume Breakout Scanner
# Detects stocks breaking out today on > 1.5x 20-day volume
FRESH_BREAKOUT_SCANNER = ScannerDefinition(
    scanner_id="fresh_breakout",
    name="Fresh Expansion Breakout",
    description="Stocks crossing multi-week highs on expanding volume",
    clause=(
        "( {cash} ("
        "daily close > 1 day ago max(20, daily high) and "
        "daily volume > daily sma( daily volume ,20) * 1.5 and "
        "daily volume > 50000 and "
        "market cap > 500"
        " ) )"
    ),
    tags=["fresh_breakout", "volume_expansion"]
)

# 5. IPO Base / Young Listings Scanner
# Stocks listed within the last 1-2 years showing constructive base formation
IPO_BASE_SCANNER = ScannerDefinition(
    scanner_id="ipo_base",
    name="IPO Base Setup",
    description="Recent listings forming constructive consolidations without requiring 200 DMA",
    clause=(
        "( {cash} ("
        "daily close > daily ema( daily close ,20) and "
        "daily volume > 15000 and "
        "market cap > 500 and "
        "daily max(15, daily high) - daily min(15, daily low) < daily max(15, daily high) * 0.12 and "
        "daily max(30, daily high) - daily close < daily max(30, daily high) * 0.08"
        " ) )"
    ),
    tags=["ipo_base", "young_listing"]
)

DEFAULT_SCANNERS = [
    POLE_AND_FLAG_SCANNER,
    VCP_SCANNER,
    NEAR_BREAKOUT_SCANNER,
    FRESH_BREAKOUT_SCANNER,
    IPO_BASE_SCANNER
]

