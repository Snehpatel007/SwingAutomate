# SwingAutomate — Historical Data Foundation: Phase 0B Feasibility Pilot Report

**Status:** Executed & Empirical Probe Complete (`2026-12-06` IST / HTTP server date `Sat, 05 Dec 2026 GMT`)  
**Scope:** Empirical verification of external data availability, accessibility, schemas, and historical coverage (`2022-01` through `2026-11`) before implementing `swing_automate/data_foundation/`.  
**Constraint Verification:** M1–M7 code, tests, configurations, and SQLite databases (`data_cache.db`, `evaluations/m7_ohlcv_cache.db`) were **not modified**. No production ingestion code or package was created. All temporary pilot artifacts were isolated to `/tmp/hdf_pilot/`.

---

## Executive Verdict

Official NSE archives (`nsearchives.nseindia.com`), NSE web APIs (`www.nseindia.com/api/*`), and NSE Indices (`www.niftyindices.com`) provide **substantially stronger empirical coverage than initially assumed for Datasets A, B, C, E, and F**, while **Dataset D (Point-in-Time Nifty 50 / Nifty 500 membership with independent verification)** remains **constrained without either commercial EOD Constituent Data procurement or structured automated PDF parsing + audit reconciliation**.

Specifically, four major empirical discoveries reshaped Phase 0B expectations:
1. **Circuit Bands (Dataset C) Are Historically Available Back to 2020–2026:** Dated `sec_list_{DDMMYYYY}.csv` daily snapshots on `nsearchives.nseindia.com` returned HTTP `200` for `2020-01-01`, `2021-01-01`, `2021-01-04`, `2022-01-03`, `2024-07-05`, and `2026-11-27`, containing full `Band` (`2`, `5`, `10`, `20`, `40`, `No Band`) coverage for ~`2,028–3,636` securities per day, alongside daily `eq_band_changes_{DDMMYYYY}.csv`. **Full-strategy historical M4 CircuitFilter replay (`enforce_circuit_replay=True`) is feasible** without degrading Gate 10—subject to `Symbol+Series` -> `ISIN` resolution.
2. **Corporate Actions (Dataset B) API Works Full-Range Without Truncation (When Brotli Is Omitted), With Severe Schema Quirks:** When requested with `Accept-Encoding: gzip, deflate` (omitting `br` because `brotli`/`brotlicffi` is absent in `.venv`), `corporates-corporateActions` returned **all `11,766` records across `2022-01-01` to `2026-11-30` in a single response** (exact sum of annual slices: `2,482 + 2,586 + 2,693 + 1,927 + 2,078`). However, **ISINs can be stale** (`HDFCBANK` reports legacy ISIN `INE040A01018` instead of active `INE040A01034`; `HDFC` reports `INE001A01028` instead of `INE001A01036`), **symbols are retroactively overwritten** (`LTI`/`LTIM` actions under `2022–2025` appear under `LTM`), and **demerger records omit allocation ratios** (`subject = "Demerger"`).
3. **Nifty Indices Free Monthly Constituent ZIP (`indices_data{MMMYYYY}.zip`) Dropped `NIFTY 500` by June 2022:** `indices_dataJan2022.zip` (`5.48 MB`, `41` PDFs) includes `NIFTY_500_Jan2022.pdf` (`19` pages, `HDFC`, `IDFC`, `LTI`, `MINDTREE` all verified present), whereas `Jun2022`, `Dec2022`, `Jun2023`, `Dec2023`, `Mar2024`, `Jul2024`, and `Nov2026` ZIPs contain only `4–7` flagship derivatives indices and **omit `NIFTY 500`**. However, `www.niftyindices.com/media` exposes **all `1,544` official Press Release PDFs (`772` in `2022–2026`, `253` reconstitution/exclusion-related)** containing structured exclusion/inclusion tables with exact effective dates across Nifty 50 and Nifty 500.
4. **Nifty 50 & Nifty 500 Historical OHLC + TRI + NTR (Dataset E) Are Directly Accessible via Official JSON Endpoints:** `POST /BackPage/getHistoricaldatatabletoString` and `POST /BackPage/getTotalReturnIndexString` both returned HTTP `200` for **the entire `1,216`-day `2022-01-03` to `2026-11-27` span in one request**, supplying both Price Index OHLC and `TotalReturnsIndex` / `NTR_Value`.

---

## 1. Dataset-Wise Source Availability & Classification

