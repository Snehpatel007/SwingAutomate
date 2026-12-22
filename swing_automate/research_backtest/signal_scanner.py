"""Causal M2-M5 Signal Scanner & Historical Gate 10 / Level-1 Benchmark Posture Engine."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import math
import multiprocessing as mp
import os
from typing import Any, Dict, List, Optional, Set, Tuple
import zoneinfo

import numpy as np
import pandas as pd

from swing_automate.backtest_engine.calendar_engine import M7SessionCalendar, M7WeeklyAggregator, TickSizeEngine
from swing_automate.backtest_engine.data_universe import PITCorporateActionAdjuster
from swing_automate.backtest_engine.execution_sim import AdaptedCandidate, M5M6ToM7CandidateAdapter
from swing_automate.backtest_engine.models import InvalidPostRoundingHierarchyError
from swing_automate.backtest_engine.models import (
    CorporateActionEvent,
    CorporateActionType,
    OrderClass,
)
from swing_automate.backtest_engine.pipeline import BenchmarkStateBuilder
from swing_automate.config.calendar_config import SessionWindow, TradingSession
from swing_automate.cycle_engine.indicators import compute_all_metrics
from swing_automate.cycle_engine.lifecycle import CycleLifecycleManager
from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus, CycleState, DataSufficiency
from swing_automate.data_foundation.circuit_adapter import (
    HistoricalCircuitGateAdapter,
    MAPPED_NO_BAND_100PCT,
)
from swing_automate.data_foundation.models import CircuitBandKind
from swing_automate.research_backtest.chartink_quality import (
    ChartinkQualityEvaluator,
    compute_chartink_indicators,
)
from swing_automate.research_backtest.config import EarlierEntryConfig
from swing_automate.research_backtest.v7_quality import (
    V7QualityEvaluator,
    compute_v7_indicators,
)
from swing_automate.research_backtest.v8_quality import V8QualityEvaluator
from swing_automate.research_backtest.v9_quality import (
    evaluate_v9_uptrend_relaxed,
    is_m5_failure_only_g6_g7,
)
from swing_automate.research_backtest.data_loader import (
    CircuitAuditMappingRecord,
    InMemoryCircuitRepoProxy,
    LoadedHistoricalBundle,
)
from swing_automate.risk_engine.config import DEFAULT_RISK_CONFIG, RiskConfig
from swing_automate.risk_engine.market_regime import classify_benchmark_state
from swing_automate.risk_engine.models import BenchmarkPosture, FTDPhase, FTDStatus, OrderType
from swing_automate.scoring_engine.engine import ScoringEngine
from swing_automate.scoring_engine.models import EligibilityStatus, GateResult, ScoredCandidate
from swing_automate.scoring_engine.pricing import PricingEngine, round_to_tick_up
from swing_automate.setup_engine.base_counter import BaseCounter
from swing_automate.setup_engine.base_detector import BaseDetector
from swing_automate.setup_engine.models import (
    BaseLifecycleState,
    BaseState,
    SetupLifecycleState,
    SetupPatternResult,
    SetupPatternType,
)
from swing_automate.setup_engine.setup_manager import SetupManager

IST = zoneinfo.ZoneInfo("Asia/Kolkata")

STRATEGY_NAMES: Tuple[str, ...] = (
    SetupPatternType.VCP.value,
    SetupPatternType.POLE_AND_FLAG.value,
    SetupPatternType.IPO_BASE.value,
    SetupPatternType.FLAT_BASE_SHELF.value,
    SetupPatternType.CONVENTIONAL_CONSOLIDATION.value,
)


class HistoricalFoundationCalendar(M7SessionCalendar):
    """
    M7SessionCalendar backed strictly by verified exchange trading sessions from `historical_foundation.db`.
    Never invents holidays or trading days: dates absent from `confirmed_trading_dates` (like 2024-11-20)
    are non-trading, while actual observed sessions (including 2026-11-30..2026-12-08) have verified EOD schedules.
    """

    def __init__(self, confirmed_trading_dates: List[date]) -> None:
        super().__init__()
        self._trading_dates: List[date] = sorted(set(confirmed_trading_dates))
        self._trading_set: Set[date] = set(self._trading_dates)

    def get_session(self, target_date: date) -> Optional[TradingSession]:
        if target_date not in self._trading_set:
            return None
        base_sess = super().get_session(target_date)
        if base_sess is not None:
            return base_sess
        return TradingSession(
            session_date=target_date,
            windows=[SessionWindow(open_time=time(9, 15), close_time=time(15, 30), description="Observed Exchange Session")],
            eod_finality_time=self.default_eod_finality,
            is_special=(target_date.weekday() >= 5),
            is_confirmed=True,
            description="Verified Exchange Session",
        )

    def is_trading_day(self, target_date: date) -> bool:
        return target_date in self._trading_set

    def get_trading_days(self, start_date: date, end_date: date) -> List[date]:
        lo = bisect_left(self._trading_dates, start_date)
        hi = bisect_right(self._trading_dates, end_date)
        return self._trading_dates[lo:hi]

    def get_previous_trading_day(self, ref_date: date) -> date:
        idx = bisect_left(self._trading_dates, ref_date)
        if idx > 0:
            return self._trading_dates[idx - 1]
        cand = ref_date - timedelta(days=1)
        while cand.weekday() >= 5:
            cand -= timedelta(days=1)
        return cand

    def get_next_trading_day(self, ref_date: date) -> date:
        idx = bisect_right(self._trading_dates, ref_date)
        if idx < len(self._trading_dates):
            return self._trading_dates[idx]
        cand = ref_date + timedelta(days=1)
        while cand.weekday() >= 5:
            cand += timedelta(days=1)
        return cand

    def add_trading_days(self, ref_date: date, n_days: int) -> date:
        if n_days == 0:
            return ref_date
        if n_days > 0:
            cur = ref_date
            for _ in range(n_days):
                cur = self.get_next_trading_day(cur)
            return cur
        cur = ref_date
        for _ in range(-n_days):
            cur = self.get_previous_trading_day(cur)
        return cur


@dataclass(frozen=True)
class Level1DailyRegime:
    """Causal Level-1 Benchmark Posture without requiring missing PIT Nifty 500 breadth."""

    session_date: date
    n50_posture: str
    n500_posture: str
    n50_ftd: str
    n500_ftd: str
    n50_dd25: int
    n500_dd25: int
    combined_l1_regime: str


@dataclass
class SetupDetectionRecord:
    """Distinct `(canonical_isin, base_id, strategy, year, month)` setup activity record."""

    canonical_isin: str
    symbol: str
    company_name: str
    strategy: str
    base_id: str
    first_detected_date: date
    year: int
    month: int
    is_young_ipo_path: bool
    chartink_passed_at_detect: bool = True
    chartink_failed_at_detect: Tuple[str, ...] = ()
    chartink_ever_passed: bool = True


@dataclass
class BreakoutSignalRecord:
    """Confirmed EOD breakout signal and downstream scoring/circuit audit outcome."""

    signal_id: str
    canonical_isin: str
    symbol: str
    company_name: str
    strategy: str
    setup_id: str
    base_id: str
    setup_detection_date: date
    breakout_date: date
    next_session_date: Optional[date]
    year: int
    month: int
    pivot_price: float
    entry_reference: float
    sim_entry_price: float
    initial_stop_loss: float
    risk_per_share: float
    signal_status: str  # BUY_ELIGIBLE | WATCHLIST_ONLY | REJECTED
    failed_gates: Tuple[str, ...]
    restricted_gates: Tuple[str, ...]
    circuit_band_kind: str
    circuit_observed_pct: Optional[float]
    level1_regime_at_breakout: str
    is_young_ipo_isolated_path: bool
    sector: str
    industry: str
    adto20_inr: float
    adapted_candidate: Optional[AdaptedCandidate]
    scored_candidate: Optional[ScoredCandidate]
    trade_execution_status: str = "PENDING_SIMULATION"
    exit_date: Optional[date] = None
    exit_price: Optional[float] = None
    trade_pnl: Optional[float] = None
    r_multiple: Optional[float] = None
    mfe_r: Optional[float] = None
    mae_r: Optional[float] = None
    hold_days: Optional[int] = None
    execution_classification: str = "NOT_EXECUTED"
    signal_mode: str = "POST_EOD_CONFIRMED"  # POST_EOD_CONFIRMED | PRE_BREAKOUT_STOP_LIMIT
    signal_decision_date: Optional[date] = None
    trigger_price: Optional[float] = None
    max_chase_limit: Optional[float] = None
    supply_regime: str = "UNKNOWN"
    high_overhead: Optional[float] = None
    ath_lifetime: Optional[float] = None
    atr14_at_signal: Optional[float] = None
    atr_pct_at_signal: Optional[float] = None
    chartink_passed: bool = True
    chartink_failed_conditions: Tuple[str, ...] = ()
    chartink_passed_groups: Tuple[str, ...] = ()
    chartink_deferred_conditions: Tuple[str, ...] = ()
    chartink_close_at_signal: Optional[float] = None
    chartink_ema20_at_signal: Optional[float] = None
    chartink_rsi14_at_signal: Optional[float] = None
    chartink_volume_at_signal: Optional[float] = None
    v7_passed: bool = True
    v7_failed_conditions: Tuple[str, ...] = ()
    v7_warnings: Tuple[str, ...] = ()
    v7_range_5d_pct: Optional[float] = None
    v7_range_10d_pct: Optional[float] = None
    v7_atr5_to_atr14: Optional[float] = None
    v7_min_ret_15d_pct: Optional[float] = None
    v7_max_bar_rng_15d_pct: Optional[float] = None
    v7_max_upper_wick_10d_pct: Optional[float] = None
    v7_rejection_candle_count_10d: Optional[int] = None
    v7_consolidation_high_10d: Optional[float] = None
    v7_breakout_proximity_pct: Optional[float] = None
    v7_initial_sl_pct: Optional[float] = None
    v7_circuit_downgrades_45d: Tuple[str, ...] = ()
    v7_wide_range_days_60d: int = 0
    v7_whipsaw_flips_60d: int = 0
    v7_avg_delivery_20d_pct: Optional[float] = None
    v7_operator_contributing_signals: Tuple[str, ...] = ()
    universe_passed: bool = True
    universe_exclusion_reason: Optional[str] = None
    v8_passed: bool = True
    v8_failed_conditions: Tuple[str, ...] = ()
    v9_uptrend_passed: bool = True
    v9_uptrend_failed_conditions: Tuple[str, ...] = ()
    v9_relaxed_adapted_candidate: Optional[AdaptedCandidate] = None


@dataclass
class SignalScanResult:
    """Complete deterministic signal & Level-1 regime scan across 2024-2026."""

    level1_regimes: Dict[date, Level1DailyRegime]
    setup_detections: List[SetupDetectionRecord]
    breakout_signals: List[BreakoutSignalRecord]
    circuit_audit_records: List[CircuitAuditMappingRecord]
    ca_blocked_evaluations: List[Dict[str, Any]]
    ipo_gate1_incompatibility_count: int
    working_adjusted_data_snapshots: Dict[str, pd.DataFrame] = field(default_factory=dict)
    early_breakout_signals: List[BreakoutSignalRecord] = field(default_factory=list)
    pre_breakout_armed_count: int = 0
    v7_early_breakout_signals: List[BreakoutSignalRecord] = field(default_factory=list)
    v7_pre_breakout_armed_count: int = 0


def _derive_combined_l1_regime(p50: BenchmarkPosture, p500: BenchmarkPosture) -> str:
    if p50 == BenchmarkPosture.DEFENSIVE_DISTRIBUTION or p500 == BenchmarkPosture.DEFENSIVE_DISTRIBUTION:
        return "L1_DEFENSIVE_DISTRIBUTION"
    if p50 == BenchmarkPosture.CORRECTION or p500 == BenchmarkPosture.CORRECTION:
        return "L1_CORRECTION"
    if p50 == BenchmarkPosture.RALLY_ATTEMPT or p500 == BenchmarkPosture.RALLY_ATTEMPT:
        return "L1_RALLY_ATTEMPT"
    if p50 == BenchmarkPosture.CONSTRUCTIVE_UPTREND and p500 == BenchmarkPosture.CONSTRUCTIVE_UPTREND:
        return "L1_CONSTRUCTIVE_UPTREND"
    if p50 in (BenchmarkPosture.PRESSURE, BenchmarkPosture.RALLY_ATTEMPT_STALE) or p500 in (
        BenchmarkPosture.PRESSURE,
        BenchmarkPosture.RALLY_ATTEMPT_STALE,
    ):
        return "L1_UNDER_PRESSURE"
    return "L1_OTHER"


def _precompute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    vol = df["Volume"].astype(float)
    turnover = df["Turnover"].astype(float) if "Turnover" in df.columns else (close * vol)
    prev_close = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    out["Close"] = close
    out["EMA20"] = close.ewm(span=20, adjust=False).mean()
    out["SMA20"] = close.rolling(20, min_periods=20).mean()
    out["SMA50"] = close.rolling(50, min_periods=50).mean()
    out["SMA200"] = close.rolling(200, min_periods=200).mean()
    out["ATR14"] = tr.rolling(14, min_periods=5).mean()
    out["SWING_LOW10"] = low.rolling(10, min_periods=1).min()
    out["ADV20_PREV"] = vol.rolling(20, min_periods=10).mean().shift(1)
    out["ADTO20_CR"] = (turnover / 10_000_000.0).rolling(20, min_periods=10).mean()
    return out


@dataclass
class _ForkScanContext:
    """Immutable read-only scan context shared across forked worker processes via CoW memory."""

    bundle: LoadedHistoricalBundle
    risk_config: RiskConfig
    earlier_entry_config: EarlierEntryConfig
    calendar: HistoricalFoundationCalendar
    weekly_agg: M7WeeklyAggregator
    all_dates: List[date]
    eval_dates: List[date]
    eval_start: date
    eval_end: date
    cycle_warmup_start: date
    week_end_dates: Set[date]
    bench_weekly_by_weekend: Dict[date, pd.DataFrame]
    b_slice_320_by_day: Dict[date, pd.DataFrame]
    b_base_320_by_day: Dict[date, pd.DataFrame]
    next_date_by_day: Dict[date, Optional[date]]
    eod_dt_by_day: Dict[date, datetime]
    level1_regimes: Dict[date, Level1DailyRegime]
    mature_capable_set: Set[str]
    young_ipo_set: Set[str]


_FORK_CTX: Optional[_ForkScanContext] = None


def _process_single_isin(
    isin: str,
    ctx: _ForkScanContext,
    *,
    cycle_mgr: CycleLifecycleManager,
    base_detector: BaseDetector,
    base_counter: BaseCounter,
    setup_mgr: SetupManager,
    tick_engine: TickSizeEngine,
    adapter: M5M6ToM7CandidateAdapter,
    circuit_proxy: InMemoryCircuitRepoProxy,
    circuit_adapter: HistoricalCircuitGateAdapter,
) -> Tuple[
    List[SetupDetectionRecord],
    List[BreakoutSignalRecord],
    List[BreakoutSignalRecord],
    List[CircuitAuditMappingRecord],
    List[Dict[str, Any]],
    int,
    int,
]:
    meta = ctx.bundle.securities[isin]
    raw_df = ctx.bundle.raw_bars_by_isin[isin]
    df_w = raw_df[["Open", "High", "Low", "Close", "Volume", "Turnover"]].copy()
    d_list: List[date] = [idx.date() for idx in df_w.index]
    date_pos_map: Dict[date, int] = {dt: i for i, dt in enumerate(d_list)}
    raw_closes: Dict[date, float] = dict(zip(d_list, map(float, raw_df["Close"].to_numpy())))
    syms_list: List[str] = [str(x).upper() for x in raw_df["Symbol"].tolist()]
    sers_list: List[str] = [str(x).upper() for x in raw_df["Series"].tolist()]

    # State rebuilt only when verified split/bonus ex_date modifies df_w
    df_date_only: pd.DataFrame
    closes_arr: np.ndarray
    highs_arr: np.ndarray
    vols_arr: np.ndarray
    pc_ema20: np.ndarray
    pc_sma50: np.ndarray
    pc_sma200: np.ndarray
    pc_atr14: np.ndarray
    pc_adto20_cr: np.ndarray
    ci_df: pd.DataFrame
    v7_df: pd.DataFrame
    weekly_agg_cache: Optional[Tuple[pd.DataFrame, List[date]]] = None

    def _rebuild_working_views() -> None:
        nonlocal df_date_only, closes_arr, highs_arr, vols_arr
        nonlocal pc_ema20, pc_sma50, pc_sma200, pc_atr14, pc_adto20_cr, ci_df, v7_df, weekly_agg_cache
        df_date_only = df_w.copy(deep=False)
        df_date_only.index = pd.Index(d_list)
        pc_df = _precompute_indicators(df_w)
        ci_df = compute_chartink_indicators(df_w)
        v7_df = compute_v7_indicators(df_w)
        closes_arr = df_w["Close"].to_numpy(dtype=float)
        highs_arr = df_w["High"].to_numpy(dtype=float)
        vols_arr = df_w["Volume"].to_numpy(dtype=float)
        pc_ema20 = pc_df["EMA20"].to_numpy(dtype=float)
        pc_sma50 = pc_df["SMA50"].to_numpy(dtype=float)
        pc_sma200 = pc_df["SMA200"].to_numpy(dtype=float)
        pc_atr14 = pc_df["ATR14"].to_numpy(dtype=float)
        pc_adto20_cr = pc_df["ADTO20_CR"].to_numpy(dtype=float)
        weekly_agg_cache = None

    def _get_weekly_df() -> Tuple[pd.DataFrame, List[date]]:
        nonlocal weekly_agg_cache
        if weekly_agg_cache is None:
            w_agg = ctx.weekly_agg.aggregate_from_daily(
                df_w,
                include_partial_week=False,
                as_of_datetime=datetime.combine(ctx.all_dates[-1], time(16, 0), tzinfo=IST),
            )
            weekly_agg_cache = (w_agg, [idx.date() for idx in w_agg.index])
        return weekly_agg_cache

    _rebuild_working_views()

    ca_by_ex_dt: Dict[date, List[CorporateActionEvent]] = {}
    for (ca_isin, ex_dt), evs in ctx.bundle.verified_ca_by_isin_date.items():
        if ca_isin == isin:
            ca_by_ex_dt[ex_dt] = evs

    blocking_dates_sorted = sorted(
        ex_dt for (b_isin, ex_dt) in ctx.bundle.blocking_ca_by_isin_date if b_isin == isin
    )
    active_blocking_ex: List[date] = []
    blk_ptr = 0

    is_mature = isin in ctx.mature_capable_set
    is_young_ipo = isin in ctx.young_ipo_set

    cyc_state: Optional[CycleState] = None
    prev_base_mature: Optional[BaseState] = None
    prev_base_ipo: Optional[BaseState] = None

    seen_setup_months: Dict[Tuple[int, int, str, str], SetupDetectionRecord] = {}
    first_setup_detect_date: Dict[str, date] = {}
    breakout_emitted_bases: Set[Tuple[str, bool]] = set()
    early_emitted_bases: Set[Tuple[str, bool]] = set()
    v7_early_emitted_bases: Set[Tuple[str, bool]] = set()

    # Stores causal D-1 armed pre-breakout setup snapshot per path:
    # (d_prev, pos_prev, setup_prev, base_prev, cyc_prev, listing_age_prev, adto_prev, detect_dt_prev, pivot_prev, trig_p, max_chase_p)
    armed_pre_breakout: Dict[bool, Tuple[Any, ...]] = {}
    v7_armed_pre_breakout: Dict[bool, Tuple[Any, ...]] = {}

    setup_detections: List[SetupDetectionRecord] = []
    breakout_signals: List[BreakoutSignalRecord] = []
    early_breakout_signals: List[BreakoutSignalRecord] = []
    v7_early_breakout_signals: List[BreakoutSignalRecord] = []
    circuit_audits: List[CircuitAuditMappingRecord] = []
    ca_blocked_evals: List[Dict[str, Any]] = []
    ipo_g1_fail_count = 0
    pre_breakout_armed_count = 0
    v7_pre_breakout_armed_count = 0

    def _score_and_build_signal(
        *,
        eval_pos: int,
        decision_date: date,
        breakout_date: date,
        exec_session_date: Optional[date],
        setup_res_in: SetupPatternResult,
        b_state_in: BaseState,
        cyc_in: CycleState,
        listing_age_in: int,
        adto_cr_in: float,
        detect_date_in: date,
        is_young_ipo_path: bool,
        signal_mode: str,
        override_trigger_price: Optional[float] = None,
        override_pivot_val: Optional[float] = None,
        max_chase_limit: Optional[float] = None,
    ) -> BreakoutSignalRecord:
        nonlocal ipo_g1_fail_count

        sym_dec = syms_list[eval_pos]
        ser_dec = sers_list[eval_pos]
        s_start_dec = max(0, eval_pos - 319)
        s_slice_dec = df_w.iloc[s_start_dec : eval_pos + 1]

        g10_res = circuit_adapter.evaluate_gate10_for_isin(
            isin,
            decision_date,
            series=ser_dec,
            symbol_override=sym_dec,
            enforce_circuit_replay=True,
        )
        raw_cb = circuit_proxy.get_circuit_band_record(isin, decision_date.isoformat(), series=ser_dec)
        circuit_audits.append(
            CircuitAuditMappingRecord(
                trade_date=decision_date.isoformat(),
                symbol=sym_dec,
                canonical_isin=isin,
                series=ser_dec,
                band_kind=g10_res.historical_band_kind,
                source_status=raw_cb.source_status if raw_cb else "MISSING_RECORD",
                reported_band_pct=raw_cb.band_pct if raw_cb else None,
                adapter_contract_pct=g10_res.contract.circuit_band_pct,
                no_band_policy=g10_res.no_band_policy,
                gate10_result=g10_res.gate_result.value,
                gate10_diagnostic=g10_res.diagnostic_code,
            )
        )

        closes = s_slice_dec["Close"].astype(float)
        vols = s_slice_dec["Volume"].astype(float)
        n_obs = len(s_slice_dec)
        curr_close = float(closes_arr[eval_pos])
        ath_lifetime = float(highs_arr[: eval_pos + 1].max())
        high_52w = float(highs_arr[max(0, eval_pos - 251) : eval_pos + 1].max())
        piv_val = float(PricingEngine.resolve_actionable_pivot(setup_res_in) or setup_res_in.pivot_price)
        high_oh: Optional[float] = None
        if piv_val < 0.98 * ath_lifetime:
            cand_oh = float(highs_arr[s_start_dec : eval_pos + 1].max())
            if cand_oh > piv_val:
                high_oh = cand_oh

        diffs = closes.diff()
        up_v = float(vols.tail(50)[diffs.tail(50) > 0].sum())
        dn_v = float(vols.tail(50)[diffs.tail(50) < 0].sum())
        ud_ratio = (up_v / dn_v) if dn_v > 0 else (2.0 if up_v > 0 else 1.0)
        s5 = float(vols.tail(5).mean())
        s20 = float(vols.tail(20).mean())
        vdry = (s5 / s20) if s20 > 0 else None

        b_slice_320 = ctx.b_slice_320_by_day[breakout_date]
        aligned_b = b_slice_320["Close"].reindex(s_slice_dec.index).ffill().dropna()
        c_idx = s_slice_dec.index.intersection(aligned_b.index)
        s_dict: Dict[int, float] = {}
        b_dict: Dict[int, float] = {}
        for h in (0, 21, 63, 126, 252):
            if len(c_idx) > h:
                tsh = c_idx[-(h + 1)]
                s_dict[h] = float(s_slice_dec.loc[tsh, "Close"])
                b_dict[h] = float(aligned_b.loc[tsh])
        if is_young_ipo_path and listing_age_in not in s_dict and len(c_idx) >= 2:
            s_dict[listing_age_in] = float(s_slice_dec.loc[c_idx[0], "Close"])
            b_dict[listing_age_in] = float(aligned_b.loc[c_idx[0]])

        prior_gain = None
        if n_obs >= 150 and float(closes_arr[eval_pos - 149]) > 0:
            prior_gain = ((curr_close - float(closes_arr[eval_pos - 149])) / float(closes_arr[eval_pos - 149])) * 100.0

        s50_raw = pc_sma50[eval_pos]
        s200_raw = pc_sma200[eval_pos]
        e20_raw = pc_ema20[eval_pos]
        atr_raw = pc_atr14[eval_pos]
        sma50_v = float(s50_raw) if not np.isnan(s50_raw) else None
        sma200_v = float(s200_raw) if not np.isnan(s200_raw) else None
        ema20_v = float(e20_raw) if not np.isnan(e20_raw) else None
        atr14_v = float(atr_raw) if not np.isnan(atr_raw) else None
        atr_pct_v = round((atr14_v / curr_close) * 100.0, 4) if (atr14_v and curr_close > 0) else None

        scored = ScoringEngine.evaluate_candidate(
            symbol=sym_dec,
            eval_date=decision_date,
            setup=setup_res_in,
            base_geometry=b_state_in.geometry,
            ath_lifetime=ath_lifetime,
            high_52w=high_52w,
            high_overhead=high_oh,
            close_price=curr_close,
            base_lifecycle_state=b_state_in.lifecycle_state,
            base_stage=b_state_in.base_stage,
            is_base_on_base=b_state_in.is_base_on_base,
            near_escalation=b_state_in.near_escalation,
            cycle_phase=cyc_in.phase,
            cycle_reset_status=cyc_in.reset_status,
            cycle_confidence=cyc_in.confidence,
            stock_closes=s_dict,
            benchmark_closes=b_dict,
            calendar_listing_age=listing_age_in,
            n_observations=n_obs,
            up_down_ratio=ud_ratio,
            dry_up_ratio=vdry,
            n_up_down_bars=min(50, n_obs),
            n_dry_up_bars=min(20, n_obs),
            prior_trend_gain_pct=prior_gain,
            n_prior_trend_bars=min(150, n_obs),
            ema20=ema20_v,
            sma50=sma50_v,
            sma200=sma200_v,
            slope50="RISING" if (sma50_v and sma200_v and sma50_v > sma200_v) else "FLATTENING",
            slope200="RISING" if (sma200_v and curr_close > sma200_v) else "FLATTENING",
            n_obs_ma=n_obs,
            adto_cr=adto_cr_in,
            n_volume_bars=min(20, n_obs),
            circuit_contract=g10_res.contract,
            is_replay=True,
            enforce_circuit_replay=True,
        )

        failed = tuple(
            f"G{g.gate_number}:{g.diagnostic}"
            for g in scored.eligibility.gates
            if g.result == GateResult.FAILED
        )
        restricted = tuple(
            f"G{g.gate_number}:{g.diagnostic}"
            for g in scored.eligibility.gates
            if g.result == GateResult.RESTRICTED
        )

        if is_young_ipo_path and any(f.startswith("G1:") for f in failed):
            ipo_g1_fail_count += 1

        raw_closes_dec = {dt: pv for dt, pv in raw_closes.items() if dt <= decision_date}
        adapted_cand: Optional[AdaptedCandidate] = None
        if scored.eligibility.status == EligibilityStatus.BUY_ELIGIBLE and exec_session_date is not None:
            adapted_cand, _ = adapter.adapt_candidate(
                candidate=scored,
                next_session_date=exec_session_date,
                unadjusted_closes=raw_closes_dec,
                sector="General",
                industry="General",
                adto_20=adto_cr_in * 10_000_000.0,
                ipo_listing_date=meta.listing_date,
            )
            if adapted_cand is not None:
                if signal_mode == "PRE_BREAKOUT_STOP_LIMIT" and override_trigger_price is not None and max_chase_limit is not None:
                    tick_exec = adapted_cand.tick_size
                    s_init_r = adapted_cand.stop_loss
                    trig_r = round_to_tick_up(override_trigger_price, tick_exec)
                    chase_r = max(trig_r, round_to_tick_up(max_chase_limit, tick_exec))
                    if s_init_r < trig_r:
                        adapted_cand = AdaptedCandidate(
                            original_candidate=adapted_cand.original_candidate,
                            symbol=isin,
                            setup_id=adapted_cand.setup_id,
                            order_class=OrderClass.CLASS_A_STOP_LIMIT,
                            order_type=OrderType.BUY_MARKETABLE_LIMIT,
                            tick_size=tick_exec,
                            trigger_price=trig_r,
                            sim_entry=chase_r,
                            stop_loss=s_init_r,
                            risk_pct=round(((chase_r - s_init_r) / chase_r) * 100.0, 2),
                            net_score=adapted_cand.net_score,
                            sort_key=adapted_cand.sort_key,
                            sector=adapted_cand.sector,
                            industry=adapted_cand.industry,
                            adto_20=adapted_cand.adto_20,
                            circuit_band_pct=adapted_cand.circuit_band_pct,
                            base_stage=adapted_cand.base_stage,
                            quality_tier=adapted_cand.quality_tier,
                            pattern_type=adapted_cand.pattern_type,
                            eligibility=adapted_cand.eligibility,
                            is_exceptional=adapted_cand.is_exceptional,
                        )
                    else:
                        adapted_cand = None
                else:
                    adapted_cand = AdaptedCandidate(
                        original_candidate=adapted_cand.original_candidate,
                        symbol=isin,
                        setup_id=adapted_cand.setup_id,
                        order_class=adapted_cand.order_class,
                        order_type=adapted_cand.order_type,
                        tick_size=adapted_cand.tick_size,
                        trigger_price=adapted_cand.trigger_price,
                        sim_entry=adapted_cand.sim_entry,
                        stop_loss=adapted_cand.stop_loss,
                        risk_pct=adapted_cand.risk_pct,
                        net_score=adapted_cand.net_score,
                        sort_key=adapted_cand.sort_key,
                        sector=adapted_cand.sector,
                        industry=adapted_cand.industry,
                        adto_20=adapted_cand.adto_20,
                        circuit_band_pct=adapted_cand.circuit_band_pct,
                        base_stage=adapted_cand.base_stage,
                        quality_tier=adapted_cand.quality_tier,
                        pattern_type=adapted_cand.pattern_type,
                        eligibility=adapted_cand.eligibility,
                        is_exceptional=adapted_cand.is_exceptional,
                    )

        # V9 isolated research-layer candidate admission for Uptrends when M5 failed ONLY on G6/G7 (SL<=18%)
        v9_relaxed_cand: Optional[AdaptedCandidate] = None
        if (
            adapted_cand is None
            and exec_session_date is not None
            and is_m5_failure_only_g6_g7(failed, restricted)
            and scored.pricing.stop_loss > 0.0
        ):
            ref_p9 = tick_engine.resolve_reference_price(
                session_date=exec_session_date,
                unadjusted_closes=raw_closes_dec,
                ipo_listing_date=meta.listing_date,
            )
            if ref_p9 is None:
                ref_p9 = float(scored.pricing.entry_ref)
            tick9 = tick_engine.get_tick_size(session_date=exec_session_date, ref_price=ref_p9)
            lc_v9 = (
                scored.setup.lifecycle_state.value
                if hasattr(scored.setup.lifecycle_state, "value")
                else str(scored.setup.lifecycle_state)
            )
            if signal_mode == "PRE_BREAKOUT_STOP_LIMIT" and override_trigger_price is not None and max_chase_limit is not None:
                oc9, ot9 = OrderClass.CLASS_A_STOP_LIMIT, OrderType.BUY_MARKETABLE_LIMIT
                raw_t9 = float(override_trigger_price)
                raw_l9 = float(max_chase_limit)
            elif lc_v9 in (SetupLifecycleState.CONFIRMED.value, "CONFIRMED_BREAKOUT"):
                oc9, ot9 = OrderClass.CLASS_B_BUY_LIMIT, OrderType.BUY_LIMIT
                raw_t9 = float(scored.pricing.entry_ref)
                raw_l9 = float(scored.pricing.sim_entry)
            else:
                oc9, ot9 = OrderClass.CLASS_A_STOP_LIMIT, OrderType.BUY_MARKETABLE_LIMIT
                raw_t9 = float(scored.pricing.entry_ref)
                raw_l9 = max(float(scored.pricing.sim_entry), raw_t9 * 1.0020)
            try:
                s9, t9, l9 = tick_engine.round_and_validate_order_prices(
                    stop_raw=float(scored.pricing.stop_loss),
                    trigger_raw=raw_t9,
                    limit_raw=raw_l9,
                    tick=tick9,
                )
                rk9 = ((l9 - s9) / l9) * 100.0 if l9 > 0 else 999.0
                if rk9 <= 18.0:
                    cb9 = 20.0
                    g10_obj = next((g for g in getattr(scored.eligibility, "gates", []) if getattr(g, "gate_number", 0) == 10), None)
                    if g10_obj is not None and isinstance(getattr(g10_obj, "observed_value", None), (int, float)):
                        cb9 = float(g10_obj.observed_value)
                    v9_relaxed_cand = AdaptedCandidate(
                        original_candidate=scored,
                        symbol=isin,
                        setup_id=scored.setup.setup_id,
                        order_class=oc9,
                        order_type=ot9,
                        tick_size=tick9,
                        trigger_price=t9,
                        sim_entry=l9,
                        stop_loss=s9,
                        risk_pct=round(rk9, 2),
                        net_score=scored.score.net_score,
                        sort_key=scored.sort_key,
                        sector="General",
                        industry="General",
                        adto_20=adto_cr_in * 10_000_000.0,
                        circuit_band_pct=cb9,
                        base_stage=getattr(scored.setup, "cycle_number", 1),
                        quality_tier=scored.setup.quality_tier,
                        pattern_type=scored.setup.archetype,
                        eligibility=scored.eligibility,
                        is_exceptional=bool(getattr(scored.setup.quality_tier, "value", scored.setup.quality_tier) == "EXCEPTIONAL"),
                    )
            except InvalidPostRoundingHierarchyError:
                v9_relaxed_cand = None

        strat_lbl = (
            setup_res_in.archetype.value
            if hasattr(setup_res_in.archetype, "value")
            else str(setup_res_in.archetype)
        )
        ci_sig = ChartinkQualityEvaluator.evaluate_df_at(ci_df, eval_pos, strat_lbl)
        if signal_mode == "PRE_BREAKOUT_STOP_LIMIT" and override_trigger_price is not None:
            entry_ref = override_trigger_price
            tick_f = adapted_cand.tick_size if adapted_cand else 0.05
            sim_entry = round_to_tick_up(
                override_trigger_price * (1.0 + ctx.earlier_entry_config.conservative_fill_slippage_pct / 100.0),
                tick_f,
            )
            if max_chase_limit is not None:
                sim_entry = min(sim_entry, max_chase_limit)
            stop_loss = float(adapted_cand.stop_loss if adapted_cand else scored.pricing.stop_loss)
        else:
            entry_ref = float(scored.pricing.entry_ref)
            sim_entry = float(adapted_cand.sim_entry if adapted_cand else scored.pricing.sim_entry)
            stop_loss = float(adapted_cand.stop_loss if adapted_cand else scored.pricing.stop_loss)

        risk_sh = round(max(0.0, sim_entry - stop_loss), 4)
        l1_label = ctx.level1_regimes[breakout_date].combined_l1_regime
        prefix = "EARLY" if signal_mode == "PRE_BREAKOUT_STOP_LIMIT" else "BO"
        v7_eval_pos = eval_pos if signal_mode == "PRE_BREAKOUT_STOP_LIMIT" else max(0, eval_pos - 1)
        v7_res = V7QualityEvaluator.evaluate_at(
            v7_df,
            d_list,
            v7_eval_pos,
            sim_entry_price=sim_entry,
            initial_stop_loss=stop_loss,
            band_downgrades=ctx.bundle.band_downgrades_by_isin.get(isin, ()),
            delivery_by_date=ctx.bundle.delivery_pct_by_isin.get(isin),
        )
        v8_res = V8QualityEvaluator.evaluate_at(
            v7_df,
            d_list,
            v7_eval_pos,
        )
        v9_up_res = evaluate_v9_uptrend_relaxed(
            v7_df,
            d_list,
            v7_eval_pos,
        )
        effective_pivot = float(override_pivot_val) if override_pivot_val is not None else piv_val

        return BreakoutSignalRecord(
            signal_id=f"{prefix}_{strat_lbl}_{isin}_{breakout_date.strftime('%Y%m%d')}",
            canonical_isin=isin,
            symbol=syms_list[eval_pos] if signal_mode == "POST_EOD_CONFIRMED" else syms_list[min(eval_pos + 1, len(syms_list) - 1)],
            company_name=meta.company_name,
            strategy=strat_lbl,
            setup_id=setup_res_in.setup_id,
            base_id=b_state_in.base_id,
            setup_detection_date=detect_date_in,
            breakout_date=breakout_date,
            next_session_date=exec_session_date,
            year=breakout_date.year,
            month=breakout_date.month,
            pivot_price=round(effective_pivot, 4),
            entry_reference=round(entry_ref, 4),
            sim_entry_price=round(sim_entry, 4),
            initial_stop_loss=round(stop_loss, 4),
            risk_per_share=risk_sh,
            signal_status=scored.eligibility.status.value,
            failed_gates=failed,
            restricted_gates=restricted,
            circuit_band_kind=g10_res.historical_band_kind,
            circuit_observed_pct=(
                raw_cb.band_pct
                if (raw_cb is not None and raw_cb.band_kind == CircuitBandKind.FIXED_BAND)
                else None
            ),
            level1_regime_at_breakout=l1_label,
            is_young_ipo_isolated_path=is_young_ipo_path,
            sector="General",
            industry="General",
            adto20_inr=round(adto_cr_in * 10_000_000.0, 2),
            adapted_candidate=adapted_cand,
            scored_candidate=scored,
            trade_execution_status=(
                "ELIGIBLE_AWAITING_SIM"
                if adapted_cand is not None
                else f"NOT_SUBMITTED_{scored.eligibility.status.value}"
            ),
            signal_mode=signal_mode,
            signal_decision_date=decision_date,
            trigger_price=round(override_trigger_price if override_trigger_price is not None else entry_ref, 4),
            max_chase_limit=round(max_chase_limit, 4) if max_chase_limit is not None else None,
            supply_regime=scored.pricing.supply_regime.value,
            high_overhead=scored.pricing.high_overhead,
            ath_lifetime=scored.pricing.ath_lifetime,
            atr14_at_signal=round(atr14_v, 4) if atr14_v is not None else None,
            atr_pct_at_signal=atr_pct_v,
            chartink_passed=ci_sig.passed,
            chartink_failed_conditions=ci_sig.failed_conditions,
            chartink_passed_groups=ci_sig.passed_common_groups,
            chartink_deferred_conditions=ci_sig.deferred_conditions,
            chartink_close_at_signal=ci_sig.close_at_signal,
            chartink_ema20_at_signal=ci_sig.ema20_at_signal,
            chartink_rsi14_at_signal=ci_sig.rsi14_at_signal,
            chartink_volume_at_signal=ci_sig.volume_at_signal,
            v7_passed=v7_res.passed,
            v7_failed_conditions=v7_res.failed_conditions,
            v7_warnings=v7_res.warnings,
            v7_range_5d_pct=v7_res.range_5d_pct,
            v7_range_10d_pct=v7_res.range_10d_pct,
            v7_atr5_to_atr14=v7_res.atr5_to_atr14,
            v7_min_ret_15d_pct=v7_res.min_ret_15d_pct,
            v7_max_bar_rng_15d_pct=v7_res.max_bar_rng_15d_pct,
            v7_max_upper_wick_10d_pct=v7_res.max_upper_wick_near_high_10d_pct,
            v7_rejection_candle_count_10d=v7_res.rejection_candle_count_10d,
            v7_consolidation_high_10d=v7_res.consolidation_high_10d,
            v7_breakout_proximity_pct=v7_res.breakout_proximity_pct,
            v7_initial_sl_pct=v7_res.initial_sl_pct,
            v7_circuit_downgrades_45d=v7_res.circuit_downgrades_45d,
            v7_wide_range_days_60d=v7_res.wide_range_days_60d,
            v7_whipsaw_flips_60d=v7_res.whipsaw_flips_60d,
            v7_avg_delivery_20d_pct=v7_res.avg_delivery_20d_pct,
            v7_operator_contributing_signals=v7_res.operator_contributing_signals,
            v8_passed=v8_res.passed,
            v8_failed_conditions=v8_res.failed_conditions,
            v9_uptrend_passed=v9_up_res.passed,
            v9_uptrend_failed_conditions=v9_up_res.failed_conditions,
            v9_relaxed_adapted_candidate=v9_relaxed_cand,
        )

    def _eval_one_path(pos: int, d: date, eod_dt: datetime, is_young_ipo_path: bool) -> None:
        nonlocal prev_base_mature, prev_base_ipo, pre_breakout_armed_count, v7_pre_breakout_armed_count

        sym_at_date = syms_list[pos]
        slice_start = max(0, pos - 319)
        first_slice_dt = d_list[slice_start]

        if active_blocking_ex:
            for blk_dt in active_blocking_ex:
                if first_slice_dt <= blk_dt <= d:
                    armed_pre_breakout.pop(is_young_ipo_path, None)
                    v7_armed_pre_breakout.pop(is_young_ipo_path, None)
                    ca_blocked_evals.append(
                        {
                            "date": d.isoformat(),
                            "canonical_isin": isin,
                            "symbol": sym_at_date,
                            "blocking_ex_date": blk_dt.isoformat(),
                            "path": "IPO_ISOLATED" if is_young_ipo_path else "MATURE",
                        }
                    )
                    return

        # 0) Check any causal D-1 armed pre-breakout stop-limit order against today's High
        armed = armed_pre_breakout.pop(is_young_ipo_path, None)
        if armed is not None:
            (
                d_prev,
                pos_prev,
                setup_prev,
                base_prev,
                cyc_prev,
                listing_age_prev,
                adto_prev,
                detect_dt_prev,
                _piv_prev,
                trig_p,
                max_chase_p,
            ) = armed
            early_key = (base_prev.base_id, is_young_ipo_path)
            if early_key not in early_emitted_bases and float(highs_arr[pos]) >= trig_p:
                early_emitted_bases.add(early_key)
                early_sig = _score_and_build_signal(
                    eval_pos=pos_prev,
                    decision_date=d_prev,
                    breakout_date=d,
                    exec_session_date=d,
                    setup_res_in=setup_prev,
                    b_state_in=base_prev,
                    cyc_in=cyc_prev,
                    listing_age_in=listing_age_prev,
                    adto_cr_in=adto_prev,
                    detect_date_in=detect_dt_prev,
                    is_young_ipo_path=is_young_ipo_path,
                    signal_mode="PRE_BREAKOUT_STOP_LIMIT",
                    override_trigger_price=trig_p,
                    max_chase_limit=max_chase_p,
                )
                early_breakout_signals.append(early_sig)

        # 0b) Check V7 causal D-1 armed pre-breakout (anchored above preceding 10d consolidation high)
        v7_armed = v7_armed_pre_breakout.pop(is_young_ipo_path, None)
        if v7_armed is not None:
            (
                v7_d_prev,
                v7_pos_prev,
                v7_setup_prev,
                v7_base_prev,
                v7_cyc_prev,
                v7_listing_age_prev,
                v7_adto_prev,
                v7_detect_dt_prev,
                v7_piv_prev,
                v7_trig_p,
                v7_max_chase_p,
            ) = v7_armed
            v7_early_key = (v7_base_prev.base_id, is_young_ipo_path)
            if v7_early_key not in v7_early_emitted_bases and float(highs_arr[pos]) >= v7_trig_p:
                v7_early_emitted_bases.add(v7_early_key)
                v7_early_sig = _score_and_build_signal(
                    eval_pos=v7_pos_prev,
                    decision_date=v7_d_prev,
                    breakout_date=d,
                    exec_session_date=d,
                    setup_res_in=v7_setup_prev,
                    b_state_in=v7_base_prev,
                    cyc_in=v7_cyc_prev,
                    listing_age_in=v7_listing_age_prev,
                    adto_cr_in=v7_adto_prev,
                    detect_date_in=v7_detect_dt_prev,
                    is_young_ipo_path=is_young_ipo_path,
                    signal_mode="PRE_BREAKOUT_STOP_LIMIT",
                    override_trigger_price=v7_trig_p,
                    override_pivot_val=v7_piv_prev,
                    max_chase_limit=v7_max_chase_p,
                )
                v7_early_breakout_signals.append(v7_early_sig)

        adto_v = pc_adto20_cr[pos]
        adto_cr = float(adto_v) if not np.isnan(adto_v) else 0.0
        if adto_cr < 0.75:
            return

        if is_young_ipo_path:
            n_since_listing = pos + 1
            listing_age = n_since_listing
            cyc = CycleState(
                symbol=sym_at_date,
                as_of_date=d,
                phase=CyclePhase.UNKNOWN,
                confidence=0.0,
                is_confirmed=False,
                data_sufficiency=DataSufficiency.INSUFFICIENT,
                cycle_number=1,
                reset_status=CycleResetStatus.ACTIVE,
            )
            prev_base = prev_base_ipo
        else:
            listing_age = max(300, pos + 1)
            cyc = cyc_state
            if cyc is None or cyc.phase != CyclePhase.MARKUP or adto_cr < 2.00:
                return
            prev_base = prev_base_mature

        if prev_base is not None:
            if prev_base.lifecycle_state in (BaseLifecycleState.FAILED, BaseLifecycleState.INVALIDATED):
                prev_base = None
            elif prev_base.lifecycle_state == BaseLifecycleState.CONFIRMED_BREAKOUT:
                bo_d = prev_base.breakout_date or prev_base.as_of_date
                if (d - bo_d).days > 14:
                    prev_base = None

        c_stage = base_counter.evaluate_advance_and_stage(
            isin, float(highs_arr[max(slice_start, pos - 59) : pos + 1].max()), cyc.cycle_number
        )[0]
        s_base = df_date_only.iloc[slice_start : pos + 1]
        b_base = ctx.b_base_320_by_day[d]

        b_state = base_detector.evaluate_base(
            symbol=sym_at_date,
            daily_df=s_base,
            eval_dt=eod_dt,
            prev_state=prev_base,
            benchmark_df=b_base,
            active_cycle_number=cyc.cycle_number,
            base_stage=c_stage,
        )
        if is_young_ipo_path:
            prev_base_ipo = b_state
        else:
            prev_base_mature = b_state

        if b_state is None or b_state.lifecycle_state in (
            BaseLifecycleState.FAILED,
            BaseLifecycleState.INVALIDATED,
        ):
            return

        s_slice = df_w.iloc[slice_start : pos + 1]
        setup_res, _ = setup_mgr.evaluate_symbol_eod(
            symbol=sym_at_date,
            df=s_slice,
            base_state=b_state,
            eval_dt=eod_dt,
            cycle_number=cyc.cycle_number,
            rs_slope_norm=cyc.metrics.rs_slope if cyc.metrics else None,
        )
        if setup_res is None or not setup_res.is_valid:
            return

        strat_name = (
            setup_res.archetype.value
            if hasattr(setup_res.archetype, "value")
            else str(setup_res.archetype)
        )
        if is_young_ipo_path and strat_name != SetupPatternType.IPO_BASE.value:
            return
        if not is_young_ipo_path and strat_name == SetupPatternType.IPO_BASE.value:
            return

        if b_state.base_id not in first_setup_detect_date:
            first_setup_detect_date[b_state.base_id] = d
        ci_det = ChartinkQualityEvaluator.evaluate_df_at(ci_df, pos, strat_name)
        month_setup_key = (d.year, d.month, strat_name, b_state.base_id)
        if month_setup_key not in seen_setup_months:
            rec_sd = SetupDetectionRecord(
                canonical_isin=isin,
                symbol=sym_at_date,
                company_name=meta.company_name,
                strategy=strat_name,
                base_id=b_state.base_id,
                first_detected_date=first_setup_detect_date[b_state.base_id],
                year=d.year,
                month=d.month,
                is_young_ipo_path=is_young_ipo_path,
                chartink_passed_at_detect=ci_det.passed,
                chartink_failed_at_detect=ci_det.failed_conditions,
                chartink_ever_passed=ci_det.passed,
            )
            seen_setup_months[month_setup_key] = rec_sd
            setup_detections.append(rec_sd)
        elif ci_det.passed and not seen_setup_months[month_setup_key].chartink_ever_passed:
            seen_setup_months[month_setup_key].chartink_ever_passed = True

        if setup_res.lifecycle_state == SetupLifecycleState.CONFIRMED and setup_res.breakout_date == d:
            bo_dedup_key = (b_state.base_id, is_young_ipo_path)
            if bo_dedup_key not in breakout_emitted_bases:
                breakout_emitted_bases.add(bo_dedup_key)
                piv_bo = float(PricingEngine.resolve_actionable_pivot(setup_res) or setup_res.pivot_price)
                tick_bo = tick_engine.get_tick_size(ctx.next_date_by_day[d] or d, float(closes_arr[pos]))
                max_chase_bo = round_to_tick_up(
                    piv_bo * (1.0 + ctx.earlier_entry_config.max_chase_pct / 100.0), tick_bo
                )
                breakout_signals.append(
                    _score_and_build_signal(
                        eval_pos=pos,
                        decision_date=d,
                        breakout_date=d,
                        exec_session_date=ctx.next_date_by_day[d],
                        setup_res_in=setup_res,
                        b_state_in=b_state,
                        cyc_in=cyc,
                        listing_age_in=listing_age,
                        adto_cr_in=adto_cr,
                        detect_date_in=first_setup_detect_date[b_state.base_id],
                        is_young_ipo_path=is_young_ipo_path,
                        signal_mode="POST_EOD_CONFIRMED",
                        override_trigger_price=None,
                        max_chase_limit=max_chase_bo,
                    )
                )
        elif (
            setup_res.lifecycle_state in (SetupLifecycleState.FORMING, SetupLifecycleState.NEAR_TRIGGER)
            and ctx.next_date_by_day[d] is not None
        ):
            piv_pre = PricingEngine.resolve_actionable_pivot(setup_res)
            curr_c = float(closes_arr[pos])
            e_cfg = ctx.earlier_entry_config
            if piv_pre is not None and piv_pre > 0:
                next_sess = ctx.next_date_by_day[d]
                assert next_sess is not None
                tick_pre = tick_engine.get_tick_size(next_sess, curr_c)
                min_c = piv_pre * (1.0 - e_cfg.min_pre_breakout_proximity_pct / 100.0)
                trig_pre = round_to_tick_up(piv_pre * (1.0 + e_cfg.trigger_buffer_pct / 100.0), tick_pre)
                chase_pre = round_to_tick_up(piv_pre * (1.0 + e_cfg.max_chase_pct / 100.0), tick_pre)
                if (b_state.base_id, is_young_ipo_path) not in early_emitted_bases and min_c <= curr_c < trig_pre:
                    armed_pre_breakout[is_young_ipo_path] = (
                        d,
                        pos,
                        setup_res,
                        b_state,
                        cyc,
                        listing_age,
                        adto_cr,
                        first_setup_detect_date[b_state.base_id],
                        piv_pre,
                        trig_pre,
                        chase_pre,
                    )
                    pre_breakout_armed_count += 1

                max10_val = float(v7_df["MAX10_H"].iloc[pos]) if pd.notna(v7_df["MAX10_H"].iloc[pos]) else 0.0
                piv_v7 = max(float(piv_pre), max10_val)
                trig_v7 = round_to_tick_up(piv_v7 * (1.0 + e_cfg.trigger_buffer_pct / 100.0), tick_pre)
                chase_v7 = round_to_tick_up(piv_v7 * (1.0 + e_cfg.max_chase_pct / 100.0), tick_pre)
                min_c_v7 = piv_v7 * (1.0 - e_cfg.min_pre_breakout_proximity_pct / 100.0)
                if (b_state.base_id, is_young_ipo_path) not in v7_early_emitted_bases and min_c_v7 <= curr_c < trig_v7:
                    v7_armed_pre_breakout[is_young_ipo_path] = (
                        d,
                        pos,
                        setup_res,
                        b_state,
                        cyc,
                        listing_age,
                        adto_cr,
                        first_setup_detect_date[b_state.base_id],
                        piv_v7,
                        trig_v7,
                        chase_v7,
                    )
                    v7_pre_breakout_armed_count += 1

    for d in ctx.all_dates:
        if d > ctx.eval_end:
            break

        evs_today = ca_by_ex_dt.get(d)
        if evs_today:
            ca_changed = False
            for ev in evs_today:
                if ev.action_type in (
                    CorporateActionType.SPLIT,
                    CorporateActionType.BONUS,
                    CorporateActionType.REVERSE_SPLIT,
                ):
                    df_w = PITCorporateActionAdjuster.apply_ex_date_adjustment(df_w, d, ev.multiplier)
                    ca_changed = True
            if ca_changed:
                _rebuild_working_views()

        while blk_ptr < len(blocking_dates_sorted) and blocking_dates_sorted[blk_ptr] <= d:
            active_blocking_ex.append(blocking_dates_sorted[blk_ptr])
            blk_ptr += 1

        if is_mature and d in ctx.week_end_dates and d >= ctx.cycle_warmup_start:
            pos_w = date_pos_map.get(d)
            if pos_w is not None and pos_w + 1 >= 150:
                wb = ctx.bench_weekly_by_weekend.get(d)
                if wb is not None and len(wb) >= 34:
                    w_full, w_dates = _get_weekly_df()
                    ws = w_full.iloc[: bisect_right(w_dates, d)]
                    if len(ws) >= 34:
                        m = compute_all_metrics(ws, wb)
                        cyc_state = cycle_mgr.step(isin, m, prev_state=cyc_state)

        if d >= ctx.eval_start:
            pos = date_pos_map.get(d)
            if pos is not None:
                eod_dt = ctx.eod_dt_by_day[d]
                if is_mature and pos + 1 >= 150:
                    _eval_one_path(pos, d, eod_dt, False)
                if is_young_ipo and 15 <= (pos + 1) <= 150:
                    _eval_one_path(pos, d, eod_dt, True)

    return (
        setup_detections,
        breakout_signals,
        early_breakout_signals,
        v7_early_breakout_signals,
        circuit_audits,
        ca_blocked_evals,
        ipo_g1_fail_count,
        pre_breakout_armed_count,
        v7_pre_breakout_armed_count,
    )


def _scan_isin_chunk(
    isins: List[str],
    ctx: Optional[_ForkScanContext] = None,
) -> Tuple[
    List[SetupDetectionRecord],
    List[BreakoutSignalRecord],
    List[BreakoutSignalRecord],
    List[BreakoutSignalRecord],
    List[CircuitAuditMappingRecord],
    List[Dict[str, Any]],
    int,
    int,
    int,
    int,
]:
    active_ctx = ctx if ctx is not None else _FORK_CTX
    assert active_ctx is not None
    cycle_mgr = CycleLifecycleManager()
    base_detector = BaseDetector(calendar=active_ctx.calendar)
    base_counter = BaseCounter(cycle_lifecycle=cycle_mgr)
    setup_mgr = SetupManager(calendar=active_ctx.calendar)
    tick_engine = TickSizeEngine(calendar=active_ctx.calendar)
    adapter = M5M6ToM7CandidateAdapter(tick_engine)
    circuit_proxy = InMemoryCircuitRepoProxy(active_ctx.bundle.circuit_lookup)
    circuit_adapter = HistoricalCircuitGateAdapter(
        circuit_proxy,  # type: ignore[arg-type]
        no_band_policy=MAPPED_NO_BAND_100PCT,
    )

    out_setups: List[SetupDetectionRecord] = []
    out_bos: List[BreakoutSignalRecord] = []
    out_early_bos: List[BreakoutSignalRecord] = []
    out_v7_early_bos: List[BreakoutSignalRecord] = []
    out_audits: List[CircuitAuditMappingRecord] = []
    out_blocked: List[Dict[str, Any]] = []
    ipo_g1 = 0
    armed_cnt = 0
    v7_armed_cnt = 0
    for isin in isins:
        s, b, eb, v7_eb, a, blk, g1, ac, v7_ac = _process_single_isin(
            isin,
            active_ctx,
            cycle_mgr=cycle_mgr,
            base_detector=base_detector,
            base_counter=base_counter,
            setup_mgr=setup_mgr,
            tick_engine=tick_engine,
            adapter=adapter,
            circuit_proxy=circuit_proxy,
            circuit_adapter=circuit_adapter,
        )
        out_setups.extend(s)
        out_bos.extend(b)
        out_early_bos.extend(eb)
        out_v7_early_bos.extend(v7_eb)
        out_audits.extend(a)
        out_blocked.extend(blk)
        ipo_g1 += g1
        armed_cnt += ac
        v7_armed_cnt += v7_ac
    return out_setups, out_bos, out_early_bos, out_v7_early_bos, out_audits, out_blocked, ipo_g1, armed_cnt, v7_armed_cnt, len(isins)


class CausalSignalScanner:
    """
    Runs forward-causal M2 -> M3 -> M4 -> M5 -> Historical Gate 10 across `2024-01-01..2026-12-08`.
    Produces deterministic setups, confirmed EOD breakouts, causal pre-breakout stop-limit candidates,
    and Level-1 benchmark posture labels.
    """

    def __init__(
        self,
        bundle: LoadedHistoricalBundle,
        *,
        risk_config: RiskConfig = DEFAULT_RISK_CONFIG,
        earlier_entry_config: EarlierEntryConfig = EarlierEntryConfig(),
    ) -> None:
        self.bundle = bundle
        self.risk_config = risk_config
        self.earlier_entry_config = earlier_entry_config
        self.calendar = HistoricalFoundationCalendar(bundle.all_trading_dates)
        self.weekly_agg = M7WeeklyAggregator(calendar=self.calendar)
        self.tick_engine = TickSizeEngine(calendar=self.calendar)
        self.adapter = M5M6ToM7CandidateAdapter(self.tick_engine)
        self.circuit_proxy = InMemoryCircuitRepoProxy(bundle.circuit_lookup)
        self.circuit_adapter = HistoricalCircuitGateAdapter(
            self.circuit_proxy,  # type: ignore[arg-type]
            no_band_policy=MAPPED_NO_BAND_100PCT,
        )

    def scan(
        self,
        *,
        eval_start: date = date(2024, 1, 1),
        eval_end: date = date(2026, 12, 8),
        progress_every: int = 100,
        max_workers: Optional[int] = None,
        allowed_isins: Optional[Set[str]] = None,
    ) -> SignalScanResult:
        global _FORK_CTX
        b50_df = self.bundle.benchmark_n50
        b500_df = self.bundle.benchmark_n500
        all_dates = self.bundle.all_trading_dates
        eval_dates = [d for d in all_dates if eval_start <= d <= eval_end]

        bench_weekly_full = self.weekly_agg.aggregate_from_daily(
            b500_df, include_partial_week=False, as_of_datetime=datetime.combine(all_dates[-1], time(16, 0), tzinfo=IST)
        )
        bench_weekly_dates = [idx.date() for idx in bench_weekly_full.index]

        n50_builder = BenchmarkStateBuilder("NIFTY50", self.risk_config)
        n500_builder = BenchmarkStateBuilder("NIFTY500", self.risk_config)
        n50_pos = {idx.date(): i for i, idx in enumerate(b50_df.index)}
        n500_pos = {idx.date(): i for i, idx in enumerate(b500_df.index)}

        last_session_per_week: Dict[Tuple[int, int], date] = {}
        for d in all_dates:
            last_session_per_week[d.isocalendar()[:2]] = d
        week_end_dates: Set[date] = set(last_session_per_week.values())

        cycle_warmup_start = date(2023, 1, 1) if eval_start >= date(2024, 1, 1) else (eval_start - timedelta(days=365))
        young_ipo_cutoff = date(2023, 6, 1) if eval_start >= date(2024, 1, 1) else (eval_start - timedelta(days=215))

        bench_weekly_by_weekend: Dict[date, pd.DataFrame] = {}
        for d in all_dates:
            if d in week_end_dates and d >= cycle_warmup_start:
                bench_weekly_by_weekend[d] = bench_weekly_full.iloc[: bisect_right(bench_weekly_dates, d)]

        b500_date_indexed = b500_df.copy(deep=False)
        b500_date_indexed.index = pd.Index([idx.date() for idx in b500_df.index])

        b_slice_320_by_day: Dict[date, pd.DataFrame] = {}
        b_base_320_by_day: Dict[date, pd.DataFrame] = {}
        next_date_by_day: Dict[date, Optional[date]] = {}
        level1_regimes: Dict[date, Level1DailyRegime] = {}

        eval_set = set(eval_dates)
        for d in all_dates:
            if d > eval_end:
                break
            s50 = b50_df.iloc[: n50_pos[d] + 1]
            s500 = b500_df.iloc[: n500_pos[d] + 1]
            b50 = n50_builder.step(s50)
            b500 = n500_builder.step(s500)
            p50, f50 = classify_benchmark_state(b50, n50_builder.session_count, self.risk_config)
            p500, f500 = classify_benchmark_state(b500, n500_builder.session_count, self.risk_config)
            n50_builder.rally_active = b50.rally_attempt_active
            n50_builder.rally_day = b50.rally_day
            n50_builder.rally_low = b50.rally_low
            n50_builder.in_correction = b50.in_correction
            n50_builder.correction_low = b50.correction_low
            n50_builder.ftd_status = f50
            n500_builder.rally_active = b500.rally_attempt_active
            n500_builder.rally_day = b500.rally_day
            n500_builder.rally_low = b500.rally_low
            n500_builder.in_correction = b500.in_correction
            n500_builder.correction_low = b500.correction_low
            n500_builder.ftd_status = f500

            if d in eval_set:
                l1_label = _derive_combined_l1_regime(p50, p500)
                level1_regimes[d] = Level1DailyRegime(
                    session_date=d,
                    n50_posture=p50.value,
                    n500_posture=p500.value,
                    n50_ftd=f50.phase.value,
                    n500_ftd=f500.phase.value,
                    n50_dd25=b50.distribution_days_25,
                    n500_dd25=b500.distribution_days_25,
                    combined_l1_regime=l1_label,
                )
                end_b = n500_pos[d] + 1
                start_b = max(0, end_b - 320)
                b_slice_320_by_day[d] = b500_df.iloc[start_b:end_b]
                b_base_320_by_day[d] = b500_date_indexed.iloc[start_b:end_b]

        eod_dt_by_day: Dict[date, datetime] = {}
        for idx_day, d in enumerate(eval_dates):
            next_date_by_day[d] = eval_dates[idx_day + 1] if idx_day + 1 < len(eval_dates) else None
            sched = self.calendar.get_session_schedule(d)
            eod_t = sched.t_eod if sched is not None else time(16, 0)
            eod_dt_by_day[d] = datetime.combine(d, eod_t, tzinfo=IST)

        mature_capable_set: Set[str] = set()
        young_ipo_set: Set[str] = set()
        for isin, raw_df in self.bundle.raw_bars_by_isin.items():
            if raw_df.index[-1].date() < eval_start:
                continue
            meta = self.bundle.securities[isin]
            if meta.has_verified_listing_date and (meta.listing_date or date(1900, 1, 1)) >= young_ipo_cutoff:
                young_ipo_set.add(isin)
            if len(raw_df) >= 150:
                to_s = raw_df["Turnover"].astype(float) if "Turnover" in raw_df.columns else (raw_df["Close"].astype(float) * raw_df["Volume"].astype(float))
                adto = (to_s / 10_000_000.0).rolling(20, min_periods=10).mean()
                sub = adto.loc[[idx.date() >= eval_start for idx in raw_df.index]]
                if len(sub) > 0 and sub.notna().any() and float(sub.max()) >= 2.00:
                    mature_capable_set.add(isin)

        target_isins = sorted(mature_capable_set | young_ipo_set)
        if allowed_isins is not None:
            target_isins = [i for i in target_isins if i in allowed_isins]
        ctx = _ForkScanContext(
            bundle=self.bundle,
            risk_config=self.risk_config,
            earlier_entry_config=self.earlier_entry_config,
            calendar=self.calendar,
            weekly_agg=self.weekly_agg,
            all_dates=all_dates,
            eval_dates=eval_dates,
            eval_start=eval_start,
            eval_end=eval_end,
            cycle_warmup_start=cycle_warmup_start,
            week_end_dates=week_end_dates,
            bench_weekly_by_weekend=bench_weekly_by_weekend,
            b_slice_320_by_day=b_slice_320_by_day,
            b_base_320_by_day=b_base_320_by_day,
            next_date_by_day=next_date_by_day,
            eod_dt_by_day=eod_dt_by_day,
            level1_regimes=level1_regimes,
            mature_capable_set=mature_capable_set,
            young_ipo_set=young_ipo_set,
        )

        setup_detections: List[SetupDetectionRecord] = []
        breakout_signals: List[BreakoutSignalRecord] = []
        early_breakout_signals: List[BreakoutSignalRecord] = []
        v7_early_breakout_signals: List[BreakoutSignalRecord] = []
        circuit_audits: List[CircuitAuditMappingRecord] = []
        ca_blocked_evals: List[Dict[str, Any]] = []
        ipo_g1_fail_count = 0
        pre_breakout_armed_count = 0
        v7_pre_breakout_armed_count = 0

        workers = max_workers if max_workers is not None else min(8, os.cpu_count() or 1)
        if workers <= 1 or len(target_isins) <= 20:
            s, b, eb, v7_eb, a, blk, g1, ac, v7_ac, _ = _scan_isin_chunk(target_isins, ctx=ctx)
            setup_detections.extend(s)
            breakout_signals.extend(b)
            early_breakout_signals.extend(eb)
            v7_early_breakout_signals.extend(v7_eb)
            circuit_audits.extend(a)
            ca_blocked_evals.extend(blk)
            ipo_g1_fail_count += g1
            pre_breakout_armed_count += ac
            v7_pre_breakout_armed_count += v7_ac
        else:
            chunk_size = 15
            chunks = [target_isins[i : i + chunk_size] for i in range(0, len(target_isins), chunk_size)]
            done_cnt = 0
            _FORK_CTX = ctx
            try:
                with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork")) as ex:
                    futures = [ex.submit(_scan_isin_chunk, ch) for ch in chunks]
                    for fut in as_completed(futures):
                        s, b, eb, v7_eb, a, blk, g1, ac, v7_ac, n_done = fut.result()
                        setup_detections.extend(s)
                        breakout_signals.extend(b)
                        early_breakout_signals.extend(eb)
                        v7_early_breakout_signals.extend(v7_eb)
                        circuit_audits.extend(a)
                        ca_blocked_evals.extend(blk)
                        ipo_g1_fail_count += g1
                        pre_breakout_armed_count += ac
                        v7_pre_breakout_armed_count += v7_ac
                        done_cnt += n_done
                        if progress_every > 0:
                            print(f"[SignalScan] Completed {done_cnt}/{len(target_isins)} target ISINs", flush=True)
            finally:
                _FORK_CTX = None

        setup_detections.sort(key=lambda r: (r.year, r.month, r.strategy, r.canonical_isin, r.base_id))
        breakout_signals.sort(key=lambda r: (r.breakout_date, r.strategy, r.canonical_isin))
        early_breakout_signals.sort(key=lambda r: (r.breakout_date, r.strategy, r.canonical_isin))
        v7_early_breakout_signals.sort(key=lambda r: (r.breakout_date, r.strategy, r.canonical_isin))
        circuit_audits.sort(key=lambda r: (r.trade_date, r.canonical_isin, r.series))
        ca_blocked_evals.sort(key=lambda r: (r["date"], r["canonical_isin"], r["path"]))

        return SignalScanResult(
            level1_regimes=level1_regimes,
            setup_detections=setup_detections,
            breakout_signals=breakout_signals,
            circuit_audit_records=circuit_audits,
            ca_blocked_evaluations=ca_blocked_evals,
            ipo_gate1_incompatibility_count=ipo_g1_fail_count,
            working_adjusted_data_snapshots={},
            early_breakout_signals=early_breakout_signals,
            pre_breakout_armed_count=pre_breakout_armed_count,
            v7_early_breakout_signals=v7_early_breakout_signals,
            v7_pre_breakout_armed_count=v7_pre_breakout_armed_count,
        )
