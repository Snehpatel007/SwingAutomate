# Historical Data Foundation — Phase 1 Identity & Calendar Quality Report

- **Report ID:** `p1_qr_32a11bef2e374a82`
- **Generated (UTC):** `2026-12-08T19:58:38.429056+00:00`
- **Coverage Window:** `2022-01-01` to `2026-12-31`
- **Overall Integrity Status:** `PASS`
- **Calendar Confirmation Coverage:** `1775/1826` days (`97.21%`)

## Explicit Gaps & Warnings (Honest Reporting)
- 51 weekdays in [2022-01-01, 2026-12-31] remain UNCONFIRMED_UNKNOWN awaiting official 2022-2023/election holiday circulars or full Bhavcopy scan
- 887 identity exceptions remain UNRESOLVED or AMBIGUOUS (preserved transparently without fabrication)

## Security Master & Identity Lineage Summary

| Metric | Count |
| :--- | ---: |
| Canonical ISINs (`security_master`) | 4767 |
| With `EQUITY_L` `listing_date` | 2641 |
| With UDiFF `fin_instrm_id` | 4320 |
| Effective-dated `symbol_history` intervals | 5963 |
| Corporate `entity_lineage` events | 786 |
| Overlapping `(symbol, series)` conflicts | 0 |

### Lifecycle Spot-Checks (`HDFC`, `HDFCBANK`, `IDFC`, `IDFCFIRSTB`, `MINDTREE`, `LTI/LTIM/LTM`)

| ISIN | Current Symbol | Status | First Bhav | Last Bhav | Delisting/Merger Date | Symbol History Intervals |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `INE001A01036` | `HDFC` | `ACTIVE` | `2022-01-03` | `2023-06-15` | `—` | HDFC(EQ) [2022-01-03, open) |
| `INE040A01034` | `HDFCBANK` | `ACTIVE` | `2022-01-03` | `2026-11-27` | `—` | HDFCBANK(EQ) [2022-01-03, open) |
| `INE043D01016` | `IDFC` | `ACTIVE` | `2022-01-03` | `2024-07-08` | `—` | IDFC(EQ) [2022-01-03, open) |
| `INE092T01019` | `IDFCFIRSTB` | `ACTIVE` | `2022-01-03` | `2026-11-27` | `—` | IDFCFIRSTB(EQ) [2022-01-03, open) |
| `INE018I01017` | `MINDTREE` | `ACTIVE` | `2022-01-03` | `2022-01-03` | `—` | MINDTREE(EQ) [2022-01-03, open) |
| `INE214T01019` | `LTM` | `ACTIVE` | `2022-01-03` | `2026-11-27` | `—` | LTI(EQ) [2022-01-03, 2022-12-05); LTIM(EQ) [2022-12-05, 2026-02-27); LTM(EQ) [2026-02-27, open) |

## 2022–2026 Trading Calendar Coverage by Year

| Year | `CONFIRMED_TRADING` | `EXCEPTIONAL_TRADING` | `CONFIRMED_HOLIDAY` | `UNCONFIRMED_UNKNOWN` |
| :--- | ---: | ---: | ---: | ---: |
| 2022 | 248 | 0 | 105 | 12 |
| 2023 | 245 | 1 | 104 | 15 |
| 2024 | 245 | 4 | 116 | 1 |
| 2025 | 247 | 2 | 116 | 0 |
| 2026 | 222 | 2 | 118 | 23 |

## Exception Register Summary

| Exception Kind | Status | Count |
| :--- | :--- | ---: |
| `CALENDAR_SOURCE_DISCREPANCY` | `INFORMATIONAL` | 1 |
| `CALENDAR_UNCONFIRMED_WEEKDAY` | `UNRESOLVED` | 51 |
| `DELISTED_OUTSIDE_BHAVCOPY_COVERAGE` | `INFORMATIONAL` | 327 |
| `SYMBOLCHANGE_AMBIGUOUS` | `AMBIGUOUS` | 84 |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | 462 |
| `UNCONFIRMED_EXIT_MISSING_CIRCULAR` | `UNRESOLVED` | 341 |

