"""Phase 3 — Separate Cash Dividend Entitlement & Three-Stage Lifecycle Accounting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
from typing import Iterable, List, Optional, Sequence

from swing_automate.data_foundation.models import (
    CAReviewStatus,
    CorporateActionRecord,
    CorporateActionType,
    DividendEntitlementRecord,
    DividendSettlementStatus,
)
from swing_automate.data_foundation.repository import HistoricalFoundationRepository
from swing_automate.data_foundation.validators import parse_source_date, validate_isin


@dataclass(frozen=True)
class TradeExecution:
    """Trade execution event used to evaluate ex-date / cum-date eligibility."""

    trade_date: str
    canonical_isin: str
    side: str  # BUY, SELL
    quantity: float

    def __post_init__(self) -> None:
        validate_isin(self.canonical_isin)
        parse_source_date(self.trade_date, field_name="trade_date")
        clean_side = self.side.strip().upper()
        if clean_side not in {"BUY", "SELL"}:
            raise ValueError(f"Unsupported trade side: {self.side!r}")
        if self.quantity <= 0.0:
            raise ValueError(f"Trade quantity must be > 0, got {self.quantity}")


class DividendEntitlementEngine:
    """
    Explicit 3-stage cash dividend accounting separated strictly from price adjustments.

    Stages modeled per cash dividend event:
    1. **Ex-date eligibility (`cum_date` position):** Only shares bought strictly before
       `ex_date` (held at end of `cum_date`) qualify. Selling ON `ex_date` retains
       entitlement; buying ON `ex_date` or ON `payout_date` yields zero entitlement.
    2. **Record-date entitlement confirmation:** Confirms `record_date_entitled_shares` and
       `gross_cash_entitlement_inr = entitled_shares * dividend_per_share_inr`.
    3. **Payout-date settlement:** Credits `settled_cash_inr` ONLY once `as_of_date >= payout_date`.
       Missing `payout_date` never fabricates cash settlement and stays `PAYOUT_DATE_MISSING_PENDING`.
    """

    def __init__(self, repo: HistoricalFoundationRepository) -> None:
        self.repo = repo

    @staticmethod
    def compute_position_before_ex_date(
        *,
        canonical_isin: str,
        ex_date: date | str,
        trades: Iterable[TradeExecution],
    ) -> float:
        """
        Compute settled share holdings at end of `cum_date` (all trades strictly `< ex_date`).

        Never inspects holdings on `payout_date` or purchases on `>= ex_date`.
        """
        canon = validate_isin(canonical_isin)
        ex_iso = parse_source_date(ex_date, field_name="ex_date").isoformat()

        ordered = sorted(
            (t for t in trades if validate_isin(t.canonical_isin) == canon),
            key=lambda t: (parse_source_date(t.trade_date).isoformat(), 0 if t.side.upper() == "BUY" else 1),
        )
        qty = 0.0
        for tr in ordered:
            t_iso = parse_source_date(tr.trade_date, field_name="trade_date").isoformat()
            if t_iso >= ex_iso:
                break
            if tr.side.strip().upper() == "BUY":
                qty += float(tr.quantity)
            else:
                qty -= float(tr.quantity)
                if qty < -1e-9:
                    raise ValueError(
                        f"Short/oversold position before ex_date {ex_iso} for {canon}: {qty}"
                    )
        return max(0.0, qty)

    def evaluate_dividend_event(
        self,
        *,
        account_id: str,
        action: CorporateActionRecord,
        trades: Sequence[TradeExecution],
        as_of_date: date | str,
        payout_date_override: Optional[date | str] = None,
        persist: bool = False,
    ) -> DividendEntitlementRecord:
        """Evaluate 3-stage cash entitlement for a single `CASH_DIVIDEND` corporate action."""
        if action.action_type != CorporateActionType.CASH_DIVIDEND:
            raise ValueError(f"Expected CASH_DIVIDEND event, got {action.action_type.value}")
        if not action.canonical_isin:
            raise ValueError(f"Cannot account cash dividend without resolved canonical_isin ({action.action_id})")
        if action.review_status not in (CAReviewStatus.PARSED_AUTO, CAReviewStatus.VERIFIED_MANUAL):
            raise ValueError(
                f"Cannot account unverified CASH_DIVIDEND {action.action_id} ({action.review_status.value})"
            )

        canon = validate_isin(action.canonical_isin)
        ex_iso = parse_source_date(action.ex_date, field_name="ex_date").isoformat()
        as_of_iso = parse_source_date(as_of_date, field_name="as_of_date").isoformat()
        rec_iso = (
            parse_source_date(action.record_date, field_name="record_date").isoformat()
            if action.record_date
            else None
        )
        raw_pay = payout_date_override if payout_date_override is not None else action.payout_date
        pay_iso = parse_source_date(raw_pay, field_name="payout_date").isoformat() if raw_pay else None
        cum_iso = (
            parse_source_date(action.cum_date, field_name="cum_date").isoformat()
            if action.cum_date
            else None
        )

        cum_shares = self.compute_position_before_ex_date(
            canonical_isin=canon,
            ex_date=ex_iso,
            trades=trades,
        )
        ex_eligible = cum_shares > 0.0 and as_of_iso >= ex_iso
        entitled_shares = cum_shares if ex_eligible else 0.0
        gross_cash = round(entitled_shares * float(action.cash_dividend_inr), 6)

        settled_cash = 0.0
        payout_settled_dt: Optional[str] = None
        notes: List[str] = []

        if cum_shares <= 0.0:
            status = DividendSettlementStatus.NOT_ELIGIBLE
            notes.append(f"Zero settled holdings strictly prior to ex_date={ex_iso}")
        elif as_of_iso < ex_iso:
            status = DividendSettlementStatus.NOT_ELIGIBLE
            entitled_shares = 0.0
            gross_cash = 0.0
            ex_eligible = False
            notes.append(f"Evaluation as_of_date={as_of_iso} precedes ex_date={ex_iso}")
        elif rec_iso is not None and as_of_iso < rec_iso:
            status = DividendSettlementStatus.EX_ELIGIBLE_ACCRUED
            notes.append(f"Eligible via cum_date={cum_iso or 'T-1'}; awaiting record_date={rec_iso}")
        elif pay_iso is None:
            status = DividendSettlementStatus.PAYOUT_DATE_MISSING_PENDING
            notes.append(
                f"Record-date entitled ({entitled_shares:g} sh, INR {gross_cash:.2f}); payout_date missing in source"
            )
        elif as_of_iso < pay_iso:
            status = DividendSettlementStatus.RECORD_CONFIRMED
            notes.append(f"Confirmed on record_date={rec_iso or ex_iso}; awaiting payout_date={pay_iso}")
        else:
            status = DividendSettlementStatus.SETTLED_CASH
            settled_cash = gross_cash
            payout_settled_dt = pay_iso
            notes.append(f"Cash settled on payout_date={pay_iso} from ex-date eligible shares={entitled_shares:g}")

        ent_id = f"div_{hashlib.sha256(f'{account_id}|{action.action_id}'.encode('utf-8')).hexdigest()[:24]}"
        rec = DividendEntitlementRecord(
            entitlement_id=ent_id,
            account_id=account_id.strip(),
            action_id=action.action_id,
            canonical_isin=canon,
            symbol_at_ex=action.symbol_at_ex,
            cum_date=cum_iso,
            ex_date=ex_iso,
            record_date=rec_iso,
            payout_date=pay_iso,
            cum_date_settled_shares=cum_shares,
            ex_date_eligible=ex_eligible,
            record_date_entitled_shares=entitled_shares,
            dividend_per_share_inr=float(action.cash_dividend_inr),
            gross_cash_entitlement_inr=gross_cash,
            settlement_status=status,
            settled_cash_inr=settled_cash,
            payout_settled_date=payout_settled_dt,
            audit_notes="; ".join(notes),
            created_at_utc=datetime.now(timezone.utc).isoformat(),
        )
        if persist:
            self.repo.upsert_dividend_entitlement(rec)
        return rec

