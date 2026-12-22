"""Phase 3 — Point-in-Time Causal Corporate-Action Adjustment Engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

from swing_automate.data_foundation.models import (
    CAReviewStatus,
    CausalAdjustedBarRecord,
    CausalAdjustedSeriesResult,
    CorporateActionRecord,
    CorporateActionType,
    MappingResolutionStatus,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import parse_source_date, validate_isin

_PRICE_ADJUSTING_TYPES = frozenset(
    {
        CorporateActionType.SPLIT,
        CorporateActionType.REVERSE_SPLIT,
        CorporateActionType.BONUS,
    }
)
_BLOCKING_IF_PENDING_TYPES = frozenset(
    {
        CorporateActionType.DEMERGER,
        CorporateActionType.CAPITAL_REDUCTION,
        CorporateActionType.UNSUPPORTED_RESTRUCTURING,
        CorporateActionType.RIGHTS,
        CorporateActionType.SPLIT,
        CorporateActionType.REVERSE_SPLIT,
        CorporateActionType.BONUS,
    }
)


@dataclass(frozen=True)
class KnowableCorporateAction:
    """Active corporate action paired with its causal knowable_date."""

    record: CorporateActionRecord
    knowable_date: str


class CausalAdjustmentEngine:
    """
    Causal point-in-time OHLCV adjuster preserving raw exchange bars permanently.

    Mathematical rules:
    - Split (`FV_old -> FV_new`): `k = FV_old / FV_new` (`adj_price = raw_price / k`, `adj_vol = raw_vol * k`).
    - Reverse Split / Consolidation (`FV_old -> FV_new`): `k = FV_old / FV_new < 1`.
    - Bonus `X:Y`: `k = (X + Y) / Y`.
    - Ordinary / special cash dividends (`CASH_DIVIDEND`): `k = 1.0` strictly (zero OHLC/volume modification).
    - Multiple events on the same `ex_date` multiply deterministically ordered by `(ex_date, seq, action_id)`.
    - An event is visible at `as_of_date` ONLY when `ex_date <= as_of_date` and `knowable_date <= as_of_date`.
    - Unresolved/pending demergers, capital reductions, restructuring schemes, rights, or unverified
      splits/bonuses between `(bar_date, as_of_date]` BLOCK the affected series cleanly rather than
      silently emitting unadjusted/corrupted prices.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    def list_knowable_actions(
        self,
        canonical_isin: str,
        *,
        as_of_date: date | str,
    ) -> List[KnowableCorporateAction]:
        """Return active CA events for `canonical_isin` effective and knowable on or before `as_of_date`."""
        canon = validate_isin(canonical_isin)
        as_of_iso = parse_source_date(as_of_date, field_name="as_of_date").isoformat()

        with self.repo.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, COALESCE(l.knowable_date, e.ex_date) AS knowable_date
                  FROM corporate_actions_events e
                  LEFT JOIN corporate_action_source_ledger l ON l.action_id = e.action_id
                 WHERE e.canonical_isin = ?
                   AND e.is_active = 1
                   AND e.ex_date <= ?
                   AND COALESCE(l.knowable_date, e.ex_date) <= ?
                 ORDER BY e.ex_date ASC, e.seq ASC, e.revision_seq ASC, e.action_id ASC
                """,
                (canon, as_of_iso, as_of_iso),
            ).fetchall()

        out: List[KnowableCorporateAction] = []
        for r in rows:
            rec = CorporateActionRecord(
                action_id=str(r["action_id"]),
                canonical_isin=r["canonical_isin"],
                raw_isin_reported=str(r["raw_isin_reported"]),
                ex_date=str(r["ex_date"]),
                action_type=CorporateActionType(str(r["action_type"])),
                seq=int(r["seq"]),
                revision_seq=int(r["revision_seq"]),
                is_active=bool(int(r["is_active"])),
                superseded_by_action_id=r["superseded_by_action_id"],
                symbol_at_ex=str(r["symbol_at_ex"]),
                series_at_ex=str(r["series_at_ex"]),
                cum_date=r["cum_date"],
                record_date=r["record_date"],
                bc_start_date=r["bc_start_date"],
                bc_end_date=r["bc_end_date"],
                payout_date=r["payout_date"],
                ratio_num=float(r["ratio_num"]),
                ratio_den=float(r["ratio_den"]),
                multiplier_k=float(r["multiplier_k"]),
                cash_dividend_inr=float(r["cash_dividend_inr"]),
                is_extraordinary_adj=bool(int(r["is_extraordinary_adj"])),
                parent_cost_alloc_pct=(
                    float(r["parent_cost_alloc_pct"]) if r["parent_cost_alloc_pct"] is not None else None
                ),
                resulting_isin=r["resulting_isin"],
                purpose_raw=str(r["purpose_raw"]),
                review_status=CAReviewStatus(str(r["review_status"])),
                identity_resolution_status=MappingResolutionStatus(str(r["identity_resolution_status"])),
                circular_ref=r["circular_ref"],
                artifact_id=str(r["artifact_id"]),
            )
            out.append(KnowableCorporateAction(record=rec, knowable_date=str(r["knowable_date"])))
        return out

    @staticmethod
    def _evaluate_bar_factor(
        bar_date_iso: str,
        knowable_actions: Sequence[KnowableCorporateAction],
    ) -> Tuple[float, Tuple[str, ...], Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]]:
        """
        Compute causal cumulative multiplier `K` for a raw bar on `bar_date_iso` given
        actions already constrained to `ex_date <= as_of_date` and `knowable_date <= as_of_date`.

        Only actions strictly AFTER the bar (`ex_date > bar_date_iso`) rescale `bar_date_iso`.
        """
        cum_k = 1.0
        applied_ids: List[str] = []
        div_ids: List[str] = []
        blocking_ids: List[str] = []
        blocking_reasons: List[str] = []

        for item in knowable_actions:
            ev = item.record
            if ev.ex_date <= bar_date_iso:
                continue

            if ev.review_status == CAReviewStatus.PENDING_MANUAL_REVIEW:
                if ev.action_type in _BLOCKING_IF_PENDING_TYPES:
                    blocking_ids.append(ev.action_id)
                    blocking_reasons.append(
                        f"{ev.action_type.value} on {ev.ex_date} ({ev.action_id}) is PENDING_MANUAL_REVIEW: {ev.purpose_raw}"
                    )
                continue

            if ev.review_status not in (CAReviewStatus.PARSED_AUTO, CAReviewStatus.VERIFIED_MANUAL):
                continue

            if ev.action_type == CorporateActionType.CASH_DIVIDEND:
                div_ids.append(ev.action_id)
                continue

            if ev.action_type in _PRICE_ADJUSTING_TYPES or (
                ev.review_status == CAReviewStatus.VERIFIED_MANUAL and ev.multiplier_k != 1.0
            ):
                cum_k *= float(ev.multiplier_k)
                applied_ids.append(ev.action_id)

        return (
            cum_k,
            tuple(applied_ids),
            tuple(div_ids),
            tuple(blocking_ids),
            tuple(blocking_reasons),
        )

    def get_adjusted_series(
        self,
        canonical_isin: str,
        *,
        series: str = "EQ",
        start_date: date | str,
        end_date: date | str,
        as_of_date: date | str,
    ) -> CausalAdjustedSeriesResult:
        """
        Compute causally adjusted OHLCV bars for `(canonical_isin, series)` as of `as_of_date`.

        Never mutates `raw_daily_ohlcv`; strictly bounds raw observations to `<= as_of_date`
        and applies only CA events knowable and effective on/before `as_of_date`.
        """
        canon = validate_isin(canonical_isin)
        clean_series = series.strip().upper()
        start_iso = parse_source_date(start_date, field_name="start_date").isoformat()
        end_iso = parse_source_date(end_date, field_name="end_date").isoformat()
        as_of_iso = parse_source_date(as_of_date, field_name="as_of_date").isoformat()
        effective_end = min(end_iso, as_of_iso)

        if effective_end < start_iso:
            return CausalAdjustedSeriesResult(
                canonical_isin=canon,
                series=clean_series,
                start_date=start_iso,
                end_date=end_iso,
                as_of_date=as_of_iso,
                status="EMPTY",
            )

        with self.repo.db.connect() as conn:
            raw_rows = conn.execute(
                """
                SELECT canonical_isin, series, trade_date, symbol_at_date,
                       open, high, low, close, volume, artifact_id
                  FROM raw_daily_ohlcv
                 WHERE canonical_isin = ?
                   AND series = ?
                   AND trade_date >= ?
                   AND trade_date <= ?
                 ORDER BY trade_date ASC
                """,
                (canon, clean_series, start_iso, effective_end),
            ).fetchall()

        if not raw_rows:
            return CausalAdjustedSeriesResult(
                canonical_isin=canon,
                series=clean_series,
                start_date=start_iso,
                end_date=end_iso,
                as_of_date=as_of_iso,
                status="EMPTY",
            )

        knowable = self.list_knowable_actions(canon, as_of_date=as_of_iso)
        adjusted_bars: List[CausalAdjustedBarRecord] = []
        all_blocking_ids: List[str] = []
        all_blocking_reasons: List[str] = []
        seen_block_ids = set()

        for row in raw_rows:
            td = str(row["trade_date"])
            k, applied_ids, div_ids, block_ids, block_reasons = self._evaluate_bar_factor(td, knowable)
            is_blocked = bool(block_ids)
            for bid, breason in zip(block_ids, block_reasons):
                if bid not in seen_block_ids:
                    seen_block_ids.add(bid)
                    all_blocking_ids.append(bid)
                    all_blocking_reasons.append(breason)

            r_open = float(row["open"])
            r_high = float(row["high"])
            r_low = float(row["low"])
            r_close = float(row["close"])
            r_vol = int(row["volume"])

            adjusted_bars.append(
                CausalAdjustedBarRecord(
                    canonical_isin=canon,
                    series=clean_series,
                    trade_date=td,
                    as_of_date=as_of_iso,
                    symbol_at_date=str(row["symbol_at_date"]),
                    raw_open=r_open,
                    raw_high=r_high,
                    raw_low=r_low,
                    raw_close=r_close,
                    raw_volume=r_vol,
                    raw_artifact_id=str(row["artifact_id"]),
                    cumulative_factor_k=k,
                    adj_open=r_open / k,
                    adj_high=r_high / k,
                    adj_low=r_low / k,
                    adj_close=r_close / k,
                    adj_volume=float(r_vol) * k,
                    applied_action_ids=applied_ids,
                    inspected_dividend_ids=div_ids,
                    blocking_action_ids=block_ids,
                    is_blocked=is_blocked,
                )
            )

        status = "BLOCKED_UNRESOLVED_CA" if all_blocking_ids else "OK"
        return CausalAdjustedSeriesResult(
            canonical_isin=canon,
            series=clean_series,
            start_date=start_iso,
            end_date=end_iso,
            as_of_date=as_of_iso,
            status=status,
            bars=tuple(adjusted_bars),
            blocking_action_ids=tuple(all_blocking_ids),
            blocking_reasons=tuple(all_blocking_reasons),
        )