### Unconfirmed Calendar Weekdays (51)

`2022-01-26`, `2022-03-01`, `2022-03-18`, `2022-04-14`, `2022-04-15`, `2022-05-03`, `2022-08-09`, `2022-08-15`, `2022-08-31`, `2022-10-05`, `2022-10-26`, `2022-11-08`, `2023-01-26`, `2023-03-07`, `2023-03-30`, `2023-04-04`, `2023-04-07`, `2023-04-14`, `2023-05-01`, `2023-06-29`, `2023-08-15`, `2023-09-19`, `2023-10-02`, `2023-10-24`, `2023-11-14`, `2023-11-27`, `2023-12-25`, `2024-11-20`, `2026-11-30`, `2026-12-01`, `2026-12-02`, `2026-12-03`, `2026-12-04`, `2026-12-07`, `2026-12-08`, `2026-12-09`, `2026-12-10`, `2026-12-11`, `2026-12-14`, `2026-12-15`, `2026-12-16`, `2026-12-17`, `2026-12-18`, `2026-12-21`, `2026-12-22`, `2026-12-23`, `2026-12-24`, `2026-12-28`, `2026-12-29`, `2026-12-30`, `2026-12-31`

### Unresolved / Ambiguous Identity Exceptions (Showing up to 50 of 887)

