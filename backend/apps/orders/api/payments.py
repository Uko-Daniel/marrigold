"""Customer wallet top-up endpoints.

Top-ups use the Smart Pricing model: the customer pays ``coins + ₦100``,
receives exactly ``coins`` in their wallet, and the restaurant absorbs
Paystack's 1.5% + ₦100 fee minus the ₦100 the customer already paid.

No `from __future__ import annotations`.
"""
import uuid

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.chopsmart.models import Payment
from apps.chopsmart.services.exceptions import PaymentInitError
from apps.chopsmart.services.paystack_client import (
    PAYSTACK_CHANNELS,
    PaystackClient,
    paystack_customer_email,
)
from apps.chopsmart.services.pricing import paystack_fee
from apps.core.enums import PaymentPurpose, PaymentState
from apps.users.auth import RoleBearer

payments_router = Router(tags=["payments"])

_CUSTOMER = RoleBearer("customer")


# --- Schemas ---


class TopupIn(Schema):
    """Request a top-up.

    ``amount_kobo`` is the number of coins to credit. The Paystack charge
    will be ``amount_kobo + processing_fee``. Minimum is ``MIN_TOPUP_KOBO``.
    """
    amount_kobo: int
    client_ref: str = ""


class TopupOut(Schema):
    reference: str
    authorization_url: str
    access_code: str
    state: str
    # Backward-compat: same value as coins_kobo. Deprecated but kept so the
    # old front end keeps working.
    amount_kobo: int
    coins_kobo: int
    processing_fee_kobo: int
    charge_kobo: int


class PaymentStatusOut(Schema):
    reference: str
    amount_kobo: int
    credit_kobo: int
    instore_value_kobo: int | None
    channel: str
    state: str
    purpose: str
    failure_reason: str
    created_at: str
    resolved_at: str | None


# --- Helpers ---


def _topup_out_from_payment(payment: Payment) -> TopupOut:
    """Build the top-up response from a Payment row.

    Handles both new rows (``credit_kobo`` set explicitly) and legacy rows
    (``credit_kobo == 0`` → fall back to ``amount_kobo`` meaning coins).
    """
    coins = (
        payment.credit_kobo
        if payment.credit_kobo > 0
        else payment.amount_kobo
    )
    charge = payment.amount_kobo
    processing_fee = charge - coins
    return TopupOut(
        reference=payment.reference,
        authorization_url=payment.authorization_url,
        access_code=payment.access_code,
        state=payment.state,
        amount_kobo=coins,
        coins_kobo=coins,
        processing_fee_kobo=processing_fee,
        charge_kobo=charge,
    )


# --- Endpoints ---

@payments_router.post(
    "/topup", auth=_CUSTOMER, response={201: TopupOut}
)
def create_topup(request, payload: TopupIn):
    """Initiate a wallet top-up.

    Order of operations:
    1. Idempotency — idempotent retry never consumes rate budget.
    2. Rate limit — new attempts consume budget regardless of validity.
    3. Amount validation.
    4. Paystack init.
    """
    from django.conf import settings
    from apps.core.services.rate_limit import enforce_rate_limit

    customer = request.auth

    # 1. Idempotency — retries with same client_ref don't consume budget.
    if payload.client_ref:
        existing = Payment.objects.filter(
            customer=customer, client_ref=payload.client_ref
        ).first()
        if existing is not None:
            return 201, _topup_out_from_payment(existing)

    # 2. Rate limit — BEFORE validation, so invalid amounts still count.
    enforce_rate_limit(
        f"topup:user:{customer.id}",
        window_seconds=10 * 60,
        max_attempts=5,
    )

    # 3. Validation.
    coins_kobo = payload.amount_kobo
    processing_fee_kobo = settings.TOPUP_PROCESSING_FEE_KOBO
    charge_kobo = coins_kobo + processing_fee_kobo

    if coins_kobo < settings.MIN_TOPUP_KOBO:
        raise HttpError(
            400,
            f"minimum top-up is {settings.MIN_TOPUP_KOBO // 100} naira",
        )

    max_coins = settings.PAYMENT_MAX_KOBO - processing_fee_kobo
    if charge_kobo > settings.PAYMENT_MAX_KOBO:
        raise HttpError(
            400,
            f"maximum top-up is {max_coins // 100} naira",
        )

    # 4. Paystack init.
    reference = f"mg_{uuid.uuid4().hex[:20]}"
    expected_fee = paystack_fee(charge_kobo)

    try:
        client = PaystackClient()
        result = client.initialize_transaction(
            email=paystack_customer_email(customer),
            amount_kobo=charge_kobo,
            reference=reference,
            callback_url=getattr(settings, "PAYMENT_CALLBACK_URL", ""),
            metadata={
                "customer_id": customer.id,
                "purpose": "topup",
                "coins_kobo": coins_kobo,
                "charge_kobo": charge_kobo,
            },
            channels=PAYSTACK_CHANNELS,
        )
    except PaymentInitError as exc:
        raise HttpError(
            502, f"payment processor unavailable: {exc}"
        ) from exc

    payment = Payment.objects.create(
        customer=customer,
        reference=result["reference"],
        client_ref=payload.client_ref,
        amount_kobo=charge_kobo,
        credit_kobo=coins_kobo,
        instore_value_kobo=None,
        expected_fee_kobo=expected_fee,
        state=PaymentState.INITIATED,
        purpose=PaymentPurpose.TOPUP,
        processor="paystack",
        authorization_url=result["authorization_url"],
        access_code=result["access_code"],
    )

    return 201, _topup_out_from_payment(payment)


@payments_router.get(
    "/{reference}", auth=_CUSTOMER, response=PaymentStatusOut
)
def get_payment_status(request, reference: str):
    customer = request.auth
    payment = Payment.objects.filter(
        customer=customer, reference=reference
    ).first()
    if payment is None:
        raise HttpError(404, "payment not found")

    return PaymentStatusOut(
        reference=payment.reference,
        amount_kobo=payment.amount_kobo,
        credit_kobo=payment.credit_kobo,
        instore_value_kobo=payment.instore_value_kobo,
        channel=payment.channel,
        state=payment.state,
        purpose=payment.purpose,
        failure_reason=payment.failure_reason,
        created_at=payment.created_at.isoformat(),
        resolved_at=(
            payment.resolved_at.isoformat() if payment.resolved_at else None
        ),
    )