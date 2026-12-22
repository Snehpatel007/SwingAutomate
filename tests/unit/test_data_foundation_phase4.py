"""Phase 4 unit & compatibility tests for Historical Circuit Bands & Frozen M4/M5 Gate 10 Adapter."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import sqlite3

import pytest

from swing_automate.data_foundation import (
    CircuitBandIngestor,
    CircuitBandKind,
    DataFoundationConfig,
    HistoricalCircuitGateAdapter,
    HistoricalFoundationRepository,
    ISINStatus,
    MAPPED_NO_BAND_100PCT,
    MappingResolutionStatus,
    NseCircuitHttpFetcher,
    Phase4BackfillRunner,
    Phase4QualityReporter,
    STRICT_FROZEN_M4,
    SecurityMasterRecord,
    SessionStatus,
    SourceName,
    SymbolHistoryRecord,
    TradingCalendarRecord,
    build_eq_band_changes_url,
    build_sec_list_url,
)
from swing_automate.data_foundation.circuit_ingestor import CircuitFetchResponse
from swing_automate.scoring_engine.eligibility import EligibilityGateEvaluator
from swing_automate.scoring_engine.models import GateResult


def _make_repo(tmp_path: Path) -> HistoricalFoundationRepository:
    cfg = DataFoundationConfig(
        db_path=tmp_path / "db" / "historical_foundation.db",
        vault_root=tmp_path / "vault",
    )
    return HistoricalFoundationRepository(cfg)


def _seed_identity_and_calendar(repo: HistoricalFoundationRepository) -> str:
    art_id = repo.vault.store_raw_artifact(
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

    for d_iso, st in (
        ("2022-01-25", SessionStatus.CONFIRMED_TRADING),
        ("2022-01-26", SessionStatus.CONFIRMED_HOLIDAY),
        ("2022-01-27", SessionStatus.CONFIRMED_TRADING),
        ("2024-07-05", SessionStatus.CONFIRMED_TRADING),
        ("2024-07-08", SessionStatus.CONFIRMED_TRADING),
        ("2026-03-02", SessionStatus.CONFIRMED_TRADING),
    ):
        repo.upsert_calendar_session(
            TradingCalendarRecord(
                session_date=d_iso,
                session_status=st,
                is_trading_day=(st == SessionStatus.CONFIRMED_TRADING),
                is_confirmed=True,
                session_kind="HOLIDAY" if st == SessionStatus.CONFIRMED_HOLIDAY else "REGULAR",
                windows_json="[]",
                holiday_name="Republic Day" if d_iso == "2022-01-26" else None,
                evidence_source="SEED_CAL",
                source_artifact_id=art_id,
            )
        )

    for isin, sym, name in (
        ("INE214T01019", "LTM", "LTM Limited"),
        ("INE040A01034", "HDFCBANK", "HDFC Bank Limited"),
        ("INE002A01018", "RELIANCE", "Reliance Industries Limited"),
        ("INE009A01021", "SMALLCAP", "Small Cap Narrow Co"),
    ):
        repo.upsert_security_master(
            SecurityMasterRecord(
                canonical_isin=isin,
                current_symbol=sym,
                company_name=name,
                primary_series="EQ",
                source_artifact_id=art_id,
                isin_status=ISINStatus.ACTIVE,
            )
        )

    # LTI -> LTIM -> LTM effective-dated history + HDFCBANK + RELIANCE + SMALLCAP + AMBIGCO conflict
    for hid, isin, sym, ef, et in (
        ("sh_lti", "INE214T01019", "LTI", "2022-01-01", "2022-12-05"),
        ("sh_ltim", "INE214T01019", "LTIM", "2022-12-05", "2026-02-27"),
        ("sh_ltm", "INE214T01019", "LTM", "2026-02-27", None),
        ("sh_hb", "INE040A01034", "HDFCBANK", "2022-01-01", None),
        ("sh_rel", "INE002A01018", "RELIANCE", "2022-01-01", None),
        ("sh_sc", "INE009A01021", "SMALLCAP", "2022-01-01", None),
        ("sh_amb1", "INE040A01034", "AMBIGCO", "2022-01-01", None),
        ("sh_amb2", "INE002A01018", "AMBIGCO", "2022-01-01", None),
    ):
        repo.register_symbol_history(
            SymbolHistoryRecord(
                history_id=hid,
                canonical_isin=isin,
                symbol=sym,
                series="EQ",
                effective_from=ef,
                effective_to=et,
                change_reason="SEED",
                source_artifact_id=art_id,
            )
        )
    return art_id


def test_historical_bands_symbol_renames_no_band_vs_missing_and_idempotency(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_identity_and_calendar(repo)
    ing = CircuitBandIngestor(repo)

    # 2022-01-25: LTI is 20, HDFCBANK is No Band, SMALLCAP is 5, UNLISTED is missing SM, BLANKBAND has '-'
    sec_2022 = (
        "Symbol,Series,Security Name,Band,Remarks\n"
        "LTI,EQ,Larsen & Toubro Infotech,20,-\n"
        "HDFCBANK,EQ,HDFC Bank Ltd,No Band,-\n"
        "SMALLCAP,EQ,Small Cap Co,5,ESM Stage 1\n"
        "RELIANCE,EQ,Reliance Industries,,-\n"
        "AMBIGCO,EQ,Ambiguous Co,10,-\n"
        "NEWCO,EQ,Unresolved Co,20,-\n"
    ).encode("utf-8")
    u1, f1 = build_sec_list_url("2022-01-25")
    r1 = ing.ingest_sec_list_bytes(sec_2022, expected_trade_date="2022-01-25", filename=f1, source_url=u1)
    assert r1.status == "INGESTED"
    assert r1.inserted_rows == 6
    assert r1.fixed_band_rows == 3  # LTI(20), SMALLCAP(5), NEWCO(20); AMBIGCO stored under AMBIGUOUS_IDENTITY
    assert r1.no_band_rows == 1  # HDFCBANK
    assert r1.unresolved_identity_rows == 1  # NEWCO
    assert r1.ambiguous_identity_rows == 1  # AMBIGCO

    # Blank band ('') on RELIANCE MUST become MISSING_CIRCUIT_DATA (never EXPLICIT_NO_BAND!)
    rel_rec = repo.get_circuit_band_record("INE002A01018", "2022-01-25", "EQ")
    assert rel_rec is not None
    assert rel_rec.band_kind == CircuitBandKind.MISSING_CIRCUIT_DATA
    assert rel_rec.is_no_band is False

    # LTI on 2022-01-25 resolved to INE214T01019; now 2024-07-05 LTIM -> 2026-03-02 LTM with band change 20 -> 10
    sec_2026 = (
        "Symbol,Series,Security Name,Band,Remarks\n"
        "LTM,EQ,LTM Limited,10,Band Change\n"
        "SMALLCAP,EQ,Small Cap Co,2,ASM\n"
        "HDFCBANK,EQ,HDFC Bank Ltd,No Band,-\n"
    ).encode("utf-8")
    u2, f2 = build_sec_list_url("2026-03-02")
    ing.ingest_sec_list_bytes(sec_2026, expected_trade_date="2026-03-02", filename=f2, source_url=u2)

    # Repeat ingestion is idempotent
    dup = ing.ingest_sec_list_bytes(sec_2026, expected_trade_date="2026-03-02", filename=f2, source_url=u2)
    assert dup.was_duplicate is True
    assert dup.inserted_rows == 0

    # Adapter date accuracy + frozen Gate 10 compatibility
    strict_adapter = HistoricalCircuitGateAdapter(repo, no_band_policy=STRICT_FROZEN_M4)
    mapped_adapter = HistoricalCircuitGateAdapter(repo, no_band_policy=MAPPED_NO_BAND_100PCT)

    # LTI on 2022-01-25 (20%) vs LTM on 2026-03-02 (10%) via canonical ISIN and symbol lookup
    g_lti = strict_adapter.evaluate_gate10_for_symbol("LTI", "2022-01-25", series="EQ")
    assert g_lti.canonical_isin == "INE214T01019"
    assert g_lti.gate_result == GateResult.PASSED
    assert g_lti.active_band_pct == pytest.approx(20.0)

    g_ltm = strict_adapter.evaluate_gate10_for_symbol("LTM", "2026-03-02", series="EQ")
    assert g_ltm.canonical_isin == "INE214T01019"
    assert g_ltm.gate_result == GateResult.PASSED
    assert g_ltm.active_band_pct == pytest.approx(10.0)

    # Narrow bands (5% & 2%) fail closed via Gate 10
    g_sc_22 = strict_adapter.evaluate_gate10_for_isin("INE009A01021", "2022-01-25", series="EQ")
    assert g_sc_22.gate_result == GateResult.FAILED
    assert g_sc_22.diagnostic_code == "CIRCUIT_BAND_TOO_NARROW"

    g_sc_26 = strict_adapter.evaluate_gate10_for_isin("INE009A01021", "2026-03-02", series="EQ")
    assert g_sc_26.gate_result == GateResult.FAILED
    assert g_sc_26.active_band_pct == pytest.approx(2.0)

    # Explicit No Band: strict frozen behavior vs explicit opt-in 100% policy; MISSING row ALWAYS fails in BOTH policies!
    g_hb_strict = strict_adapter.evaluate_gate10_for_isin("INE040A01034", "2022-01-25", series="EQ")
    assert g_hb_strict.historical_band_kind == CircuitBandKind.EXPLICIT_NO_BAND.value
    assert g_hb_strict.gate_result == GateResult.FAILED
    assert g_hb_strict.diagnostic_code == "CIRCUIT_STATUS_DATA_CONTRADICTION"
    assert g_hb_strict.limitation_note is not None

    g_hb_mapped = mapped_adapter.evaluate_gate10_for_isin("INE040A01034", "2022-01-25", series="EQ")
    assert g_hb_mapped.gate_result == GateResult.PASSED
    assert g_hb_mapped.active_band_pct == pytest.approx(100.0)

    # Missing blank band (RELIANCE on 2022-01-25) AND absent date (2022-01-27) ALWAYS fail closed even under mapped policy!
    g_rel_blank = mapped_adapter.evaluate_gate10_for_isin("INE002A01018", "2022-01-25", series="EQ")
    assert g_rel_blank.gate_result == GateResult.FAILED
    assert g_rel_blank.diagnostic_code == "CIRCUIT_DATA_UNAVAILABLE"

    g_missing_dt = mapped_adapter.evaluate_gate10_for_isin("INE040A01034", "2022-01-27", series="EQ")
    assert g_missing_dt.gate_result == GateResult.FAILED
    assert g_missing_dt.diagnostic_code == "CIRCUIT_DATA_UNAVAILABLE"

    # Ambiguous symbol MUST fail closed cleanly
    g_ambig = mapped_adapter.evaluate_gate10_for_symbol("AMBIGCO", "2022-01-25", series="EQ")
    assert g_ambig.gate_result == GateResult.FAILED
    assert g_ambig.canonical_isin is None

    # Direct frozen M5 EligibilityGateEvaluator.evaluate_gate10_circuit_band integration test
    ge = EligibilityGateEvaluator.evaluate_gate10_circuit_band(
        contract=mapped_adapter.build_contract_for_isin("INE040A01034", "2022-01-25")[0],
        eval_date=date(2022, 1, 25),
        is_replay=True,
        enforce_circuit_replay=True,
    )
    assert ge.gate_number == 10
    assert ge.result == GateResult.PASSED


def test_conflicting_band_evidence_eq_band_changes_and_sec_list_fails_closed(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_identity_and_calendar(repo)
    ing = CircuitBandIngestor(repo)

    # Duplicate conflicting SMALLCAP rows inside sec_list + HDFCBANK fixed 20 vs eq_band_changes To='10'
    sec_bytes = (
        "Symbol,Series,Security Name,Band,Remarks\n"
        "HDFCBANK,EQ,HDFC Bank Ltd,20,-\n"
        "SMALLCAP,EQ,Small Cap Co,10,-\n"
        "SMALLCAP,EQ,Small Cap Co,5,Conflicting dup\n"
    ).encode("utf-8")
    u1, f1 = build_sec_list_url("2024-07-05")
    sres = ing.ingest_sec_list_bytes(sec_bytes, expected_trade_date="2024-07-05", filename=f1, source_url=u1)
    assert sres.conflicting_rows == 1  # SMALLCAP duplicate conflict

    # eq_band_changes with minor header variant ('Sr. No.', 'Security', optional 'Remarks') claiming HDFCBANK -> 10
    chg_bytes = (
        "Sr. No.,Symbol,Series,Security,From,To,Remarks\n"
        "1,HDFCBANK,EQ,HDFC Bank Ltd,20,10,Surveillance mismatch\n"
        "2,GONECO,EQ,Absent Company,20,5,-\n"
    ).encode("utf-8")
    u2, f2 = build_eq_band_changes_url("2024-07-05")
    eres = ing.ingest_eq_band_changes_bytes(chg_bytes, expected_trade_date="2024-07-05", filename=f2, source_url=u2)
    assert eres.conflicting_with_sec_list == 1
    assert eres.absent_from_sec_list == 1

    # Both SMALLCAP and HDFCBANK must now fail closed via frozen Gate 10!
    adapter = HistoricalCircuitGateAdapter(repo, no_band_policy=MAPPED_NO_BAND_100PCT)
    g_sc = adapter.evaluate_gate10_for_isin("INE009A01021", "2024-07-05", series="EQ")
    assert g_sc.gate_result == GateResult.FAILED
    assert g_sc.diagnostic_code == "CORRUPTED_CIRCUIT_LIMITS"

    g_hb = adapter.evaluate_gate10_for_isin("INE040A01034", "2024-07-05", series="EQ")
    assert g_hb.gate_result == GateResult.FAILED
    assert g_hb.diagnostic_code == "CORRUPTED_CIRCUIT_LIMITS"


def test_backfill_404_holiday_skip_immutability_and_phase4_report(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _seed_identity_and_calendar(repo)

    class StubFetcher:
        def fetch_sec_list(self, trade_date: date) -> CircuitFetchResponse:
            iso = trade_date.isoformat()
            url, fn = build_sec_list_url(iso)
            if iso == "2022-01-25":
                body = b"Symbol,Series,Security Name,Band,Remarks\nHDFCBANK,EQ,HDFC Bank Ltd,20,-\n"
                return CircuitFetchResponse(url=url, filename=fn, http_status=200, raw_bytes=body)
            return CircuitFetchResponse(url=url, filename=fn, http_status=404, raw_bytes=None, error_message="HTTP 404")

        def fetch_eq_band_changes(self, trade_date: date) -> CircuitFetchResponse:
            iso = trade_date.isoformat()
            url, fn = build_eq_band_changes_url(iso)
            if iso == "2022-01-25":
                body = b"Sr. No,Symbol,Series,Security Name,From,To\n1,HDFCBANK,EQ,HDFC Bank Ltd,10,20\n"
                return CircuitFetchResponse(url=url, filename=fn, http_status=200, raw_bytes=body)
            return CircuitFetchResponse(url=url, filename=fn, http_status=404, raw_bytes=None, error_message="HTTP 404")

    runner = Phase4BackfillRunner(repo, StubFetcher())
    summary = runner.run("2022-01-25", "2022-01-27", partition_key="test_p4")
    assert summary.sec_list_ingested_dates == 1
    assert summary.holiday_or_weekend_skipped == 1  # 2022-01-26 skipped
    assert summary.sec_list_missing_404_dates == 1  # 2022-01-27 404
    assert "2022-01-27" in summary.missing_confirmed_sec_list_dates

    # Raw artifact immutability in manifest + vault verification + Phase 4 reports
    with repo.db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
            conn.execute("UPDATE raw_artifact_manifest SET sha256 = 'tampered'")

    reporter = Phase4QualityReporter(repo)
    md_out = tmp_path / "p4.md"
    json_out = tmp_path / "p4.json"
    exc_out = tmp_path / "p4_exc.json"
    qres = reporter.generate_report(
        coverage_start="2022-01-25",
        coverage_end="2022-01-27",
        markdown_output_path=md_out,
        json_output_path=json_out,
        exceptions_output_path=exc_out,
        verify_checksums=True,
    )
    assert qres.report_record.overall_status == "PASS"
    assert qres.checksum_failures == ()
    assert "2022-01-27" in qres.missing_confirmed_sec_list_dates
    assert md_out.is_file() and json_out.is_file() and exc_out.is_file()
