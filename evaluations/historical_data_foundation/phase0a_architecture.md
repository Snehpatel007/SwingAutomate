# SwingAutomate — Historical Data Foundation: Phase 0A Architecture & Setup

**Phase:** Phase 0A — Foundation Setup (Schema, Vault, Migrations, Data Contracts, Identity & Tests)  
**Source of Truth:** Approved Revision 2.0 Architecture + [pilot_feasibility_report.md](file:///Users/snehpatel/Desktop/SwingAutomate/evaluations/historical_data_foundation/pilot_feasibility_report.md)  
**Freeze Compliance:** M1–M7 modules, strategy/scoring/risk/backtest configs, existing test suites, and `evaluations/m7_ohlcv_cache.db` remain unmodified. Zero live scraping or bulk historical ingestion is executed in Phase 0A.

---

## 1. Repository Infrastructure Inspection & Reuse Decisions

| Existing Module | Existing Role | Decision for Historical Data Foundation |
| :--- | :--- | :--- |
| [calendar.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data/calendar.py) & [calendar_engine.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/backtest_engine/calendar_engine.py) | M1 `MarketCalendar` (`NSE_HOLIDAYS` 2024–2026) and M7 `M7SessionCalendar` (2026 holiday/Muhurat overlay, CAS/PCAS/SPOS). | **Preserved frozen.** Phase 0A stores explicit evidence-backed sessions (`trading_calendar`) across `2022–2026+` without guessing unconfirmed holidays. |
| [cache.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data/cache.py) & [data_universe.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/backtest_engine/data_universe.py) | Live SQLite WAL cache (`data_cache.db`) & M7 `HistoricalBacktestDataLoader` (`evaluations/m7_ohlcv_cache.db`). | **Isolated & preserved frozen.** New `evaluations/historical_foundation.db` + `evaluations/historical_vault/` live cleanly apart from M1/M7 caches. |
| [circuit_filter.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/scoring_engine/circuit_filter.py) | Frozen M4 Gate 10 `CircuitFilter` (bands `<= 5%` fail, `(5%, 10%)` restricted, `>= 10%` pass; `enforce_circuit_replay`). | **Preserved frozen.** Phase 0A `CircuitBandRecord` cleanly separates `EXPLICIT_NO_BAND` vs `MISSING_CIRCUIT_DATA` vs `FIXED_BAND` and fails closed on missing/ambiguous data. |
| [models.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/backtest_engine/models.py) (`CorporateActionEvent`) | M7 CA multiplier semantics (`SPLIT`, `BONUS`, `REVERSE_SPLIT`, `CASH_DIVIDEND` with `multiplier=1.0`). | **Contract aligned.** Phase 0A `corporate_actions_events` enforces `CASH_DIVIDEND` `multiplier_k == 1.0`, multi-action `(isin, ex_date)` ordering (`seq`, `revision_seq`), and `PENDING_MANUAL_REVIEW` gating. |
| [symbol_mapping.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data/symbol_mapping.py) | Static suffix/exchange cleanup (`NSE:`, `.NS`). | **Insufficient for PIT.** Replaced downstream in Phase 0A by ISO-6166 `security_master`, effective-dated `isin_lineage`, and half-open `[effective_from, effective_to)` `symbol_history`. |

---

## 2. Module Map (`swing_automate/data_foundation/`)

| Module | Responsibility |
| :--- | :--- |
| [config.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/config.py) | `DataFoundationConfig` defining isolated `evaluations/historical_vault/`, `evaluations/historical_foundation.db`, directory layout creation, and `DEFAULT_HTTP_ACCEPT_ENCODING = "gzip, deflate"`. |
| [exceptions.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/exceptions.py) | Explicit domain exceptions (`SchemaMigrationError`, `DuplicateArtifactError`, `ChecksumMismatchError`, `SourceDateValidationError`, `SchemaValidationError`, `DuplicateKeyError`, `ISINValidationError`, `AmbiguousIdentityError`, `ImmutabilityViolationError`). |
| [models.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/models.py) | Strict enums and frozen dataclasses for artifacts, security master, ISIN lineage, symbol history, trading calendar, immutable raw OHLCV, benchmarks/TRI, corporate actions, circuit bands, checkpoints, and quality reports. |
| [migrations.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/migrations.py) | Versioned DDL migrations `v1` (12 core tables + `schema_migrations` constraints) and `v2` (SQLite triggers enforcing raw manifest & raw OHLCV immutability). |
| [database.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/database.py) | `DatabaseManager`: `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, idempotent initialization, checksum tamper verification on applied migrations. |
| [vault.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/vault.py) | `RawArtifactVault`: atomic temp-file writes, `0o444` read-only permissions, SHA-256 deduplication (`DuplicateArtifactError` or verified `return_existing`), read-time checksum verification, `quarantine/` isolation, and provenance-preserving superseding. |
| [validators.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/validators.py) | ISO-6166 Luhn ISIN validator, versioned `SOURCE_SCHEMA_CONTRACTS` (pre-UDiFF, UDiFF, `sec_bhavdata_full`, `sec_list`, `eq_band_changes`, `EQUITY_L`, `symbolchange`, `delisted`, `ind_close_all`, `NIFTY_CONSTITUENT_LIST_CSV`, NSE CA JSON), source-date equality check, duplicate-key batch guard, raw bar integrity & missing-data/circuit/CA validators. |
| [identity.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/identity.py) | `IdentityResolver`: effective-dated `isin_lineage` and `[effective_from, effective_to)` `symbol_history` resolution returning explicit `RESOLVED`, `UNRESOLVED_PENDING_REVIEW`, or `AMBIGUOUS_MANUAL_REVIEW`. **Zero ISIN-prefix guessing.** |
| [repository.py](file:///Users/snehpatel/Desktop/SwingAutomate/swing_automate/data_foundation/repository.py) | `HistoricalFoundationRepository`: transactional API tying DB, vault, validators, and identity resolution together, including fail-closed `evaluate_circuit_eligibility()`. |

---

## 3. Isolated Raw Artifact Vault Layout (`evaluations/historical_vault/`)

```text
evaluations/historical_vault/
├── nse_bhavcopy/
│   ├── legacy/              # Pre-UDiFF cm{DDMMMYYYY}bhav.csv.zip (< 2024-07-08)
│   └── udiff/               # UDiFF BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip (>= 2024-07-08)
├── nse_sec_bhavdata/        # sec_bhavdata_full_{DDMMYYYY}.csv
├── nse_corporate_actions/   # NSE CA API JSON slices (decoded gzip)
├── nse_circuit_bands/
│   ├── sec_list/            # Daily sec_list_{DDMMYYYY}.csv
│   └── eq_band_changes/     # Daily eq_band_changes_{DDMMYYYY}.csv
├── nse_security_master/
│   ├── equity_l/
│   ├── symbolchange/
│   ├── delisted/
│   └── holidays/
├── benchmarks/
│   ├── ind_close_all/
│   ├── nifty_indices_ohlc/
│   └── nifty_indices_tri/
├── pit_universe/
│   ├── anchors/             # ind_nifty50list.csv, ind_nifty500list.csv, NIFTY_500_Jan2022.pdf
│   ├── press_releases/      # Audited ind_prs*.pdf reconstitution files
│   ├── vendor_eod/          # Licensed NSE Indices / vendor EOD files (if procured)
│   └── manual_audits/       # Demerger cost allocation & corporate action review sheets
└── quarantine/              # Corrupted or rejected files isolated from active partitions
```

---

## 4. Core Design Invariants Enforced by Phase 0A

1. **Raw Immutability (`vault.py` + `migrations.py` v2 triggers):** Raw files are stored atomically with `0o444` read-only permissions, SHA-256 checksum, source URL, logical date, download UTC timestamp, byte size, schema version, and ingestion status. SQLite triggers reject overwriting immutable manifest metadata and block modifying or deleting `raw_daily_ohlcv` rows.
2. **Explicit Effective-Dated Identity (`identity.py`):** Resolves `old_isin -> canonical_isin` via `isin_lineage` and `(symbol, series) -> canonical_isin` via `[effective_from, effective_to)` `symbol_history`. **Automatic ISIN-prefix matching is strictly prohibited.** Missing or conflicting matches stay `UNRESOLVED_PENDING_REVIEW` or `AMBIGUOUS_MANUAL_REVIEW`.
3. **Circuit Data vs `No Band` (`models.py` + `validators.py` + `repository.py`):** `EXPLICIT_NO_BAND` (`is_no_band=1`, `band_pct=NULL`) passes eligibility deterministically only with a resolved identity and explicit `sec_list` evidence. `MISSING_CIRCUIT_DATA`, absent records, or `AMBIGUOUS_IDENTITY` **never silently pass** (`FAIL_MISSING_DATA` / `FAIL_AMBIGUOUS_IDENTITY`).
4. **Multiple Corporate Actions & Pending Review Gates (`migrations.py` + `validators.py`):** Multiple actions on `(canonical_isin, ex_date)` (different `action_type` or distinct `seq`) coexist deterministically. `CASH_DIVIDEND` enforces `multiplier_k == 1.0`. Unresolved demergers (`parent_cost_alloc_pct IS NULL`) and ambiguous/unresolved identities must remain `PENDING_MANUAL_REVIEW`.
5. **Calendar & Missing-Data Honesty (`trading_calendar` + `validators.py`):** Absent calendar rows return `None` (`UNCONFIRMED`) rather than assuming a holiday, and `CONFIRMED_HOLIDAY` / `VERIFIED_ZERO_TRADE_OR_HALT` fail validation if `evidence_source` is missing.

---

## 5. Completed (Phase 0A) vs Deferred (Phases 1–6) Scope

### Completed in Phase 0A
- Isolated `evaluations/historical_vault/` directory layout and initialized `evaluations/historical_foundation.db` (WAL + FK ON, migrations `v1` & `v2`).
- Idempotent migration manager with SQL checksum tamper detection.
- Immutable raw artifact storage + SHA-256 verification + duplicate detection + quarantine isolation.
- Full SQLite schema & constraints across raw artifact manifests, security master, effective-dated ISIN lineage, symbol history, trading calendar, raw OHLCV, benchmarks/TRI, corporate actions, daily circuit bands, PIT index intervals, ingestion checkpoints, and dataset quality reports.
- Strict data contracts & validators (`validate_isin`, `validate_source_date`, `validate_schema` covering all Phase 0B observed schemas/quirks, `validate_no_duplicate_keys`, raw OHLCV, calendar missing-data classification, circuit bands, corporate actions).
- Effective-dated `IdentityResolver` without ISIN-prefix guessing.
- 15 unit tests verifying all Phase 0A invariants.

### Intentionally Deferred to Phases 1–6
- **Phase 1 (Raw Ingestion):** Bulk downloading & parsing of 2022–2026 pre-/post-UDiFF Bhavcopies, `sec_bhavdata_full`, security master backfill, and `2022–2025` NSE trading calendar derivation.
- **Phase 2 (Corporate Actions Ingestion):** Automated ingestion of `11,766+` NSE CA JSON records (`Accept-Encoding: gzip, deflate`), ratio parsing, overnight jump reconciliation, and manual demerger circular table maintenance.
- **Phase 3 (PIT Universe Reconstruction):** Auditable PIT `Nifty 50` & `Nifty 500` constituent reconstruction (`NIFTY_500_Jan2022.pdf` + `ind_prs*.pdf` or commercial NSE Indices EOD feed) and 100% forward/backward reconciliation against `ind_nifty50list.csv` / `ind_nifty500list.csv`.
- **Phase 4 (Historical Circuit Ingestion):** Bulk ingestion of `sec_list_{DDMMYYYY}.csv` and `eq_band_changes_{DDMMYYYY}.csv` + special sessions (`CAS`/`PCAS`/`SPOS`) + M7 adapter wiring to M4 `CircuitFilter`.
- **Phase 5 (M7 Snapshot Bridge & Mode B Re-run):** Read-only M7 adapter backed by `historical_foundation.db` and `dataset_quality_reports` scoring (`TIER1` vs `TIER2`).
- **Phase 6 (L1/L2 Execution Microstructure):** Commercial TBT order/trade replay.

