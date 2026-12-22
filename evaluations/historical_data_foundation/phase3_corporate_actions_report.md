# Phase 3 — Corporate Actions Ingestion, Reconciliation & Adjustment Audit Report

- **Report ID:** `p3_qr_fc64aabdb9e44624`
- **Generated At (UTC):** `2026-12-12T14:45:06.189517+00:00`
- **Coverage Window:** `2022-01-01` .. `2026-12-31`
- **Overall Status:** **PASS**
- **CA Vault SHA-256 Verification:** `5` / `5` verified (`0` failed)

## 1. Ingestion & Normalized Event Ledger Totals
- Total CA rows persisted (`corporate_actions_events`): **11,773** (active: **11,770**, superseded/inactive: **3**)
- Source provenance ledger rows (`corporate_action_source_ledger`): **11,773**
- Same `(raw_isin_reported, ex_date)` multi-event pairs: **314**
- Same-day structural split+bonus pairs: **27**
- Active events in `PENDING_MANUAL_REVIEW`: **832** (non-GSec: **787**, affecting **377** canonical securities)

## 2. Classification & Review Status Breakdown

| Action Type | Review Status | Count |
|---|---|---:|
| `AGM_INFO` | `PARSED_AUTO` | 2,370 |
| `AGM_INFO` | `PENDING_MANUAL_REVIEW` | 45 |
| `BONUS` | `PARSED_AUTO` | 249 |
| `CAPITAL_REDUCTION` | `PENDING_MANUAL_REVIEW` | 3 |
| `CASH_DIVIDEND` | `PARSED_AUTO` | 7,623 |
| `CASH_DIVIDEND` | `PENDING_MANUAL_REVIEW` | 17 |
| `CASH_DIVIDEND` | `REJECTED_DUPLICATE` | 2 |
| `DEMERGER` | `PENDING_MANUAL_REVIEW` | 65 |
| `OTHER` | `PARSED_AUTO` | 433 |
| `OTHER` | `PENDING_MANUAL_REVIEW` | 494 |
| `OTHER` | `REJECTED_DUPLICATE` | 1 |
| `REVERSE_SPLIT` | `PARSED_AUTO` | 1 |
| `RIGHTS` | `PENDING_MANUAL_REVIEW` | 201 |
| `SPLIT` | `PARSED_AUTO` | 262 |
| `SPLIT` | `PENDING_MANUAL_REVIEW` | 1 |
| `UNSUPPORTED_RESTRUCTURING` | `PENDING_MANUAL_REVIEW` | 6 |

## 3. Effective-Dated Identity Reconciliation Breakdown (`active` events)