| Dataset | Scope / Requirement | Primary Source(s) Tested | Pilot Classification | Notes / Rationale |
| :--- | :--- | :--- | :--- | :--- |
| **A.1 Raw CM Bhavcopy** | Daily pre- & post-UDiFF OHLCV, `ISIN`, series (`2022–2026`) | `nsearchives.nseindia.com` (`cm{DDMMMYYYY}bhav.csv.zip`, `BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip`) | **`AUTO_HTTP_VERIFIED`** | 6/6 trading dates HTTP `200`, 2/2 holidays HTTP `404`, `100%` valid `ISIN` coverage. |
| **A.2 Full Security Bhavdata** | Delivery qty/%, VWAP, turnover (`DELIV_QTY`, `DELIV_PER`, `AVG_PRICE`) | `nsearchives.nseindia.com/products/content/sec_bhavdata_full_{DDMMYYYY}.csv` | **`AUTO_HTTP_VERIFIED`** | HTTP `200` on 6/6 trading dates, **but stale previous-day file returned `200` on `2022-01-26` holiday**; missing `ISIN`. |
| **B. Corporate Actions** | Splits, bonuses, consolidations, dividends, rights, demergers | `www.nseindia.com/api/corporates-corporateActions` | **`AUTO_HTTP_VERIFIED`** *(with parser/reconciliation dependencies)* | Full `11,766` records HTTP `200` via `gzip`; requires ISIN-alias + symbol-history reconciliation; demerger cost ratios require external/manual circulars. |
| **C.1 Daily Circuit Bands** | Historical security-wise daily band (`2`, `5`, `10`, `20`, `40`, `No Band`) | `nsearchives.nseindia.com/content/equities/sec_list_{DDMMYYYY}.csv` | **`AUTO_HTTP_VERIFIED`** | HTTP `200` on `2020-01-01`, `2021-01-01`, `2021-01-04`, `2022-01-03`, `2024-07-05`, `2026-11-27`; HTTP `404` on both holidays (`2022-01-26`, `2025-08-15`). |
| **C.2 Daily Band Changes** | Daily intraday/surveillance band transitions (`From`, `To`, `Remarks`) | `nsearchives.nseindia.com/content/equities/eq_band_changes_{DDMMYYYY}.csv` | **`AUTO_HTTP_VERIFIED`** | HTTP `200` on `2022-01-03`, `2024-07-05`, `2026-11-27`, latest. Useful cross-check; minor header drift across eras. |
| **D.1 PIT Universe (Legacy XLS)** | `IndexInclExcl.xls` historical additions/deletions | `archives`/`nsearchives.nseindia.com/content/indices/IndexInclExcl.xls` | **`UNAVAILABLE`** *(stale archive)* | HTTP `200`, `820,736` bytes, but ends around `2017` (`0` hits for `2020–2026`). Unusable for `2022–2026`. |
| **D.2 PIT Universe (Current Snapshots)** | Current `Nifty 50` / `Nifty 500` constituent CSVs (`ISIN Code`) | `niftyindices.com/IndexConstituent/ind_nifty50list.csv`, `ind_nifty500list.csv` | **`AUTO_HTTP_VERIFIED`** *(current anchor only)* | Exact `50` and `500` rows with `ISIN Code`; non-PIT on its own. |
| **D.3 PIT Universe (Monthly Weightage ZIPs)** | Monthly `Indices - Market Capitalisation & Weightage` archives | `niftyindices.com/Indices_-_Market_Capitalisation_and_Weightage/indices_data{MMMYYYY}.zip` | **`AUTO_HTTP_VERIFIED` (`Nifty 50`) / `UNAVAILABLE` (`Nifty 500` post-Jan 2022)** | PDF-only archives; `NIFTY_500_Jan2022.pdf` exists (`2022-01` anchor), dropped from free ZIP by `Jun 2022`. |
| **D.4 PIT Universe (Press Release Audit + Ledger)** | Semi-annual & ad-hoc exclusion/inclusion tables (`2022–2026`) + commercial EOD option | `niftyindices.com/Press_Release/ind_prs*.pdf` (free web archive) vs NSE Indices EOD Constituent Data subscription | **`CHUNKED_MANUAL_CSV_EXPORT` / `COMMERCIAL_PROCUREMENT_REQUIRED`** | `253` reconstitution PDFs (`2022–2026`) give exact symbols + effective dates (validated via `ind_prs28022024.pdf`), but NIFTY ToU prohibits automated scraping and PDFs omit `ISIN`; cleanest zero-drift audit-grade source is NSE Indices EOD subscription (`indices@nseids.co.in`) or vendor (`Bloomberg`, `FactSet`, `LSEG/Refinitiv`, etc.). |
| **E. Benchmarks (Index OHLC + TRI)** | Daily Nifty 50 & Nifty 500 Price OHLC (`ind_close_all`) + `TotalReturnsIndex` (`TRI`) & `NTR` | `nsearchives.nseindia.com/content/indices/ind_close_all_{DDMMYYYY}.csv`; `niftyindices.com/BackPage/getHistoricaldatatabletoString` & `getTotalReturnIndexString` | **`AUTO_HTTP_VERIFIED`** | Both `ind_close_all` (`5/5` dates HTTP `200`, no TRI) and Nifty Indices POST APIs (`1,216` daily rows in single call with TRI & NTR) verified. |
| **F. Security Master & Lifecycle** | Current equity list, symbol changes, delistings, holidays | `EQUITY_L.csv`, `symbolchange.csv`, `delisted.csv`, `/api/holiday-master?type=trading` | **`AUTO_HTTP_VERIFIED`** *(with `delisted.csv` stale caveat)* | `EQUITY_L.csv` (`2,641` rows, omits `SM` & merged/delisted equities), `symbolchange.csv` (`1,088` rows, up to `2026`, no ISIN), **`delisted.csv` stale after `09-Nov-20`** (`328` rows, CP1252 encoded, omits mergers). Holiday master returned `20` `CM` holidays for `2026` (`2022–2025` holidays require historical calendar archive/Bhavcopy presence derivation). |

---

## 2. Actual Sample Download Results

All probes executed against live servers on `2026-12-05 UTC` (`2026-12-06 IST`). Local files were stored strictly in `/tmp/hdf_pilot/`.

### 2.1 NSE CM Bhavcopy (`nsearchives.nseindia.com`)

| Tag / Date | Exact URL | HTTP | Size (bytes) | Rows | Non-empty `ISIN` | Server `Date` Header |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| Pre-UDiFF `2022-01-03` | `https://nsearchives.nseindia.com/content/historical/EQUITIES/2022/JAN/cm03JAN2022bhav.csv.zip` | `200` | `83,368` | `2,227` | `2,227` | `Sat, 05 Dec 2026 18:17:29 GMT` |
| Pre-UDiFF `2023-06-15` | `https://nsearchives.nseindia.com/content/historical/EQUITIES/2023/JUN/cm15JUN2023bhav.csv.zip` | `200` | `91,812` | `2,436` | `2,436` | `Sat, 05 Dec 2026 18:17:30 GMT` |
| Pre-UDiFF `2024-07-05` | `https://nsearchives.nseindia.com/content/historical/EQUITIES/2024/JUL/cm05JUL2024bhav.csv.zip` | `200` | `109,203` | `2,775` | `2,775` | `Sat, 05 Dec 2026 18:17:32 GMT` |
| Post-UDiFF `2024-07-08` | `https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip` | `200` | `166,236` | `2,815` | `2,815` | `Sat, 05 Dec 2026 18:17:33 GMT` |
| Post-UDiFF `2025-05-15` | `https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20250515_F_0000.csv.zip` | `200` | `167,356` | `2,969` | `2,969` | `Sat, 05 Dec 2026 18:17:34 GMT` |
| Post-UDiFF `2026-11-27` | `https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261127_F_0000.csv.zip` | `200` | `209,250` | `3,756` | `3,756` | `Sat, 05 Dec 2026 18:17:35 GMT` |
| Holiday `2022-01-26` | `https://nsearchives.nseindia.com/content/historical/EQUITIES/2022/JAN/cm26JAN2022bhav.csv.zip` | `404` | `3,425` | — | — | `Sat, 05 Dec 2026 18:17:36 GMT` |
| Holiday `2025-08-15` | `https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20250815_F_0000.csv.zip` | `404` | `3,425` | — | — | `Sat, 05 Dec 2026 18:17:37 GMT` |

