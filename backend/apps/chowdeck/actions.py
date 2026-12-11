"""Chef-side actions on Chowdeck orders: accept, reject, mark ready.

Optimistic concurrency — no DB lock held during the Chowdeck API call.

Sequence per action:
1. Load order (no lock), validate state
2. Call Chowdeck API (no lock)
3. Conditional UPDATE ... WHERE state=<old> — atomic
4. On 0 rows affected: reload
   - target state reached → 200 (idempotent, another chef won the race)
   - different state → conflict

If the API call fails, no state change occurs. If the API call succeeds
but the UPDATE fails for a non-race reason, the corresponding Chowdeck
webhook (ORDER_ACCEPTED / ORDER_CANCELLED / ORDER_AWAITING_PICKUP)
eventually reconciles the state — the local DB is not left permanently
divergent.

Requires CHOWDECK_API_KEY and CHOWDECK_MERCHANT_REF for real API calls.
In dev (empty creds) the stub returns success immediately, so the whole
flow is testable end-to-end without Chowdeck infrastructure.
"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.core.enums import OrderSource, OrderState
from apps.orders.models import Order
from apps.orders.services.exceptions import OrderError

from .client import get_client
from .exceptions import ChowdeckError

# Sane operational bound. Mirrors client-side validation.
_MIN_PREP_MINUTES = 1
_MAX_PREP_MINUTES = 180
_DEFAULT_PREP_MINUTES = 20


def _update_payload_with_action(order: Order, action: str, data: dict) -> dict:
    """Preserve original webhook payload, append the chef action record."""
    base = dict(order.external_payload or {})
    history = list(base.get("actions") or [])
    history.append({"action": action, **data})
    base["actions"] = history
    return base


def accept_chowdeck_order(
    order: Order, *, preparation_duration: int | None = None,
) -> Order:
    """Accept a received Chowdeck order. PLACED → PREPARING."""
    if order.source != OrderSource.CHOWDECK:
        raise OrderError("accept is only valid for marketplace orders")
    if order.state != OrderState.PLACED:
        raise OrderError(
            f"order is in state '{order.state}', expected 'placed'"
        )

    prep = (
        preparation_duration
        if preparation_duration is not None
        else _DEFAULT_PREP_MINUTES
    )
    if not (_MIN_PREP_MINUTES <= prep <= _MAX_PREP_MINUTES):
        raise OrderError(
            f"preparation_duration must be "
            f"{_MIN_PREP_MINUTES}-{_MAX_PREP_MINUTES} minutes"
        )

    # --- API call (no lock) ---
    try:
        get_client().accept_order(
            order.external_ref, preparation_duration=prep,
        )
    except ChowdeckError as exc:
        raise OrderError(f"Chowdeck accept failed: {exc}") from exc

    # --- Conditional state update (atomic) ---
    now = timezone.now()
    payload = _update_payload_with_action(order, "accept", {
        "preparation_duration": prep,
        "at": now.isoformat(),
    })
    updated = Order.objects.filter(
        pk=order.pk, state=OrderState.PLACED,
    ).update(
        state=OrderState.PREPARING,
        started_at=now,
        accepted_at=now,
        external_payload=payload,
    )
    if updated == 0:
        order.refresh_from_db()
        if order.state == OrderState.PREPARING:
            return order  # concurrent accept — idempotent
        raise OrderError(
            f"order state changed to '{order.state}' during accept"
        )

    order.refresh_from_db()
    return order


def reject_chowdeck_order(order: Order, *, reason: str) -> Order:
    """Reject a Chowdeck order. PLACED/PREPARING → CANCELLED."""
    if order.source != OrderSource.CHOWDECK:
        raise OrderError("reject is only valid for marketplace orders")
    if order.state not in (OrderState.PLACED, OrderState.PREPARING):
        raise OrderError(
            f"order is in state '{order.state}'; reject requires "
            f"'placed' or 'preparing'"
        )

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise OrderError("reason is required and must be non-empty")
    if len(clean_reason) > 200:
        raise OrderError("reason must be 200 characters or fewer")

    old_state = order.state

    try:
        get_client().reject_order(order.external_ref, reason=clean_reason)
    except ChowdeckError as exc:
        raise OrderError(f"Chowdeck reject failed: {exc}") from exc

    now = timezone.now()
    payload = _update_payload_with_action(order, "reject", {
        "reason": clean_reason,
        "at": now.isoformat(),
    })
    updated = Order.objects.filter(
        pk=order.pk, state=old_state,
    ).update(
        state=OrderState.CANCELLED,
        cancelled_at=now,
        cancellation_reason=f"rejected: {clean_reason}"[:200],
        external_payload=payload,
    )
    if updated == 0:
        order.refresh_from_db()
        if order.state == OrderState.CANCELLED:
            return order  # concurrent reject — idempotent
        raise OrderError(
            f"order state changed to '{order.state}' during reject"
        )

    order.refresh_from_db()
    return order


def mark_chowdeck_order_ready(order: Order) -> Order:
    """Mark a Chowdeck order ready for pickup. PREPARING → READY."""
    if order.source != OrderSource.CHOWDECK:
        raise OrderError(
            "use /ready for native orders; this path is Chowdeck-only"
        )
    if order.state != OrderState.PREPARING:
        raise OrderError(
            f"order is in state '{order.state}', expected 'preparing'"
        )

    try:
        get_client().mark_ready(order.external_ref)
    except ChowdeckError as exc:
        raise OrderError(f"Chowdeck ready failed: {exc}") from exc

    now = timezone.now()
    payload = _update_payload_with_action(order, "ready", {
        "at": now.isoformat(),
    })
    updated = Order.objects.filter(
        pk=order.pk, state=OrderState.PREPARING,
    ).update(
        state=OrderState.READY,
        ready_at=now,
        external_payload=payload,
    )
    if updated == 0:
        order.refresh_from_db()
        if order.state == OrderState.READY:
            return order
        raise OrderError(
            f"order state changed to '{order.state}' during ready"
        )

    order.refresh_from_db()
    return order