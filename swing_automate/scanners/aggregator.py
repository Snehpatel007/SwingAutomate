"""
Candidate Aggregator & Deduplication Engine.
Unifies candidates from multiple scanners and merges tags without data loss.
"""

from typing import Dict, List
from swing_automate.scanners.chartink_client import ScannedCandidate
from swing_automate.scanners.scanner_definitions import ScannerDefinition


class CandidateAggregator:
    """Aggregates and deduplicates candidate lists from multiple scanners."""

    @staticmethod
    def deduplicate(candidates: List[ScannedCandidate]) -> List[ScannedCandidate]:
        """
        Deduplicate candidates by symbol.
        Preserves all unique scanner tags and records all matching scanner IDs.
        """
        merged_map: Dict[str, ScannedCandidate] = {}

        for cand in candidates:
            sym = cand.symbol.strip().upper()
            if not sym:
                continue

            if sym not in merged_map:
                # First time seeing this symbol
                merged_map[sym] = ScannedCandidate(
                    symbol=sym,
                    name=cand.name,
                    close=cand.close,
                    percent_change=cand.percent_change,
                    volume=cand.volume,
                    scanner_tags=list(set(cand.scanner_tags)),
                    matched_scanners=list(set(cand.matched_scanners)),
                    raw_data=cand.raw_data
                )
            else:
                # Merge tags and scanner ids
                existing = merged_map[sym]
                combined_tags = sorted(list(set(existing.scanner_tags + cand.scanner_tags)))
                combined_scanners = sorted(list(set(existing.matched_scanners + cand.matched_scanners)))
                
                # Update attributes with latest non-zero data
                close = cand.close if cand.close > 0 else existing.close
                volume = cand.volume if cand.volume > 0 else existing.volume
                pct_chg = cand.percent_change if cand.percent_change != 0 else existing.percent_change

                merged_map[sym] = ScannedCandidate(
                    symbol=sym,
                    name=existing.name or cand.name,
                    close=close,
                    percent_change=pct_chg,
                    volume=volume,
                    scanner_tags=combined_tags,
                    matched_scanners=combined_scanners,
                    raw_data={**existing.raw_data, **cand.raw_data}
                )

        return list(merged_map.values())