### 2.2 NSE `sec_bhavdata_full` (`nsearchives.nseindia.com/products/content/`)

| Date | Exact URL | HTTP | Size (bytes) | Rows | Internal `DATE1` Observed |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `2022-01-03` | `.../sec_bhavdata_full_03012022.csv` | `200` | `251,873` | `2,216` | `03-Jan-2022` |
| `2023-06-15` | `.../sec_bhavdata_full_15062023.csv` | `200` | `273,229` | `2,402` | `15-Jun-2023` |
| `2024-07-05` | `.../sec_bhavdata_full_05072024.csv` | `200` | `301,805` | `2,615` | `05-Jul-2024` |
| `2024-07-08` | `.../sec_bhavdata_full_08072024.csv` | `200` | `303,411` | `2,637` | `08-Jul-2024` |
| `2025-05-15` | `.../sec_bhavdata_full_15052025.csv` | `200` | `323,779` | `2,835` | `15-May-2025` |
| `2026-11-27` | `.../sec_bhavdata_full_27112026.csv` | `200` | `403,571` | `3,572` | `27-Nov-2026` |
| `2022-01-26` (Holiday) | `.../sec_bhavdata_full_26012022.csv` | **`200`** | `247,913` | `2,174` | **`25-Jan-2022` (STALE FILE QUIRK!)** |
| `2025-08-15` (Holiday) | `.../sec_bhavdata_full_15082025.csv` | `404` | `3,537` | — | — |

### 2.3 Security Master, Corporate Actions, Circuit Bands & Holidays (`nseindia.com`)

| Artifact / Endpoint | URL | HTTP | Size (bytes) | Rows / Notes |
| :--- | :--- | :---: | :---: | :--- |
| Equity Master | `https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv` | `200` | `186,564` | `2,641` rows (`EQ: 2429, BE: 179, BZ: 33`); `2,641` ISINs |
| Symbol Changes | `https://nsearchives.nseindia.com/content/equities/symbolchange.csv` | `200` | `70,440` | `1,088` rows (`30-OCT-2019` .. `27-FEB-2026`), no `ISIN` |
| Delisted List | `https://nsearchives.nseindia.com/content/equities/delisted.csv` | `200` | `24,715` | `328` rows (`15-Apr-02` .. `09-Nov-20`), CP1252, no `ISIN` |
| `sec_list` (`2020-01-01`) | `https://nsearchives.nseindia.com/content/equities/sec_list_01012020.csv` | `200` | `88,683` | `1,908` lines (`1,907` rows) |
| `sec_list` (`2021-01-01`) | `https://nsearchives.nseindia.com/content/equities/sec_list_01012021.csv` | `200` | `92,010` | `1,955` lines (`1,954` rows) |
| `sec_list` (`2021-01-04`) | `https://nsearchives.nseindia.com/content/equities/sec_list_04012021.csv` | `200` | `90,560` | `1,929` lines (`1,928` rows) |
| `sec_list` (`2022-01-03`) | `https://nsearchives.nseindia.com/content/equities/sec_list_03012022.csv` | `200` | `95,747` | `2,028` rows (`Band`: `2:1, 5:529, 10:158, 20:1138, 40:2, No Band:200`) |
| `sec_list` (`2024-07-05`) | `https://nsearchives.nseindia.com/content/equities/sec_list_05072024.csv` | `200` | `123,730` | `2,595` rows (`Band`: `2:73, 5:500, 10:195, 20:1642, 40:3, No Band:182`) |
| `sec_list` (`2026-11-27`) | `https://nsearchives.nseindia.com/content/equities/sec_list_27112026.csv` | `200` | `177,881` | `3,633` rows (`Band`: `2:39, 5:611, 10:215, 20:2202, 40:1, No Band:565`) |
| `sec_list` (latest) | `https://nsearchives.nseindia.com/content/equities/sec_list.csv` | `200` | `178,146` | `3,636` rows |
| `sec_list` (holidays) | `sec_list_26012022.csv`, `sec_list_15082025.csv` | `404` | `3,537` | Both holidays returned HTML 404 |
| `eq_band_changes` | `.../eq_band_changes_{03012022,05072024,27112026}.csv` & latest | `200` | `211 – 766` | `16`, `6`, `6`, `4` rows respectively |
| CA (`2022`..`2026` annual + multiyear `gzip`) | `https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=...&to_date=...` | `200` | `584 KB – 3.60 MB` | `2,482` (`2022`), `2,586` (`2023`), `2,693` (`2024`), `1,927` (`2025`), `2,078` (`2026`), **`11,766` multiyear exact sum** |
| Holiday Master API | `https://www.nseindia.com/api/holiday-master?type=trading` | `200` | `35,739` | `CM`: `20` entries, `2026` only (`12` market segments total) |

### 2.4 Benchmarks, Index Metadata & Historical Membership (`nsearchives` & `niftyindices.com`)

