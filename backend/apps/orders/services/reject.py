"""Chef-initiated rejection of native orders.

Two paths by state:
- PLACED: coins reserved, not spent. Void the reservation.
- PREPARING: coins captured, lots drained. Refund as new cash lot.

Customers cannot cancel at PREPARING (food is already being made). The
chef reject path is the operational escape hatch — it refunds the
customer and cancels the order.

Meal plan orders at PREPARING cannot be rejected via this path — their
credits were consumed at commit and would need to be reversed into the
plan's credit pool. Use cancel_plan instead.
"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.core.enums import OrderSource, OrderState, PaymentMethod
from apps.orders.models import Order

from .exceptions import OrderError


def reject_order(order: Order, *, reason: str) -> Order:
    """Reject a native order. Allowed from PLACED or PREPARING."""
    if order.source != OrderSource.MARRIGOLD:
        raise OrderError(
            "use the Chowdeck reject path for marketplace orders"
        )

    # Idempotency check FIRST — before reason validation, before state
    # dispatch. A prior kitchen reject means we're done; return without
    # touching the DB, without re-refunding, without re-validating.
    if order.state == OrderState.CANCELLED:
        if (order.cancellation_reason or "").startswith("kitchen rejected:"):
            return order
        raise OrderError(
            f"order was already cancelled: "
            f"{order.cancellation_reason or 'unknown'}"
        )

    clean = (reason or "").strip()
    if not clean:
        raise OrderError("reason is required and must be non-empty")
    if len(clean) > 200:
        raise OrderError("reason must be 200 characters or fewer")

    if order.state == OrderState.PLACED:
        from .cancel_order import cancel_order
        return cancel_order(order, reason=f"kitchen rejected: {clean}")

    if order.state == OrderState.PREPARING:
        return _reject_preparing(order, reason=clean)

    raise OrderError(
        f"reject requires 'placed' or 'preparing', got '{order.state}'"
    )

def _reject_preparing(order: Order, *, reason: str) -> Order:
    """Refund captured coins as a new cash lot, cancel the order."""
    if order.payment_method == PaymentMethod.MEAL_PLAN:
        raise OrderError(
            "meal plan orders cannot be rejected at preparing — "
            "cancel the plan instead (credits are refunded to your wallet)"
        )

    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)

        # Idempotent on prior kitchen reject.
        if locked.state == OrderState.CANCELLED:
            if (locked.cancellation_reason or "").startswith(
                "kitchen rejected:"
            ):
                return locked
            raise OrderError(
                f"order was already cancelled: "
                f"{locked.cancellation_reason or 'unknown'}"
            )

        if locked.state != OrderState.PREPARING:
            raise OrderError(
                f"state is '{locked.state}', expected 'preparing'"
            )

        # Determine refund amount by payment method.
        if locked.payment_method == PaymentMethod.WALLET:
            amount = locked.total_kobo
            note = f"kitchen rejected (wallet refund): {reason}"
        elif locked.payment_method == PaymentMethod.DIRECT_PAYSTACK:
            # Customer paid card charge; T&Cs say cancel credits wallet
            # with in-store value (excludes Paystack fee).
            amount = locked.instore_value_kobo or locked.total_kobo
            note = f"kitchen rejected (card, credited to wallet): {reason}"
        else:
            raise OrderError(
                f"reject not supported for payment_method "
                f"'{locked.payment_method}'"
            )

        if amount <= 0:
            raise OrderError(
                f"refund amount is {amount}, cannot reject"
            )

        # Refund as new cash lot. Idempotent on source_ref — a retried
        # reject (already cancelled) returns early above, but this
        # source_ref also protects against future replay.
        from apps.chopsmart.services.coins import refund
        refund(
            locked.customer,
            amount,
            source_ref=f"reject:{locked.idempotency_key}",
            notes=note,
        )

        locked.state = OrderState.CANCELLED
        locked.cancelled_at = timezone.now()
        locked.cancellation_reason = f"kitchen rejected: {reason}"[:200]
        locked.save(
            update_fields=["state", "cancelled_at", "cancellation_reason"]
        )

        from apps.core.enums import NotificationKind
        from apps.notifications.services.notifications import notify_async

        _customer = locked.customer
        _pid = str(locked.public_id)
        _link = f"/orders/{_pid}"
        transaction.on_commit(
            lambda c=_customer, p=_pid, l=_link: notify_async(
                c,
                NotificationKind.ORDER_CANCELLED,
                context={"order_public_id": p},
                link=l,
            )
        )

        return locked