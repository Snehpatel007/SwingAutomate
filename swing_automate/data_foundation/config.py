"""Configuration and isolated filesystem layout for Historical Data Foundation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple


REPO_ROOT: Path = Path(__file__).resolve().parent.parent.parent

# Explicit wire-encoding policy discovered in Phase 0B:
# Requests to NSE endpoints must omit 'br' (Brotli) so gzip JSON decodes reliably.
DEFAULT_HTTP_ACCEPT_ENCODING: str = "gzip, deflate"

# Canonical vault subdirectory layout partitioned by source family and immutability quarantine.
VAULT_SUBDIRECTORIES: Tuple[str, ...] = (
    "nse_bhavcopy/legacy",
    "nse_bhavcopy/udiff",
    "nse_sec_bhavdata",
    "nse_corporate_actions",
    "nse_circuit_bands/sec_list",
    "nse_circuit_bands/eq_band_changes",
    "nse_security_master/equity_l",
    "nse_security_master/symbolchange",
    "nse_security_master/delisted",
    "nse_security_master/holidays",
    "benchmarks/ind_close_all",
    "benchmarks/nifty_indices_ohlc",
    "benchmarks/nifty_indices_tri",
    "pit_universe/anchors",
    "pit_universe/press_releases",
    "pit_universe/vendor_eod",
    "pit_universe/manual_audits",
    "quarantine",
)

SOURCE_TO_VAULT_SUBDIR: Dict[str, str] = {
    "NSE_BHAVCOPY_LEGACY": "nse_bhavcopy/legacy",
    "NSE_BHAVCOPY_UDIFF": "nse_bhavcopy/udiff",
    "NSE_SEC_BHAVDATA_FULL": "nse_sec_bhavdata",
    "NSE_CORPORATE_ACTIONS_API": "nse_corporate_actions",
    "NSE_SEC_LIST": "nse_circuit_bands/sec_list",
    "NSE_EQ_BAND_CHANGES": "nse_circuit_bands/eq_band_changes",
    "NSE_EQUITY_L": "nse_security_master/equity_l",
    "NSE_SYMBOLCHANGE": "nse_security_master/symbolchange",
    "NSE_DELISTED": "nse_security_master/delisted",
    "NSE_HOLIDAY_MASTER": "nse_security_master/holidays",
    "NSE_IND_CLOSE_ALL": "benchmarks/ind_close_all",
    "NIFTY_INDICES_HISTORICAL_API": "benchmarks/nifty_indices_ohlc",
    "NIFTY_INDICES_TRI_API": "benchmarks/nifty_indices_tri",
    "NIFTY_CONSTITUENT_LIST_CSV": "pit_universe/anchors",
    "NIFTY_MONTHLY_WEIGHTAGE_PDF": "pit_universe/anchors",
    "NIFTY_PRESS_RELEASE_PDF": "pit_universe/press_releases",
    "VENDOR_EOD_CONSTITUENTS": "pit_universe/vendor_eod",
    "MANUAL_CIRCULAR_AUDIT": "pit_universe/manual_audits",
}


@dataclass(frozen=True)
class DataFoundationConfig:
    """
    Isolated storage configuration for Phase 0A+.

    Never points at frozen M1 `data_cache.db` or M7 `evaluations/m7_ohlcv_cache.db`.
    """

    vault_root: Path = REPO_ROOT / "evaluations" / "historical_vault"
    db_path: Path = REPO_ROOT / "evaluations" / "historical_foundation.db"
    http_accept_encoding: str = DEFAULT_HTTP_ACCEPT_ENCODING

    def vault_dir_for_source(self, source_name: str) -> Path:
        """Return the vault subdirectory path for a registered source name."""
        key = source_name.strip().upper()
        if key not in SOURCE_TO_VAULT_SUBDIR:
            raise ValueError(f"Unsupported source_name for vault routing: {source_name!r}")
        return self.vault_root / SOURCE_TO_VAULT_SUBDIR[key]

    def quarantine_dir(self) -> Path:
        """Return the vault quarantine directory path."""
        return self.vault_root / "quarantine"

    def ensure_layout(self) -> None:
        """Create vault subdirectories and database parent directory idempotently."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.vault_root.mkdir(parents=True, exist_ok=True)
        for rel in VAULT_SUBDIRECTORIES:
            (self.vault_root / rel).mkdir(parents=True, exist_ok=True)

