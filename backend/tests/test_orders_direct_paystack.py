"""Tests for direct Paystack order payment (Stage 6C)."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.chopsmart.models import CoinLot, Payment
from apps.chopsmart.services.exceptions import PaymentInitError
from apps.chopsmart.services.paystack_webhook import handle_webhook
from apps.core.enums import (
    CoinSourceKind,
    OrderState,
    PaymentState,
    WithdrawalState,
)
from apps.orders.models import Order
from apps.orders.services.cancel_order import cancel_order
from apps.orders.services.exceptions import CannotCancel, OrderError
from apps.orders.services.place_order import place_order

from tests.factories import (
    AddressFactory,
    FakePaystackClient,
    MenuItemFactory,
    UserFactory,
    make_paystack_webhook_payload,
)


_SECRET = "sk_test_direct_order_32_bytes_long_xx!"


def _line(item, qty=1):
    return {"menu_item_id": item.id, "quantity": qty, "addons": []}


def _setup(user):
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=250_000)
    return address, item


# ---------- Place order ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_place_direct_paystack_creates_draft_order():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user,
            address_id=address.id,
            meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-1",
            payment_method="direct_paystack",
        )

    assert order.state == OrderState.DRAFT
    assert order.payment_method == "direct_paystack"
    assert order.total_kobo == 264_000
    assert order.instore_value_kobo == 250_000

    payment = Payment.objects.get(order_id=order.pk)
    assert payment.purpose == "direct_order"
    assert payment.state == PaymentState.INITIATED
    assert payment.amount_kobo == 264_000
    assert payment.credit_kobo == 250_000
    assert payment.authorization_url == "https://checkout.paystack.test/abc"

    # Coin wallet was NOT touched (no grant, no reserve)
    from apps.chopsmart.models import CoinWallet
    assert not CoinWallet.objects.filter(
        user=user, cash_balance_kobo__gt=0
    ).exists()


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_place_direct_paystack_attaches_payment_to_returned_order():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user,
            address_id=address.id,
            meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-attach",
            payment_method="direct_paystack",
        )

    assert hasattr(order, "_payment")
    assert order._payment.authorization_url == "https://checkout.paystack.test/abc"


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_place_direct_paystack_idempotent():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order1 = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-idem",
            payment_method="direct_paystack",
        )
        order2 = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-idem",
            payment_method="direct_paystack",
        )
    assert order1.pk == order2.pk
    assert Order.objects.filter(customer=user).count() == 1


@pytest.mark.django_db
def test_place_direct_paystack_without_secret_raises():
    user = UserFactory(role="customer")
    address, item = _setup(user)
    with override_settings(PAYSTACK_SECRET_KEY=""):
        from apps.orders.services.exceptions import UnsupportedPaymentMethod
        with pytest.raises(UnsupportedPaymentMethod, match="PAYSTACK_SECRET_KEY"):
            place_order(
                user=user, address_id=address.id, meal_window="lunch",
                delivery_method="self_pickup",
                lines_data=[_line(item, qty=1)],
                idempotency_key="dp-nokey",
                payment_method="direct_paystack",
            )


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_place_direct_paystack_init_failure_rolls_back():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    class FailingClient:
        def __init__(self, secret_key=None):
            pass

        def initialize_transaction(self, **kwargs):
            raise PaymentInitError("paystack down")

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FailingClient,
    ):
        with pytest.raises(OrderError, match="processor unavailable"):
            place_order(
                user=user, address_id=address.id, meal_window="lunch",
                delivery_method="self_pickup",
                lines_data=[_line(item, qty=1)],
                idempotency_key="dp-fail",
                payment_method="direct_paystack",
            )

    # Order + Payment both rolled back
    assert not Order.objects.filter(customer=user).exists()
    assert not Payment.objects.filter(customer=user).exists()


@pytest.mark.django_db
def test_place_wallet_order_unchanged():
    """Regression: wallet flow still works as before."""
    user = UserFactory(role="customer")
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 500_000, source_ref="paystack:setup")
    address, item = _setup(user)

    order = place_order(
        user=user, address_id=address.id, meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[_line(item, qty=1)],
        idempotency_key="wallet-1",
        payment_method="wallet",
    )
    assert order.state == OrderState.PLACED
    assert order.payment_method == "wallet"
    assert not hasattr(order, "_payment")


# ---------- Webhook resolves direct-order ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_webhook_resolves_draft_order_to_placed():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-webhook-ok",
            payment_method="direct_paystack",
        )
    payment = Payment.objects.get(order_id=order.pk)

    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {
            "reference": payment.reference,
            "amount": 264_000,
            "fees": 13_960,
            "status": "success",
            "id": 999,
        },
        secret=_SECRET,
    )
    result = handle_webhook(body, sig)
    assert result["handled"] is True
    assert result["message"] == "order placed"

    order.refresh_from_db()
    assert order.state == OrderState.PLACED
    assert order.placed_at is not None

    payment.refresh_from_db()
    assert payment.state == PaymentState.SUCCEEDED
    assert payment.coin_lot_id is not None

    # Wallet net effect: grant then spend = 0 balance.
    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 0

    # Ledger trail: 1 grant + 1 spend on the same lot.
    lot = payment.coin_lot
    assert lot.source_kind == CoinSourceKind.DIRECT_ORDER_PAYMENT
    assert lot.remaining_kobo == 0
    assert lot.granted_kobo == 250_000


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_webhook_direct_order_does_not_touch_existing_wallet():
    """Customer has existing coins, pays direct — existing coins untouched."""
    user = UserFactory(role="customer")
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 500_000, source_ref="paystack:prior")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-preserve",
            payment_method="direct_paystack",
        )
    payment = Payment.objects.get(order_id=order.pk)

    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {
            "reference": payment.reference,
            "amount": 264_000,
            "status": "success",
        },
        secret=_SECRET,
    )
    handle_webhook(body, sig)

    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 500_000  # unchanged


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_webhook_direct_order_idempotent():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-idem-webhook",
            payment_method="direct_paystack",
        )
    payment = Payment.objects.get(order_id=order.pk)

    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {
            "reference": payment.reference,
            "amount": 264_000,
            "status": "success",
        },
        secret=_SECRET,
    )
    handle_webhook(body, sig)
    handle_webhook(body, sig)  # replay

    # Only one grant lot created
    assert (
        CoinLot.objects.filter(
            wallet__user=user,
            source_ref=f"paystack:{payment.reference}",
        ).count()
        == 1
    )


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_webhook_amount_mismatch_keeps_order_draft():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-mismatch",
            payment_method="direct_paystack",
        )
    payment = Payment.objects.get(order_id=order.pk)

    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {
            "reference": payment.reference,
            "amount": 50_000,  # mismatch
            "status": "success",
        },
        secret=_SECRET,
    )
    handle_webhook(body, sig)

    payment.refresh_from_db()
    assert payment.state == PaymentState.FAILED
    order.refresh_from_db()
    assert order.state == OrderState.DRAFT  # unchanged
    assert not order.lines.first().order is None  # order intact


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_webhook_cancelled_order_credits_wallet():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-cancelled",
            payment_method="direct_paystack",
        )
    payment = Payment.objects.get(order_id=order.pk)

    # Customer cancels before paying (draft cancel)
    cancel_order(order, reason="changed mind")

    # Then webhook fires — customer actually completed payment
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {
            "reference": payment.reference,
            "amount": 264_000,
            "status": "success",
        },
        secret=_SECRET,
    )
    result = handle_webhook(body, sig)
    assert result["handled"] is True
    assert "cancelled" in result["message"]

    # Order stays cancelled
    order.refresh_from_db()
    assert order.state == OrderState.CANCELLED

    # Customer credited to wallet
    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 250_000

    # Payment marked succeeded
    payment.refresh_from_db()
    assert payment.state == PaymentState.SUCCEEDED
    assert "credited to wallet" in payment.failure_reason


# ---------- Cancel semantics ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_cancel_draft_direct_order():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-cancel-draft",
            payment_method="direct_paystack",
        )

    cancelled = cancel_order(order)
    assert cancelled.state == OrderState.CANCELLED

    payment = Payment.objects.get(order_id=order.pk)
    assert payment.state == PaymentState.ABANDONED

    # No coins were ever granted/spent
    from apps.chopsmart.models import CoinWallet
    assert not CoinWallet.objects.filter(
        user=user, cash_balance_kobo__gt=0
    ).exists()


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_cancel_placed_direct_order_refused():
    user = UserFactory(role="customer")
    address, item = _setup(user)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="dp-cancel-placed",
            payment_method="direct_paystack",
        )
    payment = Payment.objects.get(order_id=order.pk)

    # Simulate webhook success
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {"reference": payment.reference, "amount": 264_000, "status": "success"},
        secret=_SECRET,
    )
    handle_webhook(body, sig)
    order.refresh_from_db()
    assert order.state == OrderState.PLACED

    with pytest.raises(CannotCancel, match="contact support"):
        cancel_order(order)