"""Phase 3 unit & adversarial tests for Corporate Actions Ingestion, Reconciliation & Causal Adjustments."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from swing_automate.data_foundation import (
    CAReconciliationMethod,
    CAReviewStatus,
    CausalAdjustmentEngine,
    CorporateActionType,
    CorporateActionsIngestor,
    DataFoundationConfig,
    DividendEntitlementEngine,
    DividendSettlementStatus,
    HistoricalFoundationRepository,
    ISINStatus,
    MappingResolutionStatus,
    MissingDataClassification,
    Phase3QualityReporter,
    RawDailyOHLCVRecord,
    SecurityMasterRecord,
    SessionStatus,
    SourceName,
    SymbolHistoryRecord,
    TradeExecution,
    TradingCalendarRecord,
    classify_nse_ca_subject,
)


def _make_repo(tmp_path: Path) -> HistoricalFoundationRepository:
    cfg = DataFoundationConfig(
        db_path=tmp_path / "db" / "historical_foundation.db",
        vault_root=tmp_path / "vault",
    )
    return HistoricalFoundationRepository(cfg)


def _seed_identity_and_calendar(repo: HistoricalFoundationRepository) -> str:
    art = repo.vault.store_raw_artifact(
        source_name=SourceName.NSE_EQUITY_L,
        dataset_type="test_seed",
        logical_date="2022-01-01",
        filename="seed.csv",
        raw_bytes=b"SEED\n",
        source_url="https://example.local/seed.csv",
        schema_version="equity_l_v1",
        parser_version="test_seed",
        on_duplicate="return_existing",
    ).artifact_id

    for td in ("2022-06-29", "2022-06-30", "2023-05-15", "2023-05-16", "2024-07-04", "2024-07-05", "2025-06-24", "2025-06-25", "2025-08-25", "2025-08-26"):
        repo.upsert_calendar_session(
            TradingCalendarRecord(
                session_date=td,
                session_status=SessionStatus.CONFIRMED_TRADING,
                is_trading_day=True,
                is_confirmed=True,
                session_kind="REGULAR",
                windows_json="[]",
                evidence_source="SEED_CAL",
                source_artifact_id=art,
            )
        )

    securities = [
        # HDFCBANK
        SecurityMasterRecord(
            canonical_isin="INE040A01034",
            current_symbol="HDFCBANK",
            company_name="HDFC Bank Limited",
            primary_series="EQ",
            source_artifact_id=art,
            isin_status=ISINStatus.ACTIVE,
            first_seen_bhav_date="2022-01-03",
            last_seen_bhav_date="2026-12-08",
        ),
        # HDFC (pre-UDiFF placeholder company_name == 'HDFC')
        SecurityMasterRecord(
            canonical_isin="INE001A01036",
            current_symbol="HDFC",
            company_name="HDFC",
            primary_series="EQ",
            source_artifact_id=art,
            isin_status=ISINStatus.MERGED_EXTINCT,
            delisting_date="2023-07-13",
            delisting_reason="MERGER",
            successor_isin="INE040A01034",
            first_seen_bhav_date="2022-01-03",
            last_seen_bhav_date="2023-07-12",
        ),
        # LTI -> LTIM -> LTM
        SecurityMasterRecord(
            canonical_isin="INE214T01019",
            current_symbol="LTM",
            company_name="LTM Limited",
            primary_series="EQ",
            source_artifact_id=art,
            isin_status=ISINStatus.ACTIVE,
            first_seen_bhav_date="2022-01-03",
            last_seen_bhav_date="2026-12-08",
        ),
        # VERTOZ (split+bonus + consolidation)
        SecurityMasterRecord(
            canonical_isin="INE188Y01015",
            current_symbol="VERTOZ",
            company_name="Vertoz Limited",
            primary_series="EQ",
            source_artifact_id=art,
            isin_status=ISINStatus.ACTIVE,
            first_seen_bhav_date="2022-01-03",
            last_seen_bhav_date="2026-12-08",
        ),
    ]
    for sm in securities:
        repo.upsert_security_master(sm)

    histories = [
        SymbolHistoryRecord(
            history_id="sh_hdfcbank",
            canonical_isin="INE040A01034",
            symbol="HDFCBANK",
            series="EQ",
            effective_from="2022-01-01",
            effective_to=None,
            change_reason="SEED",
            source_artifact_id=art,
        ),
        SymbolHistoryRecord(
            history_id="sh_hdfc",
            canonical_isin="INE001A01036",
            symbol="HDFC",
            series="EQ",
            effective_from="2022-01-01",
            effective_to="2023-07-13",
            change_reason="SEED",
            source_artifact_id=art,
        ),
        SymbolHistoryRecord(
            history_id="sh_lti",
            canonical_isin="INE214T01019",
            symbol="LTI",
            series="EQ",
            effective_from="2022-01-01",
            effective_to="2022-12-05",
            change_reason="SEED",
            source_artifact_id=art,
        ),
        SymbolHistoryRecord(
            history_id="sh_ltim",
            canonical_isin="INE214T01019",
            symbol="LTIM",
            series="EQ",
            effective_from="2022-12-05",
            effective_to="2026-02-27",
            change_reason="NAME_CHANGE",
            source_artifact_id=art,
        ),
        SymbolHistoryRecord(
            history_id="sh_ltm",
            canonical_isin="INE214T01019",
            symbol="LTM",
            series="EQ",
            effective_from="2026-02-27",
            effective_to=None,
            change_reason="NAME_CHANGE",
            source_artifact_id=art,
        ),
        SymbolHistoryRecord(
            history_id="sh_vertoz",
            canonical_isin="INE188Y01015",
            symbol="VERTOZ",
            series="EQ",
            effective_from="2022-01-01",
            effective_to=None,
            change_reason="SEED",
            source_artifact_id=art,
        ),
    ]
    for sh in histories:
        repo.register_symbol_history(sh)

    # Seed raw unadjusted bars for VERTOZ across Split+Bonus (2024-07-05) and Consolidation (2025-06-25)
    repo.insert_raw_ohlcv_bars(
        [
            RawDailyOHLCVRecord(
                canonical_isin="INE188Y01015",
                series="EQ",
                trade_date="2024-07-04",
                symbol_at_date="VERTOZ",
                open=980.0,
                high=1020.0,
                low=970.0,
                close=1000.0,
                volume=10000,
                turnover_inr=10000000.0,
                bar_classification=MissingDataClassification.TRADED_PRESENT,
                artifact_id=art,
            ),
            RawDailyOHLCVRecord(
                canonical_isin="INE188Y01015",
                series="EQ",
                trade_date="2024-07-05",
                symbol_at_date="VERTOZ",
                open=50.0,
                high=55.0,
                low=49.0,
                close=52.0,
                volume=200000,
                turnover_inr=10400000.0,
                bar_classification=MissingDataClassification.TRADED_PRESENT,
                artifact_id=art,
            ),
            RawDailyOHLCVRecord(
                canonical_isin="INE188Y01015",
                series="EQ",
                trade_date="2025-06-24",
                symbol_at_date="VERTOZ",
                open=48.0,
                high=51.0,
                low=47.0,
                close=50.0,
                volume=150000,
                turnover_inr=7500000.0,
                bar_classification=MissingDataClassification.TRADED_PRESENT,
                artifact_id=art,
            ),
            RawDailyOHLCVRecord(
                canonical_isin="INE188Y01015",
                series="EQ",
                trade_date="2025-06-25",
                symbol_at_date="VERTOZ",
                open=500.0,
                high=520.0,
                low=495.0,
                close=510.0,
                volume=15000,
                turnover_inr=7650000.0,
                bar_classification=MissingDataClassification.TRADED_PRESENT,
                artifact_id=art,
            ),
        ]
    )
    return art


def _nse_ca_row(
    *,
    symbol: str,
    isin: str,
    ex_date: str,
    subject: str,
    comp: str,
    rec_date: str = "-",
    series: str = "EQ",
    face_val: str = "10",
    bcast_date: str | None = None,
) -> dict:
    return {
        "symbol": symbol,
        "series": series,
        "ind": "-",
        "faceVal": face_val,
        "subject": subject,
        "exDate": ex_date,
        "recDate": rec_date,
        "bcStartDate": "-",
        "bcEndDate": "-",
        "ndStartDate": "-",
        "ndEndDate": "-",
        "comp": comp,
        "isin": isin,
        "caBroadcastDate": bcast_date,
    }


def test_ca_subject_classification_ratios_and_pending_gates() -> None:
    s1 = classify_nse_ca_subject("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share")
    assert s1.action_type == CorporateActionType.SPLIT
    assert s1.multiplier_k == pytest.approx(5.0)
    assert s1.review_status == CAReviewStatus.PARSED_AUTO

    rs = classify_nse_ca_subject("Consolidation Of Equity Shares From Re 1 Per Share To Rs 10 Per Share")
    assert rs.action_type == CorporateActionType.REVERSE_SPLIT
    assert rs.multiplier_k == pytest.approx(0.1)
    assert rs.review_status == CAReviewStatus.PARSED_AUTO

    b1 = classify_nse_ca_subject("Bonus 3:2")
    assert b1.action_type == CorporateActionType.BONUS
    assert b1.multiplier_k == pytest.approx(2.5)
    assert b1.review_status == CAReviewStatus.PARSED_AUTO

    div = classify_nse_ca_subject("Annual General Meeting/Dividend - Rs 2 Per Share/Special Dividend - Rs 3 Per Share")
    assert div.action_type == CorporateActionType.CASH_DIVIDEND
    assert div.multiplier_k == 1.0
    assert div.cash_dividend_inr == pytest.approx(5.0)
    assert div.review_status == CAReviewStatus.PARSED_AUTO

    blank_div = classify_nse_ca_subject("Annual General Meeting/Dividend - Rs  Per Sh/")
    assert blank_div.action_type == CorporateActionType.CASH_DIVIDEND
    assert blank_div.review_status == CAReviewStatus.PENDING_MANUAL_REVIEW

    dem = classify_nse_ca_subject("Demerger")
    assert dem.action_type == CorporateActionType.DEMERGER
    assert dem.review_status == CAReviewStatus.PENDING_MANUAL_REVIEW

    ncrps = classify_nse_ca_subject("Scheme Of Arrangement - Bonus Ncrps 4:1")
    assert ncrps.action_type == CorporateActionType.UNSUPPORTED_RESTRUCTURING
    assert ncrps.review_status == CAReviewStatus.PENDING_MANUAL_REVIEW

    rts = classify_nse_ca_subject("Rights 1:4 @ Premium Rs 110/-")
    assert rts.action_type == CorporateActionType.RIGHTS
    assert rts.review_status == CAReviewStatus.PENDING_MANUAL_REVIEW


def test_reconciliation_hdfcbank_hdfc_lti_ltim_ltm_and_idempotency(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    art_id = _seed_identity_and_calendar(repo)
    ing = CorporateActionsIngestor(repo)

    # Also test ambiguous symbol_history failure: two active ISINs share AMBIG on EQ
    repo.upsert_security_master(
        SecurityMasterRecord(
            canonical_isin="INE009A01021",
            current_symbol="AMBIGCO",
            company_name="Ambig Co A",
            primary_series="EQ",
            source_artifact_id=art_id,
        )
    )
    repo.upsert_security_master(
        SecurityMasterRecord(
            canonical_isin="INE018I01017",
            current_symbol="AMBIGCO",
            company_name="Ambig Co B",
            primary_series="EQ",
            source_artifact_id=art_id,
        )
    )
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_amb_1",
            canonical_isin="INE009A01021",
            symbol="AMBIGCO",
            series="EQ",
            effective_from="2022-01-01",
            change_reason="SEED",
            source_artifact_id=art_id,
        )
    )
    repo.register_symbol_history(
        SymbolHistoryRecord(
            history_id="sh_amb_2",
            canonical_isin="INE018I01017",
            symbol="AMBIGCO",
            series="EQ",
            effective_from="2022-01-01",
            change_reason="SEED",
            source_artifact_id=art_id,
        )
    )

    payload = [
        # HDFCBANK stale ISIN INE040A01018 -> resolves via symbol_history to INE040A01034 (no prefix guess)
        _nse_ca_row(
            symbol="HDFCBANK",
            isin="INE040A01018",
            ex_date="26-Aug-2025",
            rec_date="27-Aug-2025",
            subject="Bonus 1:1",
            comp="HDFC Bank Limited",
        ),
        # HDFC stale ISIN INE001A01028 -> resolves via symbol_history + pre-UDiFF placeholder acronym
        _nse_ca_row(
            symbol="HDFC",
            isin="INE001A01028",
            ex_date="16-May-2023",
            rec_date="16-May-2023",
            subject="Interim Dividend - Rs 44 Per Share",
            comp="Housing Development Finance Corporation Limited",
        ),
        # LTI -> LTIM -> LTM: NSE returns symbol='LTM' retroactively across 2022/2023/2026
        _nse_ca_row(
            symbol="LTM",
            isin="INE214T01019",
            ex_date="30-Jun-2022",
            rec_date="01-Jul-2022",
            subject="Dividend - Rs 30 Per Share",
            comp="LTM Limited",
        ),
        _nse_ca_row(
            symbol="LTM",
            isin="INE214T01019",
            ex_date="10-Jul-2023",
            rec_date="10-Jul-2023",
            subject="Dividend - Rs 40 Per Share",
            comp="LTM Limited",
        ),
        # Ambiguous symbol on unknown ISIN MUST NEVER silently resolve
        _nse_ca_row(
            symbol="AMBIGCO",
            isin="INE043D01016",
            ex_date="20-Jun-2024",
            subject="Dividend - Rs 5 Per Share",
            comp="Ambig Co A",
        ),
        # Unrelated symbol sharing same 8-char prefix INE040A0 must NOT resolve by prefix!
        _nse_ca_row(
            symbol="NOTHDFC",
            isin="INE040A01018",
            ex_date="26-Aug-2025",
            subject="Dividend - Rs 2 Per Share",
            comp="Unrelated Prefix Test Company",
        ),
    ]
    raw_bytes = json.dumps(payload).encode("utf-8")
    r1 = ing.ingest_corporate_actions_bytes(
        raw_bytes,
        logical_date="2026-12-12",
        filename="ca_test_batch1.json",
        source_url="https://www.nseindia.com/api/corporates-corporateActions?test=1",
    )
    assert r1.inserted_events == 6
    assert r1.ambiguous_identity_events == 1
    assert r1.unresolved_identity_events == 1

    # Verify HDFCBANK & HDFC preserve raw_isin_reported separately from canonical_isin
    hb = repo.list_corporate_actions(canonical_isin="INE040A01034", active_only=True)
    assert len(hb) == 1
    assert hb[0].raw_isin_reported == "INE040A01018"
    assert hb[0].action_type == CorporateActionType.BONUS
    assert hb[0].multiplier_k == pytest.approx(2.0)

    hb_ledger = repo.list_ca_source_ledger(action_id=hb[0].action_id)[0]
    assert hb_ledger.reconciliation_method == CAReconciliationMethod.SYMBOL_HISTORY_EX_DATE_CORROBORATED

    hdfc = repo.list_corporate_actions(canonical_isin="INE001A01036", active_only=True)
    assert len(hdfc) == 1
    assert hdfc[0].raw_isin_reported == "INE001A01028"
    assert hdfc[0].cash_dividend_inr == pytest.approx(44.0)
    assert hdfc[0].multiplier_k == 1.0

    # Verify LTI -> LTIM symbol_at_ex preserved in canonical rows + raw_symbol_reported='LTM' preserved in ledger
    ltm_rows = repo.list_corporate_actions(canonical_isin="INE214T01019", active_only=True)
    assert [r.symbol_at_ex for r in ltm_rows] == ["LTI", "LTIM"]
    ltm_ledgers = repo.list_ca_source_ledger(canonical_isin="INE214T01019")
    assert all(l.raw_symbol_reported == "LTM" for l in ltm_ledgers)

    # Verify prefix-only row (NOTHDFC INE040A01018) and AMBIGCO remain PENDING_MANUAL_REVIEW with canonical_isin=None
    pending = repo.list_corporate_actions(review_status=CAReviewStatus.PENDING_MANUAL_REVIEW, active_only=True)
    assert len(pending) == 2
    assert all(p.canonical_isin is None for p in pending)

    # Repeat ingestion of exact same bytes -> idempotent short-circuit
    r2 = ing.ingest_corporate_actions_bytes(
        raw_bytes,
        logical_date="2026-12-12",
        filename="ca_test_batch1.json",
        source_url="https://www.nseindia.com/api/corporates-corporateActions?test=1",
    )
    assert r2.was_duplicate is True
    assert r2.inserted_events == 0


def test_causal_adjustments_same_ex_date_split_bonus_reverse_split_no_lookahead_and_revision(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_identity_and_calendar(repo)
    ing = CorporateActionsIngestor(repo)
    adj_engine = CausalAdjustmentEngine(repo)

    # Initial payload: VERTOZ same-day Split (FV 10 -> 1, k=10) + Bonus 1:1 (k=2) => k_total = 20.0 on 2024-07-05,
    # plus Reverse Split Consolidation (FV 1 -> 10, k=0.1) on 2025-06-25.
    # Also test knowable_date later than ex_date: future broadcast on 2024-07-06 prevents leakage on 2024-07-05!
    payload_v1 = [
        _nse_ca_row(
            symbol="VERTOZ",
            isin="INE188Y01015",
            ex_date="05-Jul-2024",
            subject="Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share",
            comp="Vertoz Limited",
        ),
        _nse_ca_row(
            symbol="VERTOZ",
            isin="INE188Y01015",
            ex_date="05-Jul-2024",
            subject="Bonus 1:1",
            comp="Vertoz Limited",
        ),
        _nse_ca_row(
            symbol="VERTOZ",
            isin="INE188Y01015",
            ex_date="25-Jun-2025",
            subject="Consolidation Of Equity Shares From Re 1 Per Share To Rs 10 Per Share",
            comp="Vertoz Limited",
        ),
    ]
    res1 = ing.ingest_corporate_actions_bytes(
        json.dumps(payload_v1).encode("utf-8"),
        logical_date="2025-06-30",
        filename="ca_vertoz_v1.json",
        source_url="https://www.nseindia.com/api/ca?v=1",
    )
    assert res1.inserted_events == 3

    # 1. No-lookahead as_of_date = 2024-07-04 (prior to ex_date): raw close=1000.0, factor=1.0
    s_pre = adj_engine.get_adjusted_series(
        "INE188Y01015", series="EQ", start_date="2024-07-01", end_date="2025-06-30", as_of_date="2024-07-04"
    )
    assert s_pre.status == "OK"
    assert len(s_pre.bars) == 1
    assert s_pre.bars[0].cumulative_factor_k == pytest.approx(1.0)
    assert s_pre.bars[0].adj_close == pytest.approx(1000.0)

    # 2. As of 2024-07-05: Split(10) * Bonus(2) = 20 applies to 2024-07-04 bar (adj=50.0), NOT future consolidation!
    s_mid = adj_engine.get_adjusted_series(
        "INE188Y01015", series="EQ", start_date="2024-07-04", end_date="2025-06-30", as_of_date="2024-07-05"
    )
    assert [b.trade_date for b in s_mid.bars] == ["2024-07-04", "2024-07-05"]
    assert s_mid.bars[0].cumulative_factor_k == pytest.approx(20.0)
    assert s_mid.bars[0].adj_close == pytest.approx(50.0)
    assert s_mid.bars[0].adj_volume == pytest.approx(200000.0)
    assert s_mid.bars[1].cumulative_factor_k == pytest.approx(1.0)
    assert s_mid.bars[1].adj_close == pytest.approx(52.0)

    # 3. As of 2025-06-25: Reverse split (0.1) applies to 2024-07-04 (20 * 0.1 = 2.0), 2024-07-05 (0.1), 2025-06-24 (0.1)
    s_post_1 = adj_engine.get_adjusted_series(
        "INE188Y01015", series="EQ", start_date="2024-07-04", end_date="2025-06-25", as_of_date="2025-06-25"
    )
    s_post_2 = adj_engine.get_adjusted_series(
        "INE188Y01015", series="EQ", start_date="2024-07-04", end_date="2025-06-25", as_of_date="2025-06-25"
    )
    assert s_post_1 == s_post_2  # Bit-exact reproducibility
    assert [b.cumulative_factor_k for b in s_post_1.bars] == pytest.approx([2.0, 0.1, 0.1, 1.0])
    assert [b.adj_close for b in s_post_1.bars] == pytest.approx([500.0, 520.0, 500.0, 510.0])

    # 4. Raw OHLCV remains 100% immutable
    with repo.db.connect() as conn:
        raw_20240704 = conn.execute(
            "SELECT close, volume FROM raw_daily_ohlcv WHERE canonical_isin='INE188Y01015' AND trade_date='2024-07-04'"
        ).fetchone()
    assert float(raw_20240704["close"]) == 1000.0
    assert int(raw_20240704["volume"]) == 10000

    # 5. Explicit Revision & Supersession: revised official payload updates Bonus 1:1 -> Bonus 1:2 (k=1.5)
    payload_v2 = [
        payload_v1[0],
        _nse_ca_row(
            symbol="VERTOZ",
            isin="INE188Y01015",
            ex_date="05-Jul-2024",
            subject="Bonus 1:2",
            comp="Vertoz Limited",
        ),
        payload_v1[2],
    ]
    res2 = ing.ingest_corporate_actions_bytes(
        json.dumps(payload_v2).encode("utf-8"),
        logical_date="2025-07-01",
        filename="ca_vertoz_v2.json",
        source_url="https://www.nseindia.com/api/ca?v=2",
    )
    assert res2.revised_superseded_events == 1
    assert res2.skipped_unchanged_events == 2

    all_vertoz = repo.list_corporate_actions(canonical_isin="INE188Y01015", active_only=False)
    superseded = [r for r in all_vertoz if r.review_status == CAReviewStatus.SUPERSEDED]
    assert len(superseded) == 1
    assert superseded[0].superseded_by_action_id is not None

    s_revised = adj_engine.get_adjusted_series(
        "INE188Y01015", series="EQ", start_date="2024-07-04", end_date="2024-07-05", as_of_date="2024-07-05"
    )
    # New k = 10 * 1.5 = 15.0 -> 1000 / 15 = 66.6667
    assert s_revised.bars[0].cumulative_factor_k == pytest.approx(15.0)
    assert s_revised.bars[0].adj_close == pytest.approx(1000.0 / 15.0)


def test_unresolved_demerger_blocks_adjusted_output_and_report_generates(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_identity_and_calendar(repo)
    ing = CorporateActionsIngestor(repo)
    adj_engine = CausalAdjustmentEngine(repo)

    # Demerger on 2025-06-25 blocks affected historical bars when viewed as_of_date >= 2025-06-25
    payload = [
        _nse_ca_row(
            symbol="VERTOZ",
            isin="INE188Y01015",
            ex_date="25-Jun-2025",
            subject="Demerger",
            comp="Vertoz Limited",
        ),
    ]
    ing.ingest_corporate_actions_bytes(
        json.dumps(payload).encode("utf-8"),
        logical_date="2025-06-25",
        filename="ca_demerger.json",
        source_url="https://www.nseindia.com/api/ca?dem=1",
    )

    blocked = adj_engine.get_adjusted_series(
        "INE188Y01015", series="EQ", start_date="2024-07-04", end_date="2025-06-25", as_of_date="2025-06-25"
    )
    assert blocked.status == "BLOCKED_UNRESOLVED_CA"
    assert len(blocked.blocking_action_ids) == 1
    assert any(b.is_blocked for b in blocked.bars)

    # Prior to demerger ex-date (2025-06-24), future unresolved demerger does NOT block historical snapshot
    pre_dem = adj_engine.get_adjusted_series(
        "INE188Y01015", series="EQ", start_date="2024-07-04", end_date="2025-06-24", as_of_date="2025-06-24"
    )
    assert pre_dem.status == "OK"

    reporter = Phase3QualityReporter(repo)
    q_md = tmp_path / "p3.md"
    q_json = tmp_path / "p3.json"
    q_queue = tmp_path / "p3_queue.json"
    qres = reporter.generate_report(
        markdown_output_path=q_md,
        json_output_path=q_json,
        manual_review_output_path=q_queue,
        verify_checksums=True,
    )
    assert qres.report_record.overall_status == "PASS"
    assert qres.checksum_failures == ()
    assert len(qres.manual_review_queue) == 1
    assert q_md.is_file() and q_json.is_file() and q_queue.is_file()


def test_dividend_three_stage_accounting_never_uses_payout_date_holdings(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_identity_and_calendar(repo)
    ing = CorporateActionsIngestor(repo)
    div_engine = DividendEntitlementEngine(repo)

    payload = [
        _nse_ca_row(
            symbol="HDFCBANK",
            isin="INE040A01018",
            ex_date="27-Jun-2025",
            rec_date="27-Jun-2025",
            subject="Dividend - Rs 22 Per Share",
            comp="HDFC Bank Limited",
        ),
    ]
    ing.ingest_corporate_actions_bytes(
        json.dumps(payload).encode("utf-8"),
        logical_date="2025-06-27",
        filename="ca_hb_div.json",
        source_url="https://www.nseindia.com/api/ca?div=1",
    )
    ev = repo.list_corporate_actions(canonical_isin="INE040A01034", active_only=True)[0]
    assert ev.multiplier_k == 1.0
    assert ev.cash_dividend_inr == pytest.approx(22.0)

    # Holder A: bought 100 before ex_date (2025-06-25), SOLD all 100 ON ex_date (2025-06-27), holds 0 on payout (2025-07-15)
    trades_a = [
        TradeExecution(trade_date="2025-06-25", canonical_isin="INE040A01034", side="BUY", quantity=100),
        TradeExecution(trade_date="2025-06-27", canonical_isin="INE040A01034", side="SELL", quantity=100),
    ]
    # Before payout_date -> RECORD_CONFIRMED (or PAYOUT_DATE_MISSING_PENDING if payout_date missing)
    ent_a_missing_pay = div_engine.evaluate_dividend_event(
        account_id="acct_a", action=ev, trades=trades_a, as_of_date="2025-06-27"
    )
    assert ent_a_missing_pay.ex_date_eligible is True
    assert ent_a_missing_pay.record_date_entitled_shares == pytest.approx(100.0)
    assert ent_a_missing_pay.gross_cash_entitlement_inr == pytest.approx(2200.0)
    assert ent_a_missing_pay.settlement_status == DividendSettlementStatus.PAYOUT_DATE_MISSING_PENDING
    assert ent_a_missing_pay.settled_cash_inr == 0.0

    # Between record_date & known payout_date -> RECORD_CONFIRMED, settled_cash == 0
    ent_a_pre_payout = div_engine.evaluate_dividend_event(
        account_id="acct_a",
        action=ev,
        trades=trades_a,
        as_of_date="2025-07-05",
        payout_date_override="2025-07-15",
    )
    assert ent_a_pre_payout.settlement_status == DividendSettlementStatus.RECORD_CONFIRMED
    assert ent_a_pre_payout.settled_cash_inr == 0.0

    # On payout_date 2025-07-15 -> settles full 2200.0 even though Holder A has 0 shares on payout_date!
    ent_a_settled = div_engine.evaluate_dividend_event(
        account_id="acct_a",
        action=ev,
        trades=trades_a,
        as_of_date="2025-07-15",
        payout_date_override="2025-07-15",
        persist=True,
    )
    assert ent_a_settled.settlement_status == DividendSettlementStatus.SETTLED_CASH
    assert ent_a_settled.settled_cash_inr == pytest.approx(2200.0)

    # Holder B: bought 500 ON ex_date (2025-06-27) & 200 ON payout_date (2025-07-15) -> 0 entitlement!
    trades_b = [
        TradeExecution(trade_date="2025-06-27", canonical_isin="INE040A01034", side="BUY", quantity=500),
        TradeExecution(trade_date="2025-07-15", canonical_isin="INE040A01034", side="BUY", quantity=200),
    ]
    ent_b = div_engine.evaluate_dividend_event(
        account_id="acct_b",
        action=ev,
        trades=trades_b,
        as_of_date="2025-07-15",
        payout_date_override="2025-07-15",
        persist=True,
    )
    assert ent_b.ex_date_eligible is False
    assert ent_b.record_date_entitled_shares == 0.0
    assert ent_b.gross_cash_entitlement_inr == 0.0
    assert ent_b.settled_cash_inr == 0.0
    assert ent_b.settlement_status == DividendSettlementStatus.NOT_ELIGIBLE
    assert len(repo.list_dividend_entitlements(canonical_isin="INE040A01034")) == 2