| Artifact / Endpoint | URL | HTTP | Size (bytes) | Rows / Notes |
| :--- | :--- | :---: | :---: | :--- |
| Daily Index Snapshot (`ind_close_all`) | `https://nsearchives.nseindia.com/content/indices/ind_close_all_{DDMMYYYY}.csv` (`03012022`, `15062023`, `08072024`, `15052025`, `27112026`) | `200` | `9,168 – 17,906` | `94`, `107`, `118`, `138`, `169` index rows respectively; has `Nifty 50` and `Nifty 500`, **no TRI** |
| Historical Index OHLC API | `POST https://www.niftyindices.com/BackPage/getHistoricaldatatabletoString` (`01-Jan-2022`..`27-Nov-2026`) | `200` | `226,210` (`N50`), `227,437` (`N500`) | `1,216` rows each in a single 5-year request |
| Historical Index TRI / NTR API | `POST https://www.niftyindices.com/BackPage/getTotalReturnIndexString` (`01-Jan-2022`..`27-Nov-2026`) | `200` | `173,754` (`N50`), `174,913` (`N500`) | `1,216` rows each (`TotalReturnsIndex`, `NTR_Value`) |
| Legacy `IndexInclExcl.xls` | `https://archives.nseindia.com/...` & `https://nsearchives.nseindia.com/.../IndexInclExcl.xls` | `200` | `820,736` | Identical binary BIFF8 files; latest embedded date string `2017-05-26` (`0` post-2019 hits) |
| Current Nifty 50 & 500 CSVs | `.../IndexConstituent/ind_nifty{50,500}list.csv` | `200` | `3,344` / `32 KB+` | Exact `50` and `500` constituents with `ISIN Code` |
| Monthly Weightage ZIP (`2022-01`) | `.../Indices_-_Market_Capitalisation_and_Weightage/indices_dataJan2022.zip` | `200` | `5,475,349` | `41` PDFs incl. `NIFTY_50_Jan2022.pdf`, `NIFTY_500_Jan2022.pdf` (`19` pages, all 500 stocks) |
| Monthly Weightage ZIPs (`2022-06`..`2026-11`) | `.../indices_data{Jun2022,Dec2022,Jun2023,Dec2023,Mar2024,Jul2024,Nov2026}.zip` | `200` | `512 KB – 920 KB` | Only `4–7` PDFs; **`has_nifty500 = False` in every file tested from `Jun2022` onward** |
| Nifty Press Releases Index + PDFs | `https://www.niftyindices.com/media` & `/Press_Release/ind_prs{28022024,20072026,10082026}.pdf` | `200` | `935,981` HTML; `331 KB – 983 KB` PDFs | `1,544` PDFs (`772` in `2022–2026`); verified `ind_prs28022024.pdf` (`37` pp.) lists full semi-annual Nifty 50 / Nifty 500 replacements |
| NSE Terms of Use URL | `https://www.nseindia.com/terms-of-use` | `502` | `18,404` | Edge gateway `502` on plain HTTP GET without full browser cookies; `niftyindices.com/terms-of-use` returned `200` (`94,374` B) |

---

## 3. Inspected Schemas & Field Differences

### 3.1 OHLCV Schemas (`Pre-UDiFF` vs `Post-UDiFF` vs `sec_bhavdata_full`)

- **Pre-UDiFF CM Bhavcopy (`cm03JAN2022bhav.csv`, `cm15JUN2023bhav.csv`, `cm05JUL2024bhav.csv`) — 13 columns + trailing `""`:**
  `['SYMBOL', 'SERIES', 'OPEN', 'HIGH', 'LOW', 'CLOSE', 'LAST', 'PREVCLOSE', 'TOTTRDQTY', 'TOTTRDVAL', 'TIMESTAMP', 'TOTALTRADES', 'ISIN', '']`
  - Every line ends with a trailing comma `,`, creating an unnamed 14th empty column `""`.
  - `TIMESTAMP` format: `DD-MMM-YYYY` (e.g., `03-JAN-2022`).
- **Post-UDiFF CM Bhavcopy (`BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv` onward) — 34 columns:**
  `['TradDt', 'BizDt', 'Sgmt', 'Src', 'FinInstrmTp', 'FinInstrmId', 'ISIN', 'TckrSymb', 'SctySrs', 'XpryDt', 'FininstrmActlXpryDt', 'StrkPric', 'OptnTp', 'FinInstrmNm', 'OpnPric', 'HghPric', 'LwPric', 'ClsPric', 'LastPric', 'PrvsClsgPric', 'UndrlygPric', 'SttlmPric', 'OpnIntrst', 'ChngInOpnIntrst', 'TtlTradgVol', 'TtlTrfVal', 'TtlNbOfTxsExctd', 'SsnId', 'NewBrdLotQty', 'Rmks', 'Rsvd1', 'Rsvd2', 'Rsvd3', 'Rsvd4']`
  - `TradDt` / `BizDt` format: ISO `YYYY-MM-DD`.
  - Adds persistent exchange numeric identifier `FinInstrmId` (e.g., `20092`), `FinInstrmTp` (`STK`, etc.), `SttlmPric`, `SsnId` (`F1`), `NewBrdLotQty`.
- **`sec_bhavdata_full_{DDMMYYYY}.csv` — 15 columns (no `ISIN`):**
  `['SYMBOL', 'SERIES', 'DATE1', 'PREV_CLOSE', 'OPEN_PRICE', 'HIGH_PRICE', 'LOW_PRICE', 'LAST_PRICE', 'CLOSE_PRICE', 'AVG_PRICE', 'TTL_TRD_QNTY', 'TURNOVER_LACS', 'NO_OF_TRADES', 'DELIV_QTY', 'DELIV_PER']`
  - `DATE1` format: `DD-Mon-YYYY` (e.g., `03-Jan-2022`). Note `TURNOVER_LACS` (Rs. Lakhs) vs `TOTTRDVAL` / `TtlTrfVal` (Rs. exact).

### 3.2 Corporate Actions JSON (`corporates-corporateActions`)

14 exact JSON keys per record:
`['bcEndDate', 'bcStartDate', 'caBroadcastDate', 'comp', 'exDate', 'faceVal', 'ind', 'isin', 'ndEndDate', 'ndStartDate', 'recDate', 'series', 'subject', 'symbol']`
- Across `11,766` records (`2022-01-01` to `2026-11-30`):
  - `11,766 / 11,766` (`100%`) have non-empty `isin` (**though stale ISINs were observed — see §5**).
  - Coarse breakdown by `subject`: `7,818` Dividend, `261` Split/Face-Value Sub-division, `255` Bonus, `201` Rights, `70` Demerger/Arrangement/Amalgamation (plus `4` Consolidation/Capital Reduction, `2,287` AGM, `464` Interest Payment, `150+` Buyback).
  - Observed **`315` `(symbol, exDate)` pairs with `>= 2` simultaneous events** (e.g., `ONEPOINT` on `18-Jan-2022`: both `"Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"` and `"Bonus 1:2"`), validating the Phase 0/M7 requirement to preserve multiple actions per `(isin, ex_date)`.