| Reconciliation Method | Identity Status | Count |
|---|---|---:|
| `EXACT_ISIN` | `RESOLVED` | 10,089 |
| `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `RESOLVED` | 1,568 |
| `UNRESOLVED` | `UNRESOLVED_PENDING_REVIEW` | 113 |

## 4. Empirical Adjustment-Factor Audit vs `raw_daily_ohlcv` Cum->Ex Transitions
- Total resolved split/bonus/reverse-split `(canonical_isin, ex_date)` pairs: **485**
- Paired with raw Bhavcopy cum-close & ex-open: **232**
- Ex-date open within ±20–25% of `cum_close / K_total`: **231** / **232**
- Outliers outside tolerance: **1**

| Symbol | Ex-Date | `K_total` | Actions | Cum Close | Predicted Ex Open | Actual Ex Open | Ratio |
|---|---|---:|---|---:|---:|---:|---:|
| `IMFA` | `2022-01-07` | 2.0000 | `BONUS(2.0)` | 884.50 | 442.25 | 445.00 | 1.0062 |
| `IPCALAB` | `2022-01-10` | 2.0000 | `SPLIT(2.0)` | 2199.80 | 1099.90 | 1123.95 | 1.0219 |
| `ONEPOINT` | `2022-01-18` | 7.5000 | `BONUS(1.5) + SPLIT(5.0)` | 96.00 | 12.80 | 13.40 | 1.0469 |
| `AAKASH` | `2022-02-03` | 10.0000 | `SPLIT(10.0)` | 282.25 | 28.23 | 29.40 | 1.0416 |
| `SCHAEFFLER` | `2022-02-08` | 5.0000 | `SPLIT(5.0)` | 8933.30 | 1786.66 | 1790.00 | 1.0019 |
| `GREENLAM` | `2022-02-10` | 5.0000 | `SPLIT(5.0)` | 1816.30 | 363.26 | 363.95 | 1.0019 |
| `JBMA` | `2022-02-21` | 2.5000 | `SPLIT(2.5)` | 1243.00 | 497.20 | 504.00 | 1.0137 |
| `SBC` | `2022-02-22` | 20.0000 | `BONUS(2.0) + SPLIT(10.0)` | 147.50 | 7.38 | 7.75 | 1.0508 |
| `HGS` | `2022-02-22` | 2.0000 | `BONUS(2.0)` | 2733.80 | 1366.90 | 1300.00 | 0.9511 |
| `EASEMYTRIP` | `2022-02-28` | 2.0000 | `BONUS(2.0)` | 549.30 | 274.65 | 286.00 | 1.0413 |
| `SUPREMEENG` | `2022-03-03` | 10.0000 | `SPLIT(10.0)` | 21.55 | 2.15 | 2.25 | 1.0441 |
| `VISHAL` | `2022-03-10` | 3.0000 | `BONUS(3.0)` | 121.90 | 40.63 | 42.00 | 1.0336 |

## 5. Key Identity Spot-Check Verification

### HDFCBANK (INE040A01034, stale INE040A01018) (`7` active events)
| Ex-Date | Raw ISIN | Canonical ISIN | Raw Symbol -> Symbol@Ex | Method | Type | k / Div Rs | Review |
|---|---|---|---|---|---|---:|---|
| `2022-05-12` | `INE040A01018` | `INE040A01034` | `HDFCBANK` -> `HDFCBANK` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 15.50 | `PARSED_AUTO` |
| `2023-05-16` | `INE040A01018` | `INE040A01034` | `HDFCBANK` -> `HDFCBANK` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 19.00 | `PARSED_AUTO` |
| `2024-05-10` | `INE040A01018` | `INE040A01034` | `HDFCBANK` -> `HDFCBANK` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 19.50 | `PARSED_AUTO` |
| `2025-06-27` | `INE040A01018` | `INE040A01034` | `HDFCBANK` -> `HDFCBANK` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 22.00 | `PARSED_AUTO` |
| `2025-07-25` | `INE040A01018` | `INE040A01034` | `HDFCBANK` -> `HDFCBANK` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 5.00 | `PARSED_AUTO` |
| `2025-08-26` | `INE040A01018` | `INE040A01034` | `HDFCBANK` -> `HDFCBANK` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `BONUS` | k=2.0000 | `PARSED_AUTO` |
| `2026-06-19` | `INE040A01018` | `INE040A01034` | `HDFCBANK` -> `HDFCBANK` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 13.00 | `PARSED_AUTO` |

### HDFC (INE001A01036, stale INE001A01028) (`2` active events)
| Ex-Date | Raw ISIN | Canonical ISIN | Raw Symbol -> Symbol@Ex | Method | Type | k / Div Rs | Review |
|---|---|---|---|---|---|---:|---|
| `2022-05-31` | `INE001A01028` | `INE001A01036` | `HDFC` -> `HDFC` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 30.00 | `PARSED_AUTO` |
| `2023-05-16` | `INE001A01028` | `INE001A01036` | `HDFC` -> `HDFC` | `SYMBOL_HISTORY_EX_DATE_CORROBORATED` | `CASH_DIVIDEND` | Rs 44.00 | `PARSED_AUTO` |

### LTI->LTIM->LTM (INE214T01019) (`10` active events)
| Ex-Date | Raw ISIN | Canonical ISIN | Raw Symbol -> Symbol@Ex | Method | Type | k / Div Rs | Review |
|---|---|---|---|---|---|---:|---|
| `2022-06-30` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTI` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 30.00 | `PARSED_AUTO` |
| `2023-01-31` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTIM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 20.00 | `PARSED_AUTO` |
| `2023-07-10` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTIM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 40.00 | `PARSED_AUTO` |
| `2023-10-27` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTIM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 20.00 | `PARSED_AUTO` |
| `2024-06-19` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTIM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 45.00 | `PARSED_AUTO` |
| `2024-10-25` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTIM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 20.00 | `PARSED_AUTO` |
| `2025-05-23` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTIM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 45.00 | `PARSED_AUTO` |
| `2025-10-24` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTIM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 22.00 | `PARSED_AUTO` |
| `2026-05-25` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 53.00 | `PARSED_AUTO` |
| `2026-10-23` | `INE214T01019` | `INE214T01019` | `LTM` -> `LTM` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 25.00 | `PARSED_AUTO` |

