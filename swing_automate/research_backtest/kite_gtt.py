"""Kite GTT Integration Readiness: Broker Reconciliation & Dry-Run State Machine.

NOTE: Strictly non-live (`dry_run=True`). Simulates broker GTT placement, trailing
stop modification, stale-order reconciliation, duplicate suppression, and rejection
recovery without issuing live brokerage API requests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import logging
from typing import Any, Dict, List, Optional, Protocol
import zoneinfo

from swing_automate.data.symbol_mapping import SymbolMapper
from swing_automate.scoring_engine.pricing import round_to_tick_down

logger = logging.getLogger(__name__)
IST = zoneinfo.ZoneInfo("Asia/Kolkata")


class BrokerGTTStatus(str, Enum):
    ACTIVE = "active"
    TRIGGERED = "triggered"
    DISABLED = "disabled"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


class GTTLocalSyncState(str, Enum):
    UNARMED = "UNARMED"
    SYNCED = "SYNCED"
    PENDING_SUBMIT = "PENDING_SUBMIT"
    PENDING_MODIFY = "PENDING_MODIFY"
    MODIFY_REJECTED_LOCAL_DIVERGENCE = "MODIFY_REJECTED_LOCAL_DIVERGENCE"
    STALE_BROKER_ORDER_DETECTED = "STALE_BROKER_ORDER_DETECTED"
    BROKER_TERMINATED = "BROKER_TERMINATED"


@dataclass
class BrokerGTTView:
    """Broker-side GTT state snapshot returned by `get_gtts()`."""

    trigger_id: int
    tradingsymbol: str
    exchange: str
    transaction_type: str
    quantity: int
    trigger_price: float
    limit_price: float
    status: BrokerGTTStatus
    version: int = 1
    rejection_reason: Optional[str] = None


@dataclass
class GTTSubmissionResponse:
    """Explicit broker acknowledgement payload required before marking GTT synced."""

    accepted: bool
    trigger_id: Optional[int]
    confirmed_trigger_price: Optional[float] = None
    confirmed_quantity: Optional[int] = None
    broker_status: Optional[BrokerGTTStatus] = None
    version: int = 0
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@dataclass
class GTTAuditEntry:
    """Immutable audit log event for every GTT submission, modify, reconciliation, or failure."""

    timestamp: str
    trade_id: str
    tradingsymbol: str
    action: str
    request_id: str
    previous_confirmed_stop: Optional[float]
    desired_stop: float
    broker_confirmed_stop: Optional[float]
    sync_state: str
    broker_trigger_id: Optional[int]
    reason: str
    error_detail: Optional[str] = None


@dataclass
class LocalGTTPositionBinding:
    """Tracks synchronization between local trailing-stop engine and broker GTT."""

    trade_id: str
    canonical_isin: str
    tradingsymbol: str
    desired_stop: float
    desired_quantity: int
    confirmed_stop: Optional[float] = None
    confirmed_quantity: int = 0
    trigger_id: Optional[int] = None
    last_known_version: int = 0
    sync_state: GTTLocalSyncState = GTTLocalSyncState.UNARMED
    processed_request_ids: set[str] = field(default_factory=set)


class BrokerGTTClientProtocol(Protocol):
    """Broker adapter contract (implemented by SimulatedBrokerGTTClient; future live KiteConnect)."""

    def place_stop_gtt(
        self,
        *,
        tradingsymbol: str,
        exchange: str,
        quantity: int,
        trigger_price: float,
        limit_price: float,
        last_price: float,
        request_id: str,
    ) -> GTTSubmissionResponse: ...

    def modify_stop_gtt(
        self,
        *,
        trigger_id: int,
        tradingsymbol: str,
        exchange: str,
        quantity: int,
        trigger_price: float,
        limit_price: float,
        last_price: float,
        request_id: str,
    ) -> GTTSubmissionResponse: ...

    def get_gtts(self) -> List[BrokerGTTView]: ...


class SimulatedBrokerGTTClient:
    """
    Deterministic in-memory Kite GTT simulator for tests and backtest parity validation.
    Can inject rejections, stale broker modifications/cancellations, and trigger events.
    """

    def __init__(self) -> None:
        self._next_id: int = 900001
        self._gtts: Dict[int, BrokerGTTView] = {}
        self._seen_requests: Dict[str, GTTSubmissionResponse] = {}
        self.fail_next_modify_reason: Optional[str] = None
        self.fail_next_place_reason: Optional[str] = None

    def place_stop_gtt(
        self,
        *,
        tradingsymbol: str,
        exchange: str,
        quantity: int,
        trigger_price: float,
        limit_price: float,
        last_price: float,
        request_id: str,
    ) -> GTTSubmissionResponse:
        if request_id in self._seen_requests:
            return self._seen_requests[request_id]
        if self.fail_next_place_reason:
            msg = self.fail_next_place_reason
            self.fail_next_place_reason = None
            resp = GTTSubmissionResponse(accepted=False, trigger_id=None, error_code="BROKER_REJECTED", error_message=msg)
            self._seen_requests[request_id] = resp
            return resp
        if trigger_price >= last_price:
            resp = GTTSubmissionResponse(
                accepted=False,
                trigger_id=None,
                error_code="INVALID_STOP_ABOVE_LTP",
                error_message=f"Trigger {trigger_price:.2f} >= LTP {last_price:.2f}",
            )
            self._seen_requests[request_id] = resp
            return resp

        tid = self._next_id
        self._next_id += 1
        view = BrokerGTTView(
            trigger_id=tid,
            tradingsymbol=tradingsymbol,
            exchange=exchange,
            transaction_type="SELL",
            quantity=quantity,
            trigger_price=trigger_price,
            limit_price=limit_price,
            status=BrokerGTTStatus.ACTIVE,
            version=1,
        )
        self._gtts[tid] = view
        resp = GTTSubmissionResponse(
            accepted=True,
            trigger_id=tid,
            confirmed_trigger_price=trigger_price,
            confirmed_quantity=quantity,
            broker_status=BrokerGTTStatus.ACTIVE,
            version=1,
        )
        self._seen_requests[request_id] = resp
        return resp

    def modify_stop_gtt(
        self,
        *,
        trigger_id: int,
        tradingsymbol: str,
        exchange: str,
        quantity: int,
        trigger_price: float,
        limit_price: float,
        last_price: float,
        request_id: str,
    ) -> GTTSubmissionResponse:
        if request_id in self._seen_requests:
            return self._seen_requests[request_id]
        if self.fail_next_modify_reason:
            msg = self.fail_next_modify_reason
            self.fail_next_modify_reason = None
            resp = GTTSubmissionResponse(accepted=False, trigger_id=trigger_id, error_code="MODIFY_REJECTED", error_message=msg)
            return resp
        view = self._gtts.get(trigger_id)
        if view is None or view.status != BrokerGTTStatus.ACTIVE:
            return GTTSubmissionResponse(
                accepted=False,
                trigger_id=trigger_id,
                broker_status=view.status if view else None,
                error_code="STALE_OR_INACTIVE_GTT",
                error_message="Cannot modify missing or non-active broker GTT",
            )
        if trigger_price >= last_price:
            return GTTSubmissionResponse(
                accepted=False,
                trigger_id=trigger_id,
                error_code="INVALID_STOP_ABOVE_LTP",
                error_message=f"Trigger {trigger_price:.2f} >= LTP {last_price:.2f}",
            )
        view.quantity = quantity
        view.trigger_price = trigger_price
        view.limit_price = limit_price
        view.version += 1
        resp = GTTSubmissionResponse(
            accepted=True,
            trigger_id=trigger_id,
            confirmed_trigger_price=trigger_price,
            confirmed_quantity=quantity,
            broker_status=BrokerGTTStatus.ACTIVE,
            version=view.version,
        )
        self._seen_requests[request_id] = resp
        return resp

    def get_gtts(self) -> List[BrokerGTTView]:
        return [
            BrokerGTTView(
                trigger_id=v.trigger_id,
                tradingsymbol=v.tradingsymbol,
                exchange=v.exchange,
                transaction_type=v.transaction_type,
                quantity=v.quantity,
                trigger_price=v.trigger_price,
                limit_price=v.limit_price,
                status=v.status,
                version=v.version,
                rejection_reason=v.rejection_reason,
            )
            for v in self._gtts.values()
        ]

    def inject_broker_external_status(self, trigger_id: int, status: BrokerGTTStatus, reason: Optional[str] = None) -> None:
        if trigger_id in self._gtts:
            self._gtts[trigger_id].status = status
            self._gtts[trigger_id].rejection_reason = reason
            self._gtts[trigger_id].version += 1


class KiteGTTReconciler:
    """
    Reconciles TrailingStopEngine desired stop states against broker-side GTT records.

    Safety Invariants:
    1. Strictly dry-run / broker-client abstracted (`allow_live_orders` disabled by default).
    2. Never marks `confirmed_stop` updated without explicit broker confirmation or `get_gtts()` verification.
    3. Suppresses duplicate requests deterministically via `request_id`.
    4. Detects stale/externally modified/cancelled GTTs on reconciliation and recovers cleanly.
    """

    def __init__(
        self,
        broker_client: Optional[BrokerGTTClientProtocol] = None,
        *,
        dry_run: bool = True,
        sl_limit_slippage_pct: float = 0.50,
    ) -> None:
        if not dry_run:
            raise RuntimeError("LIVE_KITE_GTT_DISABLED: Live brokerage orders are disabled in research phase.")
        self.dry_run = dry_run
        self.sl_limit_slippage_pct = sl_limit_slippage_pct
        self.client: BrokerGTTClientProtocol = broker_client or SimulatedBrokerGTTClient()
        self.bindings: Dict[str, LocalGTTPositionBinding] = {}
        self.audit_log: List[GTTAuditEntry] = []

    def _now_iso(self, ts: Optional[datetime] = None) -> str:
        dt = ts or datetime.now(IST)
        return dt.isoformat()

    def _compute_limit_price(self, trigger_price: float, tick_size: float) -> float:
        raw = trigger_price * (1.0 - self.sl_limit_slippage_pct / 100.0)
        return max(tick_size, round_to_tick_down(raw, tick_size))

    def ensure_stop_gtt(
        self,
        *,
        trade_id: str,
        canonical_isin: str,
        symbol: str,
        desired_stop: float,
        quantity: int,
        last_price: float,
        reason: str,
        tick_size: float = 0.05,
        timestamp: Optional[datetime] = None,
    ) -> LocalGTTPositionBinding:
        """
        Submit or modify broker stop GTT when trailing engine sets/raises a stop.
        Ignores duplicate requests and never assumes modification success without broker ack.
        """
        tradingsymbol = SymbolMapper.to_kite(symbol)
        desired_stop_r = round_to_tick_down(desired_stop, tick_size)
        limit_p = self._compute_limit_price(desired_stop_r, tick_size)

        binding = self.bindings.get(trade_id)
        if binding is None:
            binding = LocalGTTPositionBinding(
                trade_id=trade_id,
                canonical_isin=canonical_isin,
                tradingsymbol=tradingsymbol,
                desired_stop=desired_stop_r,
                desired_quantity=quantity,
            )
            self.bindings[trade_id] = binding

        # Monotonic safety guard: never lower an already confirmed stop on longs unless CA rebase called explicitly
        if binding.confirmed_stop is not None and desired_stop_r < binding.confirmed_stop - 1e-9:
            self.audit_log.append(
                GTTAuditEntry(
                    timestamp=self._now_iso(timestamp),
                    trade_id=trade_id,
                    tradingsymbol=tradingsymbol,
                    action="REJECTED_DOWNWARD_STOP",
                    request_id=f"{trade_id}:DOWN:{desired_stop_r:.2f}",
                    previous_confirmed_stop=binding.confirmed_stop,
                    desired_stop=desired_stop_r,
                    broker_confirmed_stop=binding.confirmed_stop,
                    sync_state=binding.sync_state.value,
                    broker_trigger_id=binding.trigger_id,
                    reason=reason,
                    error_detail="Monotonic long-stop guard refused downward stop update",
                )
            )
            return binding

        binding.desired_stop = desired_stop_r
        binding.desired_quantity = quantity

        # Already strictly synced -> suppress duplicate API call cleanly
        if (
            binding.sync_state == GTTLocalSyncState.SYNCED
            and binding.trigger_id is not None
            and binding.confirmed_stop is not None
            and abs(binding.confirmed_stop - desired_stop_r) < 1e-6
            and binding.confirmed_quantity == quantity
        ):
            self.audit_log.append(
                GTTAuditEntry(
                    timestamp=self._now_iso(timestamp),
                    trade_id=trade_id,
                    tradingsymbol=tradingsymbol,
                    action="DUPLICATE_NOOP_SKIPPED",
                    request_id=f"{trade_id}:{binding.trigger_id}:{desired_stop_r:.2f}:{quantity}",
                    previous_confirmed_stop=binding.confirmed_stop,
                    desired_stop=desired_stop_r,
                    broker_confirmed_stop=binding.confirmed_stop,
                    sync_state=binding.sync_state.value,
                    broker_trigger_id=binding.trigger_id,
                    reason=reason,
                )
            )
            return binding

        req_id = f"{trade_id}:{binding.trigger_id or 0}:{desired_stop_r:.2f}:{quantity}:{binding.last_known_version}"
        if req_id in binding.processed_request_ids:
            self.audit_log.append(
                GTTAuditEntry(
                    timestamp=self._now_iso(timestamp),
                    trade_id=trade_id,
                    tradingsymbol=tradingsymbol,
                    action="IDEMPOTENT_DUPLICATE_SUPPRESSED",
                    request_id=req_id,
                    previous_confirmed_stop=binding.confirmed_stop,
                    desired_stop=desired_stop_r,
                    broker_confirmed_stop=binding.confirmed_stop,
                    sync_state=binding.sync_state.value,
                    broker_trigger_id=binding.trigger_id,
                    reason=reason,
                )
            )
            return binding

        prev_confirmed = binding.confirmed_stop
        if binding.trigger_id is None:
            binding.sync_state = GTTLocalSyncState.PENDING_SUBMIT
            resp = self.client.place_stop_gtt(
                tradingsymbol=tradingsymbol,
                exchange="NSE",
                quantity=quantity,
                trigger_price=desired_stop_r,
                limit_price=limit_p,
                last_price=last_price,
                request_id=req_id,
            )
            action = "PLACE_GTT"
        else:
            binding.sync_state = GTTLocalSyncState.PENDING_MODIFY
            resp = self.client.modify_stop_gtt(
                trigger_id=binding.trigger_id,
                tradingsymbol=tradingsymbol,
                exchange="NSE",
                quantity=quantity,
                trigger_price=desired_stop_r,
                limit_price=limit_p,
                last_price=last_price,
                request_id=req_id,
            )
            action = "MODIFY_GTT"

        if resp.accepted and resp.trigger_id is not None and resp.confirmed_trigger_price is not None:
            binding.processed_request_ids.add(req_id)
            binding.trigger_id = resp.trigger_id
            binding.confirmed_stop = resp.confirmed_trigger_price
            binding.confirmed_quantity = resp.confirmed_quantity or quantity
            binding.last_known_version = resp.version
            binding.sync_state = GTTLocalSyncState.SYNCED
            err_txt = None
        else:
            # Never assume success without broker confirmation! Keep prev_confirmed intact.
            binding.sync_state = (
                GTTLocalSyncState.STALE_BROKER_ORDER_DETECTED
                if resp.error_code == "STALE_OR_INACTIVE_GTT"
                else GTTLocalSyncState.MODIFY_REJECTED_LOCAL_DIVERGENCE
            )
            err_txt = f"{resp.error_code}: {resp.error_message}"

        self.audit_log.append(
            GTTAuditEntry(
                timestamp=self._now_iso(timestamp),
                trade_id=trade_id,
                tradingsymbol=tradingsymbol,
                action=action,
                request_id=req_id,
                previous_confirmed_stop=prev_confirmed,
                desired_stop=desired_stop_r,
                broker_confirmed_stop=binding.confirmed_stop,
                sync_state=binding.sync_state.value,
                broker_trigger_id=binding.trigger_id,
                reason=reason,
                error_detail=err_txt,
            )
        )
        return binding

    def reconcile_with_broker(
        self,
        *,
        last_prices_by_symbol: Dict[str, float],
        auto_repair: bool = True,
        tick_size: float = 0.05,
        timestamp: Optional[datetime] = None,
    ) -> Dict[str, str]:
        """
        Pull authoritative broker `get_gtts()` snapshot, detect stale/missing/cancelled
        GTT orders or price mismatches, and optionally re-submit/re-sync.
        """
        broker_by_id = {g.trigger_id: g for g in self.client.get_gtts()}
        report: Dict[str, str] = {}

        for tid, binding in self.bindings.items():
            prev_c = binding.confirmed_stop
            if binding.trigger_id is None:
                report[tid] = binding.sync_state.value
                continue

            bview = broker_by_id.get(binding.trigger_id)
            if bview is None:
                binding.sync_state = GTTLocalSyncState.STALE_BROKER_ORDER_DETECTED
                binding.confirmed_stop = None
                binding.trigger_id = None
                self.audit_log.append(
                    GTTAuditEntry(
                        timestamp=self._now_iso(timestamp),
                        trade_id=tid,
                        tradingsymbol=binding.tradingsymbol,
                        action="RECONCILE_MISSING_AT_BROKER",
                        request_id=f"{tid}:REC_MISS:{binding.desired_stop:.2f}",
                        previous_confirmed_stop=prev_c,
                        desired_stop=binding.desired_stop,
                        broker_confirmed_stop=None,
                        sync_state=binding.sync_state.value,
                        broker_trigger_id=None,
                        reason="Broker get_gtts() did not return previously tracked trigger_id",
                    )
                )
            elif bview.status in (BrokerGTTStatus.TRIGGERED, BrokerGTTStatus.CANCELLED, BrokerGTTStatus.EXPIRED, BrokerGTTStatus.REJECTED):
                binding.sync_state = GTTLocalSyncState.BROKER_TERMINATED
                self.audit_log.append(
                    GTTAuditEntry(
                        timestamp=self._now_iso(timestamp),
                        trade_id=tid,
                        tradingsymbol=binding.tradingsymbol,
                        action="RECONCILE_BROKER_TERMINATED",
                        request_id=f"{tid}:REC_TERM:{bview.version}",
                        previous_confirmed_stop=prev_c,
                        desired_stop=binding.desired_stop,
                        broker_confirmed_stop=bview.trigger_price,
                        sync_state=binding.sync_state.value,
                        broker_trigger_id=bview.trigger_id,
                        reason=f"Broker GTT transitioned to {bview.status.value} ({bview.rejection_reason or 'no reason'})",
                    )
                )
                report[tid] = binding.sync_state.value
                continue
            else:
                binding.confirmed_stop = bview.trigger_price
                binding.confirmed_quantity = bview.quantity
                binding.last_known_version = max(binding.last_known_version, bview.version)
                if abs(bview.trigger_price - binding.desired_stop) > 1e-6 or bview.quantity != binding.desired_quantity:
                    binding.sync_state = GTTLocalSyncState.STALE_BROKER_ORDER_DETECTED
                else:
                    binding.sync_state = GTTLocalSyncState.SYNCED

            if auto_repair and binding.sync_state in (
                GTTLocalSyncState.STALE_BROKER_ORDER_DETECTED,
                GTTLocalSyncState.MODIFY_REJECTED_LOCAL_DIVERGENCE,
            ):
                ltp = last_prices_by_symbol.get(binding.tradingsymbol) or last_prices_by_symbol.get(binding.canonical_isin)
                if ltp is not None and ltp > binding.desired_stop:
                    self.ensure_stop_gtt(
                        trade_id=tid,
                        canonical_isin=binding.canonical_isin,
                        symbol=binding.tradingsymbol,
                        desired_stop=binding.desired_stop,
                        quantity=binding.desired_quantity,
                        last_price=ltp,
                        reason="AUTO_REPAIR_AFTER_RECONCILE",
                        tick_size=tick_size,
                        timestamp=timestamp,
                    )

            report[tid] = binding.sync_state.value
        return report

    @staticmethod
    def get_live_integration_requirements() -> List[str]:
        """Exact engineering work remaining before enabling live Kite GTT orders."""
        return [
            "1. Bind concrete `kiteconnect.KiteConnect` client implementing `BrokerGTTClientProtocol` (`place_gtt`, `modify_gtt`, `get_gtts`) using daily rotated `KITE_ACCESS_TOKEN` / OAuth session flow.",
            "2. Map NSE canonical ISIN + active series (EQ/BE) to Kite `instrument_token` & `tradingsymbol` from daily `/instruments/NSE` master dump before pre-market session.",
            "3. Handle Kite single-leg vs two-leg (OCO) GTT conversion when partial profit booking target + trailing stop coexist on remaining shares.",
            "4. Add pre-market corporate-action hook to cancel & re-arm GTTs cleanly on split/bonus ex-dates (`ex_date - 1` EOD vs `ex_date` pre-open) since NSE purges/adjusts pending orders while broker GTTs may disable or trigger on unadjusted price.",
            "5. Persist `LocalGTTPositionBinding` and `GTTAuditEntry` into SQLite so process restarts reconcile against live `get_gtts()` without duplicate placement or orphaned stops.",
            "6. Add rate-limit backoff (<= 3 requests/sec) and Telegram alerting on `MODIFY_REJECTED_LOCAL_DIVERGENCE` or `INVALID_STOP_ABOVE_LTP` (gap-down through stop).",
        ]