### 3.3 Circuit Bands (`sec_list` & `eq_band_changes`)

- **`sec_list_{DDMMYYYY}.csv`:** `['Symbol', 'Series', 'Security Name', 'Band', 'Remarks']` (**no `ISIN`**).
  - Observed `Band` values: `'2'`, `'5'`, `'10'`, `'20'`, `'40'`, `'No Band'`.
  - Covers `EQ`, `BE`, `SM`, `ST`, `BZ`, `IV`, `RR`, `IT`, `E1`, `W1`, etc.
- **`eq_band_changes_{DDMMYYYY}.csv`:** Schema varies slightly over time (**no `ISIN`**):
  - `2022-01-03`: `['Sr. No', 'Symbol', 'Series', 'Security Name', 'From', 'To']`
  - `2024-07-05`: `['Sr. No', 'Symbol', 'Series', 'Security Name', 'From', 'To', 'Remarks']` (e.g., `Remarks = "ASM"`)
  - Latest `eq_band_changes.csv`: `['Sr. No.', 'Symbol', 'Series', 'Security', 'From', 'To']` (note trailing period on `Sr. No.` and `Security` instead of `Security Name`!).

### 3.4 Security Master Files (`EQUITY_L`, `symbolchange`, `delisted`)

- **`EQUITY_L.csv`:** `['SYMBOL', 'NAME OF COMPANY', ' SERIES', ' DATE OF LISTING', ' PAID UP VALUE', ' MARKET LOT', ' ISIN NUMBER', ' FACE VALUE']` (notice **leading spaces on 6 of 8 column headers**!). Covers only currently listed `EQ`, `BE`, `BZ` series; **excludes `SM` (SME) and merged/delisted securities**.
- **`symbolchange.csv`:** `['NAME OF THE COMPANY', 'OLD SYMBOL', 'NEW SYMBOL', 'EFFECTIVE DATE']` (no `ISIN`).
- **`delisted.csv`:** `['Symbol', 'Company', 'Delisted Date', 'Type of Delisting', '', '', '', '', '']` (5 trailing blank columns, **CP1252 encoded with `\xa0` byte at offset 349**, stops at `09-Nov-20`, no `ISIN`).

### 3.5 Benchmarks & Constituent Datasets (`ind_close_all`, `getHistoricaldatatabletoString`, `getTotalReturnIndexString`, Constituent CSV/PDFs)

- **`ind_close_all_{DDMMYYYY}.csv`:** `['Index Name', 'Index Date', 'Open Index Value', 'High Index Value', 'Low Index Value', 'Closing Index Value', 'Points Change', 'Change(%)', 'Volume', 'Turnover (Rs. Cr.)', 'P/E', 'P/B', 'Div Yield']` (**no TRI**).
- **`getHistoricaldatatabletoString`:** `['RequestNumber', 'Index Name', 'INDEX_NAME', 'HistoricalDate', 'OPEN', 'HIGH', 'LOW', 'CLOSE']`.
- **`getTotalReturnIndexString`:** `['RequestNumber', 'Index Name', 'Date', 'TotalReturnsIndex', 'NTR_Value']`.
- **`ind_nifty50list.csv` / `ind_nifty500list.csv`:** `['Company Name', 'Industry', 'Symbol', 'Series', 'ISIN Code']`.
- **`NIFTY_500_Jan2022.pdf`:** Columns `Symbol | Security Name | Industry | Close Price | Index Mcap (Rs. Crores) | Weightage (%)` (**no ISIN**).
- **Press Release `ind_prs28022024.pdf`:** Exclusion/Inclusion tables per index with `Sr. No. | Company Name | Symbol` (**no ISIN**) and explicit effective date (`March 28, 2024 (close of March 27, 2024)`).

---

## 4. Historical Coverage & Delisted/Merged Securities Lifecycle Findings

Empirical tracing across all downloaded datasets verified end-to-end survivorship handling for the mandatory merged/renamed equity test cases:

| Security | ISIN (Bhavcopy Verified) | `2022-01-03` Bhavcopy & `sec_list` | `2023-06-15` Bhavcopy | `2024-07-05` & `2024-07-08` Bhavcopy | `2025-05-15` & `2026-11-27` Bhavcopy | `EQUITY_L.csv` (Current) | `delisted.csv` | `symbolchange.csv` | `NIFTY_500_Jan2022.pdf` | Corporate Actions API Quirk Observed |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :---: | :--- | :---: | :--- |
| **HDFC** | `INE001A01036` | Present (`EQ`, `2636.4`, `No Band`) | Present (`2620.15`) | Absent (merged July 2023) | Absent | **Absent** | **Absent** | Absent (merger, not rename) | **Present** (`3.97%` wt, p.8) | Reports legacy ISIN `INE001A01028` on `2022`–`2023` dividends (`2` rows) |
| **HDFCBANK** | `INE040A01034` | Present (`EQ`, `1519.65`, `No Band`) | Present (`1582.05`) | Present (`1648.1` / `1635.35`) | Present (`1933.80` / `857.25`) | **Present** | N/A | N/A | **Present** (`5.67%` wt, p.7) | **Reports stale pre-split ISIN `INE040A01018` across all `7` rows (`2022–2026`)**, including `Bonus 1:1` on `26-Aug-2025`! |
| **IDFC** | `INE043D01016` | Present (`EQ`, `63.85`, `No Band`) | Present (`105.6`) | Present (`121.3` / `119.20`) | Absent (merged Oct 2024) | **Absent** | **Absent** | Absent | **Present** (`0.08%` wt, p.8) | Matches `INE043D01016` (`3` dividend rows); also in `ind_prs28022024.pdf`! |
| **IDFCFIRSTB** | `INE092T01019` | Present (`EQ`, `49.65`, `No Band`) | Present (`79`) | Present (`81.19` / `79.76`) | Present (`69.48` / `86.80`) | **Present** | N/A | `IDFCBANK -> IDFCFIRSTB (16-JAN-2019)` | **Present** (`0.13%` wt, p.8) | Matches `INE092T01019` (`2` rows) |
| **MINDTREE** | `INE018I01017` | Present (`EQ`, `4842.05`, `No Band`) | Absent (merged Dec 2022) | Absent | Absent | **Absent** | **Absent** | Absent (`LTI` absorbed Mindtree) | **Present** (`0.22%` wt, p.12) | Matches `INE018I01017` (`1` row `05-Jul-2022`) |
| **LTI / LTIM / LTM** | `INE214T01019` | `LTI` (`7532.85`, `No Band`) | `LTIM` (`4971.15`) | `LTIM` (`5421.7` / `5389.70`) | `LTIM` (`5033.90`) -> `LTM` (`4320.00`) | Active under `LTM` / updated | N/A | `LTI->LTIM (05-DEC-2022)`; `LTIM->LTM (27-FEB-2026)` | **Present** as `LTI` (`0.25%`, p.11) | **Retroactive symbol overwrite:** `LTI=0`, `LTIM=0`, all `10` rows (`2022–2026`) returned under `symbol="LTM"`! |

