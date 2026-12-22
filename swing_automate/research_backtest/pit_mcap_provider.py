"""Point-in-Time (PIT) Annual Market-Capitalization Provider from official AMFI archives.

Loads AMFI's semi-annual Average Market Capitalization Excel disclosures for the six
months ended December 31 of year (Y - 1) and applies them causally to trading year Y
(2021 through 2026) with zero lookahead and full retention of merged/delisted equities
that traded during year Y.

Classification follows SEBI Circular Oct 6, 2017 ranks explicitly:
- Rank 1 - 100   -> Large Cap -> NIFTY_500 (excluded by default in V10 Mid+Small universe)
- Rank 101 - 250 -> Mid Cap   -> CNX_MIDCAP (NIFTY MIDCAP 100)
- Rank 251+      -> Small Cap -> CNX_SMALLCAP (NIFTY SMALLCAP 100)

Default V10 tradable universe includes ALL Mid Cap (101-250) and Small Cap (251+)
common equities subject to progressive yearly minimum PIT market-cap floors X[Y]:
  2021 >= 1,000 Cr | 2022 >= 2,000 Cr | 2023 >= 3,000 Cr |
  2024 >= 4,000 Cr | 2025 >= 5,000 Cr | 2026 >= 6,000 Cr
with NO upper market-cap cap.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Dict, List, Optional, Sequence, Tuple
import xml.etree.ElementTree as ET
import zipfile

from swing_automate.research_backtest.data_loader import SecurityEvaluationMeta
from swing_automate.research_backtest.v9_regime import (
    CapTier,
    Index20DMARegimeConfig,
)

V10_SYSTEM_VERSION = "V10_PIT_MCAP_2STRAT_REGIME"
V10_STRATEGIES: Tuple[str, ...] = ("POLE_AND_FLAG", "CONVENTIONAL_CONSOLIDATION")
V10_DEFAULT_ALLOWED_TIERS: Tuple[CapTier, ...] = (CapTier.MIDCAP, CapTier.SMALLCAP)
DEFAULT_YEARLY_MIN_MCAP_CR: Dict[int, float] = {
    2021: 1_000.0,
    2022: 2_000.0,
    2023: 3_000.0,
    2024: 4_000.0,
    2025: 5_000.0,
    2026: 6_000.0,
}

DEFAULT_AMFI_PIT_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "evaluations"
    / "historical_vault_2019_2026"
    / "pit_market_cap"
    / "amfi"
)

AMFI_YEAR_FILE_MAP: Dict[int, Tuple[str, str]] = {
    2021: ("Jul - Dec 2020", "amfi_avg_mcap_dec2020_for_2021.xlsx"),
    2022: ("Jul - Dec 2021", "amfi_avg_mcap_dec2021_for_2022.xlsx"),
    2023: ("Jul - Dec 2022", "amfi_avg_mcap_dec2022_for_2023.xlsx"),
    2024: ("Jul - Dec 2023", "amfi_avg_mcap_dec2023_for_2024.xlsx"),
    2025: ("Jul - Dec 2024", "amfi_avg_mcap_dec2024_for_2025.xlsx"),
    2026: ("Jul - Dec 2025", "amfi_avg_mcap_dec2025_for_2026.xlsx"),
}


def resolve_sebi_cap_tier(
    sebi_category: str = "",
    amfi_rank: Optional[int] = None,
) -> Tuple[CapTier, str, str]:
    """Resolve CapTier, reference tier index key, and explicit V10 SEBI label from AMFI rank/category."""
    cat_l = (sebi_category or "").strip().lower()
    if "mid" in cat_l:
        return CapTier.MIDCAP, "CNX_MIDCAP", "SEBI_MIDCAP_101_250"
    if "small" in cat_l:
        return CapTier.SMALLCAP, "CNX_SMALLCAP", "SEBI_SMALLCAP_251PLUS"
    if "large" in cat_l:
        return CapTier.LARGECAP, "NIFTY_500", "SEBI_LARGECAP_1_100"
    if amfi_rank is not None and amfi_rank >= 1:
        if amfi_rank <= 100:
            return CapTier.LARGECAP, "NIFTY_500", "SEBI_LARGECAP_1_100"
        if amfi_rank <= 250:
            return CapTier.MIDCAP, "CNX_MIDCAP", "SEBI_MIDCAP_101_250"
        return CapTier.SMALLCAP, "CNX_SMALLCAP", "SEBI_SMALLCAP_251PLUS"
    return CapTier.UNKNOWN, "NIFTY_500", "UNKNOWN_SEBI_TIER"


@dataclass(frozen=True)
class PitMarketCapRecord:
    """One company's PIT market-capitalization observation for calendar year `effective_year`."""

    effective_year: int
    amfi_period: str
    canonical_isin: str
    nse_symbol: str
    company_name: str
    market_cap_cr: float
    sebi_category: str
    cap_tier: CapTier
    tier_index_key: str
    amfi_rank: Optional[int] = None
    sebi_tier_label: str = ""


