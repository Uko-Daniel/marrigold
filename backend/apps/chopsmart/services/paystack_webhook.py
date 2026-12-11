"""Paystack webhook verification and dispatch.

Verifies ``x-paystack-signature`` (HMAC SHA512 of raw body, hex, using
``PAYSTACK_SECRET_KEY``) before dispatching to handlers.

Handles events:
- ``charge.success`` — top-up or direct-order payment settled.
- ``transfer.success`` — withdrawal succeeded on Paystack side.
- ``transfer.failed`` — withdrawal failed; coins reversed.
- All other events: logged + ack'd (return ``{"handled": False}``).

Handlers are idempotent: replaying a webhook is safe. Each handler
finds the entity in a state that may already be terminal and no-ops.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.chopsmart.models import Payment, Withdrawal
from apps.core.enums import (
    CoinSourceKind,
    PaymentPurpose,
    PaymentState,
    WithdrawalState,
)

from .coins import grant_cash
from .exceptions import WebhookProcessingError, WebhookSignatureError


# ---------------------------------------------------------------------------
# Signature verification
# ---------------------------------------------------------------------------


def verify_signature(raw_body: bytes, signature_header: str) -> bool:
    """Constant-time comparison of HMAC SHA512(raw_body) against header."""
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "").strip()
    if not secret or not signature_header:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha512,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def handle_webhook(
    raw_body: bytes, signature_header: str
) -> dict:
    """Verify + dispatch. Returns ``{"handled": bool, "event": str, "message": str}``.

    Raises ``WebhookSignatureError`` for bad signature or malformed JSON.
    Raises ``WebhookProcessingError`` when a known event fails to process
    (Paystack will retry).
    """
    if not verify_signature(raw_body, signature_header):
        raise WebhookSignatureError("invalid signature")

    try:
        payload = json.loads(raw_body)
    except ValueError:
        raise WebhookSignatureError("malformed JSON") from None

    event = payload.get("event", "")
    data = payload.get("data") or {}

    handler = _HANDLERS.get(event)
    if handler is None:
        return {"handled": False, "event": event, "message": "ignored"}

    try:
        return handler(data)
    except WebhookProcessingError:
        raise
    except Exception as exc:
        raise WebhookProcessingError(
            f"{event} handler failed: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# charge.success
# ---------------------------------------------------------------------------


def _handle_charge_success(data: dict) -> dict:
    reference = data.get("reference", "")
    status = data.get("status", "")
    amount_kobo = int(data.get("amount", 0) or 0)

    if status != "success":
        return {
            "handled": False,
            "event": "charge.success",
            "message": f"status={status}",
        }

    if not reference:
        return {
            "handled": False,
            "event": "charge.success",
            "message": "missing reference",
        }

    with transaction.atomic():
        payment = (
            Payment.objects.select_for_update()
            .filter(processor="paystack", reference=reference)
            .first()
        )
        if payment is None:
            return {
                "handled": False,
                "event": "charge.success",
                "message": f"unknown reference {reference}",
            }

        if payment.state == PaymentState.SUCCEEDED:
            return {
                "handled": True,
                "event": "charge.success",
                "message": "already succeeded",
            }

        if payment.state == PaymentState.FAILED:
            # A previously-failed payment receiving a success webhook is
            # suspicious (replay, or the failure was our decision not
            # Paystack's). Do not silently re-process; raise so Paystack
            # retries and ops can investigate.
            raise WebhookProcessingError(
                f"charge.success for already-failed payment {payment.pk} "
                f"(was: {payment.failure_reason})"
            )

        # Amount check applies to INITIATED and ABANDONED alike. Paystack
        # always sends the settled amount — a mismatch means we should not
        # trust this charge.
        if payment.amount_kobo != amount_kobo:
            payment.state = PaymentState.FAILED
            payment.failure_reason = (
                f"amount mismatch: expected {payment.amount_kobo}, "
                f"got {amount_kobo}"
            )
            payment.resolved_at = timezone.now()
            payment.save(
                update_fields=["state", "failure_reason", "resolved_at"]
            )
            return {
                "handled": True,
                "event": "charge.success",
                "message": "amount mismatch — payment failed",
            }

        # --- ABANDONED: customer cancelled but paid anyway ---
        # Honour the payment by crediting the wallet. The order was already
        # cancelled; there is no order to cook. The customer's money is
        # returned as cash coins (no expiry, withdrawable).
        if payment.state == PaymentState.ABANDONED:
            grant_amount = (
                payment.credit_kobo
                if payment.credit_kobo > 0
                else amount_kobo
            )
            lot, _created = grant_cash(
                payment.customer,
                grant_amount,
                source_ref=f"paystack:{reference}",
                notes="cancelled order — payment credited to wallet",
            )
            payment.state = PaymentState.SUCCEEDED
            payment.processor_ref = str(data.get("id", ""))
            payment.coin_lot = lot
            payment.failure_reason = "order cancelled; credited to wallet"
            payment.resolved_at = timezone.now()
            payment.save(
                update_fields=[
                    "state",
                    "processor_ref",
                    "coin_lot",
                    "failure_reason",
                    "resolved_at",
                ]
            )
            return {
                "handled": True,
                "event": "charge.success",
                "message": "cancelled → wallet credited",
            }

        if payment.state != PaymentState.INITIATED:
            return {
                "handled": True,
                "event": "charge.success",
                "message": f"already {payment.state}",
            }

        # --- INITIATED: dispatch by purpose ---
        if payment.purpose == PaymentPurpose.TOPUP:
            grant_amount = (
                payment.credit_kobo
                if payment.credit_kobo > 0
                else amount_kobo
            )
            lot, _created = grant_cash(
                payment.customer,
                grant_amount,
                source_ref=f"paystack:{reference}",
                notes=f"top-up payment #{payment.pk}",
            )
            payment.state = PaymentState.SUCCEEDED
            payment.processor_ref = str(data.get("id", ""))
            payment.coin_lot = lot
            payment.actual_fee_kobo = int(data.get("fees", 0) or 0)
            payment.channel = str(data.get("channel", ""))
            payment.resolved_at = timezone.now()
            payment.save(
                update_fields=[
                    "state", "processor_ref", "coin_lot",
                    "actual_fee_kobo", "channel", "resolved_at",
                ]
            )
            return {
                "handled": True,
                "event": "charge.success",
                "message": "credited",
            }

        if payment.purpose == PaymentPurpose.DIRECT_ORDER:
            from apps.orders.models import Order
            from apps.chopsmart.services.coins import grant_and_spend_for_order
            from apps.core.enums import OrderState

            if payment.order_id is None:
                payment.state = PaymentState.FAILED
                payment.failure_reason = "direct_order payment has no order_id"
                payment.resolved_at = timezone.now()
                payment.save(
                    update_fields=["state", "failure_reason", "resolved_at"]
                )
                return {
                    "handled": True,
                    "event": "charge.success",
                    "message": "missing order_id",
                }

            order = (
                Order.objects.select_for_update()
                .filter(pk=payment.order_id)
                .first()
            )
            if order is None:
                payment.state = PaymentState.FAILED
                payment.failure_reason = (
                    f"order {payment.order_id} not found"
                )
                payment.resolved_at = timezone.now()
                payment.save(
                    update_fields=["state", "failure_reason", "resolved_at"]
                )
                return {
                    "handled": True,
                    "event": "charge.success",
                    "message": "order not found",
                }

            if order.state == OrderState.CANCELLED:
                grant_amount = (
                    payment.credit_kobo
                    if payment.credit_kobo > 0
                    else amount_kobo
                )
                lot, _created = grant_cash(
                    payment.customer,
                    grant_amount,
                    source_ref=f"paystack:{reference}",
                    notes=(
                        f"cancelled order {order.public_id} — "
                        f"payment credited to wallet"
                    ),
                )
                payment.state = PaymentState.SUCCEEDED
                payment.processor_ref = str(data.get("id", ""))
                payment.coin_lot = lot
                payment.actual_fee_kobo = int(data.get("fees", 0) or 0)
                payment.channel = str(data.get("channel", ""))
                payment.failure_reason = (
                    f"order {order.public_id} was cancelled; "
                    f"credited to wallet"
                )
                payment.resolved_at = timezone.now()
                payment.save(
                    update_fields=[
                        "state",
                        "processor_ref",
                        "coin_lot",
                        "actual_fee_kobo",
                        "channel",
                        "failure_reason",
                        "resolved_at",
                    ]
                )
                return {
                    "handled": True,
                    "event": "charge.success",
                    "message": "cancelled → wallet credited",
                }

            if order.state != OrderState.DRAFT:
                return {
                    "handled": True,
                    "event": "charge.success",
                    "message": f"order in state {order.state}",
                }

            # Happy path: draft order → grant + spend → placed
            spend_amount = (
                payment.credit_kobo
                if payment.credit_kobo > 0
                else amount_kobo
            )
            try:
                lot, spend_txs = grant_and_spend_for_order(
                    payment.customer,
                    spend_amount,
                    source_ref=f"paystack:{reference}",
                    order_ref=str(order.public_id),
                    notes=f"direct payment for order {order.public_id}",
                )
            except Exception as exc:
                raise WebhookProcessingError(
                    f"grant_and_spend failed for order {order.public_id}: {exc}"
                ) from exc

            order.state = OrderState.PLACED
            order.placed_at = timezone.now()
            order.save(update_fields=["state", "placed_at"])

            payment.state = PaymentState.SUCCEEDED
            payment.processor_ref = str(data.get("id", ""))
            payment.coin_lot = lot
            payment.actual_fee_kobo = int(data.get("fees", 0) or 0)
            payment.channel = str(data.get("channel", ""))
            payment.resolved_at = timezone.now()
            payment.save(
                update_fields=[
                    "state", "processor_ref", "coin_lot",
                    "actual_fee_kobo", "channel", "resolved_at",
                ]
            )
            return {
                "handled": True,
                "event": "charge.success",
                "message": "order placed",
            }

        return {
            "handled": False,
            "event": "charge.success",
            "message": f"unknown purpose {payment.purpose}",
        }

# ---------------------------------------------------------------------------
# transfer.success / transfer.failed
# ---------------------------------------------------------------------------


def _handle_transfer_success(data: dict) -> dict:
    transfer_code = data.get("transfer_code", "")
    if not transfer_code:
        return {
            "handled": False,
            "event": "transfer.success",
            "message": "missing transfer_code",
        }

    with transaction.atomic():
        withdrawal = (
            Withdrawal.objects.select_for_update()
            .filter(
                processor="PaystackProcessor",
                external_ref=transfer_code,
                state=WithdrawalState.PENDING,
            )
            .first()
        )
        if withdrawal is None:
            return {
                "handled": False,
                "event": "transfer.success",
                "message": f"unknown/already-resolved transfer {transfer_code}",
            }
        withdrawal.state = WithdrawalState.SUCCEEDED
        withdrawal.resolved_at = timezone.now()
        withdrawal.save(update_fields=["state", "resolved_at"])
        
        from apps.core.enums import NotificationKind
        from apps.notifications.services.notifications import notify_async

        _customer = withdrawal.wallet.user
        _amount = withdrawal.amount_kobo
        transaction.on_commit(
            lambda c=_customer, a=_amount: notify_async(
                c,
                NotificationKind.WITHDRAWAL_SUCCEEDED,
                context={"amount_kobo": a},
            )
        )

    return {
        "handled": True,
        "event": "transfer.success",
        "message": "succeeded",
    }


def _handle_transfer_failed(data: dict) -> dict:
    transfer_code = data.get("transfer_code", "")
    if not transfer_code:
        return {
            "handled": False,
            "event": "transfer.failed",
            "message": "missing transfer_code",
        }

    with transaction.atomic():
        withdrawal = (
            Withdrawal.objects.select_for_update()
            .filter(
                processor="PaystackProcessor",
                external_ref=transfer_code,
                state=WithdrawalState.PENDING,
            )
            .first()
        )
        if withdrawal is None:
            return {
                "handled": False,
                "event": "transfer.failed",
                "message": f"unknown/already-resolved transfer {transfer_code}",
            }

        # Reverse coins to customer.
        try:
            grant_cash(
                withdrawal.wallet.user,
                withdrawal.amount_kobo,
                source_ref=f"withdrawal_reversal:{withdrawal.pk}",
                source_kind=CoinSourceKind.WITHDRAWAL_REVERSAL,
                notes=f"webhook reversal: transfer failed {transfer_code}",
            )
        except Exception as exc:
            raise WebhookProcessingError(
                f"reversal failed for withdrawal #{withdrawal.pk}: {exc}"
            ) from exc

        withdrawal.state = WithdrawalState.FAILED
        withdrawal.failure_reason = f"transfer failed: {transfer_code}"
        withdrawal.resolved_at = timezone.now()
        withdrawal.save(
            update_fields=["state", "failure_reason", "resolved_at"]
        )
        
        from apps.core.enums import NotificationKind
        from apps.notifications.services.notifications import notify_async

        _customer = withdrawal.wallet.user
        _amount = withdrawal.amount_kobo
        transaction.on_commit(
            lambda c=_customer, a=_amount: notify_async(
                c,
                NotificationKind.WITHDRAWAL_FAILED,
                context={"amount_kobo": a},
            )
        )

    return {
        "handled": True,
        "event": "transfer.failed",
        "message": "reversed",
    }


_HANDLERS: dict[str, Callable[[dict], dict]] = {
    "charge.success": _handle_charge_success,
    "transfer.success": _handle_transfer_success,
    "transfer.failed": _handle_transfer_failed,
}