**Core Consequence:** Historical equity universe construction and symbol-to-ISIN resolution **cannot** rely on `EQUITY_L.csv` or `delisted.csv`. Only **daily historical Bhavcopies keyed by `ISIN`**, combined with `symbolchange.csv` and CA ISIN-alias normalization, retain merged/delisted equities intact.

---

## 5. Missing Dates, Schema Gaps & Observed Ingestion Quirks

Pilot file inspection surfaced **10 concrete defects** that MUST be handled explicitly in `swing_automate/data_foundation/`:

1. **`sec_bhavdata_full` Stale Holiday Quirk (`CRITICAL`):** `sec_bhavdata_full_26012022.csv` (Republic Day holiday) returned HTTP **`200`** with `2,174` rows dated `DATE1 = "25-Jan-2022"` internally, whereas `cm26JAN2022bhav.csv.zip` properly returned `404`. *Mandate:* Strictly parse and assert internal `DATE1` == requested `logical_date` before accepting any `sec_bhavdata_full` file.
2. **Corporate Actions Stale ISIN Quirk (`CRITICAL`):** `HDFCBANK` (`INE040A01034` since 2019) still emits `INE040A01018` in NSE CA JSON across `2022–2026`, and `HDFC` emits `INE001A01028` instead of `INE001A01036`. *Mandate:* Never join CA strictly by exact `isin` alone; maintain an `(isin_prefix_first_8_chars / symbol_as_of_exdate)` matcher verified against Bhavcopy prices on `ex_date`.
3. **Corporate Actions Retroactive Symbol Overwrite (`HIGH`):** Historical `2022–2025` events for `LTI`/`LTIM` are returned solely under current symbol `"LTM"`. *Mandate:* Resolve symbols via time-bounded symbol lineage (`symbolchange.csv` + Bhavcopy `(symbol, isin, first_seen, last_seen)` intervals).
4. **Brotli Wire Encoding When `Accept-Encoding` Includes `br` (`HIGH`):** `requests` sends `br` in default headers or server honors `Accept-Encoding: br`; without `brotli` installed in `.venv`, NSE CA endpoints return undecodable compressed bytes despite HTTP `200` and `Content-Type: application/json`. *Mandate:* Pin `Accept-Encoding: gzip, deflate` in all NSE HTTP clients.
5. **Corporate Actions Unquantified Demergers (`HIGH`):** Records like `GMRAIRPORT` (`11-Jan-2022`) and `MOTHERSON` (`14-Jan-2022`) list `subject = "Demerger"` without parent/child valuation split ratios or spun-off ISINs. *Mandate:* Route all `Demerger` / `Capital Reduction` / `Arrangement` subjects to `adjustment_status = PENDING_MANUAL_REVIEW` backed by BSE/NSE Cost of Acquisition circulars.
6. **Legacy Bhavcopy Trailing Comma & `EQUITY_L.csv` Whitespace Headers (`MEDIUM`):** Pre-UDiFF Bhavcopies contain a trailing empty column `""`, and `EQUITY_L.csv` contains leading spaces (`" SERIES"`, `" ISIN NUMBER"`, etc.).
7. **`delisted.csv` Non-UTF8 Encoding & Post-2020 Freeze (`MEDIUM`):** Contains `0xa0` CP1252 byte and ends `09-Nov-20` (`HEXAWARE`), omitting all 2021–2026 mergers and delistings.
8. **Absent `ISIN` on Multiple Auxiliary Feeds (`MEDIUM`):** `sec_list_{DDMMYYYY}.csv`, `eq_band_changes_{DDMMYYYY}.csv`, `sec_bhavdata_full_{DDMMYYYY}.csv`, `symbolchange.csv`, `NIFTY_500_Jan2022.pdf`, and Press Release PDFs (`ind_prs*.pdf`) omit `ISIN`. All require deterministic `Symbol` (+ `Series` where applicable) -> `ISIN` resolution as of `logical_date` using the Bhavcopy-derived `security_master` / `symbol_history`.
9. **Historical Trading Calendar (`2022–2025`) Not Exposed in `/api/holiday-master` (`MEDIUM`):** `/api/holiday-master?type=trading` returns `2026` (`20` CM entries) only. For `2022–2025`, calendar derivation must use NSE annual circular archives / Bhavcopy presence (`cm...bhav` HTTP `200` vs `404`) cross-validated against `ind_close_all`.
10. **Nifty Indices Drop of `NIFTY 500` Monthly Weightage PDFs (`CRITICAL`):** `indices_data{MMMYYYY}.zip` contains `NIFTY_500_Jan2022.pdf`, but drops `NIFTY 500` starting no later than `Jun2022`.

