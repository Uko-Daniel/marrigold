"""Customer-initiated order cancellation.

Allowed only from ``placed`` state. Once the kitchen has started
(order is ``preparing`` or beyond), coins are captured — cancellation
requires a manager refund flow (Stage 6).

Idempotent: cancelling an already-cancelled order is a no-op.
"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.chopsmart.models import CoinReservation
from apps.chopsmart.services.coins import void
from apps.chopsmart.services.exceptions import CoinsError, ReservationError
from apps.core.enums import OrderState, ReservationState

from .exceptions import CannotCancel
from apps.orders.models import Order


def cancel_order(order: Order, *, reason: str = "") -> Order:
    """Cancel an order.

    - ``draft``: cancels, marks any pending Payment as abandoned. No coins
      were reserved (direct-paystack path), so nothing to reverse.
    - ``placed`` (wallet): voids the active reservation, coins return to
      available balance.
    - ``placed`` (direct-paystack): refused — coins were spent at webhook.
      Requires a proper refund flow (Stage 6F/7).
    - ``cancelled``/``refunded``: idempotent no-op.
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)

        if locked.state in (OrderState.CANCELLED, OrderState.REFUNDED):
            return locked

        # Draft: cancel, abandon payment, no coins to reverse.
        if locked.state == OrderState.DRAFT:
            from apps.chopsmart.models import Payment
            from apps.core.enums import PaymentPurpose, PaymentState

            Payment.objects.filter(
                customer=locked.customer,
                order_id=locked.pk,
                purpose=PaymentPurpose.DIRECT_ORDER,
                state=PaymentState.INITIATED,
            ).update(
                state=PaymentState.ABANDONED,
                failure_reason="order cancelled by customer before payment",
                resolved_at=timezone.now(),
            )

            locked.state = OrderState.CANCELLED
            locked.cancelled_at = timezone.now()
            locked.cancellation_reason = reason or "cancelled by customer"
            locked.save(
                update_fields=[
                    "state", "cancelled_at", "cancellation_reason",
                ]
            )
            return locked

        if locked.state != OrderState.PLACED:
            raise CannotCancel(
                f"order in state '{locked.state}' cannot be cancelled — "
                f"only 'placed' orders can be cancelled. Contact support for "
                f"orders already in preparation."
            )

        # Placed direct-paystack: refuse.
        if locked.payment_method == "direct_paystack":
            raise CannotCancel(
                "direct-paystack orders cannot be cancelled after payment. "
                "Please contact support for a refund."
            )

        # Placed wallet: void the reservation.
        reservation = CoinReservation.objects.select_for_update().filter(
            wallet__user_id=locked.customer_id,
            ref=f"order:{locked.idempotency_key}",
            state=ReservationState.ACTIVE,
        ).first()
        if reservation is not None:
            try:
                void(reservation)
            except (ReservationError, CoinsError):
                pass

        locked.state = OrderState.CANCELLED
        locked.cancelled_at = timezone.now()
        locked.cancellation_reason = reason or "cancelled by customer"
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