### VERTOZ (Split+Bonus & Consolidation) (`7` active events)
| Ex-Date | Raw ISIN | Canonical ISIN | Raw Symbol -> Symbol@Ex | Method | Type | k / Div Rs | Review |
|---|---|---|---|---|---|---:|---|
| `2022-09-22` | `INE188Y01015` | `INE188Y01015` | `VERTOZ` -> `VERTOZ` | `EXACT_ISIN` | `AGM_INFO` | k=1.0000 | `PARSED_AUTO` |
| `2022-12-07` | `INE188Y01015` | `INE188Y01015` | `VERTOZ` -> `VERTOZ` | `EXACT_ISIN` | `AGM_INFO` | k=1.0000 | `PARSED_AUTO` |
| `2023-09-22` | `INE188Y01015` | `INE188Y01015` | `VERTOZ` -> `VERTOZ` | `EXACT_ISIN` | `AGM_INFO` | k=1.0000 | `PARSED_AUTO` |
| `2024-07-05` | `INE188Y01015` | `INE188Y01015` | `VERTOZ` -> `VERTOZ` | `EXACT_ISIN` | `BONUS` | k=2.0000 | `PARSED_AUTO` |
| `2024-07-05` | `INE188Y01015` | `INE188Y01015` | `VERTOZ` -> `VERTOZ` | `EXACT_ISIN` | `SPLIT` | k=10.0000 | `PARSED_AUTO` |
| `2025-06-25` | `INE188Y01015` | `INE188Y01015` | `VERTOZ` -> `VERTOZ` | `EXACT_ISIN` | `REVERSE_SPLIT` | k=0.1000 | `PARSED_AUTO` |
| `2026-06-05` | `INE188Y01015` | `INE188Y01015` | `VERTOZ` -> `VERTOZ` | `EXACT_ISIN` | `CASH_DIVIDEND` | Rs 0.10 | `PARSED_AUTO` |

## 6. Manual Review Queue Summary (Unresolved Events & Affected Securities)
- Total `PENDING_MANUAL_REVIEW` events exported to `phase3_manual_review_queue.json`: **832**

| Category / Series | Count |
|---|---:|
| `AGM_INFO (EQ)` | 45 |
| `CAPITAL_REDUCTION (EQ)` | 3 |
| `CASH_DIVIDEND (EQ)` | 15 |
| `CASH_DIVIDEND (IV)` | 2 |
| `DEMERGER (EQ)` | 65 |
| `OTHER (EQ)` | 157 |
| `OTHER (GS)` | 45 |
| `OTHER (IV)` | 231 |
| `OTHER (RR)` | 61 |
| `RIGHTS (EQ)` | 197 |
| `RIGHTS (IV)` | 4 |
| `SPLIT (EQ)` | 1 |
| `UNSUPPORTED_RESTRUCTURING (EQ)` | 6 |

### Unresolved Structural Events Blocking Affected Adjusted Series (`DEMERGER` / `CAPITAL_REDUCTION` / `UNSUPPORTED_RESTRUCTURING`)