---

## 6. Licensing, Legal & Procurement Requirements

Inspection of live `niftyindices.com` and NSE pages surfaced explicit legal and operational boundaries:
- **`niftyindices.com` Terms of Use (`ni_terms_of_use.html`):** Explicitly states:
  > *"You may not conduct any systematic or automated data collection activities (including scraping, data mining, data extraction and data harvesting) on or in relation to our website without our express written consent."*
- **NSE Indices Official Data Subscription (`niftyindices.com/offerings/data-subscription` & `authorized-data-vendors`):**
  - NSE Indices offers commercial **EOD Index Constituent Data** (company names, identifiers/ISINs, market capitalization, weights, prices) via direct subscription (`indices@nseids.co.in`) or **Authorised Data Vendors**: *Bloomberg Finance LP*, *FactSet Research Systems Inc.*, *IHS Markit*, *MSCI Inc.*, *Rimes Technologies Limited*, and *Thomson Financial Limited / Thomson Reuters (Markets Ltd.)*.
- **NSE Website Gateway / Rate-Limit Behavior:**
  - `www.nseindia.com` requires session cookie warm-up (`GET /`) and throttled requests; `https://www.nseindia.com/terms-of-use` returned `502` on direct cold session fetch, whereas `nsearchives.nseindia.com` static archives served cleanly without session cookies (`200` / `404` deterministic).
  - For institutional redistribution or commercial production trading backtests requiring audit-grade redistribution guarantees, NSE Data & Analytics (historical CM Bhavcopy + CA + Circuit history) and NSE Indices EOD Constituent Data (`indices@nseids.co.in`) are the sanctioned commercial procurement channels. For **internal research/backtesting only**, static `nsearchives` bulk downloads + commercial EOD constituent subscription (Dataset D) eliminates scraping risk and manual PDF reconciliation.

---

## 7. Manual & Operational Dependencies

| Dependency Area | Concrete Operational Requirement | Frequency | Why Automated HTTP Alone Is Insufficient |
| :--- | :--- | :--- | :--- |
| **Demergers & Capital Reductions (Dataset B)** | Look up NSE/BSE Cost-of-Acquisition circular & spun-off listing price; record deterministic `demerger_ratio` / `PENDING` disposition. | Ad-hoc (`~70` `Demerger/Arrangement` + `4` `Capital Reduction` records observed in `2022–2026`, only a subset within Nifty 500). | NSE CA JSON `subject` omits quantitative cost-split / spin-off ratios (`"Demerger"` only). |
| **Corporate Action Cross-Check Override (Dataset B)** | Review mismatched ISINs (`HDFCBANK` `INE040A01018` vs `01034`) & complex split+bonus same-day (`315` multi-event pairs). | One-time historical audit (`2022–2026`), plus ongoing weekly/monthly check. | Automated heuristic matching could silently drop dividends/bonuses on ISIN-changed large-caps without alias rules. |
| **PIT Nifty 500 / Nifty 50 Membership Audit (Dataset D)** | Either procure NSE Indices EOD constituent history (`indices@nseids.co.in`) **OR** manually download/verify the `Jan 2022` PDF baseline + `~10` semi-annual & ad-hoc broad-market reconstitution PDFs (`/Press_Release/ind_prs*.pdf`) and reconcile member count `== 500` on every date against `ind_nifty500list.csv` (`2026` anchor) and monthly/BHAV continuity checks. | One-time `2022–2026` reconstruction (`10` semi-annual reviews + merger exclusions like `HDFC`, `IDFC`, `MINDTREE`), then semi-annual March/September. | `indices_data*.zip` omits `NIFTY 500` after `Jan2022`; Press Release PDFs omit `ISIN`; NSE Indices ToU restricts unconsented automated scraping. |

---

## 8. Recommended Primary & Fallback Sources per Dataset (A–F)

| Dataset | Recommended Primary Source | Fallback / Verification Source | Mandatory Keying / Validation Rule |
| :--- | :--- | :--- | :--- |
| **A. Daily Raw OHLCV & Delivery** | **Pre- & Post-UDiFF CM Bhavcopy ZIPs** (`nsearchives.nseindia.com`) | **`sec_bhavdata_full_{DDMMYYYY}.csv`** (also required for `DELIV_QTY`, `DELIV_PER`, `AVG_PRICE`) | Key canonically on `ISIN`; assert internal `DATE1` == `TradDt` == `logical_date` on `sec_bhavdata_full` to reject stale holiday files. |
| **B. Corporate Actions** | **NSE `corporates-corporateActions` API** (`Accept-Encoding: gzip, deflate`) | **NSE Exchange Circulars (`/api/circulars`) + Manual Circular Audit CSV** (demergers & ratios) | Normalize symbols via time-bounded `symbolchange.csv` + Bhavcopy `ISIN`; resolve stale ISINs (e.g. `INE040A01018` -> `034`) via prefix/symbol+exDate match; compare predicted cum->ex factor vs raw Bhavcopy `PrvsClsgPric`/`ClsPric` ratio. |
| **C. Circuit Bands & Gate 10 Eligibility** | **Daily `sec_list_{DDMMYYYY}.csv`** (`nsearchives.nseindia.com`) | **`eq_band_changes_{DDMMYYYY}.csv`** delta log + series surveillance (`BE`/`BZ`/`ST` checks) | Map `(Symbol, Series)` as of `logical_date` -> `ISIN`; treat missing holiday `404` identically to Bhavcopy `404`. |
| **D. PIT Universe (`Nifty 50` / `Nifty 500`)** | **Commercial Option (Cleanest):** NSE Indices EOD Index Constituent Historical Data (`indices@nseids.co.in` or Authorised Data Vendor) | **Semi-Manual Official Archive Reconstruction:** Forward/backward event-sourced ledger seeded from **`NIFTY_500_Jan2022.pdf`** (`2022-01-31`) + official **Nifty Indices Press Releases (`ind_prs*.pdf`)** (`2022–2026`), backward-reconciled to **`ind_nifty500list.csv`** and **`ind_nifty50list.csv`** (`2026-12` anchor) | **Acceptance Gate:** Exact count `50` / `500` every trading day (`±0`), zero gaps across mergers (`HDFC` `2023-07`, `IDFC` `2024-10`, `MINDTREE` `2022-12`), and 100% forward/backward parity (`2022-01` -> Press Releases -> `2026-12` CSV match). Do **not** run bulk unconsented scraping against `niftyindices.com`. |
| **E. Benchmark & TRI/NTR** | **`ind_close_all_{DDMMYYYY}.csv`** (OHLC + P/E/P/B/Div) + **`getTotalReturnIndexString`** (`TRI` & `NTR`) | **`getHistoricaldatatabletoString`** (`NIFTY 50` / `NIFTY 500` OHLC) + NSE Cash Bhavcopy cross-check | Reconcile `CLOSE` between `ind_close_all` and `getHistoricaldatatabletoString` (`0.00` tolerance verified on `2022-01-03` & `2026-11-27`). |
| **F. Security Master & Trading Calendar** | **Derived Cumulative Ledger from Historical CM Bhavcopies (`2022–2026`)** enriched by `EQUITY_L.csv` | `symbolchange.csv` (symbol renames) + Bhavcopy `404`/presence + `/api/holiday-master?type=trading` (`2026`) | Never filter historical universe by `EQUITY_L.csv` or trust `delisted.csv` after `Nov 2020`. Track `(isin, first_seen, last_seen, symbol_timeline)`. |

