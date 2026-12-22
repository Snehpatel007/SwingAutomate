"""Unit and integration tests for V7 Universe Cleanup + 2.0R Partial Profit Reversion."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import zoneinfo

import numpy as np
import pandas as pd

from swing_automate.backtest_engine.execution_sim import AdaptedCandidate, OrderType, SessionMarketSnapshot
from swing_automate.backtest_engine.fee_engine import FourEraFeeEngine
from swing_automate.backtest_engine.ledger_accounting import M7PortfolioLedger, Mode2AuditLogger
from swing_automate.backtest_engine.models import (
    AblationMode,
    BacktestConfig,
    OrderClass,
    OrderCustody,
    OrderLifecycleStatus,
    OrderSide,
    PriceBasisMode,
    RatchetState,
    SimulatedOrder,
    SimulationMode,
    UniverseScope,
)
from swing_automate.data_foundation.models import CircuitBandKind
from swing_automate.research_backtest import (
    BacktestVariant,
    CommonEquityUniverseEvaluator,
    ControlledRiskEnvelope,
    DynamicTrailingStopEngine,
    HistoricalFoundationDataLoader,
    IsolatedStrategySimulator,
    SetupQualityOverhaulConfig,
    TrailingStopConfig,
    TrailingStopMethod,
    UniverseCleanupConfig,
    V7UniverseCleanupReporter,
    compute_target_at_r_multiple,
)
from swing_automate.research_backtest.signal_scanner import (
    BreakoutSignalRecord,
    Level1DailyRegime,
    STRATEGY_NAMES,
    SignalScanResult,
)
from swing_automate.research_backtest.universe_cleanup import MarketCapRecord
from swing_automate.scoring_engine.models import EligibilityStatus, ScoredCandidate
from swing_automate.setup_engine.models import SetupPatternType
from tests.unit.test_research_backtest_harness import _seed_synthetic_foundation_db

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def test_universe_cleanup_classification_and_footer_guard(tmp_path: Path) -> None:
    # Build synthetic NSE mcap, etf, equity_l files including exchange footer aggregate rows
    mcap_p = tmp_path / "mcap.csv"
    mcap_p.write_text(
        "\n".join(
            [
                "Trade Date,Symbol,Series,Security Name,Category,Last Trade Date,Face Value(Rs.),Issue Size,Close Price/Paid up value(Rs.),Market Cap(Rs.)",
                "18 DEC 2026,MIDCAPEQ,EQ,MIDCAP INDIA LTD,Listed,18 DEC 2026,10.00,1000000,500.00,150000000000.00",
                "18 DEC 2026,EXACT70K,EQ,EXACT SEVENTY K LTD,Listed,18 DEC 2026,10.00,1000000,700.00,700000000000.00",
                "18 DEC 2026,MEGACAP,EQ,MEGA CORP LTD,Listed,18 DEC 2026,10.00,1000000,1000.00,750000000000.00",
                "18 DEC 2026,RENAMEDNOW,EQ,TAJ GVK NEW,Listed,18 DEC 2026,2.00,1000000,300.00,18000000000.00",
                "18 DEC 2026,TOTAL,EQ,TOTAL TRANSPORT SYS LTD,Listed,18 DEC 2026,10.00,16126973,79.35,1279997847.00",
                "18 DEC 2026,SOMEINVIT,IV,INFRA TRUST,Listed,18 DEC 2026,100.00,1000000,100.00,50000000000.00",
                "18 DEC 2026,Listed,,,, ,0.00,0,0.00,507346017003665.10",
                "18 DEC 2026,Permitted,,,, ,0.00,0,0.00,3766574347818.00",
                "18 DEC 2026,Total,,,, ,0.00,0,0.00,511112591351483.10",
            ]
        ),
        encoding="latin1",
    )
    etf_p = tmp_path / "etf.csv"
    etf_p.write_text(
        "SYMBOL,SECURITY\nEXCHETF,KOTAK EXCHANGE ETF\n",
        encoding="latin1",
    )
    eq_p = tmp_path / "equity_l.csv"
    eq_p.write_text(
        "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
        "RENAMEDNOW,Taj GVK Renamed,EQ,01-JAN-2005,2,1,INE586B01026,2\n",
        encoding="latin1",
    )

    cfg = UniverseCleanupConfig(
        max_market_cap_cr=70_000.0,
        exclude_missing_market_cap=True,
        snapshot_date="2026-12-18",
        mcap_csv_path=mcap_p,
        etf_csv_path=etf_p,
        equity_l_csv_path=eq_p,
    )
    ev = CommonEquityUniverseEvaluator(config=cfg)

    sec_rows = [
        {"canonical_isin": "INE100A01011", "current_symbol": "MIDCAPEQ", "company_name": "Midcap India Ltd", "is_etf_raw": 0},
        {"canonical_isin": "INE101A01011", "current_symbol": "EXACT70K", "company_name": "Exact Seventy K Ltd", "is_etf_raw": 0},
        {"canonical_isin": "INE102A01011", "current_symbol": "MEGACAP", "company_name": "Mega Corp Ltd", "is_etf_raw": 0},
        {"canonical_isin": "INE103A01011", "current_symbol": "MISSINGMC", "company_name": "Missing Mcap Ltd", "is_etf_raw": 0},
        {"canonical_isin": "INE586B01026", "current_symbol": "TAJGVK", "company_name": "Taj GVK Hotels", "is_etf_raw": 0},
        {"canonical_isin": "INE336X01012", "current_symbol": "TOTAL", "company_name": "Total Transport Sys Ltd", "is_etf_raw": 0},
        {"canonical_isin": "INF174KA1HJ8", "current_symbol": "GOLD1", "company_name": "Kotak Gold", "is_etf_raw": 0},
        {"canonical_isin": "INF999Z01001", "current_symbol": "LIQUIDMF", "company_name": "Some Mutual Fund Unit", "is_etf_raw": 0},
        {"canonical_isin": "IN9155A01020", "current_symbol": "TATAMTRDVR", "company_name": "Tata Motors DVR", "is_etf_raw": 0},
        {"canonical_isin": "INE200A01011", "current_symbol": "EXCHETF", "company_name": "Listed in ETF file", "is_etf_raw": 0},
        {"canonical_isin": "INE201A01011", "current_symbol": "SOMEINVIT", "company_name": "Infra Trust", "is_etf_raw": 0},
    ]
    cls_map, audit = ev.evaluate_all(sec_rows)

    assert audit.total_securities_before_filter == 11
    assert audit.removed_mcap_above_ceiling_count == 1  # MEGACAP (75k Cr)
    assert audit.removed_missing_mcap_count == 1  # MISSINGMC
    assert audit.removed_etf_count == 1  # EXCHETF in etf.csv
    assert audit.removed_mf_non_equity_count == 2  # GOLD1 + LIQUIDMF (INF*)
    assert audit.removed_dvr_non_standard_count == 1  # TATAMTRDVR (IN9*)
    assert audit.removed_non_eq_series_count == 1  # SOMEINVIT (Series IV)
    assert audit.securities_remaining == 4  # MIDCAPEQ, EXACT70K, TAJGVK->RENAMEDNOW, TOTAL
    assert cls_map["INE100A01011"].passed_full_universe is True  # 15,000 Cr <= 70k
    assert cls_map["INE101A01011"].passed_full_universe is True  # 70,000 Cr == 70k boundary
    assert cls_map["INE102A01011"].exclusion_category == "MCAP_GT_CEILING"
    assert cls_map["INE103A01011"].exclusion_category == "MISSING_MCAP"
    assert cls_map["INE586B01026"].passed_full_universe is True  # Renamed resolved via EQUITY_L -> RENAMEDNOW (1,800 Cr)
    assert cls_map["INE336X01012"].passed_full_universe is True  # TOTAL resolved to 128 Cr, NOT 51,111,259 Cr footer!
    assert abs((cls_map["INE336X01012"].market_cap_cr or 0.0) - 128.0) < 0.01
    assert cls_map["INF174KA1HJ8"].passed_full_universe is False
    assert cls_map["INF999Z01001"].exclusion_category == "MF_NON_EQUITY"
    assert cls_map["IN9155A01020"].exclusion_category == "DVR_NON_STANDARD"
    assert cls_map["INE200A01011"].exclusion_category == "ETF"
    assert cls_map["INE201A01011"].exclusion_category == "NON_EQ_SERIES"


def test_real_nse_snapshot_excludes_footer_and_validates_known_securities() -> None:
    ev = CommonEquityUniverseEvaluator()
    assert ev.config.snapshot_date == "2026-12-18"
    # TOTAL footer bug must never leak: TOTAL stock must be small-cap (~128 Cr), not >70k Cr
    tot = ev.classify_security(canonical_isin="INE336X01012", db_symbol="TOTAL", company_name="TOTAL TRANSPORT SYS LTD")
    assert tot.passed_full_universe is True
    assert tot.market_cap_cr is not None and tot.market_cap_cr < 500.0
    # SUNPHARMA & HDFCBANK > 70,000 Cr excluded
    sun = ev.classify_security(canonical_isin="INE044A01036", db_symbol="SUNPHARMA", company_name="Sun Pharma")
    assert sun.exclusion_category == "MCAP_GT_CEILING"
    assert sun.passed_full_universe is False
    # INF* ETF & IN9* DVR excluded regardless of is_etf_flag=0
    gld = ev.classify_security(canonical_isin="INF174KA1HJ8", db_symbol="GOLD1", company_name="KOTAKGOLD", is_etf_flag=0)
    assert gld.passed_full_universe is False
    dvr = ev.classify_security(canonical_isin="IN9155A01020", db_symbol="TATAMTRDVR", company_name="Tata Motors DVR", is_etf_flag=0)
    assert dvr.exclusion_category == "DVR_NON_STANDARD"
    # Renamed TAJGVK -> KRISHNAGVK resolved cleanly via EQUITY_L_latest.csv
    taj = ev.classify_security(canonical_isin="INE586B01026", db_symbol="TAJGVK", company_name="Taj GVK Hotels")
    assert taj.passed_full_universe is True
    assert taj.snapshot_symbol == "KRISHNAGVK"


def test_2r_partial_booking_and_s_net_be_cost_stop_no_trailing() -> None:
    cfg = BacktestConfig(
        initial_equity=500_000.0,
        simulation_mode=SimulationMode.MODE_B_FORWARD_CAUSAL,
        ablation_mode=AblationMode.REGIME_GATE_DISABLED_REDUCED_SIZING,
        universe_scope=UniverseScope.ALL_NSE_EQ_PIT,
        price_basis_mode=PriceBasisMode.RAW_UNADJUSTED_WITH_PIT_CA,
        enforce_circuit_replay=True,
    )
    fee_engine = FourEraFeeEngine()
    audit = Mode2AuditLogger()
    ledger = M7PortfolioLedger(cfg, fee_engine, audit)
    entry_dt = date(2024, 6, 3)
    entry_px = 500.0
    stop_px = 470.0  # 6.00% <= 8.00%
    tick = 0.05
    qty = 40

    _, r_tot, s_be, p_20r = compute_target_at_r_multiple(
        fee_engine, entry_dt, qty, entry_px, stop_px, tick, r_multiple=2.0
    )
    assert s_be > entry_px  # Fee-inclusive net breakeven > raw entry price
    buy_ch = fee_engine.calculate_charges("INE001A01036", entry_dt, qty, entry_px, "BUY", mutate_accumulators=False)
    sell_ch = fee_engine.calculate_charges("INE001A01036", entry_dt, qty, p_20r, "SELL", mutate_accumulators=False)
    net_if_2r = qty * (p_20r - entry_px) - buy_ch.total_charges - sell_ch.total_charges
    assert net_if_2r >= 2.0 * r_tot - 5.0

    ord_obj = SimulatedOrder(
        order_id="ORD_2R_1",
        symbol="INE001A01036",
        setup_id="STP_1",
        side=OrderSide.BUY,
        order_class=OrderClass.CLASS_A_STOP_LIMIT,
        custody=OrderCustody.BROKER_OMS,
        ordered_quantity=qty,
        trigger_price=entry_px,
        limit_price=entry_px,
        stop_price=stop_px,
        target_2r_price=p_20r,
        tick_size=tick,
        created_date=date(2024, 6, 2),
        decision_timestamp=datetime(2024, 6, 2, 16, 0, tzinfo=IST),
        submission_timestamp=datetime(2024, 6, 3, 8, 45, tzinfo=IST),
        status=OrderLifecycleStatus.PENDING,
        regime_at_entry="CONFIRMED_UPTREND",
        setup_archetype="FLAT_BASE_SHELF",
        sector="General",
        industry="General",
    )
    ledger.reserve_for_order(ord_obj, buy_ch.total_charges)
    trd = ledger.apply_entry_fill(ord_obj, qty, entry_px, entry_dt, tick)

    eng = DynamicTrailingStopEngine(
        TrailingStopConfig(
            method=TrailingStopMethod.COST_STOP_S_NET_BE_AND_EMA20_RUNNER,
            partial_target_r_label="2.0R",
        )
    )
    tstate = eng.init_state(
        trade_id=trd.trade_id,
        symbol=trd.symbol,
        entry_price=entry_px,
        initial_stop=stop_px,
        target_price=p_20r,
        partial_book_fraction=0.50,
        target_calculation="TEST_2.0R",
        s_net_be_price=s_be,
        tick_size=tick,
    )

    # Hit +2.0R intraday -> books 50% (20 shares) ONCE, moves remaining stop to S_net_be (accounting for tx costs)
    bar_hit = SessionMarketSnapshot(
        symbol=trd.symbol,
        session_date=date(2024, 6, 5),
        open_price=505.0,
        high_price=p_20r + 2.0,
        low_price=503.0,
        close_price=p_20r + 1.0,
        volume=150_000,
        adv20_prev=100_000.0,
    )
    trs, _ = eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_hit, ledger=ledger, fee_engine=fee_engine,
        settle_date=date(2024, 6, 6), cap_shares=10_000, tick_size=tick,
    )
    assert len(trs) == 1
    assert trs[0].shares == 20
    assert trs[0].exit_reason == "TARGET_2.0R_PARTIAL"
    assert tstate.partial_booked is True
    assert tstate.active_stop == s_be
    assert trd.active_stop == s_be
    assert trd.ratchet_state == RatchetState.REMAINING_STOP_RATCHETED

    # Further rally must NOT trail stop above s_be
    adj = eng.update_eod_trailing_stop(
        trade=trd, tstate=tstate, session_date=date(2024, 6, 6),
        high_today=750.0, close_today=740.0, atr14=10.0, swing_low=650.0, ema20=620.0,
        fee_engine=fee_engine, tick_size=tick, next_session_date=date(2024, 6, 7),
    )
    assert adj is None
    assert tstate.active_stop == s_be

    # Stopping out at s_be exits remaining 20 at COST_PRICE_STOP_HIT
    bar_stop = SessionMarketSnapshot(
        symbol=trd.symbol,
        session_date=date(2024, 6, 7),
        open_price=s_be + 3.0,
        high_price=s_be + 5.0,
        low_price=s_be - 0.10,
        close_price=s_be + 1.0,
        volume=100_000,
        adv20_prev=100_000.0,
    )
    trs2, _ = eng.evaluate_session_exits(
        trade=trd, tstate=tstate, bar=bar_stop, ledger=ledger, fee_engine=fee_engine,
        settle_date=date(2024, 6, 10), cap_shares=10_000, tick_size=tick,
    )
    assert len(trs2) == 1
    assert trs2[0].exit_reason == "COST_PRICE_STOP_HIT"
    assert trs2[0].exit_price == s_be
    assert trd.remaining_shares == 0


def test_e2e_simulator_universe_cleanup_blocks_etf_and_megacap_before_m6() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_p = _seed_synthetic_foundation_db(tmp_path)
        bundle = HistoricalFoundationDataLoader(db_p).load(
            warmup_start=date(2022, 12, 1), eval_start=date(2024, 1, 1), eval_end=date(2024, 3, 29)
        )
        dates = bundle.all_trading_dates
        eval_i = dates.index(bundle.eval_trading_dates[0])

        # Pick 1 real common equity from synthetic seed
        real_isin = next(k for k in bundle.securities.keys() if k.startswith("INE"))
        sym_real = bundle.securities[real_isin].current_symbol

        # Shape bars on real_isin so Day eval_i+1 triggers buy fill cleanly, eval_i+2 hits +2.0R net, eval_i+4 closes < EMA20 -> eval_i+5 open
        df_b = bundle.raw_bars_by_isin[real_isin].copy()
        for i in range(eval_i + 1):
            df_b.iloc[i, df_b.columns.get_loc("Open")] = 100.0
            df_b.iloc[i, df_b.columns.get_loc("High")] = 100.4
            df_b.iloc[i, df_b.columns.get_loc("Low")] = 99.6
            df_b.iloc[i, df_b.columns.get_loc("Close")] = 100.0
        df_b.iloc[eval_i + 1, df_b.columns.get_loc("Open")] = 101.0
        df_b.iloc[eval_i + 1, df_b.columns.get_loc("High")] = 102.0
        df_b.iloc[eval_i + 1, df_b.columns.get_loc("Low")] = 100.8
        df_b.iloc[eval_i + 1, df_b.columns.get_loc("Close")] = 101.8
        df_b.iloc[eval_i + 2, df_b.columns.get_loc("Open")] = 102.0
        df_b.iloc[eval_i + 2, df_b.columns.get_loc("High")] = 118.0  # hits +2.0R net (~114.xx)
        df_b.iloc[eval_i + 2, df_b.columns.get_loc("Low")] = 101.5
        df_b.iloc[eval_i + 2, df_b.columns.get_loc("Close")] = 116.0
        df_b.iloc[eval_i + 3, df_b.columns.get_loc("Open")] = 116.0
        df_b.iloc[eval_i + 3, df_b.columns.get_loc("High")] = 117.0
        df_b.iloc[eval_i + 3, df_b.columns.get_loc("Low")] = 104.0
        df_b.iloc[eval_i + 3, df_b.columns.get_loc("Close")] = 105.0
        df_b.iloc[eval_i + 4, df_b.columns.get_loc("Open")] = 104.0
        df_b.iloc[eval_i + 4, df_b.columns.get_loc("High")] = 105.0
        df_b.iloc[eval_i + 4, df_b.columns.get_loc("Low")] = 101.4
        df_b.iloc[eval_i + 4, df_b.columns.get_loc("Close")] = 101.5
        df_b.iloc[eval_i + 5, df_b.columns.get_loc("Open")] = 102.5
        df_b.iloc[eval_i + 5, df_b.columns.get_loc("High")] = 104.0
        df_b.iloc[eval_i + 5, df_b.columns.get_loc("Low")] = 102.0
        df_b.iloc[eval_i + 5, df_b.columns.get_loc("Close")] = 103.0
        bundle.raw_bars_by_isin[real_isin] = df_b

        bo_d = dates[eval_i + 1]
        dec_d = dates[eval_i]
        det_d = dates[eval_i - 1]

        # Build dummy signals: 1 INF* fake ETF, 1 >70k Cr stock, 1 valid common equity <= 70k Cr
        from unittest.mock import MagicMock

        def _mk_sig(sig_id: str, isin: str, sym: str, bid: str) -> BreakoutSignalRecord:
            dummy_sc = MagicMock(spec=ScoredCandidate)
            ac = AdaptedCandidate(
                original_candidate=dummy_sc,
                symbol=isin,
                setup_id="STP",
                order_class=OrderClass.CLASS_A_STOP_LIMIT,
                order_type=OrderType.BUY_MARKETABLE_LIMIT,
                tick_size=0.05,
                trigger_price=101.0,
                sim_entry=101.20,
                stop_loss=95.0,
                risk_pct=6.13,
                net_score=85.0,
                sort_key=(85.0, 0),
                sector="General",
                industry="General",
                adto_20=50_000_000.0,
                circuit_band_pct=20.0,
                base_stage=1,
                quality_tier="Q1",
                pattern_type=SetupPatternType.FLAT_BASE_SHELF,
                eligibility=EligibilityStatus.BUY_ELIGIBLE,
                is_exceptional=False,
            )
            return BreakoutSignalRecord(
                signal_id=sig_id,
                canonical_isin=isin,
                symbol=sym,
                company_name=sym,
                strategy="FLAT_BASE_SHELF",
                setup_id="STP",
                base_id=bid,
                setup_detection_date=det_d,
                breakout_date=bo_d,
                next_session_date=bo_d,
                year=bo_d.year,
                month=bo_d.month,
                pivot_price=100.0,
                entry_reference=101.0,
                sim_entry_price=101.20,
                initial_stop_loss=95.0,
                risk_per_share=6.20,
                signal_status="BUY_ELIGIBLE",
                failed_gates=(),
                restricted_gates=(),
                circuit_band_kind=CircuitBandKind.FIXED_BAND,
                circuit_observed_pct=20.0,
                level1_regime_at_breakout="L1_CONFIRMED_UPTREND",
                is_young_ipo_isolated_path=False,
                sector="General",
                industry="General",
                adto20_inr=50_000_000.0,
                adapted_candidate=ac,
                scored_candidate=dummy_sc,
                trade_execution_status="ELIGIBLE_AWAITING_SIM",
                signal_mode="PRE_BREAKOUT_STOP_LIMIT",
                signal_decision_date=dec_d,
                trigger_price=101.0,
                max_chase_limit=102.0,
                chartink_passed=True,
                v7_passed=True,
            )

        sig_inf = _mk_sig("S_INF", "INF174KA1HJ8", "GOLD1", "B_INF")
        sig_mega = _mk_sig("S_MEGA", "INE044A01036", "SUNPHARMA", "B_MEGA")
        sig_ok = _mk_sig("S_OK", real_isin, sym_real, "B_OK")

        # Configure snapshot allowing real_isin (5,000 Cr) and rejecting SUNPHARMA (500,000 Cr) & GOLD1 (INF*)
        mcap_map = {
            sym_real.upper(): MarketCapRecord("18 DEC 2026", sym_real.upper(), "EQ", "Eligible Stock", "Listed", 5e10, 5_000.0),
            "SUNPHARMA": MarketCapRecord("18 DEC 2026", "SUNPHARMA", "EQ", "Sun Pharma", "Listed", 5e12, 500_000.0),
        }
        u_eval = CommonEquityUniverseEvaluator(
            mcap_by_symbol=mcap_map,
            etf_symbols=set(),
            latest_symbol_by_isin={},
        )
        l1 = {
            dt: Level1DailyRegime(
                session_date=dt, n50_posture="CONFIRMED_UPTREND", n500_posture="CONFIRMED_UPTREND",
                n50_ftd="NONE", n500_ftd="NONE", n50_dd25=0, n500_dd25=0, combined_l1_regime="L1_CONFIRMED_UPTREND",
            )
            for dt in dates
        }
        scan = SignalScanResult(
            level1_regimes=l1,
            setup_detections=[],
            breakout_signals=[],
            circuit_audit_records=[],
            ca_blocked_evaluations=[],
            ipo_gate1_incompatibility_count=0,
            v7_early_breakout_signals=[sig_inf, sig_mega, sig_ok],
        )
        env = ControlledRiskEnvelope()
        assert env.max_open_positions == 2

        res = IsolatedStrategySimulator(
            bundle,
            scan,
            initial_equity=500_000.0,
            variant=BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
            controlled_risk_envelope=env,
            universe_cleanup_evaluator=u_eval,
        ).run_strategy("FLAT_BASE_SHELF")

        # Verify INF and >70k Cr signals were excluded BEFORE portfolio selection
        assert res.skipped_universe_count == 2
        assert len(res.trades) == 1
        trd = res.trades[0]
        assert trd.canonical_isin == real_isin
        assert trd.partial_exit_reason == "TARGET_2.0R_PARTIAL"
        assert trd.s_net_be_price is not None
        assert trd.stop_after_partial is not None and trd.stop_after_partial >= trd.s_net_be_price - 0.05
        assert len(trd.stop_adjustments) == 1  # No trailing stop!

        # Verify reporter produces required reports cleanly
        empty_res = IsolatedStrategySimulator(
            bundle, scan, initial_equity=500_000.0,
            variant=BacktestVariant.MODE_D_V7_UNIVERSE_CLEANUP_2R,
            controlled_risk_envelope=env, universe_cleanup_evaluator=u_eval,
        )
        v_map = {s: empty_res.run_strategy(s) for s in STRATEGY_NAMES}
        v_map["FLAT_BASE_SHELF"] = res
        u_cls, u_aud = u_eval.evaluate_all(bundle.securities.values())
        out_dir = tmp_path / "rep"
        paths = V7UniverseCleanupReporter(
            bundle=bundle,
            scan_result=scan,
            variant_results={"V7_UNIVERSE_CLEANUP_2_0R": v_map},
            trailing_comparison_results={"V7_CLEANUP_2.0R": v_map},
            controlled_envelope=env,
            output_root=out_dir,
            universe_classifications=u_cls,
            universe_audit=u_aud,
        ).generate_all()
        assert paths["universe_cleanup_audit_csv"].is_file()
        assert paths["filter_attrition_csv"].is_file()
        assert paths["experiment_report_md"].is_file()
        usum = json.loads(paths["universe_cleanup_summary_json"].read_text(encoding="utf-8"))
        assert usum["executed_universe_violations_in_primary_variant"] == []
