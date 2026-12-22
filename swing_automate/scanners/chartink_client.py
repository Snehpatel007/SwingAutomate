"""
Chartink Client for automated and offline scanner execution.
Handles session management, CSRF validation, explicit error reporting, and offline fallback.
"""

from dataclasses import dataclass, field
import json
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import unquote
import requests

from swing_automate.config.settings import config
from swing_automate.scanners.scanner_definitions import ScannerDefinition

logger = logging.getLogger(__name__)


@dataclass
class ScannedCandidate:
    """Standardized representation of a candidate returned by a scanner."""
    symbol: str
    name: str
    close: float
    percent_change: float
    volume: int
    scanner_tags: List[str] = field(default_factory=list)
    matched_scanners: List[str] = field(default_factory=list)
    raw_data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanExecutionResult:
    """Structured result of a scanner execution, reporting auth and network status."""
    scanner_id: str
    scanner_name: str
    success: bool
    status_code: int
    candidate_count: int
    candidates: List[ScannedCandidate]
    error_message: Optional[str] = None
    is_authenticated: bool = True


class ChartinkClient:
    """Interacts with Chartink screener API or processes local candidate payloads."""

    def __init__(
        self,
        xsrf_token: Optional[str] = None,
        ci_session: Optional[str] = None,
        timeout: int = 15
    ):
        self.xsrf_token = xsrf_token or config.chartink_xsrf_token
        self.ci_session = ci_session or config.chartink_ci_session
        self.timeout = timeout
        self.session = requests.Session()
        self._init_session()

    def _init_session(self) -> None:
        """Configure session headers and cookies."""
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://chartink.com",
            "Referer": "https://chartink.com/screener/",
        })

        if self.xsrf_token:
            self.session.cookies.set("XSRF-TOKEN", self.xsrf_token, domain="chartink.com")
        if self.ci_session:
            self.session.cookies.set("ci_session", self.ci_session, domain="chartink.com")

    def execute_scan(self, scanner: ScannerDefinition) -> ScanExecutionResult:
        """
        Execute a scanner query against Chartink with comprehensive diagnostics.
        Returns a ScanExecutionResult with status code, candidate count, and explicit errors.
        """
        if not self.xsrf_token or not self.ci_session:
            err_msg = "Chartink credentials (CHARTINK_XSRF_TOKEN, CHARTINK_CI_SESSION) not set in .env."
            logger.warning(err_msg)
            return ScanExecutionResult(
                scanner_id=scanner.scanner_id,
                scanner_name=scanner.name,
                success=False,
                status_code=0,
                candidate_count=0,
                candidates=[],
                error_message=err_msg,
                is_authenticated=False
            )

        payload = {
            "scan_clause": scanner.clause,
            "debug_clause": "",
            "column_clause": (
                " Daily Close as 'scan-column-default-close', "
                " Daily \"close - 1 candle ago close / 1 candle ago close * 100\" as 'scan-column-default-percent-change', "
                " Daily Volume as 'scan-column-default-volume'"
            )
        }

        headers = {
            "Content-Type": "application/json",
            "X-XSRF-TOKEN": unquote(self.xsrf_token),
        }

        try:
            response = self.session.post(
                "https://chartink.com/screener/process",
                json=payload,
                headers=headers,
                timeout=self.timeout
            )

            if response.status_code == 200:
                data = response.json().get("data", [])
                candidates = self._parse_chartink_data(data, scanner)
                logger.info(f"Scanner '{scanner.name}' returned {len(candidates)} candidates.")
                return ScanExecutionResult(
                    scanner_id=scanner.scanner_id,
                    scanner_name=scanner.name,
                    success=True,
                    status_code=200,
                    candidate_count=len(candidates),
                    candidates=candidates,
                    is_authenticated=True
                )
            elif response.status_code in (401, 403, 419):
                err = f"Authentication failure (HTTP {response.status_code}): Session expired or CSRF token invalid. Please update cookies."
                logger.error(f"[{scanner.scanner_id}] {err}")
                return ScanExecutionResult(
                    scanner_id=scanner.scanner_id,
                    scanner_name=scanner.name,
                    success=False,
                    status_code=response.status_code,
                    candidate_count=0,
                    candidates=[],
                    error_message=err,
                    is_authenticated=False
                )
            else:
                err = f"Chartink scan request failed with HTTP {response.status_code}."
                logger.error(f"[{scanner.scanner_id}] {err}")
                return ScanExecutionResult(
                    scanner_id=scanner.scanner_id,
                    scanner_name=scanner.name,
                    success=False,
                    status_code=response.status_code,
                    candidate_count=0,
                    candidates=[],
                    error_message=err,
                    is_authenticated=True
                )
        except Exception as e:
            err = f"Network or execution error: {str(e)}"
            logger.error(f"[{scanner.scanner_id}] {err}")
            return ScanExecutionResult(
                scanner_id=scanner.scanner_id,
                scanner_name=scanner.name,
                success=False,
                status_code=-1,
                candidate_count=0,
                candidates=[],
                error_message=err,
                is_authenticated=True
            )

    def run_scanner(self, scanner: ScannerDefinition) -> List[ScannedCandidate]:
        """Convenience method returning candidates list directly."""
        result = self.execute_scan(scanner)
        return result.candidates

    def parse_local_payload(
        self, data: List[Dict[str, Any]], scanner: Optional[ScannerDefinition] = None
    ) -> List[ScannedCandidate]:
        """Parse raw JSON data (such as previously saved Chartink results or test data)."""
        return self._parse_chartink_data(data, scanner)

    def _parse_chartink_data(
        self, data: List[Dict[str, Any]], scanner: Optional[ScannerDefinition]
    ) -> List[ScannedCandidate]:
        candidates: List[ScannedCandidate] = []
        scanner_tags = list(scanner.tags) if scanner else []
        scanner_id = scanner.scanner_id if scanner else "default"

        for row in data:
            symbol = row.get("nsecode", row.get("symbol", "")).strip().upper()
            if not symbol:
                continue

            name = row.get("name", symbol)
            close = float(row.get("scan-column-default-close", row.get("close", 0.0)))
            pct_chg = float(row.get("scan-column-default-percent-change", row.get("chg", 0.0)))
            volume = int(float(row.get("scan-column-default-volume", row.get("volume", 0))))

            candidates.append(
                ScannedCandidate(
                    symbol=symbol,
                    name=name,
                    close=close,
                    percent_change=pct_chg,
                    volume=volume,
                    scanner_tags=list(scanner_tags),
                    matched_scanners=[scanner_id],
                    raw_data=row
                )
            )

        return candidates
