"""Milestone 7 4-Phase Historical Backtest Engine, Benchmark State Builder, Ablations & Report Exporter."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
import json
import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
import zoneinfo

import numpy as np
import pandas as pd

from swing_automate.backtest_engine.calendar_engine import (
    M7SessionCalendar,
    M7WeeklyAggregator,
    TickSizeEngine,
)
from swing_automate.backtest_engine.data_universe import (
    BarIntegrityValidator,
    M7EffectiveCloseSeries,
    PITCorporateActionAdjuster,
    PITUniverseManager,
)
from swing_automate.backtest_engine.execution_sim import (
    AdaptedCandidate,
    M5M6ToM7CandidateAdapter,
    MicrostructureExecutionSimulator,
    SessionMarketSnapshot,
)
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import (
    M7PortfolioLedger,
    MetricsCalculator,
    Mode2AuditLogger,
)
from swing_automate.backtest_engine.models import (
    AblationMode,
    BacktestConfig,
    BacktestResult,
    BrokerOMSCAHandling,
    CASExitRouting,
    CorporateActionEvent,
    CorporateActionType,
    DailyEquityRecord,
    ExecutionClassification,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    PerformanceSummary,
    PriceBasisMode,
    RatchetState,
    SPOSCategory,
    SimulatedOrder,
    SimulatedTrade,
    SimulationMode,
    UniverseScope,
)
from swing_automate.cycle_engine.indicators import calculate_ma30, compute_all_metrics
from swing_automate.cycle_engine.lifecycle import CycleLifecycleManager
from swing_automate.cycle_engine.models import CyclePhase, CycleResetStatus, CycleState
from swing_automate.risk_engine.config import DEFAULT_RISK_CONFIG, RiskConfig
from swing_automate.risk_engine.engine import RiskEngine
from swing_automate.risk_engine.models import (
    BenchmarkData,
    BenchmarkPosture,
    FTDPhase,
    FTDStatus,
    MarketRegime,
)
from swing_automate.scoring_engine.circuit_filter import CircuitBandUnit
from swing_automate.scoring_engine.engine import ScoringEngine
from swing_automate.scoring_engine.models import CircuitBandContract, EligibilityStatus, ScoredCandidate
from swing_automate.setup_engine.base_counter import BaseCounter
from swing_automate.setup_engine.base_detector import BaseDetector
from swing_automate.setup_engine.models import BaseLifecycleState, BaseState, SetupPatternResult
from swing_automate.setup_engine.setup_manager import SetupManager

logger = logging.getLogger(__name__)
IST = zoneinfo.ZoneInfo("Asia/Kolkata")


# =============================================================================
# Benchmark Rally / Distribution-Day / Indicator Tracker (Feeds Frozen M6)
# =============================================================================


class BenchmarkStateBuilder:
    """Maintains BenchmarkData (MA20/50/200, 25-day DD, Rally Attempt, FTD state) causally day by day."""

    def __init__(self, symbol: str, config: RiskConfig = DEFAULT_RISK_CONFIG) -> None:
        self.symbol = symbol
        self.config = config
        self.rally_active = False
        self.rally_day = 0
        self.rally_low: Optional[float] = None
        self.in_correction = False
        self.correction_low: Optional[float] = None
        self.ftd_status = FTDStatus(phase=FTDPhase.NONE)
        self.dd_history: List[Tuple[int, float]] = []  # (session_idx, close_at_dd)
        self.session_count = 0

    def step(self, df_up_to_d: pd.DataFrame) -> BenchmarkData:
        self.session_count += 1
        idx = self.session_count
        n = len(df_up_to_d)
        if n < 2:
            return BenchmarkData(
                symbol=self.symbol,
                close=0.0, low=0.0, high=0.0, open=0.0, volume=0.0,
                prev_close=0.0, prev_volume=0.0, five_day_high=0.0,
                ma20=0.0, ma50=0.0, ma200=0.0, distribution_days_25=0,
                history_len=n, is_missing=True,
            )

        closes = df_up_to_d["Close"].astype(float)
        highs = df_up_to_d["High"].astype(float)
        lows = df_up_to_d["Low"].astype(float)
        opens = df_up_to_d["Open"].astype(float)
        vols = df_up_to_d["Volume"].astype(float)

        c = float(closes.iloc[-1])
        prev_c = float(closes.iloc[-2])
        h = float(highs.iloc[-1])
        l = float(lows.iloc[-1])
        o = float(opens.iloc[-1])
        v = float(vols.iloc[-1])
        prev_v = float(vols.iloc[-2])

        # Benchmark volume on some Yahoo index feeds (^CRSLDX) can be 0; normalize positive synthetic proxy only for volume field check
        eff_v = v if v > 0 else 1_000_000.0
        eff_prev_v = prev_v if prev_v > 0 else 1_000_000.0

        ma20 = float(closes.tail(20).mean()) if n >= 20 else float(closes.mean())
        ma50 = float(closes.tail(50).mean()) if n >= 50 else float(closes.mean())
        ma200 = float(closes.tail(200).mean()) if n >= 200 else float(closes.mean())
        five_day_high = float(highs.iloc[-6:-1].max()) if n >= 6 else float(highs.iloc[:-1].max())

        # Distribution day tracking (decline >= 0.20% on higher volume, invalidated if +5% rebound or > 25 sessions)
        pct_chg = ((c - prev_c) / prev_c) * 100.0 if prev_c > 0 else 0.0
        if v > 0 and prev_v > 0:
            if pct_chg <= -self.config.dd_decline_threshold_pct and v > prev_v:
                self.dd_history.append((idx, c))
        else:
            # Fallback if index feed lacks volume (use -0.50% drop proxy only for index without volume)
            if pct_chg <= -0.50:
                self.dd_history.append((idx, c))

        self.dd_history = [
            (s_i, dd_c)
            for (s_i, dd_c) in self.dd_history
            if (idx - s_i) <= self.config.dd_lookback_sessions
            and c < dd_c * (1.0 + self.config.dd_rebound_invalidation_pct / 100.0)
        ]
        dd_25 = len(self.dd_history)

        # Clear correction/rally states cleanly when structural uptrend (Close > MA50 > MA200)
        # re-establishes or an FTD confirms/matures so benchmarks do not stall permanently in RALLY_ATTEMPT_STALE.
        if c > ma50 and ma50 > ma200 and not self.ftd_status.is_active:
            self.in_correction = False
            self.correction_low = None
            self.rally_active = False
            self.rally_day = 0
            self.rally_low = None
            if self.ftd_status.phase != FTDPhase.NONE:
                self.ftd_status = FTDStatus(phase=FTDPhase.NONE)
        elif self.ftd_status.is_active or self.ftd_status.phase == FTDPhase.MATURED:
            self.in_correction = False
            self.correction_low = None
            self.rally_active = False
            self.rally_day = 0
            self.rally_low = None

        # Rally Attempt State Transition
        if c < ma50 and c < ma200 and not self.ftd_status.is_active:
            if not self.in_correction and not self.rally_active:
                self.in_correction = True
                self.correction_low = l
            elif self.correction_low is None or l < self.correction_low:
                self.correction_low = l

        if self.rally_active:
            if self.rally_low is not None and l < self.rally_low:
                self.rally_active = False
                self.rally_day = 0
                self.correction_low = l
                self.rally_low = None
                self.in_correction = True
                self.ftd_status = FTDStatus(phase=FTDPhase.INVALIDATED)
            elif self.rally_day >= 12 and c < ma50:
                # Failed stale rally remaining below 50DMA reverts cleanly to CORRECTION
                self.rally_active = False
                self.rally_day = 0
                self.rally_low = None
                self.in_correction = True
            else:
                self.rally_day += 1
        elif self.in_correction and not self.ftd_status.is_active:
            close_range = ((c - l) / (h - l)) if (h > l) else 0.5
            if (self.correction_low is None or l >= self.correction_low) and c > prev_c and close_range >= 0.40:
                self.rally_active = True
                self.rally_day = 1
                self.rally_low = min(l, self.correction_low or l)

        bd = BenchmarkData(
            symbol=self.symbol,
            close=c,
            low=l,
            high=h,
            open=o,
            volume=eff_v,
            prev_close=prev_c,
            prev_volume=eff_prev_v,
            five_day_high=five_day_high,
            ma20=ma20,
            ma50=ma50,
            ma200=ma200,
            distribution_days_25=dd_25,
            history_len=n,
            is_stale=False,
            is_missing=False,
            ftd_status=self.ftd_status,
            rally_attempt_active=self.rally_active,
            rally_day=self.rally_day,
            rally_low=self.rally_low,
            in_correction=self.in_correction,
            correction_low=self.correction_low,
        )
        return bd


# =============================================================================
# 4-Phase M7 Backtest Engine Orchestrator
# =============================================================================


class BacktestEngine:
    """
    Complete end-to-end 4-phase historical backtesting engine connecting:
    M7SessionCalendar + M7WeeklyAggregator + M7EffectiveCloseSeries +
    Frozen M2 CycleLifecycleManager + M3 BaseDetector/BaseCounter + M4 SetupManager +
    M5 ScoringEngine + M5M6ToM7CandidateAdapter + M6 RiskEngine + Microstructure Simulator.
    """

    def __init__(
        self,
        config: Optional[BacktestConfig] = None,
        calendar: Optional[M7SessionCalendar] = None,
        universe: Optional[PITUniverseManager] = None,
    ) -> None:
        self.config = config or BacktestConfig()
        self.calendar = calendar or M7SessionCalendar()
        self.weekly_agg = M7WeeklyAggregator(calendar=self.calendar)
        self.tick_engine = TickSizeEngine(calendar=self.calendar)
        self.fee_engine = FourEraFeeEngine(
            slab_mode=self.config.fee_slab_mode,
            dp_charge_total=self.config.dp_charge_total,
            historical_pre_oct2024_dp_charge=self.config.historical_pre_oct2024_dp_charge,
            round_per_side=self.config.round_fees_per_side,
            brokerage_pct=self.config.brokerage_pct,
        )
        self.universe = universe or PITUniverseManager(universe_scope=self.config.universe_scope)
        self.effective_closes = M7EffectiveCloseSeries()
        self.audit = Mode2AuditLogger()
        self.ledger = M7PortfolioLedger(self.config, self.fee_engine, self.audit)
        self.adapter = M5M6ToM7CandidateAdapter(self.tick_engine)
        self.sim = MicrostructureExecutionSimulator(self.config, self.calendar, self.tick_engine, self.fee_engine)

        self.risk_config = self._build_effective_risk_config()
        self.risk_engine = RiskEngine(config=self.risk_config)
        # Sub-Case 2B counterfactual pilot RiskEngine (frozen M6 returns 0.0 for CORRECTION/DEFENSIVE directly;
        # we preserve exact 0.25%/0.25%/0.75%/max=2/25% pilot sizing via an isolated RALLY_ATTEMPT-slot adapter).
        self.pilot_risk_engine: Optional[RiskEngine] = None
        if self.config.ablation_mode == AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING:
            pilot_cfg = RiskConfig(
                total_equity_capital=self.config.initial_equity,
                base_trade_risk_rally_attempt=0.25,
                daily_risk_rally_attempt=0.25,
                heat_cap_rally_attempt=0.75,
                max_positions_rally_attempt=2,
                gross_exposure_rally_attempt=25.0,
                cash_reserve_rally_attempt=75.0,
            )
            self.pilot_risk_engine = RiskEngine(config=pilot_cfg)
        self.cycle_mgr = CycleLifecycleManager()
        self.base_detector = BaseDetector(calendar=self.calendar)
        self.base_counter = BaseCounter(cycle_lifecycle=self.cycle_mgr)
        self.setup_mgr = SetupManager(calendar=self.calendar)

    def _build_effective_risk_config(self) -> RiskConfig:
        base_kw = {"total_equity_capital": self.config.initial_equity}
        if self.config.ablation_mode == AblationMode.CAPITAL_THROTTLE_DISABLED:
            return RiskConfig(
                **base_kw,
                base_trade_risk_uptrend_under_pressure=0.50,
                daily_risk_uptrend_under_pressure=1.20,
                heat_cap_uptrend_under_pressure=2.50,
                max_positions_uptrend_under_pressure=8,
                gross_exposure_uptrend_under_pressure=100.0,
                cash_reserve_uptrend_under_pressure=0.0,
                base_trade_risk_rally_attempt=0.50,
                daily_risk_rally_attempt=1.20,
                heat_cap_rally_attempt=2.50,
                max_positions_rally_attempt=8,
                gross_exposure_rally_attempt=100.0,
                cash_reserve_rally_attempt=0.0,
            )
        if self.config.ablation_mode == AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING:
            return RiskConfig(
                **base_kw,
                base_trade_risk_market_in_correction=0.25,
                daily_risk_market_in_correction=0.25,
                heat_cap_market_in_correction=0.75,
                max_positions_market_in_correction=2,
                gross_exposure_market_in_correction=25.0,
                cash_reserve_market_in_correction=75.0,
                base_trade_risk_defensive_preservation=0.25,
                daily_risk_defensive_preservation=0.25,
                heat_cap_defensive_preservation=0.75,
                max_positions_defensive_preservation=2,
                gross_exposure_defensive_preservation=25.0,
                cash_reserve_defensive_preservation=75.0,
            )
        return RiskConfig(**base_kw)

    def run(
        self,
        market_data: Dict[str, pd.DataFrame],
        benchmark_n50_df: pd.DataFrame,
        benchmark_n500_df: pd.DataFrame,
        start_date: date,
        end_date: date,
        corporate_actions: Optional[
            Union[
                Dict[Tuple[str, date], CorporateActionEvent],
                Dict[Tuple[str, date], List[CorporateActionEvent]],
                List[CorporateActionEvent],
            ]
        ] = None,
        cas_daily_info: Optional[Dict[Tuple[str, date], Dict[str, Any]]] = None,
        raw_market_data: Optional[Dict[str, pd.DataFrame]] = None,
    ) -> BacktestResult:
        """
        Execute deterministic daily 4-phase historical simulation over [start_date, end_date].
        Prior bars (< start_date, e.g. 2023) inside market_data serve strictly as causal warmup.
        When raw_market_data is provided (or in MODE_B_FORWARD_CAUSAL), execution prices stay strictly
        on the raw execution basis while working_data receives causal PIT adjustment (< ex_date) on ex_date.
        """
        self.fee_engine.reset_for_new_run()
        _ca_priority = {
            CorporateActionType.SPLIT: 0,
            CorporateActionType.BONUS: 1,
            CorporateActionType.REVERSE_SPLIT: 2,
            CorporateActionType.CASH_DIVIDEND: 3,
            CorporateActionType.UNSUPPORTED_RESTRUCTURING: 4,
        }
        ca_by_sym_date: Dict[Tuple[str, date], List[CorporateActionEvent]] = {}
        if corporate_actions:
            raw_ca_items: List[CorporateActionEvent] = []
            if isinstance(corporate_actions, list):
                raw_ca_items.extend(corporate_actions)
            else:
                for val in corporate_actions.values():
                    if isinstance(val, list):
                        raw_ca_items.extend(val)
                    else:
                        raw_ca_items.append(val)
            for ev in raw_ca_items:
                ca_by_sym_date.setdefault((ev.symbol.strip().upper(), ev.ex_date), []).append(ev)
            for key in ca_by_sym_date:
                ca_by_sym_date[key].sort(key=lambda e: (_ca_priority.get(e.action_type, 9), e.action_type.value))
        total_ca_events = sum(len(evs) for evs in ca_by_sym_date.values())
        cas_map = cas_daily_info or {}

        # Trading dates where benchmark has data inside [start_date, end_date]
        all_n50_dates = sorted(
            idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date()
            for idx in benchmark_n50_df.index
        )
        sim_dates = [d for d in all_n50_dates if start_date <= d <= end_date and self.calendar.is_trading_day(d)]

        if not sim_dates:
            raise ValueError(f"No valid trading dates found in [{start_date}, {end_date}]")

        # Separate raw execution basis from causal analytical working_data (never overwrite raw execution prices)
        has_explicit_raw = raw_market_data is not None
        raw_source = raw_market_data if raw_market_data is not None else market_data
        working_data: Dict[str, pd.DataFrame] = {sym: df.copy() for sym, df in market_data.items()}
        raw_close_lookup: Dict[str, Dict[date, float]] = {}
        causal_ref_closes: Dict[str, Dict[date, float]] = {}
        raw_bar_lookup: Dict[str, Dict[date, Tuple[float, float, float, float, int]]] = {}
        df_pos_map: Dict[str, Dict[date, int]] = {}
        precomputed: Dict[str, pd.DataFrame] = {}
        pc_lookup: Dict[str, Dict[date, Dict[str, Optional[float]]]] = {}

        def _index_raw_symbol(sym_key: str, raw_df: pd.DataFrame) -> None:
            d_list = [idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date() for idx in raw_df.index]
            op_arr = raw_df["Open"].to_numpy(dtype=float)
            hi_arr = raw_df["High"].to_numpy(dtype=float)
            lo_arr = raw_df["Low"].to_numpy(dtype=float)
            cl_arr = raw_df["Close"].to_numpy(dtype=float)
            vo_arr = raw_df["Volume"].to_numpy(dtype=int)
            raw_close_lookup[sym_key] = dict(zip(d_list, map(float, cl_arr)))
            causal_ref_closes[sym_key] = dict(raw_close_lookup[sym_key])
            raw_bar_lookup[sym_key] = {
                dd: (float(o), float(h), float(l), float(c), int(v))
                for dd, o, h, l, c, v in zip(d_list, op_arr, hi_arr, lo_arr, cl_arr, vo_arr)
            }

        def _index_analytical_symbol(sym_key: str, df_in: pd.DataFrame, pc_in: pd.DataFrame) -> None:
            d_list = [idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date() for idx in df_in.index]
            cl_arr = df_in["Close"].to_numpy(dtype=float)
            df_pos_map[sym_key] = {dd: i for i, dd in enumerate(d_list)}
            pc_d = [idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date() for idx in pc_in.index]
            e20 = pc_in["EMA20"].to_numpy(dtype=float)
            s20 = pc_in["SMA20"].to_numpy(dtype=float)
            s50 = pc_in["SMA50"].to_numpy(dtype=float)
            s200 = pc_in["SMA200"].to_numpy(dtype=float)
            advp = pc_in["ADV20_PREV"].to_numpy(dtype=float)
            adtocr = pc_in["ADTO20_CR"].to_numpy(dtype=float)
            pc_lookup[sym_key] = {
                dd: {
                    "Close": float(c),
                    "EMA20": None if math.isnan(x_e) else float(x_e),
                    "SMA20": None if math.isnan(x20) else float(x20),
                    "SMA50": None if math.isnan(x50) else float(x50),
                    "SMA200": None if math.isnan(x200) else float(x200),
                    "ADV20_PREV": None if math.isnan(xadv) else float(xadv),
                    "ADTO20_CR": None if math.isnan(xadto) else float(xadto),
                }
                for dd, c, x_e, x20, x50, x200, xadv, xadto in zip(
                    pc_d, cl_arr, e20, s20, s50, s200, advp, adtocr
                )
            }

        # Index raw execution bars once (immutable during simulation) and vectorized causal indicators
        for sym, df in working_data.items():
            raw_df_sym = raw_source.get(sym, df)
            _index_raw_symbol(sym, raw_df_sym)
            pc_df = self._precompute_causal_columns(df)
            precomputed[sym] = pc_df
            _index_analytical_symbol(sym, df, pc_df)

        if self.config.price_basis_mode is not None:
            effective_price_basis = self.config.price_basis_mode
        elif has_explicit_raw or self.config.simulation_mode == SimulationMode.MODE_B_FORWARD_CAUSAL:
            effective_price_basis = PriceBasisMode.RAW_UNADJUSTED_WITH_PIT_CA
        else:
            effective_price_basis = PriceBasisMode.RETROSPECTIVELY_ADJUSTED_OHLCV_EXPLORATORY

        n50_pos_map = {
            (idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date()): i
            for i, idx in enumerate(benchmark_n50_df.index)
        }
        n500_pos_map = {
            (idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date()): i
            for i, idx in enumerate(benchmark_n500_df.index)
        }

        n50_builder = BenchmarkStateBuilder("NIFTY50", self.risk_config)
        n500_builder = BenchmarkStateBuilder("NIFTY500", self.risk_config)

        # Warm up benchmarks causally through warmup period before start_date
        for d_warm in all_n50_dates:
            if d_warm < start_date:
                n50_slice = benchmark_n50_df.loc[: pd.Timestamp(d_warm)]
                n500_slice = benchmark_n500_df.loc[: pd.Timestamp(d_warm)]
                if not n50_slice.empty and not n500_slice.empty:
                    b50 = n50_builder.step(n50_slice)
                    b500 = n500_builder.step(n500_slice)
                    self.risk_engine.evaluate_regime(b50, b500, [], n50_builder.session_count)
                    n50_builder.rally_active = b50.rally_attempt_active
                    n50_builder.rally_day = b50.rally_day
                    n50_builder.rally_low = b50.rally_low
                    n50_builder.in_correction = b50.in_correction
                    n50_builder.correction_low = b50.correction_low
                    n50_builder.ftd_status = b50.ftd_status
                    n500_builder.rally_active = b500.rally_attempt_active
                    n500_builder.rally_day = b500.rally_day
                    n500_builder.rally_low = b500.rally_low
                    n500_builder.in_correction = b500.in_correction
                    n500_builder.correction_low = b500.correction_low
                    n500_builder.ftd_status = b500.ftd_status

        cycle_states: Dict[str, CycleState] = {}
        base_states: Dict[str, Optional[BaseState]] = {}
        last_finalized_week: Optional[Tuple[int, int]] = None
        weekly_cache: Dict[str, pd.DataFrame] = {}
        bench_weekly_cache: Optional[pd.DataFrame] = None
        pending_ema20_exits: Dict[str, int] = {}  # symbol -> shares queued for T_cont_open(D+1)
        pending_ca_exits: Dict[str, int] = {}
        warnings_set: List[str] = list(self.universe.warnings)
        if effective_price_basis == PriceBasisMode.RETROSPECTIVELY_ADJUSTED_OHLCV_EXPLORATORY:
            w_adj = "RETROSPECTIVELY_ADJUSTED_OHLC_USED_AS_EXECUTION_PROXY_IN_MODE_A"
            if w_adj not in warnings_set:
                warnings_set.append(w_adj)

        ca_events_executed = 0
        cas_sessions_executed = 0
        cas_zero_eq_sessions = 0
        pcas_sessions_executed = 0
        spos_sessions_executed = 0
        spos_paused_sessions = 0

        disclosures: List[str] = [
            f"Simulation Mode: {self.config.simulation_mode.value} ({'EXPLORATORY_ONLY' if self.config.simulation_mode == SimulationMode.MODE_A_EXPLORATORY else 'FORWARD_CAUSAL_CA_MODE'}). Never conflate Mode A exploratory historical runs with forward-causal raw-feed verification.",
            f"Price Basis: {effective_price_basis.value} (explicit raw_market_data={has_explicit_raw}, CA events supplied={total_ca_events}).",
            "Fee Model: Exact 4-era NSE schedule (56129/61137 Slab 1 Proxy pre-Oct-2024, 64232, 73061); total_fees_paid INCLUDES ₹15.34/scrip/day DP charges (fees_include_dp_charges=True); total_transaction_charges_excl_dp reports non-DP charges separately.",
            "Execution Model: Daily OHLC entries & stops classified ASSUMED_SIMULATION_FILL (intraday L1/L2 order-book depth unavailable in historical daily feeds).",
            f"Universe Model: effective_scope={self.universe.effective_universe_scope.value} (requested={self.universe.requested_universe_scope.value}, genuine_pit={self.universe.has_pit_rebalance_logs and self.universe.has_delisted_securities}).",
        ]

        equity_curve: List[DailyEquityRecord] = []
        peak_eq = self.config.initial_equity
        prev_eq = self.config.initial_equity
        order_seq = 0

        for day_idx, d in enumerate(sim_dates):
            sched = self.calendar.get_session_schedule(d)
            if sched is None or not sched.is_trading_day:
                continue

            self.fee_engine.ensure_session_month(d)
            pre_market_dt = datetime.combine(d, sched.t_pre_market, tzinfo=IST)
            cont_open_dt = datetime.combine(d, sched.t_cont_open, tzinfo=IST)
            eod_dt = datetime.combine(d, sched.t_eod, tzinfo=IST)
            ts_d = pd.Timestamp(d)

            # -----------------------------------------------------------------
            # PHASE 1: Pre-Market Corporate Actions, SPOS & Bar Integrity Checks
            # -----------------------------------------------------------------
            today_raw_closes: Dict[str, float] = {}
            today_bars: Dict[str, SessionMarketSnapshot] = {}
            spos_paused_syms: set = set()

            for sym, bar_dict in raw_bar_lookup.items():
                bar_tup = bar_dict.get(d)
                if bar_tup is None:
                    continue
                op, hi, lo, cl, vol = bar_tup
                pc_row = pc_lookup[sym].get(d)
                adv20_prev = pc_row["ADV20_PREV"] if (pc_row is not None and pc_row["ADV20_PREV"] is not None) else float(vol)
                if not math.isfinite(adv20_prev) or adv20_prev <= 0:
                    adv20_prev = float(vol)

                c_info = cas_map.get((sym, d), {})
                has_halt_log = bool(c_info.get("has_exchange_halt_log", False))
                integ = BarIntegrityValidator.validate_bar(
                    sym, d, op, hi, lo, cl, vol, self.config.simulation_mode, has_exchange_halt_log=has_halt_log
                )
                if not integ.is_valid:
                    if sym in self.ledger.open_trades:
                        self.ledger.quarantine_position(sym, d, integ.reason_code)
                    continue
                if vol > 0 and sym in self.ledger.open_trades and self.ledger.open_trades[sym].quarantined:
                    self.ledger.unquarantine_position(sym, d, cl)

                meta_sym = self.universe.metadata.get(sym)
                is_cas = self.universe.is_cas_eligible(sym, d)
                is_pcas = (meta_sym is not None and d in meta_sym.pcas_dates)
                spos_cat: Optional[SPOSCategory] = c_info.get("spos_category")
                if spos_cat is None and meta_sym is not None and d in meta_sym.spos_events:
                    spos_cat = SPOSCategory(meta_sym.spos_events[d])

                today_raw_closes[sym] = cl
                today_bars[sym] = SessionMarketSnapshot(
                    symbol=sym,
                    session_date=d,
                    open_price=op,
                    high_price=hi,
                    low_price=lo,
                    close_price=cl,
                    volume=vol,
                    adv20_prev=adv20_prev,
                    upper_circuit=c_info.get("upper_circuit"),
                    lower_circuit=c_info.get("lower_circuit"),
                    has_exchange_halt_log=has_halt_log,
                    is_cas_eligible=is_cas,
                    cas_ref_price=c_info.get("cas_ref_price"),
                    cas_ref_tier=c_info.get("cas_ref_tier", "FINAL_15M_VWAP"),
                    cas_equilibrium_price=c_info.get("cas_equilibrium_price"),
                    cas_l2_matched_qty=c_info.get("cas_l2_matched_qty"),
                    preopen_equilibrium_price=c_info.get("preopen_equilibrium_price"),
                    preopen_l2_ask_qty=c_info.get("preopen_l2_ask_qty"),
                    continuous_high=c_info.get("continuous_high"),
                    continuous_low=c_info.get("continuous_low"),
                    continuous_close=c_info.get("continuous_close"),
                    pre_cutoff_volume=c_info.get("pre_cutoff_volume"),
                    intraday_ticks=c_info.get("intraday_ticks"),
                    has_l2_orderbook=bool(c_info.get("has_l2_orderbook", False)),
                    spos_category=spos_cat,
                    spos_issue_base_price=c_info.get("spos_issue_base_price"),
                    spos_unique_pan_buyers=int(c_info.get("spos_unique_pan_buyers", 0)),
                    spos_unique_pan_sellers=int(c_info.get("spos_unique_pan_sellers", 0)),
                    is_pcas=is_pcas,
                )

                if spos_cat is not None:
                    spos_sessions_executed += 1
                    trans_ok, spos_open_p, spos_reason, allow_oms = self.sim.simulate_spos_session(
                        category=spos_cat,
                        equilibrium_price=c_info.get("preopen_equilibrium_price"),
                        issue_base_price=c_info.get("spos_issue_base_price"),
                        unique_pan_buyers=int(c_info.get("spos_unique_pan_buyers", 0)),
                        unique_pan_sellers=int(c_info.get("spos_unique_pan_sellers", 0)),
                    )
                    if spos_open_p is not None and sym in self.ledger.open_trades:
                        self.ledger.open_trades[sym].last_clean_mark_price = spos_open_p
                    if not trans_ok:
                        spos_paused_sessions += 1
                        spos_paused_syms.add(sym)
                        if sym in self.ledger.open_trades:
                            self.ledger.open_trades[sym].is_spos_paused = True
                    elif sym in self.ledger.open_trades:
                        self.ledger.open_trades[sym].is_spos_paused = False

                if is_pcas:
                    pcas_sessions_executed += 1
                    if sym in self.ledger.open_trades:
                        self.ledger.open_trades[sym].is_pcas_migrated = True
                    # PCAS does not allow stop-loss / GTT routing; cancel active stop orders cleanly
                    for oid_p, ord_p in list(self.ledger.pending_orders.items()):
                        if ord_p.symbol == sym and ord_p.custody == OrderCustody.BROKER_OMS:
                            ord_p.status = OrderLifecycleStatus.CANCELLED
                            self.ledger.release_order_reservation(oid_p, "PCAS_STOP_GTT_RESTRICTED")
                            self.audit.log_event(
                                d, oid_p, ord_p.linked_position_id, sym, OrderLifecycleStatus.CANCELLED,
                                ExecutionClassification.UNPROVEN_UNFILLED, ord_p.ordered_quantity, 0, None,
                                ord_p.decision_timestamp, ord_p.submission_timestamp, None, pre_market_dt, "PCAS_STOP_GTT_RESTRICTED",
                            )
                            self.ledger.pending_orders.pop(oid_p, None)

            # Process ex-date Corporate Actions in Phase 1 (deterministic order per symbol & ex-date)
            for sym, ex_dt in sorted(ca_by_sym_date.keys()):
                if ex_dt != d:
                    continue
                prev_td = self.calendar.get_previous_trading_day(d)
                base_t_cum = self.effective_closes.get_effective_close(
                    sym, prev_td, raw_close_lookup.get(sym, {}).get(prev_td, 100.0)
                )
                prior_k = 1.0
                for ca in ca_by_sym_date[(sym, ex_dt)]:
                    ca_events_executed += 1
                    t_cum_for_ev = base_t_cum / prior_k
                    if ca.action_type in (
                        CorporateActionType.BONUS,
                        CorporateActionType.SPLIT,
                        CorporateActionType.REVERSE_SPLIT,
                    ):
                        if self.config.simulation_mode == SimulationMode.MODE_B_FORWARD_CAUSAL and sym in working_data:
                            working_data[sym] = PITCorporateActionAdjuster.apply_ex_date_adjustment(
                                working_data[sym], ex_dt, ca.multiplier
                            )
                            precomputed[sym] = self._precompute_causal_columns(working_data[sym])
                            _index_analytical_symbol(sym, working_data[sym], precomputed[sym])
                            if sym in causal_ref_closes:
                                causal_ref_closes[sym] = {
                                    dt_k: (px_v / ca.multiplier if dt_k < ex_dt else px_v)
                                    for dt_k, px_v in causal_ref_closes[sym].items()
                                }

                        if sym in pending_ema20_exits:
                            scaled_q = math.floor(pending_ema20_exits[sym] * ca.multiplier)
                            if scaled_q > 0:
                                pending_ema20_exits[sym] = scaled_q
                            else:
                                pending_ema20_exits.pop(sym, None)
                        prior_k *= ca.multiplier
                    elif ca.action_type == CorporateActionType.UNSUPPORTED_RESTRUCTURING and sym in self.ledger.open_trades:
                        pending_ema20_exits[sym] = self.ledger.open_trades[sym].remaining_shares

                    # Prefer previous cum-date close scaled by cumulative CA multiplier for ex-date tick threshold
                    _, new_tick = self.tick_engine.resolve_ex_date_tick_size(d, base_t_cum, prior_k)
                    self.sim.apply_corporate_action_to_holding(self.ledger, ca, t_cum_for_ev, new_tick)
                    self.sim.handle_pending_orders_on_ex_date(self.ledger, ca, new_tick, pre_market_dt)

            # -----------------------------------------------------------------
            # PHASE 2 & 3: Scheduled Open Exits, Pending Entries & Intraday +2R
            # -----------------------------------------------------------------
            settle_dt = self.calendar.get_next_trading_day(d)

            # Execute queued EOD EMA20 / unsupported-CA exits at T_cont_open(D)
            for sym in list(pending_ema20_exits.keys()):
                if sym in spos_paused_syms:
                    continue
                bar = today_bars.get(sym)
                if (
                    bar is not None
                    and bar.is_cas_eligible
                    and self.config.cas_exit_routing == CASExitRouting.ROUTE_CAS_AUCTION
                ):
                    # Leave queued for Phase 3.5 CAS auction instead of unloading at continuous open
                    continue
                qty_exit = pending_ema20_exits.pop(sym)
                trd = self.ledger.open_trades.get(sym)
                if bar is None or trd is None or trd.remaining_shares <= 0:
                    continue
                cap_q = self.sim.compute_causal_exit_cap(bar.adv20_prev)
                fill_q = min(trd.remaining_shares, qty_exit, cap_q)
                if fill_q > 0:
                    rec = self.ledger.apply_exit_fill(
                        sym, fill_q, bar.open_price, d, settle_dt, "EMA20_TRAILING_EXIT", ExecutionClassification.ASSUMED_SIMULATION_FILL
                    )
                    order_seq += 1
                    oid = f"EX_{sym}_{d.strftime('%Y%m%d')}_{order_seq:05d}"
                    self.audit.log_event(
                        d, oid, trd.trade_id, sym,
                        OrderLifecycleStatus.FILLED if trd.remaining_shares == 0 else OrderLifecycleStatus.PARTIALLY_FILLED,
                        ExecutionClassification.ASSUMED_SIMULATION_FILL,
                        qty_exit, fill_q, bar.open_price,
                        pre_market_dt - timedelta(days=1), pre_market_dt, cont_open_dt, cont_open_dt, "EMA20_EXIT_FILL",
                    )
                if sym in self.ledger.open_trades and self.ledger.open_trades[sym].remaining_shares > 0:
                    pending_ema20_exits[sym] = self.ledger.open_trades[sym].remaining_shares

            # Execute queued Pending Entry Orders (Class A / Class B BUY orders)
            entered_today_proven_open: set = set()
            entered_today_intraday: set = set()
            for oid, ord_obj in list(self.ledger.pending_orders.items()):
                if ord_obj.side != OrderSide.BUY or ord_obj.created_date >= d:
                    continue
                if ord_obj.symbol in spos_paused_syms:
                    continue
                bar = today_bars.get(ord_obj.symbol)
                if bar is None:
                    self.ledger.release_order_reservation(oid, "NO_BAR_EXPIRED")
                    ord_obj.status = OrderLifecycleStatus.EXPIRED
                    self.audit.log_event(
                        d, oid, None, ord_obj.symbol, OrderLifecycleStatus.EXPIRED, ExecutionClassification.UNPROVEN_UNFILLED,
                        ord_obj.ordered_quantity, 0, None, ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, cont_open_dt, "NO_SESSION_BAR",
                    )
                    self.ledger.pending_orders.pop(oid, None)
                    continue

                if ord_obj.order_class == OrderClass.CLASS_A_STOP_LIMIT:
                    outcome = self.sim.simulate_class_a_entry(ord_obj, bar)
                else:
                    outcome = self.sim.simulate_class_b_entry(ord_obj, bar)

                for w in outcome.warnings:
                    if w not in warnings_set:
                        warnings_set.append(w)

                if outcome.filled_shares > 0 and outcome.fill_price is not None:
                    trd = self.ledger.apply_entry_fill(ord_obj, outcome.filled_shares, outcome.fill_price, d, ord_obj.tick_size)
                    self.audit.log_event(
                        d, oid, trd.trade_id, ord_obj.symbol, ord_obj.status, outcome.classification,
                        ord_obj.ordered_quantity, outcome.filled_shares, outcome.fill_price,
                        ord_obj.decision_timestamp, ord_obj.submission_timestamp, outcome.execution_timestamp, outcome.terminal_timestamp, outcome.reason_code,
                    )
                    if "A2_" in outcome.reason_code or outcome.order.order_class == OrderClass.CLASS_B_BUY_LIMIT:
                        entered_today_proven_open.add(ord_obj.symbol)
                    else:
                        entered_today_intraday.add(ord_obj.symbol)
                    if outcome.remainder_shares > 0:
                        self.ledger.release_order_reservation(oid, "REMAINDER_EXPIRED")
                else:
                    self.ledger.release_order_reservation(oid, outcome.reason_code)
                    self.audit.log_event(
                        d, oid, None, ord_obj.symbol, ord_obj.status, outcome.classification,
                        ord_obj.ordered_quantity, 0, None,
                        ord_obj.decision_timestamp, ord_obj.submission_timestamp, None, outcome.terminal_timestamp, outcome.reason_code,
                    )
                self.ledger.pending_orders.pop(oid, None)

            # Evaluate stops, +2R ratchets, and gaps on open positions
            for sym in list(self.ledger.open_trades.keys()):
                if sym in spos_paused_syms:
                    continue
                trd = self.ledger.open_trades.get(sym)
                bar = today_bars.get(sym)
                if trd is None or bar is None or trd.quarantined:
                    continue
                if bar.is_pcas:
                    # PCAS hourly auctions forbid broker stop/GTT routing
                    continue
                ref_p = self.tick_engine.resolve_reference_price(d, causal_ref_closes.get(sym)) or bar.open_price
                t_sz = self.tick_engine.get_tick_size(d, ref_p)
                tranches, exit_tags = self.sim.evaluate_position_session_exits(
                    trd, bar, self.ledger, t_sz,
                    entered_today_as_proven_open=(sym in entered_today_proven_open),
                    entered_today_intraday=(sym in entered_today_intraday),
                )
                for tc in tranches:
                    order_seq += 1
                    oid = f"EX_{sym}_{d.strftime('%Y%m%d')}_{order_seq:05d}"
                    self.audit.log_event(
                        d, oid, trd.trade_id, sym, OrderLifecycleStatus.FILLED, tc.execution_classification,
                        tc.shares, tc.shares, tc.exit_price, pre_market_dt, pre_market_dt + timedelta(seconds=1),
                        cont_open_dt + timedelta(minutes=30), cont_open_dt + timedelta(minutes=30), tc.exit_reason,
                    )

            # Phase 3.5 / CAS Auction Routing & Post-Matching Official Finality (before Phase 4)
            for sym, bar in today_bars.items():
                if bar.is_cas_eligible:
                    cas_sessions_executed += 1
                    cas_sched = self.calendar.get_cas_schedule(sym, d, is_cas_eligible=True)
                    prev_td = self.calendar.get_previous_trading_day(d)
                    prev_eff = self.effective_closes.get_effective_close(
                        sym, prev_td, raw_close_lookup.get(sym, {}).get(prev_td, bar.close_price)
                    )
                    if bar.cas_ref_price is not None:
                        ref_p, ref_tier = bar.cas_ref_price, bar.cas_ref_tier
                    else:
                        ref_p, ref_tier = self.effective_closes.compute_sebi_432_reference_price(
                            earlier_continuous_ltp=bar.continuous_close if bar.continuous_close is not None else (bar.close_price if bar.volume > 0 else None),
                            prev_effective_close=prev_eff,
                        )
                    rec_cas = self.effective_closes.record_cas_finality(
                        sym, d, ref_p, ref_tier, bar.cas_equilibrium_price
                    )
                    if not rec_cas.equilibrium_matched:
                        cas_zero_eq_sessions += 1

                    if self.config.cas_exit_routing == CASExitRouting.ROUTE_CAS_AUCTION and sym in pending_ema20_exits:
                        trd_cas = self.ledger.open_trades.get(sym)
                        if trd_cas is not None and trd_cas.remaining_shares > 0:
                            q_req = min(trd_cas.remaining_shares, pending_ema20_exits.pop(sym))
                            q_fill, p_fill, cls_cas, t_exec_cas, rsn_cas = self.sim.simulate_cas_sell_exit(
                                sym, q_req, None, True, bar, cas_sched
                            )
                            order_seq += 1
                            oid_cas = f"CAS_EX_{sym}_{d.strftime('%Y%m%d')}_{order_seq:05d}"
                            t_sub_cas = datetime.combine(d, cas_sched.t_entry_mkt_lim_start or time(15, 34), tzinfo=IST)
                            t_term_cas = datetime.combine(d, cas_sched.t_match_end or time(15, 45), tzinfo=IST)
                            if q_fill > 0 and p_fill is not None:
                                self.ledger.apply_exit_fill(sym, q_fill, p_fill, d, settle_dt, rsn_cas, cls_cas)
                                self.audit.log_event(
                                    d, oid_cas, trd_cas.trade_id, sym,
                                    OrderLifecycleStatus.FILLED if trd_cas.remaining_shares == 0 else OrderLifecycleStatus.PARTIALLY_FILLED,
                                    cls_cas, q_req, q_fill, p_fill,
                                    t_sub_cas - timedelta(minutes=1), t_sub_cas, t_exec_cas, t_term_cas, rsn_cas,
                                )
                            else:
                                self.audit.log_event(
                                    d, oid_cas, trd_cas.trade_id, sym,
                                    OrderLifecycleStatus.EXPIRED, ExecutionClassification.UNPROVEN_UNFILLED,
                                    q_req, 0, None, t_sub_cas - timedelta(minutes=1), t_sub_cas, None, t_term_cas, rsn_cas,
                                )
                            if sym in self.ledger.open_trades and self.ledger.open_trades[sym].remaining_shares > 0:
                                pending_ema20_exits[sym] = self.ledger.open_trades[sym].remaining_shares

                    today_raw_closes[sym] = rec_cas.official_close_price

            # Settle due receivables (including Phase 4 MTM update)
            self.sim.settle_due_receivables(self.ledger, d, today_raw_closes, self.effective_closes)

            # -----------------------------------------------------------------
            # PHASE 4: Post-Finality MTM, Frozen M1-M6 Replay, EMA20 Exit
            # -----------------------------------------------------------------
            n50_pos = n50_pos_map.get(d)
            n50_slice = benchmark_n50_df.iloc[: n50_pos + 1] if n50_pos is not None else benchmark_n50_df.loc[:ts_d]
            n500_pos = n500_pos_map.get(d)
            n500_slice = benchmark_n500_df.iloc[: n500_pos + 1] if n500_pos is not None else benchmark_n500_df.loc[:ts_d]
            b50 = n50_builder.step(n50_slice)
            b500 = n500_builder.step(n500_slice)

            # Compute PIT Nifty 500 breadth quorum natively for M6
            constituents_payload: List[Dict[str, Any]] = []
            for sym, pc_map in pc_lookup.items():
                if not self.universe.is_in_nifty500(sym, d):
                    continue
                pc_row = pc_map.get(d)
                if pc_row is None:
                    continue
                eff_c = self.effective_closes.get_effective_close(sym, d, pc_row["Close"])
                constituents_payload.append(
                    {
                        "symbol": sym,
                        "close": eff_c,
                        "ma20": pc_row["SMA20"],
                        "ma50": pc_row["SMA50"],
                        "ma200": pc_row["SMA200"],
                    }
                )

            if self.config.ablation_mode == AblationMode.UPTREND_LOCKED_BENCHMARK:
                regime = MarketRegime.CONFIRMED_UPTREND
            else:
                regime, _, ftd50, _, ftd500, _ = self.risk_engine.evaluate_regime(
                    b50, b500, constituents_payload, n50_builder.session_count
                )
                n50_builder.rally_active = b50.rally_attempt_active
                n50_builder.rally_day = b50.rally_day
                n50_builder.rally_low = b50.rally_low
                n50_builder.in_correction = b50.in_correction
                n50_builder.correction_low = b50.correction_low
                n50_builder.ftd_status = ftd50
                n500_builder.rally_active = b500.rally_attempt_active
                n500_builder.rally_day = b500.rally_day
                n500_builder.rally_low = b500.rally_low
                n500_builder.in_correction = b500.in_correction
                n500_builder.correction_low = b500.correction_low
                n500_builder.ftd_status = ftd500

                # Sub-Case 2B override if REGIME_GATE_DISABLED_REDUCED_SIZING passes into RiskEngine
                # natively via RiskConfig (already configured in _build_effective_risk_config).

            # EMA20 Trailing Exit Check on open positions (strictly post-CAS finality -> queued for D+1 open)
            for sym, trd in list(self.ledger.open_trades.items()):
                if trd.quarantined or sym not in pc_lookup:
                    continue
                pc_row = pc_lookup[sym].get(d)
                if pc_row is None:
                    continue
                eff_c = self.effective_closes.get_effective_close(sym, d, pc_row["Close"])
                ema20_val = pc_row["EMA20"]
                if self.sim.evaluate_ema20_eod_signal(trd, eff_c, ema20_val):
                    pending_ema20_exits[sym] = trd.remaining_shares

            # Record Daily Equity Curve
            eq_now = self.ledger.compute_net_liquidation_equity(d, today_raw_closes, self.effective_closes)
            if eq_now > peak_eq:
                peak_eq = eq_now
            dd_pct = ((peak_eq - eq_now) / peak_eq) * 100.0 if peak_eq > 0 else 0.0
            daily_ret = ((eq_now - prev_eq) / prev_eq) if prev_eq > 0 else 0.0
            prev_eq = eq_now

            equity_curve.append(
                DailyEquityRecord(
                    session_date=d,
                    free_cash=self.ledger.free_cash,
                    reserved_cash=self.ledger.reserved_cash,
                    receivables=self.ledger.receivables_total,
                    active_holdings_value=round(self.ledger.active_holdings_value(d, today_raw_closes, self.effective_closes), 2),
                    quarantined_value=round(self.ledger.quarantined_value, 2),
                    accrued_liabilities=self.ledger.accrued_liabilities,
                    e_accounting=eq_now,
                    e_net_liquidation=eq_now,
                    e_cleaned=eq_now,
                    regime=regime.value,
                    open_positions_count=len(self.ledger.open_trades),
                    daily_return=daily_ret,
                    drawdown_pct=round(dd_pct, 4),
                )
            )

            # Skip signal generation on final simulation day (no next trading day to execute)
            if day_idx == len(sim_dates) - 1:
                break
            next_d = sim_dates[day_idx + 1]

            # Update weekly M2 cycle states exclusively on week-finalizing session (§12.2, B1 fix!)
            iso_yr, iso_wk, _ = d.isocalendar()
            if bench_weekly_cache is None or last_finalized_week != (iso_yr, iso_wk):
                w_bench = self.weekly_agg.aggregate_from_daily(
                    self.effective_closes.project_dataframe("NIFTY500", n500_slice),
                    include_partial_week=False,
                    as_of_datetime=eod_dt,
                )
                if not w_bench.empty and (w_bench.index[-1].date().isocalendar()[:2] == (iso_yr, iso_wk)):
                    last_finalized_week = (iso_yr, iso_wk)
                    bench_weekly_cache = w_bench
                    for sym, df in working_data.items():
                        end_pos = int(df.index.searchsorted(ts_d, side="right"))
                        if end_pos < 150:
                            continue
                        s_slice = self.effective_closes.project_dataframe(sym, df.iloc[:end_pos])
                        w_sym = self.weekly_agg.aggregate_from_daily(
                            s_slice, include_partial_week=False, as_of_datetime=eod_dt
                        )
                        weekly_cache[sym] = w_sym
                        if len(w_sym) >= 34 and len(bench_weekly_cache) >= 34:
                            metrics = compute_all_metrics(w_sym, bench_weekly_cache)
                            cycle_states[sym] = self.cycle_mgr.step(sym, metrics, prev_state=cycle_states.get(sym))

            # M3 Base progression runs continuously across all sessions so pattern states never freeze stale
            # during DEFENSIVE_PRESERVATION / MARKET_IN_CORRECTION; M4->M6 allocation obeys allow_alloc.
            adapted_candidates: List[AdaptedCandidate] = []
            allow_alloc = (
                regime in (MarketRegime.CONFIRMED_UPTREND, MarketRegime.UPTREND_UNDER_PRESSURE, MarketRegime.RALLY_ATTEMPT)
                or self.config.ablation_mode in (
                    AblationMode.REGIME_GATE_DISABLED_ZERO_SIZING,
                    AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING,
                )
            )

            pending_syms = {o.symbol for o in self.ledger.pending_orders.values()}
            for sym, df in working_data.items():
                if sym in self.ledger.open_trades or sym in pending_syms:
                    continue
                pit_ok, _ = self.universe.evaluate_candidate_eligibility(sym, d)
                if not pit_ok:
                    continue
                cyc = cycle_states.get(sym)
                if cyc is None or cyc.phase != CyclePhase.MARKUP:
                    continue
                pc_row = pc_lookup[sym].get(d)
                if pc_row is None or pc_row["ADTO20_CR"] is None or pc_row["ADTO20_CR"] < 2.00:
                    continue

                sym_pos = df_pos_map[sym].get(d)
                if sym_pos is None or sym_pos + 1 < 40:
                    continue
                # Read-only M7EffectiveCloseSeries projection passed into frozen M3/M4/M5
                s_slice = self.effective_closes.project_dataframe(sym, df.iloc[max(0, sym_pos - 319): sym_pos + 1])
                if len(s_slice) < 40:
                    continue
                b_slice = n500_slice.iloc[-320:]

                prev_base = base_states.get(sym)
                if prev_base is not None:
                    if prev_base.lifecycle_state in (BaseLifecycleState.FAILED, BaseLifecycleState.INVALIDATED):
                        prev_base = None
                    elif prev_base.lifecycle_state == BaseLifecycleState.CONFIRMED_BREAKOUT:
                        bo_d = prev_base.breakout_date or prev_base.as_of_date
                        if (d - bo_d).days > 14:
                            prev_base = None

                c_stage = self.base_counter.evaluate_advance_and_stage(
                    sym, float(s_slice["High"].tail(60).max()), cyc.cycle_number
                )[0]

                # Adapter: M3 _standardize_df checks isinstance(idx[0], date); pass Python date index
                s_base = s_slice.copy(deep=False)
                s_base.index = pd.Index(s_slice.index.date)
                b_base = b_slice.copy(deep=False)
                b_base.index = pd.Index(b_slice.index.date)

                b_state = self.base_detector.evaluate_base(
                    symbol=sym,
                    daily_df=s_base,
                    eval_dt=eod_dt,
                    prev_state=prev_base,
                    benchmark_df=b_base,
                    active_cycle_number=cyc.cycle_number,
                    base_stage=c_stage,
                )
                base_states[sym] = b_state
                if not allow_alloc or b_state is None or b_state.lifecycle_state in (
                    BaseLifecycleState.FAILED,
                    BaseLifecycleState.INVALIDATED,
                ):
                    continue

                setup_res, bo_ev = self.setup_mgr.evaluate_symbol_eod(
                    symbol=sym,
                    df=s_slice,
                    base_state=b_state,
                    eval_dt=eod_dt,
                    cycle_number=cyc.cycle_number,
                    rs_slope_norm=cyc.metrics.rs_slope if cyc.metrics else None,
                )
                if bo_ev is not None and bo_ev.eod_finality_verified and prev_base is not None:
                    pass
                if setup_res is None or not setup_res.is_valid:
                    continue

                scored = self._score_candidate_with_m5(
                    sym, d, s_slice, b_slice, pc_row, cyc, b_state, setup_res
                )
                if scored is None or scored.eligibility.status != EligibilityStatus.BUY_ELIGIBLE:
                    continue

                meta = self.universe.metadata.get(sym)
                sector = meta.sector if meta else "General"
                industry = meta.industry if meta else "General"
                adto_rupees = float(pc_row["ADTO20_CR"]) * 10_000_000.0

                adapted, reject_reason = self.adapter.adapt_candidate(
                    candidate=scored,
                    next_session_date=next_d,
                    unadjusted_closes=causal_ref_closes.get(sym),
                    sector=sector,
                    industry=industry,
                    adto_20=adto_rupees,
                )
                if adapted is not None:
                    adapted_candidates.append(adapted)
                elif reject_reason == "INVALID_POST_ROUNDING_HIERARCHY":
                    order_seq += 1
                    rej_oid = f"REJ_{sym}_{d.strftime('%Y%m%d')}_{order_seq:05d}"
                    self.audit.log_event(
                        d, rej_oid, None, sym, OrderLifecycleStatus.REJECTED,
                        ExecutionClassification.UNPROVEN_UNFILLED,
                        0, 0, None, eod_dt, None, None, eod_dt, reject_reason,
                    )

            # Sync M7 Ledger -> Frozen M6 Ledger and allocate natively via RiskEngine
            if adapted_candidates:
                adapted_candidates.sort(key=lambda a: a.sort_key, reverse=True)
                if (
                    self.config.ablation_mode == AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING
                    and regime in (MarketRegime.MARKET_IN_CORRECTION, MarketRegime.DEFENSIVE_PRESERVATION)
                    and self.pilot_risk_engine is not None
                ):
                    alloc_engine = self.pilot_risk_engine
                    alloc_regime = MarketRegime.RALLY_ATTEMPT
                else:
                    alloc_engine = self.risk_engine
                    alloc_regime = regime

                self.ledger.sync_to_m6_ledger(alloc_engine.ledger, d, today_raw_closes, self.effective_closes)
                if alloc_engine.ledger.active_trading_date is None or d > alloc_engine.ledger.active_trading_date:
                    alloc_engine.advance_trading_session(d)

                alloc_results = alloc_engine.allocate_candidates(adapted_candidates, alloc_regime, d)
                cand_by_sym = {a.symbol: a for a in adapted_candidates}

                for res in alloc_results:
                    if not res.is_approved or res.order_slip is None:
                        continue
                    ac = cand_by_sym[res.symbol]
                    slip = res.order_slip
                    order_seq += 1
                    oid = f"ORD_{res.symbol}_{next_d.strftime('%Y%m%d')}_{order_seq:05d}"
                    next_sched = self.calendar.get_session_schedule(next_d)
                    sub_dt = datetime.combine(next_d, next_sched.t_pre_market if next_sched else time(8, 45), tzinfo=IST)

                    custody = (
                        OrderCustody.BROKER_OMS
                        if ac.order_class == OrderClass.CLASS_A_STOP_LIMIT
                        else OrderCustody.EXCHANGE_BOOK
                    )
                    sim_ord = SimulatedOrder(
                        order_id=oid,
                        symbol=res.symbol,
                        setup_id=ac.setup_id,
                        side=OrderSide.BUY,
                        order_class=ac.order_class,
                        custody=custody,
                        ordered_quantity=slip.shares,
                        trigger_price=ac.trigger_price,
                        limit_price=ac.sim_entry,
                        stop_price=ac.stop_loss,
                        target_2r_price=ac.sim_entry + 2.0 * (ac.sim_entry - ac.stop_loss),
                        tick_size=ac.tick_size,
                        created_date=d,
                        decision_timestamp=eod_dt,
                        submission_timestamp=sub_dt,
                        status=OrderLifecycleStatus.PENDING,
                        regime_at_entry=regime.value,
                        setup_archetype=ac.pattern_type.value if hasattr(ac.pattern_type, "value") else str(ac.pattern_type),
                        sector=ac.sector,
                        industry=ac.industry,
                    )
                    fees_est = self.fee_engine.calculate_charges(
                        res.symbol, next_d, slip.shares, ac.sim_entry, "BUY", mutate_accumulators=False
                    ).total_charges
                    self.ledger.reserve_for_order(sim_ord, fees_est)

        # Build Summaries & Attribution
        all_closed = list(self.ledger.closed_trades)
        open_list = list(self.ledger.open_trades.values())
        all_trades = all_closed + open_list
        open_fees = sum(
            t.total_buy_fees + sum(tr.sell_turnover_fee + tr.dp_fee_debited for tr in t.exit_tranches)
            for t in open_list
        )
        open_dp = sum(sum(tr.dp_fee_debited for tr in t.exit_tranches) for t in open_list)
        overall = MetricsCalculator.compute_summary(
            period_name=f"{start_date.isoformat()}_to_{end_date.isoformat()}",
            equity_curve=equity_curve,
            closed_trades=all_closed,
            initial_equity_override=self.config.initial_equity,
            risk_free_rate_annual=self.config.risk_free_rate_annual,
            annualization_days=self.config.annualization_days,
            open_trades_at_end=len(open_list),
            additional_fees=open_fees,
            additional_dp=open_dp,
            settled_ca_cash_pnl=self.ledger.settled_ca_cash_pnl,
        )
        periods: Dict[str, PerformanceSummary] = {}
        all_years = sorted({r.session_date.year for r in equity_curve})
        for yr in all_years:
            sub_eq = [r for r in equity_curve if r.session_date.year == yr]
            sub_tr = [t for t in all_closed if t.exit_tranches and t.exit_tranches[-1].exit_date.year == yr]
            prev_yr_eq = [r for r in equity_curve if r.session_date.year < yr]
            init_yr = prev_yr_eq[-1].e_net_liquidation if prev_yr_eq else self.config.initial_equity
            yr_open_cnt = sub_eq[-1].open_positions_count if sub_eq else 0
            yr_fees = 0.0
            yr_dp = 0.0
            yr_carry_in = 0
            for t in all_trades:
                if t.entry_date.year == yr:
                    yr_fees += t.total_buy_fees
                for tr in t.exit_tranches:
                    if tr.exit_date.year == yr:
                        yr_fees += tr.sell_turnover_fee + tr.dp_fee_debited
                        yr_dp += tr.dp_fee_debited
                if t.entry_date.year < yr and (
                    not t.exit_tranches or t.remaining_shares > 0 or t.exit_tranches[-1].exit_date.year >= yr
                ):
                    yr_carry_in += 1
            yr_settled_ca_pnl = round(
                sum(
                    rec.realized_pnl
                    for rec in self.ledger.receivables.values()
                    if rec.settled and ((rec.payout_date.year if rec.payout_date else rec.ex_date.year) == yr)
                ),
                2,
            )
            periods[str(yr)] = MetricsCalculator.compute_summary(
                period_name=str(yr),
                equity_curve=sub_eq,
                closed_trades=sub_tr,
                initial_equity_override=init_yr,
                risk_free_rate_annual=self.config.risk_free_rate_annual,
                annualization_days=self.config.annualization_days,
                open_trades_at_end=yr_open_cnt,
                override_fees_paid=yr_fees,
                override_dp_charges=yr_dp,
                cross_year_carry_in_trades=yr_carry_in,
                settled_ca_cash_pnl=yr_settled_ca_pnl,
            )

        setup_attr = MetricsCalculator.compute_group_attribution(all_closed, lambda t: t.setup_archetype)
        regime_attr = MetricsCalculator.compute_group_attribution(all_closed, lambda t: t.regime_at_entry)

        any_intraday_ticks = any(bool(v.get("intraday_ticks")) for v in cas_map.values())
        any_l2_orderbook = any(bool(v.get("has_l2_orderbook")) for v in cas_map.values())
        any_circuits = any(
            v.get("upper_circuit") is not None or v.get("lower_circuit") is not None
            for v in cas_map.values()
        )
        verified_cnt = sum(1 for e in self.audit.events if e.execution_classification == ExecutionClassification.VERIFIED_FILL)
        assumed_cnt = sum(1 for e in self.audit.events if e.execution_classification == ExecutionClassification.ASSUMED_SIMULATION_FILL)
        unfilled_cnt = sum(1 for e in self.audit.events if e.execution_classification == ExecutionClassification.UNPROVEN_UNFILLED)
        data_anomaly_cnt = sum(1 for e in self.audit.events if e.execution_classification == ExecutionClassification.DATA_ANOMALY_HALT)
        ambiguous_cnt = sum(
            1
            for e in self.audit.events
            if e.terminal_reason_code in ("A6_AMBIGUOUS_INTRADAY_ENTRY_STOP", "AMBIGUOUS_INTRADAY_ENTRY_STOP")
        )
        ambiguous_cancelled_cnt = sum(
            1 for e in self.audit.events if e.terminal_reason_code == "A6_AMBIGUOUS_INTRADAY_CANCELLED"
        )

        universe_quality = self.universe.get_universe_quality_metadata()
        price_integrity = {
            "price_basis": effective_price_basis.value,
            "has_raw_execution_bars": has_explicit_raw or (self.config.simulation_mode == SimulationMode.MODE_B_FORWARD_CAUSAL),
            "is_retrospectively_adjusted": effective_price_basis == PriceBasisMode.RETROSPECTIVELY_ADJUSTED_OHLCV_EXPLORATORY,
            "corporate_actions_supplied": total_ca_events,
        }
        execution_quality = {
            "verified_fill_count": verified_cnt,
            "assumed_simulation_fill_count": assumed_cnt,
            "unproven_unfilled_count": unfilled_cnt,
            "data_anomaly_halt_count": data_anomaly_cnt,
            "ambiguous_intraday_entry_stop_count": ambiguous_cnt,
            "ambiguous_intraday_entry_stop_warning_present": ("AMBIGUOUS_INTRADAY_ENTRY_STOP" in warnings_set),
            "a6_ambiguous_cancelled_count": ambiguous_cancelled_cnt,
            "has_intraday_ticks": any_intraday_ticks,
            "has_l2_orderbook": any_l2_orderbook,
        }
        unavailable_feeds: List[str] = []
        if not has_explicit_raw and self.config.simulation_mode != SimulationMode.MODE_B_FORWARD_CAUSAL:
            unavailable_feeds.append("RAW_UNADJUSTED_OHLCV_ARCHIVE")
        if total_ca_events == 0:
            unavailable_feeds.append("CORPORATE_ACTION_EX_DATE_ARCHIVE")
        if not any_intraday_ticks:
            unavailable_feeds.append("INTRADAY_L1_TICKS")
        if not any_l2_orderbook:
            unavailable_feeds.append("INTRADAY_L2_ORDERBOOK")
        if not any_circuits:
            unavailable_feeds.append("NSE_HISTORICAL_CIRCUIT_BANDS")
        if cas_sessions_executed == 0:
            unavailable_feeds.append("CAS_ELIGIBILITY_AND_EQUILIBRIUM_ARCHIVE")
        if pcas_sessions_executed == 0:
            unavailable_feeds.append("PCAS_HISTORICAL_SCHEDULE_ARCHIVE")
        if spos_sessions_executed == 0:
            unavailable_feeds.append("SPOS_EVENT_FEED")

        event_path_coverage = {
            "ca_events_supplied": total_ca_events,
            "ca_events_executed": ca_events_executed,
            "cas_sessions_executed": cas_sessions_executed,
            "cas_zero_eq_sessions": cas_zero_eq_sessions,
            "pcas_sessions_executed": pcas_sessions_executed,
            "spos_sessions_executed": spos_sessions_executed,
            "spos_paused_sessions": spos_paused_sessions,
            "unavailable_event_feeds": unavailable_feeds,
        }

        return BacktestResult(
            config=self.config,
            equity_curve=equity_curve,
            trades=all_trades,
            audit_log=self.audit.events,
            overall_summary=overall,
            period_summaries=periods,
            setup_attribution=setup_attr,
            regime_attribution=regime_attr,
            disclosures=disclosures,
            warnings=warnings_set,
            cas_official_finalized_dates=sorted(self.effective_closes.finalized_cas_dates),
            ablation_label=self.config.ablation_mode.value,
            universe_quality=universe_quality,
            price_integrity=price_integrity,
            execution_quality=execution_quality,
            event_path_coverage=event_path_coverage,
        )

    @staticmethod
    def _precompute_causal_columns(df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        close = out["Close"].astype(float)
        vol = out["Volume"].astype(float)
        out["EMA20"] = close.ewm(span=20, adjust=False).mean()
        out["SMA20"] = close.rolling(20, min_periods=20).mean()
        out["SMA50"] = close.rolling(50, min_periods=50).mean()
        out["SMA200"] = close.rolling(200, min_periods=200).mean()
        out["ADV20_PREV"] = vol.rolling(20, min_periods=15).mean().shift(1)
        dollar_vol_cr = (close * vol) / 10_000_000.0
        out["ADTO20_CR"] = dollar_vol_cr.rolling(20, min_periods=15).mean()
        return out

    @staticmethod
    def _score_candidate_with_m5(
        symbol: str,
        eval_date: date,
        stock_slice: pd.DataFrame,
        bench_slice: pd.DataFrame,
        pc_row: pd.Series,
        cyc: CycleState,
        b_state: BaseState,
        setup_res: SetupPatternResult,
    ) -> Optional[ScoredCandidate]:
        closes = stock_slice["Close"].astype(float)
        vols = stock_slice["Volume"].astype(float)
        n_obs = len(stock_slice)
        curr_close = float(closes.iloc[-1])
        ath_lifetime = float(stock_slice["High"].max())
        high_52w = float(stock_slice["High"].tail(252).max())

        # Overhead peak above pivot if below ATH
        high_overhead: Optional[float] = None
        if setup_res.pivot_price < 0.98 * ath_lifetime:
            cand_oh = float(stock_slice["High"].max())
            if cand_oh > setup_res.pivot_price:
                high_overhead = cand_oh

        # Up/down volume ratio & dry-up ratio over last 50/20 bars
        diffs = closes.diff()
        up_v = float(vols.tail(50)[diffs.tail(50) > 0].sum())
        dn_v = float(vols.tail(50)[diffs.tail(50) < 0].sum())
        up_down_ratio = (up_v / dn_v) if dn_v > 0 else (2.0 if up_v > 0 else 1.0)
        sma5_v = float(vols.tail(5).mean())
        sma20_v = float(vols.tail(20).mean())
        dry_up_ratio = (sma5_v / sma20_v) if sma20_v > 0 else None

        # Relative closes dict for M5 Gate 11 / C3
        aligned_b = bench_slice["Close"].reindex(stock_slice.index).ffill().dropna()
        common_idx = stock_slice.index.intersection(aligned_b.index)
        s_dict: Dict[int, float] = {}
        b_dict: Dict[int, float] = {}
        for horizon in (0, 21, 63, 126, 252):
            if len(common_idx) > horizon:
                ts_h = common_idx[-(horizon + 1)]
                s_dict[horizon] = float(stock_slice.loc[ts_h, "Close"])
                b_dict[horizon] = float(aligned_b.loc[ts_h])
            elif horizon == 252 and len(common_idx) >= 228:
                ts_h = common_idx[0]
                s_dict[252] = float(stock_slice.loc[ts_h, "Close"])
                b_dict[252] = float(aligned_b.loc[ts_h])

        prior_gain = None
        if len(closes) >= 150 and float(closes.iloc[-150]) > 0:
            prior_gain = ((curr_close - float(closes.iloc[-150])) / float(closes.iloc[-150])) * 100.0

        sma50_val = float(pc_row["SMA50"]) if pd.notna(pc_row["SMA50"]) else None
        sma200_val = float(pc_row["SMA200"]) if pd.notna(pc_row["SMA200"]) else None
        ema20_val = float(pc_row["EMA20"]) if pd.notna(pc_row["EMA20"]) else None

        circuit_contract = CircuitBandContract(
            symbol=symbol,
            trading_date=eval_date,
            status="SKIPPED_HISTORICAL_DATA_UNAVAILABLE",
            source="HISTORICAL_REPLAY",
        )

        return ScoringEngine.evaluate_candidate(
            symbol=symbol,
            eval_date=eval_date,
            setup=setup_res,
            base_geometry=b_state.geometry,
            ath_lifetime=ath_lifetime,
            high_52w=high_52w,
            high_overhead=high_overhead,
            close_price=curr_close,
            base_lifecycle_state=b_state.lifecycle_state,
            base_stage=b_state.base_stage,
            is_base_on_base=b_state.is_base_on_base,
            near_escalation=b_state.near_escalation,
            cycle_phase=cyc.phase,
            cycle_reset_status=cyc.reset_status,
            cycle_confidence=cyc.confidence,
            stock_closes=s_dict,
            benchmark_closes=b_dict,
            calendar_listing_age=max(300, n_obs),
            n_observations=n_obs,
            up_down_ratio=up_down_ratio,
            dry_up_ratio=dry_up_ratio,
            n_up_down_bars=min(50, n_obs),
            n_dry_up_bars=min(20, n_obs),
            prior_trend_gain_pct=prior_gain,
            n_prior_trend_bars=min(150, n_obs),
            ema20=ema20_val,
            sma50=sma50_val,
            sma200=sma200_val,
            slope50="RISING" if (sma50_val and sma200_val and sma50_val > sma200_val) else "FLATTENING",
            slope200="RISING" if (sma200_val and curr_close > sma200_val) else "FLATTENING",
            n_obs_ma=n_obs,
            adto_cr=float(pc_row["ADTO20_CR"]),
            n_volume_bars=min(20, n_obs),
            circuit_contract=circuit_contract,
            is_replay=True,
            enforce_circuit_replay=False,
        )


def export_backtest_artifacts(result: BacktestResult, output_dir: Path) -> Dict[str, Path]:
    """Export trade-level CSV, equity-curve CSV, and JSON summary to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    tag = result.ablation_label.lower()

    eq_path = output_dir / f"equity_curve_{tag}.csv"
    with open(eq_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "date", "free_cash", "reserved_cash", "receivables", "active_holdings_value",
            "quarantined_value", "accrued_liabilities", "e_accounting", "e_net_liquidation",
            "e_cleaned", "regime", "open_positions_count", "daily_return", "drawdown_pct",
        ])
        for r in result.equity_curve:
            writer.writerow([
                r.session_date.isoformat(), f"{r.free_cash:.2f}", f"{r.reserved_cash:.2f}",
                f"{r.receivables:.2f}", f"{r.active_holdings_value:.2f}", f"{r.quarantined_value:.2f}",
                f"{r.accrued_liabilities:.2f}", f"{r.e_accounting:.2f}", f"{r.e_net_liquidation:.2f}",
                f"{r.e_cleaned:.2f}", r.regime, r.open_positions_count, f"{r.daily_return:.6f}", f"{r.drawdown_pct:.4f}",
            ])

    trd_path = output_dir / f"trades_{tag}.csv"
    with open(trd_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "trade_id", "symbol", "setup_archetype", "regime_at_entry", "entry_date",
            "initial_shares", "remaining_shares", "entry_price", "initial_stop", "active_stop",
            "target_2r_price", "r_total", "total_buy_fees", "remaining_cost_basis", "quarantined",
            "realized_net_pnl", "realized_r_multiple", "pnl_state", "tranches_count", "exit_dates", "exit_reasons",
        ])
        for t in result.trades:
            writer.writerow([
                t.trade_id, t.symbol, t.setup_archetype, t.regime_at_entry, t.entry_date.isoformat(),
                t.initial_shares, t.remaining_shares, f"{t.entry_price:.4f}", f"{t.initial_stop:.2f}",
                f"{t.active_stop:.2f}", f"{t.target_2r_price:.2f}", f"{t.r_total:.2f}", f"{t.total_buy_fees:.2f}",
                f"{t.remaining_cost_basis:.2f}", str(t.quarantined),
                f"{t.realized_net_pnl:.2f}", f"{t.realized_r_multiple:.4f}", t.pnl_state.value,
                len(t.exit_tranches),
                "|".join(tr.exit_date.isoformat() for tr in t.exit_tranches),
                "|".join(tr.exit_reason for tr in t.exit_tranches),
            ])

    run_config_dict = {
        k: (v.value if hasattr(v, "value") else v)
        for k, v in asdict(result.config).items()
    }
    run_config_dict["cas_official_finalized_dates"] = [d.isoformat() for d in result.cas_official_finalized_dates]

    out_paths: Dict[str, Path] = {"equity_curve": eq_path, "trades": trd_path}

    summary_path = output_dir / f"summary_{tag}.json"
    payload = {
        "ablation": result.ablation_label,
        "run_config": run_config_dict,
        "overall": result.overall_summary.__dict__,
        "periods": {k: v.__dict__ for k, v in result.period_summaries.items()},
        "setup_attribution": result.setup_attribution,
        "regime_attribution": result.regime_attribution,
        "universe_quality": result.universe_quality,
        "price_integrity": result.price_integrity,
        "execution_quality": result.execution_quality,
        "event_path_coverage": result.event_path_coverage,
        "disclosures": result.disclosures,
        "warnings": result.warnings,
        "audit_events_count": len(result.audit_log),
    }
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)
    out_paths["summary"] = summary_path

    for yr, yr_sum in result.period_summaries.items():
        yr_path = output_dir / f"report_{yr}_{tag}.json"
        yr_closed = [t for t in result.trades if t.remaining_shares == 0 and t.exit_tranches and str(t.exit_tranches[-1].exit_date.year) == yr]
        yr_payload = {
            "ablation": result.ablation_label,
            "period": yr,
            "run_config": run_config_dict,
            "summary": yr_sum.__dict__,
            "setup_attribution": MetricsCalculator.compute_group_attribution(yr_closed, lambda t: t.setup_archetype),
            "regime_attribution": MetricsCalculator.compute_group_attribution(yr_closed, lambda t: t.regime_at_entry),
            "universe_quality": result.universe_quality,
            "price_integrity": result.price_integrity,
            "execution_quality": result.execution_quality,
            "event_path_coverage": result.event_path_coverage,
            "disclosures": result.disclosures,
            "warnings": result.warnings,
        }
        with open(yr_path, "w", encoding="utf-8") as f:
            json.dump(yr_payload, f, indent=2, default=str)
        out_paths[f"report_{yr}"] = yr_path

    return out_paths
