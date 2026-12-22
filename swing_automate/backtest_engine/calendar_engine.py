"""Effective-dated NSE session calendar, M7WeeklyAggregator, tick engine, and SPOS/PCAS/CAS schedules."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import math
from typing import Dict, List, Optional, Set, Tuple
import zoneinfo

import pandas as pd

from swing_automate.config.calendar_config import (
    EXCEPTIONAL_SESSIONS,
    NSE_HOLIDAYS,
    REGULAR_CLOSE_TIME,
    REGULAR_EOD_FINALITY_TIME,
    REGULAR_OPEN_TIME,
    SessionWindow,
    TradingSession,
)
from swing_automate.data.calendar import MarketCalendar
from swing_automate.backtest_engine.models import (
    CASSchedule,
    InvalidPostRoundingHierarchyError,
    PCASSchedule,
    PCASWindow,
    PreOpenOrderKind,
    SPOSCategory,
    SPOSSchedule,
    SessionSchedule,
)

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


# =============================================================================
# 2026 Official NSE Holiday Overlay (NSE/CMTR/71775, Circular 172/2025)
# Preserves frozen M1 calendar_config.py untouched while fixing M1 2026 gaps.
# =============================================================================

NSE_2026_ADDED_HOLIDAYS: Set[date] = {
    date(2026, 3, 26),   # Shri Ram Navami (Thu)
    date(2026, 3, 31),   # Shri Mahavir Jayanti (Tue)
    date(2026, 5, 28),   # Bakri Id (Thu)
    date(2026, 11, 10),  # Diwali-Balipratipada (Tue)
}

NSE_2026_REMOVED_M1_HOLIDAYS: Set[date] = {
    date(2026, 3, 20),   # M1 erroneously listed Fri Mar 20; actual Id-Ul-Fitr was Sat Mar 21
    date(2026, 5, 27),   # M1 erroneously listed Wed May 27; actual Bakri Id was Thu May 28
}


# =============================================================================
# M7 Session Calendar Overlay (Addresses B1, B3, B5 without editing M1)
# =============================================================================


class M7SessionCalendar(MarketCalendar):
    """
    Downstream NSE session calendar inheriting frozen M1 MarketCalendar.
    Adds:
    - Official 2026 NSE holidays (NSE/CMTR/71775)
    - Confirmed Sunday 2026-11-08 Diwali Muhurat Trading (NSE/CMTR/76941, Ref 149/2026)
    - Pre-Open Schedule A (< 2026-09-07) vs Schedule B (>= 2026-09-07, NSE/CMTR/74969)
    - Effective-dated CAS (03-Aug-2026, 07-Dec-2026 timing, 08-Feb-2027 Para 4.8)
    - SPOS (CIR/MRD/DP/01/2012, 32/2014, 2024/86) & actual-first PCAS schedules
    """

    SCHEDULE_B_EFFECTIVE_DATE = date(2026, 9, 7)
    CAS_PHASE1_START = date(2026, 8, 3)
    CAS_REVISED_TIMING_START = date(2026, 12, 7)
    CAS_PARA48_START = date(2027, 2, 8)
    MUHURAT_2026_DATE = date(2026, 11, 8)

    def __init__(
        self,
        holidays: Optional[Set[date]] = None,
        exceptional_sessions: Optional[Dict[date, TradingSession]] = None,
        eod_settlement_buffer: Optional[time] = None,
    ) -> None:
        patched_holidays = set(holidays if holidays is not None else NSE_HOLIDAYS)
        if holidays is None:
            patched_holidays = (patched_holidays - NSE_2026_REMOVED_M1_HOLIDAYS) | NSE_2026_ADDED_HOLIDAYS

        patched_exceptional = dict(
            exceptional_sessions if exceptional_sessions is not None else EXCEPTIONAL_SESSIONS
        )
        if exceptional_sessions is None:
            patched_exceptional[self.MUHURAT_2026_DATE] = TradingSession(
                session_date=self.MUHURAT_2026_DATE,
                windows=[
                    SessionWindow(
                        open_time=time(14, 20),
                        close_time=time(15, 30),
                        description="Muhurat Trading Continuous Window (NSE/CMTR/76941)",
                    )
                ],
                eod_finality_time=time(16, 0),
                is_special=True,
                is_confirmed=True,
                description="Diwali Laxmi Pujan Muhurat Trading (NSE/CMTR/76941, Ref 149/2026)",
            )

        super().__init__(
            holidays=patched_holidays,
            exceptional_sessions=patched_exceptional,
            eod_settlement_buffer=eod_settlement_buffer,
        )

    def get_session_schedule(self, d: date) -> Optional[SessionSchedule]:
        session = self.get_session(d)
        if session is None:
            return None

        # Multi-window DR Saturday sessions (e.g. 2024-03-02, 2024-05-18)
        if session.is_special and len(session.windows) > 1:
            return SessionSchedule(
                session_date=d,
                schedule_name="DR_SATURDAY",
                is_trading_day=True,
                is_confirmed=session.is_confirmed,
                is_special=True,
                t_pre_market=time(8, 45),
                t_pre_open_start=time(9, 0),
                t_mkt_limit_end=time(9, 8),
                t_limit_only_end=None,
                random_close_start=time(9, 7),
                random_close_end=time(9, 8),
                t_match_start=time(9, 8),
                t_match_end=time(9, 12),
                t_cont_open=session.windows[0].open_time,
                t_cont_close=session.windows[-1].close_time,
                t_close_end=session.eod_finality_time or time(13, 0),
                t_eod=session.eod_finality_time or time(13, 0),
                windows=tuple((w.open_time, w.close_time) for w in session.windows),
                pcas_suspended=True,
            )

        # Sunday 2026-11-08 Muhurat Trading (NSE/CMTR/76941)
        if d == self.MUHURAT_2026_DATE:
            return SessionSchedule(
                session_date=d,
                schedule_name="MUHURAT_2026",
                is_trading_day=True,
                is_confirmed=True,
                is_special=True,
                t_pre_market=time(13, 50),
                t_pre_open_start=time(14, 5),
                t_mkt_limit_end=time(14, 10),
                t_limit_only_end=time(14, 15),
                random_close_start=time(14, 13),
                random_close_end=time(14, 15),
                t_match_start=time(14, 15),
                t_match_end=time(14, 17),
                t_cont_open=time(14, 20),
                t_cont_close=time(15, 30),
                t_close_end=time(16, 0),
                t_eod=time(16, 0),
                windows=((time(14, 20), time(15, 30)),),
            )

        # Earlier confirmed Muhurat sessions (2024-11-01, 2025-10-21)
        if session.is_special and session.windows:
            w = session.windows[0]
            open_dt = datetime.combine(d, w.open_time)
            pre_open_start = (open_dt - timedelta(minutes=15)).time()
            pre_mkt = (open_dt - timedelta(minutes=30)).time()
            mkt_end = (open_dt - timedelta(minutes=7)).time()
            rnd_start = (open_dt - timedelta(minutes=8)).time()
            match_end = (open_dt - timedelta(minutes=3)).time()
            return SessionSchedule(
                session_date=d,
                schedule_name=f"MUHURAT_{d.year}",
                is_trading_day=True,
                is_confirmed=session.is_confirmed,
                is_special=True,
                t_pre_market=pre_mkt,
                t_pre_open_start=pre_open_start,
                t_mkt_limit_end=mkt_end,
                t_limit_only_end=None,
                random_close_start=rnd_start,
                random_close_end=mkt_end,
                t_match_start=mkt_end,
                t_match_end=match_end,
                t_cont_open=w.open_time,
                t_cont_close=w.close_time,
                t_close_end=session.eod_finality_time or (datetime.combine(d, w.close_time) + timedelta(minutes=30)).time(),
                t_eod=session.eod_finality_time or (datetime.combine(d, w.close_time) + timedelta(minutes=30)).time(),
                windows=((w.open_time, w.close_time),),
            )

        # Standard NSE session: Schedule A vs Schedule B (NSE/CMTR/74969)
        if d >= self.SCHEDULE_B_EFFECTIVE_DATE:
            return SessionSchedule(
                session_date=d,
                schedule_name="SCHEDULE_B",
                is_trading_day=True,
                is_confirmed=True,
                is_special=False,
                t_pre_market=time(8, 45),
                t_pre_open_start=time(9, 0),
                t_mkt_limit_end=time(9, 5),
                t_limit_only_end=time(9, 10),
                random_close_start=time(9, 8),
                random_close_end=time(9, 10),
                t_match_start=time(9, 10),
                t_match_end=time(9, 12),
                t_cont_open=REGULAR_OPEN_TIME,
                t_cont_close=REGULAR_CLOSE_TIME,
                t_close_end=REGULAR_EOD_FINALITY_TIME,
                t_eod=REGULAR_EOD_FINALITY_TIME,
                windows=((REGULAR_OPEN_TIME, REGULAR_CLOSE_TIME),),
            )

        return SessionSchedule(
            session_date=d,
            schedule_name="SCHEDULE_A",
            is_trading_day=True,
            is_confirmed=True,
            is_special=False,
            t_pre_market=time(8, 45),
            t_pre_open_start=time(9, 0),
            t_mkt_limit_end=time(9, 8),
            t_limit_only_end=None,
            random_close_start=time(9, 7),
            random_close_end=time(9, 8),
            t_match_start=time(9, 8),
            t_match_end=time(9, 12),
            t_cont_open=REGULAR_OPEN_TIME,
            t_cont_close=REGULAR_CLOSE_TIME,
            t_close_end=REGULAR_EOD_FINALITY_TIME,
            t_eod=REGULAR_EOD_FINALITY_TIME,
            windows=((REGULAR_OPEN_TIME, REGULAR_CLOSE_TIME),),
        )

    def validate_preopen_submission(
        self,
        dt: datetime,
        order_kind: PreOpenOrderKind,
        is_modification: bool = False,
        observed_closure_dt: Optional[datetime] = None,
    ) -> Tuple[bool, str]:
        """Validate Pre-Open timing, Schedule B Limit-Only ban, and indeterminate random close."""
        sched = self.get_session_schedule(dt.date())
        if sched is None or not sched.is_trading_day:
            return False, "NON_TRADING_DAY"

        t = dt.time()
        # Phase 1 pre-market OMS orders submitted before pre-open starts are queued cleanly before random close
        if sched.t_pre_market <= t < sched.t_pre_open_start:
            return True, "PRE_MARKET_ACCEPTED"

        if t < sched.t_pre_market or t >= sched.t_match_start:
            return False, "OUTSIDE_PREOPEN_COLLECTION"

        # Schedule B / Muhurat 2026 Limit-Only Window enforcement
        if sched.t_limit_only_end is not None and sched.t_mkt_limit_end <= t < sched.t_limit_only_end:
            if order_kind == PreOpenOrderKind.MARKET:
                return False, "MARKET_ORDER_BANNED_IN_LIMIT_ONLY_WINDOW"
            if is_modification:
                # Limit order mod/cancel permitted before random closure
                pass

        # Random closure indeterminacy check (unless exact closure timestamp observed)
        if sched.random_close_start <= t < sched.random_close_end:
            if observed_closure_dt is None:
                return False, "PREOPEN_CLOSURE_INDETERMINATE"
            if dt >= observed_closure_dt:
                return False, "PREOPEN_CLOSED_AT_RANDOM_CLOSURE"

        return True, "PREOPEN_ORDER_ACCEPTED"

    def get_cas_schedule(
        self,
        symbol: str,
        d: date,
        is_cas_eligible: bool = False,
    ) -> CASSchedule:
        """Resolve effective-dated CAS regime for a symbol on date D."""
        sched = self.get_session_schedule(d)
        default_close = sched.t_cont_close if sched else REGULAR_CLOSE_TIME

        if d < self.CAS_PHASE1_START or not is_cas_eligible:
            return CASSchedule(
                session_date=d,
                is_cas_applicable=False,
                regime_name="PRE_CAS_OR_NON_CAS",
                t_cts_cutoff=default_close,
                t_ref_end=None,
                t_entry_mkt_lim_start=None,
                t_entry_mkt_lim_end=None,
                t_entry_lim_only_end=None,
                random_close_start=None,
                random_close_end=None,
                t_match_start=None,
                t_match_end=None,
                t_post_close_start=time(15, 40) if d < self.CAS_PHASE1_START else time(15, 50),
                t_post_close_end=time(16, 0),
                carry_forward_limits=False,
                carry_forward_icebergs=False,
                drop_stop_loss=True,
            )

        if d < self.CAS_REVISED_TIMING_START:
            # Active as of 2026-12-02: CAS Phase 1 (NSE/CMTR/73362, 73845, 76941 Muhurat)
            return CASSchedule(
                session_date=d,
                is_cas_applicable=True,
                regime_name="CAS_PHASE_1",
                t_cts_cutoff=time(15, 15),
                t_ref_end=time(15, 20),
                t_entry_mkt_lim_start=time(15, 20),
                t_entry_mkt_lim_end=time(15, 25),
                t_entry_lim_only_end=time(15, 30),
                random_close_start=time(15, 28),
                random_close_end=time(15, 30),
                t_match_start=time(15, 30),
                t_match_end=time(15, 35),
                t_post_close_start=time(15, 50),
                t_post_close_end=time(16, 0),
                carry_forward_limits=True,
                carry_forward_icebergs=False,
                drop_stop_loss=True,
            )

        if d < self.CAS_PARA48_START:
            # Scheduled 07-Dec-2026..07-Feb-2027 (SEBI 23843/2026 timings + NSE/CMTR/77355 matching; Para 4.8 deferred)
            return CASSchedule(
                session_date=d,
                is_cas_applicable=True,
                regime_name="CAS_REVISED_TIMING_PRE_PARA48",
                t_cts_cutoff=time(15, 30),
                t_ref_end=time(15, 31),
                t_entry_mkt_lim_start=time(15, 31),
                t_entry_mkt_lim_end=time(15, 36),
                t_entry_lim_only_end=time(15, 40),
                random_close_start=time(15, 38),
                random_close_end=time(15, 40),
                t_match_start=time(15, 40),
                t_match_end=time(15, 45),
                t_post_close_start=time(15, 50),
                t_post_close_end=time(16, 0),
                carry_forward_limits=True,
                carry_forward_icebergs=False,
                drop_stop_loss=True,
            )

        # Scheduled >= 08-Feb-2027 (Para 4.8 limit & disclosed-converted iceberg carry-forward)
        return CASSchedule(
            session_date=d,
            is_cas_applicable=True,
            regime_name="CAS_PARA_4_8_FULL",
            t_cts_cutoff=time(15, 30),
            t_ref_end=time(15, 31),
            t_entry_mkt_lim_start=time(15, 31),
            t_entry_mkt_lim_end=time(15, 36),
            t_entry_lim_only_end=time(15, 40),
            random_close_start=time(15, 38),
            random_close_end=time(15, 40),
            t_match_start=time(15, 40),
            t_match_end=time(15, 45),
            t_post_close_start=time(15, 50),
            t_post_close_end=time(16, 0),
            carry_forward_limits=True,
            carry_forward_icebergs=True,
            drop_stop_loss=True,
        )

    def get_pcas_schedule(
        self,
        symbol: str,
        d: date,
        actual_symbol_schedules: Optional[Dict[Tuple[str, date], PCASSchedule]] = None,
        spos_overlap: bool = False,
    ) -> PCASSchedule:
        """
        Resolve symbol/session PCAS schedule:
        1. Explicit symbol/session circular override if supplied.
        2. Muhurat 2026 (NSE/CMTR/76941): single consolidated batch 14:25-15:10.
        3. Truncated DR Saturday sessions: PCAS_SUSPENDED (0 batches).
        4. Relisted SPOS-overlap starting 10:30: 5 hourly batches.
        5. Regular-day missing metadata: fallback PCAS_SIX_SESSION_FALLBACK_ASSUMPTION (09:30-15:30).
        """
        key = (symbol.strip().upper(), d)
        if actual_symbol_schedules and key in actual_symbol_schedules:
            return actual_symbol_schedules[key]

        sched = self.get_session_schedule(d)
        if sched and sched.pcas_suspended:
            return PCASSchedule(
                session_date=d,
                symbol=symbol.upper(),
                windows=(),
                is_fallback_assumption=False,
                is_suspended=True,
                warning_code="PCAS_SUSPENDED",
            )

        if d == self.MUHURAT_2026_DATE:
            return PCASSchedule(
                session_date=d,
                symbol=symbol.upper(),
                windows=(
                    PCASWindow(
                        batch_index=1,
                        entry_start=time(14, 25),
                        entry_end=time(15, 10),
                        random_close_start=time(15, 9),
                        random_close_end=time(15, 10),
                        match_start=time(15, 10),
                        match_end=time(15, 15),
                    ),
                ),
                is_fallback_assumption=False,
            )

        start_hour = 10 if spos_overlap else 9
        windows: List[PCASWindow] = []
        batch_idx = 1
        for hr in range(start_hour, 15):
            e_start = time(hr, 30)
            e_end = time(hr + 1, 15)
            windows.append(
                PCASWindow(
                    batch_index=batch_idx,
                    entry_start=e_start,
                    entry_end=e_end,
                    random_close_start=time(hr + 1, 14),
                    random_close_end=e_end,
                    match_start=e_end,
                    match_end=time(hr + 1, 23),
                )
            )
            batch_idx += 1

        return PCASSchedule(
            session_date=d,
            symbol=symbol.upper(),
            windows=tuple(windows),
            is_fallback_assumption=not spos_overlap,
            warning_code=None if spos_overlap else "PCAS_FALLBACK_SCHEDULE_ASSUMED",
        )

    def get_spos_schedule(self, d: date, category: SPOSCategory) -> SPOSSchedule:
        """Return SEBI CIR/MRD/DP/01/2012, 32/2014 & CIR/2024/86 SPOS schedule."""
        return SPOSSchedule(
            session_date=d,
            category=category,
            allows_market_orders=False,
            has_price_bands=(category != SPOSCategory.SPOS_IC_IHC),
        )


# =============================================================================
# M7 Weekly Aggregator (Resolves Blocker B1 without modifying frozen M1)
# =============================================================================


class M7WeeklyAggregator:
    """
    M7-owned weekly OHLCV aggregator mirroring frozen M1 WeeklyAggregator math
    while injecting M7SessionCalendar for partial-week / Muhurat 2026 EOD checks.
    """

    def __init__(self, calendar: Optional[M7SessionCalendar] = None) -> None:
        self.calendar = calendar or M7SessionCalendar()

    def aggregate_from_daily(
        self,
        daily_df: pd.DataFrame,
        include_partial_week: bool = False,
        as_of_datetime: Optional[datetime] = None,
    ) -> pd.DataFrame:
        if daily_df is None or daily_df.empty:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

        idx = daily_df.index if isinstance(daily_df.index, pd.DatetimeIndex) else pd.to_datetime(daily_df.index)
        if not idx.is_monotonic_increasing:
            df = daily_df.copy()
            df.index = idx
            df = df.sort_index()
            idx = df.index
        else:
            df = daily_df

        iso = idx.isocalendar()
        wk_keys = iso.year.to_numpy() * 100 + iso.week.to_numpy()
        wk_df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
        wk_df["_wk_key"] = wk_keys
        wk_df["_date"] = idx
        grouped = wk_df.groupby("_wk_key", sort=False).agg(
            Date=("_date", "last"),
            Open=("Open", "first"),
            High=("High", "max"),
            Low=("Low", "min"),
            Close=("Close", "last"),
            Volume=("Volume", "sum"),
        )
        if grouped.empty:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        weekly_df = grouped.set_index("Date")
        weekly_df.index.name = "Date"
        weekly_df["Open"] = weekly_df["Open"].astype(float)
        weekly_df["High"] = weekly_df["High"].astype(float)
        weekly_df["Low"] = weekly_df["Low"].astype(float)
        weekly_df["Close"] = weekly_df["Close"].astype(float)
        weekly_df["Volume"] = weekly_df["Volume"].astype(int)

        if not include_partial_week and len(weekly_df) > 0:
            last_ts = weekly_df.index[-1]
            last_bar_date = last_ts.date() if hasattr(last_ts, "date") else pd.Timestamp(last_ts).date()
            if as_of_datetime is not None:
                eval_dt = (
                    as_of_datetime
                    if as_of_datetime.tzinfo is not None
                    else as_of_datetime.replace(tzinfo=IST)
                )
            else:
                eval_dt = datetime.now(IST)

            week_start = last_bar_date - timedelta(days=last_bar_date.weekday())
            week_days = [week_start + timedelta(days=i) for i in range(7)]
            scheduled_days = [d for d in week_days if self.calendar.is_trading_day(d)]

            if scheduled_days:
                last_sched_day = scheduled_days[-1]
                is_week_finished = False
                if eval_dt.date() > last_sched_day:
                    is_week_finished = True
                elif eval_dt.date() == last_sched_day:
                    is_week_finished = self.calendar.is_eod_ready(eval_dt)
                if not is_week_finished:
                    weekly_df = weekly_df.iloc[:-1]

        return weekly_df


# =============================================================================
# 3-Era NSE Dynamic Tick-Size Engine (NSE/CMTR/62174, 67133, 76101)
# =============================================================================


def round_to_tick_down(price: float, tick: float) -> float:
    p_paise = round(price * 100.0, 6)
    t_paise = round(tick * 100.0)
    return (math.floor((p_paise + 1e-6) / t_paise) * t_paise) / 100.0


def round_to_tick_up(price: float, tick: float) -> float:
    p_paise = round(price * 100.0, 6)
    t_paise = round(tick * 100.0)
    return (math.ceil((p_paise - 1e-6) / t_paise) * t_paise) / 100.0


class TickSizeEngine:
    """Effective-dated 3-era NSE EQ & ETF tick-size resolver."""

    ERA2_START = date(2024, 6, 10)  # NSE/CMTR/62174
    ERA3_START = date(2025, 4, 15)  # NSE/CMTR/67133
    ETF_76101_START = date(2026, 9, 7)  # NSE/CMTR/76101

    def __init__(self, calendar: Optional[M7SessionCalendar] = None) -> None:
        self.calendar = calendar or M7SessionCalendar()

    def get_preceding_month_end_trading_day(self, session_date: date) -> date:
        first_of_month = date(session_date.year, session_date.month, 1)
        return self.calendar.get_previous_trading_day(first_of_month)

    def resolve_reference_price(
        self,
        session_date: date,
        unadjusted_closes: Optional[Dict[date, float]] = None,
        ipo_listing_date: Optional[date] = None,
        ipo_issue_price: Optional[float] = None,
    ) -> Optional[float]:
        """Resolve non-look-ahead preceding month-end close (or IPO issue price in listing month)."""
        if (
            ipo_listing_date is not None
            and ipo_issue_price is not None
            and ipo_listing_date.year == session_date.year
            and ipo_listing_date.month == session_date.month
            and session_date >= ipo_listing_date
        ):
            return float(ipo_issue_price)

        if not unadjusted_closes:
            return None

        ref_day = self.get_preceding_month_end_trading_day(session_date)
        if ref_day in unadjusted_closes:
            return float(unadjusted_closes[ref_day])

        # Holiday-aware fallback: latest trading close <= ref_day
        prior_dates = [dt for dt in unadjusted_closes if dt <= ref_day]
        if prior_dates:
            return float(unadjusted_closes[max(prior_dates)])
        return None

    def get_tick_size(
        self,
        session_date: date,
        ref_price: Optional[float],
        is_etf: bool = False,
        is_new_gold_etf: bool = False,
        existing_gold_etf_tick: float = 0.01,
    ) -> float:
        if is_etf:
            if session_date < self.ETF_76101_START:
                return existing_gold_etf_tick
            if is_new_gold_etf:
                return 0.05
            return 0.01

        if session_date < self.ERA2_START or ref_price is None:
            return 0.05

        if session_date < self.ERA3_START:
            return 0.01 if ref_price < 250.0 else 0.05

        # Era 3 (NSE/CMTR/67133 effective 2025-04-15): 6-tier schedule
        if ref_price < 250.0:
            return 0.01
        if ref_price <= 1000.0:
            return 0.05
        if ref_price <= 5000.0:
            return 0.10
        if ref_price <= 10000.0:
            return 0.50
        if ref_price <= 20000.0:
            return 1.00
        return 5.00

    def resolve_ex_date_tick_size(
        self,
        ex_date: date,
        cum_ref_price: float,
        ca_multiplier: float = 1.0,
        is_etf: bool = False,
        is_new_gold_etf: bool = False,
        existing_gold_etf_tick: float = 0.01,
    ) -> Tuple[float, float]:
        """Scale previous cum-date reference price by 1/k before resolving ex-date tick band."""
        scaled_ref = float(cum_ref_price) / float(ca_multiplier) if ca_multiplier > 0.0 else float(cum_ref_price)
        tick = self.get_tick_size(
            ex_date,
            scaled_ref,
            is_etf=is_etf,
            is_new_gold_etf=is_new_gold_etf,
            existing_gold_etf_tick=existing_gold_etf_tick,
        )
        return scaled_ref, tick

    @staticmethod
    def round_and_validate_order_prices(
        stop_raw: float,
        trigger_raw: float,
        limit_raw: float,
        tick: float,
        require_strict_spread: bool = False,
    ) -> Tuple[float, float, float]:
        s_init = round_to_tick_down(stop_raw, tick)
        p_trig = round_to_tick_up(trigger_raw, tick)
        p_lim = round_to_tick_up(limit_raw, tick)

        if not (s_init < p_trig <= p_lim):
            raise InvalidPostRoundingHierarchyError(
                f"INVALID_POST_ROUNDING_HIERARCHY: S={s_init:.2f}, P_trigger={p_trig:.2f}, P_limit={p_lim:.2f}, tick={tick:.2f}"
            )
        if require_strict_spread and not (s_init < p_trig < p_lim):
            raise InvalidPostRoundingHierarchyError(
                f"INVALID_POST_ROUNDING_HIERARCHY: strict trigger<limit failed ({p_trig:.2f} vs {p_lim:.2f})"
            )
        return s_init, p_trig, p_lim

