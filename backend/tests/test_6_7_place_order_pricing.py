"""Stage 6.7 — verify place_order wires the pricing engine correctly."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.chopsmart.models import Payment
from apps.chopsmart.services.coins import grant_cash
from apps.chopsmart.services.pricing import price_card_cart
from apps.orders.models import Order
from apps.orders.services.exceptions import OrderError
from apps.orders.services.place_order import place_order

from tests.factories import (
    AddressFactory,
    FakePaystackClient,
    MenuItemFactory,
    PackFactory,
    UserFactory,
    ZoneFactory,
)


_SECRET = "sk_test_6_7_pricing_32_bytes_min_ok!"


def _line(item, qty=1, addons=None):
    return {"menu_item_id": item.id, "quantity": qty, "addons": addons or []}


def _setup(user, base_kobo=250_000):
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=base_kobo)
    return address, item


# =========================================================================
# Coin orders — pricing fields
# =========================================================================


@pytest.mark.django_db
def test_coin_order_instore_equals_total():
    user = UserFactory(role="customer")
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    address, item = _setup(user, base_kobo=200_000)

    order = place_order(
        user=user, address_id=address.id, meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[_line(item, qty=2)],  # ₦4,000
        idempotency_key="coin-1",
        payment_method="wallet",
    )

    assert order.pricing_basis == "coin"
    assert order.instore_value_kobo == 400_000
    assert order.total_kobo == 400_000
    assert order.smart_discount_kobo == 0
    line = order.lines.first()
    assert line.base_unit_price_kobo_snapshot == 200_000
    assert line.unit_price_kobo_snapshot == 200_000


@pytest.mark.django_db
def test_coin_order_below_minimum_rejected():
    user = UserFactory(role="customer")
    grant_cash(user, 100_000, source_ref="paystack:1")
    address, item = _setup(user, base_kobo=50_000)  # ₦500 < ₦1,000 minimum

    with pytest.raises(OrderError, match="minimum coin order"):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="coin-low",
            payment_method="wallet",
        )


# =========================================================================
# Card orders — pricing fields
# =========================================================================


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_card_order_breakdown_matches_engine():
    user = UserFactory(role="customer")
    address, item = _setup(user, base_kobo=250_000)

    expected = price_card_cart([(250_000, 1)], promo_discount_kobo=0)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="card-1",
            payment_method="direct_paystack",
        )

    assert order.pricing_basis == "card"
    assert order.instore_value_kobo == expected.instore_value == 250_000
    assert order.total_kobo == expected.charge == 264_000
    assert order.smart_discount_kobo == expected.smart_discount == 0
    # Line snapshot: unit_price is card-marked-up, base is in-store.
    line = order.lines.first()
    assert line.base_unit_price_kobo_snapshot == 250_000
    assert line.unit_price_kobo_snapshot == 264_000


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_card_order_creates_payment_with_credit_and_fee():
    user = UserFactory(role="customer")
    address, item = _setup(user, base_kobo=250_000)

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="card-pay-1",
            payment_method="direct_paystack",
        )

    payment = Payment.objects.get(order_id=order.pk)
    assert payment.amount_kobo == 264_000       # what Paystack charges
    assert payment.credit_kobo == 250_000       # in-store goods value
    assert payment.instore_value_kobo == 250_000
    assert payment.expected_fee_kobo > 0        # fee estimate stored
    assert payment.actual_fee_kobo is None      # resolved on webhook


@pytest.mark.django_db
def test_card_order_below_minimum_rejected():
    user = UserFactory(role="customer")
    address, item = _setup(user, base_kobo=200_000)  # ₦2,000 < ₦2,500 minimum

    with override_settings(PAYSTACK_SECRET_KEY=_SECRET), patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        with pytest.raises(OrderError, match="minimum card order"):
            place_order(
                user=user, address_id=address.id, meal_window="lunch",
                delivery_method="self_pickup",
                lines_data=[_line(item, qty=1)],
                idempotency_key="card-low",
                payment_method="direct_paystack",
            )


@pytest.mark.django_db
def test_card_order_above_maximum_rejected():
    user = UserFactory(role="customer")
    address, item = _setup(user, base_kobo=60_000_000)  # ₦600,000 > ₦50,000 max

    with override_settings(PAYSTACK_SECRET_KEY=_SECRET), patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        with pytest.raises(OrderError, match="maximum card order"):
            place_order(
                user=user, address_id=address.id, meal_window="lunch",
                delivery_method="self_pickup",
                lines_data=[_line(item, qty=1)],
                idempotency_key="card-high",
                payment_method="direct_paystack",
            )


# =========================================================================
# Packs — auto-attached from menu_item.default_pack
# =========================================================================


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_SECRET)
def test_card_order_auto_attaches_default_pack():
    user = UserFactory(role="customer")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    pack = PackFactory(price_kobo=10_000, is_active=True)
    item = MenuItemFactory(
        base_price_kobo=250_000, default_pack=pack,
    )

    with patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        order = place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="card-pack-1",
            payment_method="direct_paystack",
        )

    line = order.lines.first()
    assert line.pack_id == pack.id
    # Pack base = ₦100 (10,000 kobo). Card pack price = markup applied.
    assert line.pack_price_kobo_snapshot > 10_000
    # In-store value includes pack: 250,000 + 10,000 = 260,000
    assert order.instore_value_kobo == 260_000


@pytest.mark.django_db
def test_coin_order_auto_attaches_default_pack():
    user = UserFactory(role="customer")
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    pack = PackFactory(price_kobo=10_000, is_active=True)
    item = MenuItemFactory(base_price_kobo=250_000, default_pack=pack)

    order = place_order(
        user=user, address_id=address.id, meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[_line(item, qty=1)],
        idempotency_key="coin-pack-1",
        payment_method="wallet",
    )

    line = order.lines.first()
    assert line.pack_id == pack.id
    assert line.pack_price_kobo_snapshot == 10_000  # no markup on coin
    # In-store total = 250,000 + 10,000 = 260,000
    assert order.total_kobo == 260_000