| Ex-Date | Symbol | Canonical ISIN | Type | Raw Subject |
|---|---|---|---|---|
| `2022-01-11` | `GMRINFRA` | `INE776C01039` | `DEMERGER` | `Demerger` |
| `2022-01-14` | `MOTHERSUMI` | `INE775A01035` | `DEMERGER` | `Demerger` |
| `2022-03-03` | `ARSHIYA` | `INE968D01022` | `DEMERGER` | `Demerger` |
| `2022-05-13` | `DHAMPURSUG` | `INE041A01016` | `DEMERGER` | `Demerger` |
| `2022-05-19` | `TIPSMUSIC` | `INE716B01029` | `DEMERGER` | `Demerger` |
| `2022-07-26` | `MAXIND` | `INE0CG601016` | `CAPITAL_REDUCTION` | `Capital Reduction Pursuant To Nclt Order` |
| `2022-08-30` | `PEL` | `INE140A01024` | `DEMERGER` | `Demerger` |
| `2022-09-01` | `YAARI` | `INE126M01010` | `DEMERGER` | `Demerger` |
| `2022-09-06` | `KAMDHENU` | `INE390H01012` | `DEMERGER` | `Demerger` |
| `2022-09-08` | `BEML` | `INE258A01016` | `DEMERGER` | `Demerger` |
| `2022-10-06` | `AHLEAST` | `INE926K01017` | `DEMERGER` | `Demerger` |
| `2022-10-19` | `AARTIIND` | `INE769A01020` | `DEMERGER` | `Demerger` |
| `2022-10-27` | `NMDC` | `INE584A01023` | `DEMERGER` | `Demerger` |
| `2022-11-22` | `NXTDIGITAL` | `INE353A01023` | `DEMERGER` | `Demerger` |
| `2023-01-13` | `RADIOCITY` | `INE919I01024` | `UNSUPPORTED_RESTRUCTURING` | `Scheme Of Arrangement - Bonus Ncrps 1:10` |
| `2023-03-24` | `SUNCLAYLTD` | `INE105A01035` | `UNSUPPORTED_RESTRUCTURING` | `Bonus Ncrps 1:116` |
| `2023-03-29` | `MIRZAINT` | `INE771A01026` | `DEMERGER` | `Demerger` |
| `2023-03-31` | `SCI` | `INE109A01011` | `DEMERGER` | `Demerger` |
| `2023-04-06` | `GHCL` | `INE539A01019` | `DEMERGER` | `Demerger` |
| `2023-04-18` | `ALLCARGO` | `INE418H01029` | `DEMERGER` | `Demerger` |
| `2023-06-02` | `EDELWEISS` | `INE532F01054` | `DEMERGER` | `Demerger` |
| `2023-06-08` | `NIITLTD` | `INE161A01038` | `DEMERGER` | `Demerger` |
| `2023-06-15` | `VAKRANGEE` | `INE051B01021` | `DEMERGER` | `Demerger` |
| `2023-07-20` | `RELIANCE` | `INE002A01018` | `DEMERGER` | `Demerger` |
| `2023-07-27` | `SAREGAMA` | `INE979A01017` | `DEMERGER` | `Demerger` |
| `2023-08-24` | `TVSHLTD` | `INE105A01035` | `DEMERGER` | `Demerger` |
| `2023-09-11` | `JHS` | `INE544H01014` | `DEMERGER` | `Demerger` |
| `2023-09-14` | `BAJAJELEC` | `INE193E01025` | `DEMERGER` | `Demerger` |
| `2023-12-05` | `BOROLTD` | `INE02PY01013` | `DEMERGER` | `Demerger` |
| `2024-04-19` | `MHLXMIRU` | `INE112D01035` | `DEMERGER` | `Demerger` |
| `2024-05-03` | `SEMAC` | `INE617A01013` | `DEMERGER` | `Demerger` |
| `2024-05-22` | `UEL` | `INE899L01030` | `DEMERGER` | `Demerger` |
| `2024-06-13` | `SANOFI` | `INE058A01010` | `DEMERGER` | `Demerger` |
| `2024-07-01` | `OCCL` | `INE321D01016` | `DEMERGER` | `Demerger` |
| `2024-07-11` | `RAYMOND` | `INE301A01014` | `DEMERGER` | `Demerger` |
| `2024-08-02` | `AJMERA` | `INE298G01027` | `DEMERGER` | `Demerger` |
| `2024-08-16` | `MELSTAR` | `INE817A01019` | `CAPITAL_REDUCTION` | `Capital Reduction` |
| `2024-09-11` | `INFIBEAM` | `INE483S01020` | `DEMERGER` | `Demerger` |
| `2024-09-20` | `ROSSELLIND` | `INE847C01020` | `DEMERGER` | `Demerger` |
| `2024-10-11` | `HERCULES` | `INE688E01024` | `DEMERGER` | `Demerger` |
| `2024-11-22` | `EASTSILK` | `INE962C01027` | `CAPITAL_REDUCTION` | `Capital Reduction` |
| `2024-12-06` | `STAR` | `INE939A01011` | `DEMERGER` | `Demerger` |
| `2025-01-06` | `ITC` | `INE154A01025` | `DEMERGER` | `Demerger` |
| `2025-03-10` | `KESORAMIND` | `INE087A01019` | `DEMERGER` | `Demerger` |
| `2025-04-07` | `SIEMENS` | `INE003A01024` | `DEMERGER` | `Demerger` |
| `2025-04-15` | `QUESS` | `INE615P01015` | `DEMERGER` | `Demerger` |
| `2025-04-24` | `STLTECH` | `INE089C01029` | `DEMERGER` | `Demerger` |
| `2025-05-09` | `CHEMBOND` | `INE995D01025` | `DEMERGER` | `Demerger` |
| `2025-05-09` | `CPCAP` | `INE521J01018` | `DEMERGER` | `Demerger` |
| `2025-05-14` | `RAYMOND` | `INE301A01014` | `DEMERGER` | `Demerger` |