@dataclass(frozen=True)
class PitYearlyUniverseSummary:
    """Audit summary of yearly SEBI Midcap/Smallcap market-cap ranges and eligible counts."""

    effective_year: int
    amfi_period: str
    source_filename: str
    sha256: str
    total_amfi_rows: int
    nse_common_rows: int
    min_mcap_floor_cr: float
    excluded_largecap_count: int
    below_min_mcap_count: int
    above_max_mcap_count: int
    eligible_count: int
    smallcap_eligible_count: int
    midcap_eligible_count: int
    largecap_eligible_count: int
    nse_midcap_total_count: int
    nse_midcap_min_cr: Optional[float]
    nse_midcap_max_cr: Optional[float]
    nse_smallcap_total_count: int
    nse_smallcap_min_cr: Optional[float]
    nse_smallcap_max_cr: Optional[float]


def _col_index(cell_ref: str) -> int:
    m = re.match(r"([A-Z]+)", cell_ref or "")
    if not m:
        return 0
    idx = 0
    for ch in m.group(1):
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def parse_amfi_xlsx(
    xlsx_path: Path,
    *,
    effective_year: int,
    amfi_period: str,
    regime_config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
) -> Tuple[List[PitMarketCapRecord], int]:
    """Parse an official AMFI Average Market Capitalization `.xlsx` file without external deps."""
    del regime_config
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        shared: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.findall("s:si", ns):
                shared.append("".join(t.text or "" for t in si.findall(".//s:t", ns)))
        sheet_names = sorted(n for n in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        if not sheet_names:
            raise ValueError(f"No worksheet XML found in {xlsx_path}")
        sheet_root = ET.fromstring(zf.read(sheet_names[0]))

    raw_rows = sheet_root.findall(".//s:sheetData/s:row", ns)
    header_idx: Optional[int] = None
    col_map: Dict[str, int] = {}
    parsed_grid: List[Dict[int, str]] = []
    for r_i, row in enumerate(raw_rows):
        cells: Dict[int, str] = {}
        for c in row.findall("s:c", ns):
            c_idx = _col_index(c.attrib.get("r", ""))
            t = c.attrib.get("t", "")
            v = c.find("s:v", ns)
            val = v.text if v is not None else ""
            if t == "s" and val != "":
                val = shared[int(val)]
            elif t == "inlineStr":
                is_el = c.find("s:is", ns)
                val = "".join(x.text or "" for x in is_el.findall(".//s:t", ns)) if is_el is not None else ""
            cells[c_idx] = val.strip() if isinstance(val, str) else str(val)
        parsed_grid.append(cells)
        if header_idx is None:
            lowered = {k: v.lower() for k, v in cells.items()}
            if any(v == "isin" for v in lowered.values()) and any("nse symbol" in v for v in lowered.values()):
                header_idx = r_i
                for k, v in lowered.items():
                    if "sr" in v and "no" in v:
                        col_map["sr_no"] = k
                    elif v == "isin":
                        col_map["isin"] = k
                    elif "company name" in v:
                        col_map["company_name"] = k
                    elif v == "nse symbol":
                        col_map["nse_symbol"] = k
                    elif "nse" in v and "avg" in v and "cap" in v:
                        col_map["nse_mcap"] = k
                    elif "average of all exchanges" in v:
                        col_map["avg_mcap"] = k
                    elif "categorization" in v:
                        col_map["category"] = k

    if header_idx is None or "isin" not in col_map or "nse_symbol" not in col_map:
        raise ValueError(f"Could not find AMFI header columns in {xlsx_path}")

    records: List[PitMarketCapRecord] = []
    total_data_rows = 0
    for seq_idx, cells in enumerate(parsed_grid[header_idx + 1 :], start=1):
        isin = cells.get(col_map["isin"], "").strip().upper()
        if not isin.startswith("IN"):
            continue
        total_data_rows += 1
        nse_sym = cells.get(col_map["nse_symbol"], "").strip().upper()
        if nse_sym in ("", "-", "NA", "N/A"):
            continue
        sr_raw = cells.get(col_map.get("sr_no", -1), "").strip()
        amfi_rank = int(sr_raw) if sr_raw.isdigit() else seq_idx

        mcap_val: Optional[float] = None
        for key in ("avg_mcap", "nse_mcap"):
            if key not in col_map:
                continue
            raw_s = cells.get(col_map[key], "").strip().replace(",", "")
            if raw_s and raw_s not in ("-", "NA", "N/A"):
                try:
                    mcap_val = float(raw_s)
                    break
                except ValueError:
                    continue
        if mcap_val is None or mcap_val <= 0.0:
            continue

        sebi_cat = cells.get(col_map.get("category", -1), "").strip()
        tier, idx_key, tier_lbl = resolve_sebi_cap_tier(sebi_cat, amfi_rank)
        records.append(
            PitMarketCapRecord(
                effective_year=effective_year,
                amfi_period=amfi_period,
                canonical_isin=isin,
                nse_symbol=nse_sym,
                company_name=cells.get(col_map.get("company_name", -1), "").strip(),
                market_cap_cr=mcap_val,
                sebi_category=sebi_cat,
                cap_tier=tier,
                tier_index_key=idx_key,
                amfi_rank=amfi_rank,
                sebi_tier_label=tier_lbl,
            )
        )
    return records, total_data_rows


class PitAnnualMarketCapProvider:
    """Point-in-time annual SEBI-rank & progressive X-floor market-cap universe filter."""

    def __init__(
        self,
        records_by_year: Dict[int, Dict[str, PitMarketCapRecord]],
        *,
        min_market_cap_cr: float = 0.0,
        min_market_cap_cr_by_year: Optional[Dict[int, float]] = None,
        max_market_cap_cr: Optional[float] = None,
        allowed_sebi_tiers: Optional[Tuple[CapTier, ...]] = V10_DEFAULT_ALLOWED_TIERS,
        allowed_series: Tuple[str, ...] = ("EQ", "BE", "BZ"),
        excluded_isin_prefixes: Tuple[str, ...] = ("INF", "IN9"),
        regime_config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
        source_meta_by_year: Optional[Dict[int, Dict[str, object]]] = None,
    ) -> None:
        self.records_by_year = records_by_year
        self.min_market_cap_cr = float(min_market_cap_cr)
        self.min_market_cap_cr_by_year: Optional[Dict[int, float]] = (
            {int(k): float(v) for k, v in min_market_cap_cr_by_year.items()}
            if min_market_cap_cr_by_year is not None
            else None
        )
        self.max_market_cap_cr: Optional[float] = (
            float(max_market_cap_cr) if max_market_cap_cr is not None else None
        )
        self.allowed_sebi_tiers = allowed_sebi_tiers
        self.allowed_series = allowed_series
        self.excluded_isin_prefixes = excluded_isin_prefixes
        self.regime_config = regime_config
        self.source_meta_by_year = source_meta_by_year or {}

    def min_mcap_for_year(self, effective_year: int) -> float:
        if self.min_market_cap_cr_by_year is not None and effective_year in self.min_market_cap_cr_by_year:
            return float(self.min_market_cap_cr_by_year[effective_year])
        return self.min_market_cap_cr

    @classmethod
    def from_amfi_vault(
        cls,
        amfi_dir: Path = DEFAULT_AMFI_PIT_DIR,
        *,
        min_market_cap_cr: float = 0.0,
        min_market_cap_cr_by_year: Optional[Dict[int, float]] = DEFAULT_YEARLY_MIN_MCAP_CR,
        max_market_cap_cr: Optional[float] = None,
        allowed_sebi_tiers: Optional[Tuple[CapTier, ...]] = V10_DEFAULT_ALLOWED_TIERS,
        regime_config: Index20DMARegimeConfig = Index20DMARegimeConfig(),
        years: Optional[Sequence[int]] = None,
    ) -> "PitAnnualMarketCapProvider":
        manifest_path = amfi_dir / "manifest.json"
        sha_by_file: Dict[str, str] = {}
        if manifest_path.is_file():
            for item in json.loads(manifest_path.read_text(encoding="utf-8")):
                sha_by_file[str(item["filename"])] = str(item["sha256"])

        records_by_year: Dict[int, Dict[str, PitMarketCapRecord]] = {}
        source_meta: Dict[int, Dict[str, object]] = {}
        target_years = list(years) if years is not None else sorted(AMFI_YEAR_FILE_MAP.keys())
        for yr in target_years:
            period, fname = AMFI_YEAR_FILE_MAP[yr]
            fp = amfi_dir / fname
            if not fp.is_file():
                raise FileNotFoundError(f"Missing AMFI PIT market cap archive for {yr}: {fp}")
            sha = sha_by_file.get(fname) or hashlib.sha256(fp.read_bytes()).hexdigest()
            recs, total_rows = parse_amfi_xlsx(
                fp,
                effective_year=yr,
                amfi_period=period,
                regime_config=regime_config,
            )
            by_isin: Dict[str, PitMarketCapRecord] = {}
            for r in recs:
                if r.canonical_isin not in by_isin:
                    by_isin[r.canonical_isin] = r
            records_by_year[yr] = by_isin
            source_meta[yr] = {
                "amfi_period": period,
                "source_filename": fname,
                "sha256": sha,
                "total_amfi_rows": total_rows,
            }
        return cls(
            records_by_year,
            min_market_cap_cr=min_market_cap_cr,
            min_market_cap_cr_by_year=min_market_cap_cr_by_year,
            max_market_cap_cr=max_market_cap_cr,
            allowed_sebi_tiers=allowed_sebi_tiers,
            regime_config=regime_config,
            source_meta_by_year=source_meta,
        )

    def get_record_for_year(
        self,
        canonical_isin: str,
        effective_year: int,
    ) -> Optional[PitMarketCapRecord]:
        return self.records_by_year.get(effective_year, {}).get(canonical_isin.strip().upper())

    def check_isin_for_year(
        self,
        canonical_isin: str,
        effective_year: int,
        *,
        sec_meta: Optional[SecurityEvaluationMeta] = None,
    ) -> Tuple[bool, Optional[str], Optional[float], CapTier, str]:
        """Validate PIT common-equity eligibility & resolve SEBI-rank tier index (`CNX_MIDCAP`/`CNX_SMALLCAP`)."""
        isin_u = canonical_isin.strip().upper()
        for pfx in self.excluded_isin_prefixes:
            if isin_u.startswith(pfx):
                return False, f"EXCLUDED_ISIN_PREFIX_{pfx}", None, CapTier.UNKNOWN, "NIFTY_500"

        if sec_meta is not None:
            if sec_meta.is_etf:
                return False, "EXCLUDED_ETF_FLAG", None, CapTier.UNKNOWN, "NIFTY_500"
            if sec_meta.primary_series not in self.allowed_series:
                return False, f"EXCLUDED_SERIES_{sec_meta.primary_series}", None, CapTier.UNKNOWN, "NIFTY_500"

        yr_map = self.records_by_year.get(effective_year)
        if not yr_map:
            return False, f"NO_PIT_MCAP_SNAPSHOT_FOR_{effective_year}", None, CapTier.UNKNOWN, "NIFTY_500"

        rec = yr_map.get(isin_u)
        if rec is None:
            return False, f"PIT_MISSING_AMFI_MCAP_{effective_year}", None, CapTier.UNKNOWN, "NIFTY_500"

        if self.allowed_sebi_tiers is not None and rec.cap_tier not in self.allowed_sebi_tiers:
            return (
                False,
                f"PIT_SEBI_TIER_EXCLUDED_{rec.cap_tier.name}",
                rec.market_cap_cr,
                rec.cap_tier,
                rec.tier_index_key,
            )

        min_floor = self.min_mcap_for_year(effective_year)
        if rec.market_cap_cr < min_floor:
            return (
                False,
                f"PIT_MCAP_BELOW_{int(min_floor)}CR",
                rec.market_cap_cr,
                rec.cap_tier,
                rec.tier_index_key,
            )
        if self.max_market_cap_cr is not None and rec.market_cap_cr > self.max_market_cap_cr:
            return (
                False,
                f"PIT_MCAP_ABOVE_{int(self.max_market_cap_cr)}CR",
                rec.market_cap_cr,
                rec.cap_tier,
                rec.tier_index_key,
            )
        return True, None, rec.market_cap_cr, rec.cap_tier, rec.tier_index_key

    def eligible_records_for_year(
        self,
        effective_year: int,
        *,
        securities: Optional[Dict[str, SecurityEvaluationMeta]] = None,
    ) -> List[PitMarketCapRecord]:
        yr_map = self.records_by_year.get(effective_year, {})
        out: List[PitMarketCapRecord] = []
        for isin, rec in yr_map.items():
            meta = securities.get(isin) if securities is not None else None
            if securities is not None and meta is None:
                continue
            ok, _, _, _, _ = self.check_isin_for_year(isin, effective_year, sec_meta=meta)
            if ok:
                out.append(rec)
        return sorted(out, key=lambda r: (r.amfi_rank if r.amfi_rank is not None else 999999, -r.market_cap_cr))

    def build_yearly_summaries(
        self,
        *,
        securities: Optional[Dict[str, SecurityEvaluationMeta]] = None,
    ) -> List[PitYearlyUniverseSummary]:
        summaries: List[PitYearlyUniverseSummary] = []
        for yr in sorted(self.records_by_year.keys()):
            yr_map = self.records_by_year[yr]
            meta_info = self.source_meta_by_year.get(yr, {})
            min_floor = self.min_mcap_for_year(yr)
            nse_common = 0
            excl_large = 0
            below = 0
            above = 0
            elig = 0
            small_elig = 0
            mid_elig = 0
            large_elig = 0
            all_mid_vals: List[float] = []
            all_small_vals: List[float] = []
            for isin, rec in yr_map.items():
                if any(isin.startswith(p) for p in self.excluded_isin_prefixes):
                    continue
                if rec.cap_tier == CapTier.MIDCAP:
                    all_mid_vals.append(rec.market_cap_cr)
                elif rec.cap_tier == CapTier.SMALLCAP:
                    all_small_vals.append(rec.market_cap_cr)

                smeta = securities.get(isin) if securities is not None else None
                if securities is not None and smeta is None:
                    continue
                if smeta is not None and (smeta.is_etf or smeta.primary_series not in self.allowed_series):
                    continue
                nse_common += 1
                if self.allowed_sebi_tiers is not None and rec.cap_tier not in self.allowed_sebi_tiers:
                    if rec.cap_tier == CapTier.LARGECAP:
                        excl_large += 1
                    continue
                if rec.market_cap_cr < min_floor:
                    below += 1
                elif self.max_market_cap_cr is not None and rec.market_cap_cr > self.max_market_cap_cr:
                    above += 1
                else:
                    elig += 1
                    if rec.tier_index_key == "CNX_SMALLCAP":
                        small_elig += 1
                    elif rec.tier_index_key == "CNX_MIDCAP":
                        mid_elig += 1
                    else:
                        large_elig += 1
            summaries.append(
                PitYearlyUniverseSummary(
                    effective_year=yr,
                    amfi_period=str(meta_info.get("amfi_period", f"Year {yr}")),
                    source_filename=str(meta_info.get("source_filename", "")),
                    sha256=str(meta_info.get("sha256", "")),
                    total_amfi_rows=int(meta_info.get("total_amfi_rows", len(yr_map))),
                    nse_common_rows=nse_common,
                    min_mcap_floor_cr=min_floor,
                    excluded_largecap_count=excl_large,
                    below_min_mcap_count=below,
                    above_max_mcap_count=above,
                    eligible_count=elig,
                    smallcap_eligible_count=small_elig,
                    midcap_eligible_count=mid_elig,
                    largecap_eligible_count=large_elig,
                    nse_midcap_total_count=len(all_mid_vals),
                    nse_midcap_min_cr=(min(all_mid_vals) if all_mid_vals else None),
                    nse_midcap_max_cr=(max(all_mid_vals) if all_mid_vals else None),
                    nse_smallcap_total_count=len(all_small_vals),
                    nse_smallcap_min_cr=(min(all_small_vals) if all_small_vals else None),
                    nse_smallcap_max_cr=(max(all_small_vals) if all_small_vals else None),
                )
            )
        return summaries
