"""
Unit and regression tests for ChartinkClient, diagnostics, and CandidateAggregator.
"""

from swing_automate.scanners.chartink_client import ChartinkClient
from swing_automate.scanners.aggregator import CandidateAggregator
from swing_automate.scanners.scanner_definitions import POLE_AND_FLAG_SCANNER, VCP_SCANNER


def test_chartink_unauthenticated_diagnostic():
    """
    Priority 7 Regression:
    Ensure that missing credentials return an explicit ScanExecutionResult
    with is_authenticated=False and clear error message without throwing exceptions.
    """
    client = ChartinkClient(xsrf_token="", ci_session="")
    result = client.execute_scan(POLE_AND_FLAG_SCANNER)

    assert not result.success
    assert not result.is_authenticated
    assert result.status_code == 0
    assert result.candidate_count == 0
    assert "not set in .env" in result.error_message


def test_parse_local_chartink_data():
    client = ChartinkClient()
    sample_data = [
        {
            "nsecode": "JINDALSAW",
            "name": "Jindal Saw Limited",
            "scan-column-default-close": 262.9,
            "scan-column-default-percent-change": 1.02,
            "scan-column-default-volume": 1581060
        },
        {
            "nsecode": "DEEPAKFERT",
            "name": "Deepak Fertilizers",
            "scan-column-default-close": 1664.3,
            "scan-column-default-percent-change": 3.72,
            "scan-column-default-volume": 340166
        }
    ]

    candidates = client.parse_local_payload(sample_data, scanner=POLE_AND_FLAG_SCANNER)
    assert len(candidates) == 2
    assert candidates[0].symbol == "JINDALSAW"
    assert candidates[0].close == 262.9
    assert "pole_and_flag" in candidates[0].matched_scanners
    assert "tight_consolidation" in candidates[0].scanner_tags


def test_deduplication_and_tag_merging():
    client = ChartinkClient()
    
    # Candidate appeared in Pole & Flag scanner
    c1 = client.parse_local_payload([
        {"nsecode": "JINDALSAW", "name": "Jindal Saw", "scan-column-default-close": 262.9, "scan-column-default-volume": 1500}
    ], scanner=POLE_AND_FLAG_SCANNER)

    # Same candidate also appeared in VCP scanner
    c2 = client.parse_local_payload([
        {"nsecode": "JINDALSAW", "name": "Jindal Saw", "scan-column-default-close": 262.9, "scan-column-default-volume": 1500}
    ], scanner=VCP_SCANNER)

    # Another candidate appeared in VCP scanner only
    c3 = client.parse_local_payload([
        {"nsecode": "TCS", "name": "Tata Consultancy", "scan-column-default-close": 3500.0, "scan-column-default-volume": 500000}
    ], scanner=VCP_SCANNER)

    all_candidates = c1 + c2 + c3
    assert len(all_candidates) == 3

    deduped = CandidateAggregator.deduplicate(all_candidates)
    assert len(deduped) == 2

    jindal = next(c for c in deduped if c.symbol == "JINDALSAW")
    assert "pole_and_flag" in jindal.matched_scanners
    assert "vcp_consolidation" in jindal.matched_scanners
    assert "momentum" in jindal.scanner_tags
    assert "volatility_contraction" in jindal.scanner_tags
