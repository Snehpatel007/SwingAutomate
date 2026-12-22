"""4-Era multi-component NSE fee engine, monthly slab tracker, DP dedup, and R-unit formulas."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional, Set, Tuple

from swing_automate.backtest_engine.calendar_engine import round_to_tick_up
from swing_automate.backtest_engine.models import FeeSlabMode


# Monthly cash-market slabs in ₹ (₹1 Crore = 1e7)
_CR = 10_000_000.0
_SLAB_BOUNDS: Tuple[Tuple[float, float], ...] = (
    (0.0, 1250.0 * _CR),
    (1250.0 * _CR, 2500.0 * _CR),
    (2500.0 * _CR, 5000.0 * _CR),
    (5000.0 * _CR, 10000.0 * _CR),
    (10000.0 * _CR, 15000.0 * _CR),
    (15000.0 * _CR, float("inf")),
)

# Era 1A: 01-Jan-2024 to 31-Mar-2024 (NSE/FA/56129)
_ERA1A_SLAB_RATES: Tuple[float, ...] = (
    0.0000325,
    0.0000320,
    0.0000315,
    0.0000310,
    0.0000305,
    0.0000300,
)

# Era 1B: 01-Apr-2024 to 30-Sep-2024 (NSE/FA/61137)
_ERA1B_SLAB_RATES: Tuple[float, ...] = (
    0.0000322,
    0.0000317,
    0.0000312,
    0.0000307,
    0.0000302,
    0.0000297,
)


@dataclass(frozen=True)
class FeeBreakdown:
    era_name: str
    turnover: float
    side: str  # "BUY" or "SELL"
    stt: float
    stamp_duty: float
    nse_txn_charge: float
    nse_ipft: float
    sebi_fee: float
    brokerage: float
    gst: float
    dp_charge: float
    total_turnover_fees: float
    total_charges: float


class FourEraFeeEngine:
    """
    Effective-dated NSE Delivery fee schedule across all 4 regulatory eras:
    - Era 1A (2024-01-01..2024-03-31): NSE/FA/56129 6 slabs + ₹10/cr IPFT
    - Era 1B (2024-04-01..2024-09-30): NSE/FA/61137 6 slabs + ₹10/cr IPFT
    - Era 2  (2024-10-01..2026-02-28): NSE/FA/64232 flat ₹297/cr txn + ₹10/cr IPFT (= ₹307/cr)
    - Era 3  (2026-03-01+):           NSE/FA/73061 flat ₹306.99/cr txn + ₹0.01/cr IPFT (= ₹307/cr)
    """

    ERA1B_START = date(2024, 4, 1)
    ERA2_START = date(2024, 10, 1)
    ERA3_START = date(2026, 3, 1)

    STT_RATE = 0.0010000  # 0.10% Buy & Sell
    STAMP_DUTY_BUY_RATE = 0.0001500  # 0.015% Buy only
    SEBI_RATE = 0.0000010  # ₹10/cr per side
    IPFT_PRE_ERA3_RATE = 0.0000010  # ₹10/cr per side
    IPFT_ERA3_RATE = 0.000000001  # ₹0.01/cr per side
    ERA2_TXN_RATE = 0.0000297  # ₹297/cr per side
    ERA3_TXN_RATE = 0.000030699  # ₹306.99/cr per side
    GST_RATE = 0.18

    def __init__(
        self,
        slab_mode: FeeSlabMode = FeeSlabMode.SLAB_TIER1_RETAIL_PROXY,
        dp_charge_total: float = 15.34,
        historical_pre_oct2024_dp_charge: Optional[float] = None,
        round_per_side: bool = True,
        brokerage_pct: float = 0.0,
    ) -> None:
        self.slab_mode = slab_mode
        self.dp_charge_total = dp_charge_total
        self.historical_pre_oct2024_dp_charge = historical_pre_oct2024_dp_charge
        self.round_per_side = round_per_side
        self.brokerage_pct = brokerage_pct
        self.monthly_broker_turnover: float = 0.0
        self._current_month: Optional[Tuple[int, int]] = None
        self.debited_dp_keys: Set[Tuple[str, date]] = set()

    def reset_for_new_run(self) -> None:
        self.monthly_broker_turnover = 0.0
        self._current_month = None
        self.debited_dp_keys.clear()

    def ensure_session_month(self, session_date: date) -> None:
        ym = (session_date.year, session_date.month)
        if self._current_month is None or ym != self._current_month:
            self.monthly_broker_turnover = 0.0
            self._current_month = ym

    def get_era_name(self, d: date) -> str:
        if d < self.ERA1B_START:
            return "ERA_1A_56129"
        if d < self.ERA2_START:
            return "ERA_1B_61137"
        if d < self.ERA3_START:
            return "ERA_2_64232"
        return "ERA_3_73061"

    def get_dp_amount(self, settlement_date: date) -> float:
        if (
            self.historical_pre_oct2024_dp_charge is not None
            and settlement_date < self.ERA2_START
        ):
            return float(self.historical_pre_oct2024_dp_charge)
        return float(self.dp_charge_total)

    def get_marginal_rates(
        self,
        d: date,
        slab_index: int = 0,
    ) -> Tuple[float, float]:
        """Return (alpha_buy, alpha_sell) marginal linear rates for ex-ante formulas."""
        era = self.get_era_name(d)
        if era == "ERA_1A_56129":
            r_txn = _ERA1A_SLAB_RATES[slab_index]
            r_ipft = self.IPFT_PRE_ERA3_RATE
        elif era == "ERA_1B_61137":
            r_txn = _ERA1B_SLAB_RATES[slab_index]
            r_ipft = self.IPFT_PRE_ERA3_RATE
        elif era == "ERA_2_64232":
            r_txn = self.ERA2_TXN_RATE
            r_ipft = self.IPFT_PRE_ERA3_RATE
        else:
            r_txn = self.ERA3_TXN_RATE
            r_ipft = self.IPFT_ERA3_RATE

        taxable = r_txn + r_ipft + self.SEBI_RATE + self.brokerage_pct
        gst = self.GST_RATE * taxable
        alpha_buy = self.STT_RATE + self.STAMP_DUTY_BUY_RATE + taxable + gst
        alpha_sell = self.STT_RATE + taxable + gst
        return alpha_buy, alpha_sell

    @staticmethod
    def _compute_incremental_slab_charge(
        turnover: float,
        prev_monthly_turnover: float,
        rates: Tuple[float, ...],
    ) -> float:
        total = 0.0
        end_m = prev_monthly_turnover + turnover
        for idx, (low, high) in enumerate(_SLAB_BOUNDS):
            overlap = max(0.0, min(end_m, high) - max(prev_monthly_turnover, low))
            if overlap > 0.0:
                total += overlap * rates[idx]
        return total

    def calculate_charges(
        self,
        symbol: str,
        session_date: date,
        shares: int,
        price: float,
        side: str,
        settlement_date: Optional[date] = None,
        mutate_accumulators: bool = True,
        prior_monthly_turnover_override: Optional[float] = None,
        slab_mode_override: Optional[FeeSlabMode] = None,
        dp_charge_override: Optional[float] = None,
    ) -> FeeBreakdown:
        self.ensure_session_month(session_date)
        turnover = float(shares) * float(price)
        era = self.get_era_name(session_date)
        mode = slab_mode_override or self.slab_mode

        prev_m = (
            prior_monthly_turnover_override
            if prior_monthly_turnover_override is not None
            else self.monthly_broker_turnover
        )

        if era in ("ERA_1A_56129", "ERA_1B_61137"):
            rates = _ERA1A_SLAB_RATES if era == "ERA_1A_56129" else _ERA1B_SLAB_RATES
            if mode == FeeSlabMode.SLAB_TIER1_RETAIL_PROXY:
                nse_txn = turnover * rates[0]
            elif mode == FeeSlabMode.SLAB_6_FLOOR:
                nse_txn = turnover * rates[5]
            else:
                nse_txn = self._compute_incremental_slab_charge(turnover, prev_m, rates)
            ipft = turnover * self.IPFT_PRE_ERA3_RATE
        elif era == "ERA_2_64232":
            nse_txn = turnover * self.ERA2_TXN_RATE
            ipft = turnover * self.IPFT_PRE_ERA3_RATE
        else:
            nse_txn = turnover * self.ERA3_TXN_RATE
            ipft = turnover * self.IPFT_ERA3_RATE

        sebi = turnover * self.SEBI_RATE
        brokerage = turnover * self.brokerage_pct
        stt = turnover * self.STT_RATE
        stamp = turnover * self.STAMP_DUTY_BUY_RATE if side.upper() == "BUY" else 0.0

        # Component-level GST computed independently and summed (zero double counting)
        gst = self.GST_RATE * (nse_txn + ipft + sebi + brokerage)

        if self.round_per_side:
            total_turnover = round(stt + stamp + nse_txn + ipft + sebi + brokerage + gst, 2)
        else:
            total_turnover = stt + stamp + nse_txn + ipft + sebi + brokerage + gst

        dp_debited = 0.0
        if side.upper() == "SELL":
            settle_dt = settlement_date or (session_date + timedelta(days=1))
            key = (symbol.strip().upper(), settle_dt)
            if key not in self.debited_dp_keys:
                dp_debited = dp_charge_override if dp_charge_override is not None else self.get_dp_amount(settle_dt)
                if mutate_accumulators:
                    self.debited_dp_keys.add(key)

        if mutate_accumulators:
            self.monthly_broker_turnover += turnover

        return FeeBreakdown(
            era_name=era,
            turnover=turnover,
            side=side.upper(),
            stt=stt,
            stamp_duty=stamp,
            nse_txn_charge=nse_txn,
            nse_ipft=ipft,
            sebi_fee=sebi,
            brokerage=brokerage,
            gst=gst,
            dp_charge=dp_debited,
            total_turnover_fees=total_turnover,
            total_charges=total_turnover + dp_debited,
        )

    def compute_ex_ante_risk_and_targets(
        self,
        session_date: date,
        shares: int,
        entry_price: float,
        initial_stop: float,
        tick_size: float,
        slab_index: int = 0,
    ) -> Tuple[float, float, float, float]:
        """
        Return exact fee-inclusive (R_unit_fee, R_total, S_net_be, P_+2R_net) per §5.2.
        """
        if shares <= 0:
            raise ValueError(f"shares must be positive, got {shares}")
        alpha_buy, alpha_sell = self.get_marginal_rates(session_date, slab_index=slab_index)
        dp_est = self.get_dp_amount(session_date)

        r_unit_fee = (
            (entry_price - initial_stop)
            + (entry_price * alpha_buy)
            + (initial_stop * alpha_sell)
            + (dp_est / float(shares))
        )
        r_total = round(float(shares) * r_unit_fee, 2)

        raw_be = (entry_price * (1.0 + alpha_buy) + (dp_est / float(shares))) / (1.0 - alpha_sell)
        raw_2r = (
            entry_price * (1.0 + alpha_buy) + ((2.0 * r_total + dp_est) / float(shares))
        ) / (1.0 - alpha_sell)

        s_net_be = round_to_tick_up(raw_be, tick_size)
        p_2r_net = round_to_tick_up(raw_2r, tick_size)
        return r_unit_fee, r_total, s_net_be, p_2r_net


def allocate_proportional_tranche_basis(total_entry_cost: float, tranche_shares: List[int]) -> List[float]:
    """Allocate C_total proportionally across M tranches so sum(C_k) == C_total to the paisa (§13.3)."""
    total_q = sum(tranche_shares)
    if total_q <= 0 or not tranche_shares:
        return [0.0 for _ in tranche_shares]
    bases: List[float] = []
    running = 0.0
    for idx, q_k in enumerate(tranche_shares):
        if idx < len(tranche_shares) - 1:
            c_k = round(total_entry_cost * (q_k / float(total_q)), 2)
            bases.append(c_k)
            running += c_k
        else:
            bases.append(round(total_entry_cost - running, 2))
    return bases