| Kind | Status | Source | Logical Date | Symbol / ISIN | Reason / Details |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `1999-09-15` | `RATNABLDG->ROOFITIND` / `` | `{"old_symbol": "RATNABLDG", "new_symbol": "ROOFITIND", "effective_date": "1999-09-15", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2000-08-09` | `KRAFTIND->NETVISTAIT` / `` | `{"old_symbol": "KRAFTIND", "new_symbol": "NETVISTAIT", "effective_date": "2000-08-09", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2000-09-20` | `WARTDEISEL->WARTSILA` / `` | `{"old_symbol": "WARTDEISEL", "new_symbol": "WARTSILA", "effective_date": "2000-09-20", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_AMBIGUOUS` | `AMBIGUOUS` | `NSE_SYMBOLCHANGE` | `2001-08-20` | `GRAMOPHONE->SAREGAMA` / `` | `{"old_isins": [], "new_isins": ["INE979A01017", "INE979A01025"], "effective_date": "2001-08-20"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2001-08-20` | `BABABUSERV->VATSMUSC` / `` | `{"old_symbol": "BABABUSERV", "new_symbol": "VATSMUSC", "effective_date": "2001-08-20", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2001-08-20` | `DLFCEMENT->AMBUJARAJN` / `` | `{"old_symbol": "DLFCEMENT", "new_symbol": "AMBUJARAJN", "effective_date": "2001-08-20", "reason": "No matching canonical ISIN found in Bhavcopy-derived security` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2001-08-20` | `FAGPRECISN->FAGBEARING` / `` | `{"old_symbol": "FAGPRECISN", "new_symbol": "FAGBEARING", "effective_date": "2001-08-20", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2001-08-20` | `PRESSMAN->NUCENTFIN` / `` | `{"old_symbol": "PRESSMAN", "new_symbol": "NUCENTFIN", "effective_date": "2001-08-20", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2001-10-15` | `COREBIO->COREEMBLG` / `` | `{"old_symbol": "COREBIO", "new_symbol": "COREEMBLG", "effective_date": "2001-10-15", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_ma` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2002-11-29` | `COATVIYELA->MADURACOAT` / `` | `{"old_symbol": "COATVIYELA", "new_symbol": "MADURACOAT", "effective_date": "2002-11-29", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-01-13` | `HINDUJAFIN->HTMT` / `` | `{"old_symbol": "HINDUJAFIN", "new_symbol": "HTMT", "effective_date": "2003-01-13", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_mast` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-03-24` | `ABBOTTLAB->PHARMACIA` / `` | `{"old_symbol": "ABBOTTLAB", "new_symbol": "PHARMACIA", "effective_date": "2003-03-24", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_AMBIGUOUS` | `AMBIGUOUS` | `NSE_SYMBOLCHANGE` | `2003-04-21` | `KOTAKMAH->KOTAKBANK` / `` | `{"old_isins": [], "new_isins": ["INE237A01028", "INE237A01036"], "effective_date": "2003-04-21"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-05-19` | `ABBALPO->APIL` / `` | `{"old_symbol": "ABBALPO", "new_symbol": "APIL", "effective_date": "2003-05-19", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master"` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-05-19` | `HOECHST->AVENTIS` / `` | `{"old_symbol": "HOECHST", "new_symbol": "AVENTIS", "effective_date": "2003-05-19", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_mast` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-05-19` | `PSLHOLD->PSL` / `` | `{"old_symbol": "PSLHOLD", "new_symbol": "PSL", "effective_date": "2003-05-19", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-06-25` | `HUGHESTELE->TATATELSER` / `` | `{"old_symbol": "HUGHESTELE", "new_symbol": "TATATELSER", "effective_date": "2003-06-25", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-07-09` | `CITICORSEC->E-SERVEINT` / `` | `{"old_symbol": "CITICORSEC", "new_symbol": "E-SERVEINT", "effective_date": "2003-07-09", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-07-09` | `STERLINTEA->STERLINBIO` / `` | `{"old_symbol": "STERLINTEA", "new_symbol": "STERLINBIO", "effective_date": "2003-07-09", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-07-29` | `SMITKLBECH->GSKCONS` / `` | `{"old_symbol": "SMITKLBECH", "new_symbol": "GSKCONS", "effective_date": "2003-07-29", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-08-07` | `MASCOT->IGS` / `` | `{"old_symbol": "MASCOT", "new_symbol": "IGS", "effective_date": "2003-08-07", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-09-17` | `ARIHANTCRE->ATNINT` / `` | `{"old_symbol": "ARIHANTCRE", "new_symbol": "ATNINT", "effective_date": "2003-09-17", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_ma` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-09-17` | `TATAPRESS->TATAINFO` / `` | `{"old_symbol": "TATAPRESS", "new_symbol": "TATAINFO", "effective_date": "2003-09-17", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2003-09-30` | `VAMORGANIC->JUBILANT` / `` | `{"old_symbol": "VAMORGANIC", "new_symbol": "JUBILANT", "effective_date": "2003-09-30", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-01-22` | `ANAMALFIN->SHIVTEX` / `` | `{"old_symbol": "ANAMALFIN", "new_symbol": "SHIVTEX", "effective_date": "2004-01-22", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_ma` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-02-11` | `IPITATASPO->TATASPONGE` / `` | `{"old_symbol": "IPITATASPO", "new_symbol": "TATASPONGE", "effective_date": "2004-02-11", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-03-12` | `BSELINFO->BSELINFRA` / `` | `{"old_symbol": "BSELINFO", "new_symbol": "BSELINFRA", "effective_date": "2004-03-12", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-03-12` | `BSES->REL` / `` | `{"old_symbol": "BSES", "new_symbol": "REL", "effective_date": "2004-03-12", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-03-12` | `MTAL->PAVCI` / `` | `{"old_symbol": "MTAL", "new_symbol": "PAVCI", "effective_date": "2004-03-12", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-03-26` | `HINDINKS->MICRO` / `` | `{"old_symbol": "HINDINKS", "new_symbol": "MICRO", "effective_date": "2004-03-26", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_maste` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-04-29` | `ATCOIND->ATCOM` / `` | `{"old_symbol": "ATCOIND", "new_symbol": "ATCOM", "effective_date": "2004-04-29", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-06-15` | `BFLSOFTWAR->MPHASISBFL` / `` | `{"old_symbol": "BFLSOFTWAR", "new_symbol": "MPHASISBFL", "effective_date": "2004-06-15", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-09-13` | `JAYSYNTDYE->JDORGO` / `` | `{"old_symbol": "JAYSYNTDYE", "new_symbol": "JDORGO", "effective_date": "2004-09-13", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_ma` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-09-15` | `ORISSACEM->OCL` / `` | `{"old_symbol": "ORISSACEM", "new_symbol": "OCL", "effective_date": "2004-09-15", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-09-20` | `KINHONDA->KINETICMOT` / `` | `{"old_symbol": "KINHONDA", "new_symbol": "KINETICMOT", "effective_date": "2004-09-20", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-09-21` | `VDOLEASE->VIDEOIND` / `` | `{"old_symbol": "VDOLEASE", "new_symbol": "VIDEOIND", "effective_date": "2004-09-21", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_ma` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-09-27` | `WOCKLIFE->CAROLINFO` / `` | `{"old_symbol": "WOCKLIFE", "new_symbol": "CAROLINFO", "effective_date": "2004-09-27", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-10-15` | `MORARJESPG->MORAREALTY` / `` | `{"old_symbol": "MORARJESPG", "new_symbol": "MORAREALTY", "effective_date": "2004-10-15", "reason": "No matching canonical ISIN found in Bhavcopy-derived securit` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-11-01` | `TATATELECM->AVAYAGCL` / `` | `{"old_symbol": "TATATELECM", "new_symbol": "AVAYAGCL", "effective_date": "2004-11-01", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2004-12-17` | `PARRYSCON->LOTTEINDIA` / `` | `{"old_symbol": "PARRYSCON", "new_symbol": "LOTTEINDIA", "effective_date": "2004-12-17", "reason": "No matching canonical ISIN found in Bhavcopy-derived security` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-01-04` | `CRESTCOMM->CRESTANI` / `` | `{"old_symbol": "CRESTCOMM", "new_symbol": "CRESTANI", "effective_date": "2005-01-04", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-01-17` | `ABANLLOYD->ABANLOYD` / `` | `{"old_symbol": "ABANLLOYD", "new_symbol": "ABANLOYD", "effective_date": "2005-01-17", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_AMBIGUOUS` | `AMBIGUOUS` | `NSE_SYMBOLCHANGE` | `2005-02-18` | `SAWPIPES->JINDALSAW` / `` | `{"old_isins": [], "new_isins": ["INE324A01024", "INE324A01032"], "effective_date": "2005-02-18"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-03-10` | `IOL->BOC` / `` | `{"old_symbol": "IOL", "new_symbol": "BOC", "effective_date": "2005-03-10", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master"}` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-03-17` | `HUGHESSOFT->FSS` / `` | `{"old_symbol": "HUGHESSOFT", "new_symbol": "FSS", "effective_date": "2005-03-17", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_maste` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-04-05` | `DGPWINDSOR->WINDSOR` / `` | `{"old_symbol": "DGPWINDSOR", "new_symbol": "WINDSOR", "effective_date": "2005-04-05", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_m` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-06-07` | `SURATELEC->TORRENTSEC` / `` | `{"old_symbol": "SURATELEC", "new_symbol": "TORRENTSEC", "effective_date": "2005-06-07", "reason": "No matching canonical ISIN found in Bhavcopy-derived security` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-06-14` | `ABSIND->LANABS` / `` | `{"old_symbol": "ABSIND", "new_symbol": "LANABS", "effective_date": "2005-06-14", "reason": "No matching canonical ISIN found in Bhavcopy-derived security_master` |
| `SYMBOLCHANGE_UNMATCHED_IN_SECURITY_MASTER` | `UNRESOLVED` | `NSE_SYMBOLCHANGE` | `2005-06-17` | `AHMEDELEC->TORRENTAEC` / `` | `{"old_symbol": "AHMEDELEC", "new_symbol": "TORRENTAEC", "effective_date": "2005-06-17", "reason": "No matching canonical ISIN found in Bhavcopy-derived security` |
| `SYMBOLCHANGE_AMBIGUOUS` | `AMBIGUOUS` | `NSE_SYMBOLCHANGE` | `2005-07-07` | `INVESTCORP->TATAINVEST` / `` | `{"old_isins": [], "new_isins": ["INE672A01018", "INE672A01026"], "effective_date": "2005-07-07"}` |
