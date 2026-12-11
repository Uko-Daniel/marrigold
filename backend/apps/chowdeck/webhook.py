"""Chowdeck webhook receiver — order ingestion.

Endpoint is unauthenticated (Chowdeck calls it, not a user). Auth is the
signature. Fail-closed: no CHOWDECK_WEBHOOK_SECRET or missing header →
reject. Webhook bodies are signed with HMAC-SHA256 hex in the
``x-chowdeck-signature`` header.

Event handling:
- Use `data.status` (not the event name) as the source of truth for
  state transitions. Events can be missed or replayed, but status
  reflects the current truth.
- First webhook (any event) creates the Order in PLACED state, then
  subsequent statuses advance it forward through the pipeline.
- Forward-only: no state regressions. DELIVERED and CANCELLED are terminal.
- Idempotent on (source=chowdeck, external_ref). Replays return 200
  without touching the order.

UNVERIFIED markers:
- Payload field is `data` or `payload` — both supported.
- Event field is `event` or `category` — both supported.
- Item fields: `name` / `item_name`, `unit_price` / `price` — both tried.
- total_price / delivery_price assumed integer kobo. If they come as
  naira, totals will be wrong by 100× — verify on first live order.
- Signature algorithm: HMAC-SHA256 hex. If SHA512 or base64, only
  `verify_webhook_signature` in client.py changes.

DEBT (Stage 10):
- Chowdeck orders do not fire notifications (customer is null). Chef
  must poll the dashboard to see incoming orders.
- ORDER_ITEMS_UPDATED updates totals + payload but does not re-sync
  OrderLines (preserves original snapshots for audit).
- No substitute-item flow. Chef rejects manually if out of stock.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.enums import (
    MealWindow,
    OrderSource,
    OrderState,
    PaymentMethod,
)
from apps.orders.models import Order, OrderLine

from .client import verify_webhook_signature
from .exceptions import ChowdeckSignatureError, ChowdeckWebhookError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Status → state mapping (forward-only)
# ---------------------------------------------------------------------------


_STATE_PIPELINE = [
    OrderState.DRAFT,
    OrderState.PLACED,
    OrderState.PREPARING,
    OrderState.READY,
    OrderState.DISPATCHED,
    OrderState.DELIVERED,
]

_TERMINAL_STATES = {OrderState.CANCELLED, OrderState.REFUNDED}

_CHOWDECK_STATUS_MAP = {
    "received": OrderState.PLACED,
    "pending": OrderState.PLACED,
    "preparing": OrderState.PREPARING,
    "accepted": OrderState.PREPARING,
    "awaiting_pickup": OrderState.READY,
    "ready": OrderState.READY,
    "in_transit": OrderState.DISPATCHED,
    "picked": OrderState.DISPATCHED,
    "picked_up": OrderState.DISPATCHED,
    "arrived": OrderState.DISPATCHED,
    "arrived_at_customer_location": OrderState.DISPATCHED,
    "complete": OrderState.DELIVERED,
    "completed": OrderState.DELIVERED,
    "success": OrderState.DELIVERED,
    "delivered": OrderState.DELIVERED,
    "rejected": OrderState.CANCELLED,
    "cancelled": OrderState.CANCELLED,
    "canceled": OrderState.CANCELLED,
}


def _resolve_target_state(chowdeck_status: str) -> str | None:
    return _CHOWDECK_STATUS_MAP.get(chowdeck_status.lower().strip())


def _can_advance(current: str, target: str) -> bool:
    if current == target:
        return False
    if current in _TERMINAL_STATES or current == OrderState.DELIVERED:
        return False
    if target == OrderState.CANCELLED:
        return True
    try:
        return _STATE_PIPELINE.index(target) > _STATE_PIPELINE.index(current)
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Payload helpers
# ---------------------------------------------------------------------------


def _as_int(value, *, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _extract_data(payload: dict) -> dict:
    """Webhook body may nest under `data` or `payload`. Support both."""
    return (
        payload.get("data")
        or payload.get("payload")
        or {}
    )


def _extract_event(payload: dict) -> str:
    return (
        payload.get("event")
        or payload.get("category")
        or ""
    )


def _derive_meal_window(data: dict, now: datetime) -> str:
    """Use `meal_window` if present; else derive from Lagos hour.

    Chowdeck has no meal-window concept — this is a required field on
    Order, so we fill it best-effort. Chef can adjust later if needed.
    """
    raw = (data.get("meal_window") or "").strip().lower()
    if raw in MealWindow.values:
        return raw
    hour = timezone.localtime(now).hour
    if hour < 11:
        return MealWindow.BREAKFAST
    if hour < 17:
        return MealWindow.LUNCH
    return MealWindow.DINNER


# ---------------------------------------------------------------------------
# Order creation / state advancement
# ---------------------------------------------------------------------------


def _create_order_from_payload(
    data: dict, order_ref: str, now: datetime, event: str,
) -> Order:
    total = _as_int(data.get("total_price"), default=0)
    delivery = _as_int(data.get("delivery_price"), default=0)
    subtotal = max(0, total - delivery)

    order = Order.objects.create(
        public_id=uuid.uuid4(),
        customer=None,
        address=None,
        zone=None,
        batch=None,
        delivery=None,
        promo=None,
        source=OrderSource.CHOWDECK,
        external_ref=order_ref,
        external_payload={
            "event": event,
            "data": data,
            "received_at": now.isoformat(),
        },
        delivery_method="chowdeck",
        meal_window=_derive_meal_window(data, now),
        state=OrderState.PLACED,
        idempotency_key=f"chowdeck:{order_ref}",
        payment_method=PaymentMethod.CHOWDECK,
        subtotal_kobo=subtotal,
        delivery_fee_kobo=delivery,
        discount_kobo=0,
        total_kobo=total,
        instore_value_kobo=total,
        smart_discount_kobo=0,
        pricing_basis="coin",
        placed_at=now,
    )

    items = data.get("items") or []
    for item in items:
        _create_order_line(order, item)

    return order


def _create_order_line(order: Order, item: dict) -> None:
    name = (
        item.get("name")
        or item.get("item_name")
        or ""
    ).strip()[:80]
    if not name:
        name = "External Item"

    qty = max(1, _as_int(item.get("quantity"), default=1))
    unit = _as_int(
        item.get("unit_price") or item.get("price"),
        default=0,
    )
    portion = (item.get("portion_unit") or "unit").strip()[:20]

    OrderLine.objects.create(
        order=order,
        menu_item=None,
        menu_item_name_snapshot=name,
        portion_unit_snapshot=portion,
        quantity=qty,
        unit_price_kobo_snapshot=unit,
        base_unit_price_kobo_snapshot=unit,
        pack=None,
        pack_price_kobo_snapshot=0,
        line_total_kobo=unit * qty,
    )


def _apply_state(order: Order, target: str, now: datetime) -> list[str]:
    """Set state + first-time-only timestamps. Returns update_fields."""
    fields = ["state", "updated_at"]
    order.state = target
    if target == OrderState.PREPARING and not order.started_at:
        order.started_at = now
        fields.append("started_at")
    elif target == OrderState.READY and not order.ready_at:
        order.ready_at = now
        fields.append("ready_at")
    elif target == OrderState.DISPATCHED and not order.dispatched_at:
        order.dispatched_at = now
        fields.append("dispatched_at")
    elif target == OrderState.DELIVERED and not order.delivered_at:
        order.delivered_at = now
        fields.append("delivered_at")
    elif target == OrderState.CANCELLED and not order.cancelled_at:
        order.cancelled_at = now
        order.cancellation_reason = "cancelled by Chowdeck"
        fields.extend(["cancelled_at", "cancellation_reason"])
    return fields


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def handle_chowdeck_webhook(
    raw_body: bytes, signature_header: str,
) -> dict:
    """Verify + dispatch. Returns dict for 200 responses.

    Raises ``ChowdeckSignatureError`` for bad/missing signature (→ 401).
    Raises ``ChowdeckWebhookError`` for transient failures (→ 5xx, retry).

    Valid-but-ignored cases (unknown event, missing reference, malformed
    post-signature JSON) return 200 with status="ignored" — no retry.
    """
    if not verify_webhook_signature(raw_body, signature_header):
        raise ChowdeckSignatureError("invalid or missing signature")

    try:
        payload = json.loads(raw_body)
    except ValueError:
        logger.warning(
            "chowdeck webhook: malformed JSON after valid signature"
        )
        return {
            "status": "ignored",
            "event": "",
            "message": "malformed JSON",
        }

    event = _extract_event(payload)
    data = _extract_data(payload)
    order_ref = (data.get("reference") or "").strip()
    chowdeck_status = (data.get("status") or "").strip().lower()

    if not order_ref:
        return {
            "status": "ignored",
            "event": event,
            "message": "missing reference",
        }

    try:
        return _process_event(event, data, order_ref, chowdeck_status)
    except ChowdeckWebhookError:
        raise
    except Exception as exc:
        logger.exception(
            "chowdeck webhook: unexpected error for %s", order_ref,
        )
        raise ChowdeckWebhookError(
            f"webhook processing failed: {exc}"
        ) from exc


def _process_event(
    event: str, data: dict, order_ref: str, chowdeck_status: str,
) -> dict:
    now = timezone.now()

    with transaction.atomic():
        order = (
            Order.objects
            .select_for_update()
            .filter(
                source=OrderSource.CHOWDECK,
                external_ref=order_ref,
            )
            .first()
        )

        if order is None:
            # New order — create regardless of whether the event is
            # technically ORDER_CREATED. First webhook for a ref is
            # treated as creation; subsequent webhooks update state.
            try:
                order = _create_order_from_payload(
                    data, order_ref, now, event,
                )
            except IntegrityError:
                # Race: another worker created it first. Re-fetch.
                order = Order.objects.get(
                    source=OrderSource.CHOWDECK,
                    external_ref=order_ref,
                )
                return _handle_existing_order(
                    order, event, data, chowdeck_status, now,
                )
            return {
                "status": "handled",
                "event": event,
                "message": "order created",
            }

        return _handle_existing_order(
            order, event, data, chowdeck_status, now,
        )


def _handle_existing_order(
    order: Order, event: str, data: dict, chowdeck_status: str,
    now: datetime,
) -> dict:
    target = _resolve_target_state(chowdeck_status)

    if target is None:
        logger.info(
            "chowdeck webhook: unknown status '%s' for %s (event=%s)",
            chowdeck_status, order.external_ref, event,
        )
        return {
            "status": "ignored",
            "event": event,
            "message": f"unknown status '{chowdeck_status}'",
        }

    if not _can_advance(order.state, target):
        # Still refresh the payload — new fields may be present.
        order.external_payload = {
            "event": event,
            "data": data,
            "received_at": now.isoformat(),
        }
        order.save(update_fields=["external_payload"])
        return {
            "status": "ignored",
            "event": event,
            "message": f"state already at or ahead of {target}",
        }

    fields = _apply_state(order, target, now)
    order.external_payload = {
        "event": event,
        "data": data,
        "received_at": now.isoformat(),
    }
    fields.append("external_payload")
    order.save(update_fields=fields)

    return {
        "status": "handled",
        "event": event,
        "message": f"state advanced to {target}",
    }