---

## 9. Phase-by-Phase Go / No-Go Verdict (Phases 1–6)

| Phase | Scope | Status | Conditions / Blocking Prerequisites |
| :--- | :--- | :---: | :--- |
| **Phase 1: Security Master, Calendar & Schema Foundation** | SQLite schema (`security_master`, `symbol_history`, `trading_calendar`), ISIN canonicalization, holiday/404 validation | **GO** | Handle legacy Bhavcopy trailing column, `EQUITY_L.csv` header whitespace, `symbolchange.csv` no-ISIN linking, and `2022–2025` calendar derivation via Bhavcopy/NSE circulars. |
| **Phase 2: Raw OHLCV & Delivery Ingestion** | Historical `2022–2026` pre-/post-UDiFF CM Bhavcopies + `sec_bhavdata_full` (`DELIV_QTY`, `AVG_PRICE`) | **GO** | Enforce strict `DATE1 == logical_date` assertion on `sec_bhavdata_full` to block holiday stale files (`2022-01-26` defect). |
| **Phase 3: Corporate Actions & Adjustment Engine** | Ingestion of `11,766+` CA records, deterministic split/bonus/consolidation/dividend factors, demerger disposition | **GO (with Human Review Queue)** | Force `Accept-Encoding: gzip, deflate`; implement ISIN-alias + symbol-history matching (critical for `HDFCBANK`, `HDFC`, `LTIM`); enforce manual circular CSV table for `Demerger` / `Capital Reduction` before activating any symbol with unresolved demerger on backtest range. |
| **Phase 4: Circuit Band Replay (`sec_list` + `eq_band_changes`)** | Full `2022–2026` historical daily price band ingestion + M7 adapter for M4 `CircuitFilter` | **GO** | Map `(Symbol, Series)` -> `ISIN` cleanly across symbol renames; preserve `No Band` (`F&O`/no circuit limit) distinction cleanly as `band_pct = None` (passes Gate 10 per existing M4 rules). Historical `sec_list` availability removes prior need for degraded M4 circuit bypass! |
| **Phase 5: Benchmark OHLC, TRI/NTR & PIT Constituents** | Daily Nifty 50 / Nifty 500 OHLC + TRI (`getTotalReturnIndexString`), plus PIT constituent membership ledger | **CONDITIONAL GO (Two Paths)** | **Indices OHLC + TRI:** **GO** unconditionally.<br>**PIT Constituents (Dataset D):** **GO ONLY IF** either (a) commercial NSE Indices EOD constituent data is procured, **OR** (b) the team executes the manual/semi-structured Press Release PDF ingestion (`NIFTY_500_Jan2022.pdf` + `2022–2026` `ind_prs*.pdf`) **AND** passes strict 100% forward-to-backward reconciliation against `ind_nifty500list.csv` & `ind_nifty50list.csv`. **NO-GO** for inferred/proxy constituent backfills. |
| **Phase 6: Point-in-Time M7 Verification & Re-Run** | Re-run frozen M1–M7 5-mode ablation with PIT Nifty 500, raw OHLCV execution, causal CA, and live M4 circuit replay | **GO (Post-Phases 1–5 Gate)** | Blocked strictly behind Phase 5 PIT constituent reconciliation completeness + Phase 3 zero unresolved CA defects on active universe. |

### Final Verdict: Are Official Free NSE & Nifty Indices Sources Sufficient Without Paid Data?
- **For Datasets A, B (excluding demerger cost-allocation circulars), C (Historical Circuit Bands), E (Benchmarks + TRI), and F (Bhavcopy-derived Security Master): YES — official free NSE / NSE Indices sources are sufficient**, provided ingestion strictly accounts for the 10 empirically identified quirks above (`sec_bhavdata_full` holiday stale file, stale CA ISINs, retroactive CA symbol overwrites, Brotli header guard, and `delisted.csv` 2020 cutoff).
- **For Dataset D (Audit-Grade PIT Nifty 500 Membership across `2022–2026`): PARTIALLY SUFFICIENT ONLY WITH OPERATIONAL EFFORT, RECOMMENDED COMMERCIAL IF BUDGET ALLOWS.** Free automated monthly ZIPs lost `NIFTY 500` by `Jun 2022`, and `niftyindices.com` Terms of Use prohibit unconsented automated scraping. Reconstructing exact daily PIT membership cleanly requires **either** purchasing NSE Indices EOD Constituent History (`indices@nseids.co.in` / Authorized Data Vendors) **or** performing a controlled, auditable manual + deterministic PDF extraction of `NIFTY_500_Jan2022.pdf` plus all `2022–2026` official Nifty Indices Replacement Press Releases verified end-to-end against `ind_nifty500list.csv`.

