"""Tests for the order placement service."""
from __future__ import annotations

from datetime import time

import pytest
from django.utils import timezone

from apps.chopsmart.models import Batch, CoinWallet
from apps.orders.models import Order, OrderLine, OrderLineAddon
from apps.orders.services.exceptions import (
    CutoffPassed,
    DeliveryUnavailable,
    EmptyOrder,
    InvalidAddress,
    ItemUnavailable,
    OrderError,
    UnsupportedDeliveryMethod,
    UnsupportedPaymentMethod,
)
from apps.orders.services.place_order import place_order
from apps.core.enums import OrderState, PromoKind

from tests.factories import (
    AddonItemFactory,
    AddressFactory,
    MenuItemFactory,
    PromoFactory,
    UserFactory,
    ZoneFactory,
)


def _make_address_with_wallet(user, zone=None, cash_kobo=1_000_000):
    """Helper: address + wallet funded. Returns (address, zone)."""
    from apps.chopsmart.services.coins import grant_cash
    if zone is None:
        zone = ZoneFactory(
            name=f"Zone-{user.id}",
            cutoff_lunch=time(23, 59),
            cutoff_dinner=time(23, 59),
            cutoff_breakfast=time(23, 59),
            fee_kobo=0,
        )
    address = AddressFactory(user=user, kind="campus", zone=zone)
    grant_cash(user, cash_kobo, source_ref=f"paystack:setup-{user.id}")
    return address, zone


def _line(menu_item, qty=1, addons=None):
    return {
        "menu_item_id": menu_item.id,
        "quantity": qty,
        "addons": addons or [],
    }


# ---------- Happy paths ----------


@pytest.mark.django_db
def test_place_self_pickup_order_simple():
    user = UserFactory()
    grant = __import__("apps.chopsmart.services.coins", fromlist=["grant_cash"])
    grant.grant_cash(user, 500_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=200_000, meal_windows=[])

    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[_line(item, qty=1)],
        idempotency_key="idem-sp-1",
    )

    assert order.state == OrderState.PLACED
    assert order.total_kobo == 200_000
    assert order.delivery_fee_kobo == 0
    assert order.discount_kobo == 0
    assert order.lines.count() == 1


@pytest.mark.django_db
def test_place_order_with_addons():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    jollof = MenuItemFactory(name="Jollof", base_price_kobo=100_000)
    beef = AddonItemFactory(name="Beef", base_price_kobo=80_000)
    coke = AddonItemFactory(name="Coke", base_price_kobo=40_000)

    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[
            _line(jollof, qty=4, addons=[
                {"menu_item_id": beef.id, "quantity": 2},
                {"menu_item_id": coke.id, "quantity": 1},
            ])
        ],
        idempotency_key="idem-addon-1",
    )

    # 4 * 100k + 2 * 80k + 1 * 40k = 400k + 160k + 40k = 600k
    assert order.total_kobo == 600_000
    line = order.lines.first()
    assert line.line_total_kobo == 600_000
    assert line.addons.count() == 2


@pytest.mark.django_db
def test_place_order_same_item_different_addons_two_lines():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    jollof = MenuItemFactory(base_price_kobo=100_000)
    beef = AddonItemFactory(base_price_kobo=80_000)
    chicken = AddonItemFactory(base_price_kobo=120_000)

    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[
            _line(jollof, qty=2, addons=[{"menu_item_id": beef.id, "quantity": 1}]),
            _line(jollof, qty=1, addons=[{"menu_item_id": chicken.id, "quantity": 1}]),
        ],
        idempotency_key="idem-two-lines-1",
    )

    assert order.lines.count() == 2
    # 2*100k + 1*80k + 1*100k + 1*120k = 200k + 80k + 100k + 120k = 500k
    assert order.total_kobo == 500_000


@pytest.mark.django_db
def test_place_order_with_promo():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=200_000)
    PromoFactory(
        code="SAVE10", kind=PromoKind.PERCENTAGE, value=10,
        min_order_kobo=100_000, max_uses_per_user=1,
    )

    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[_line(item, qty=1)],
        idempotency_key="idem-promo-1",
        promo_code="SAVE10",
    )

    assert order.discount_kobo == 20_000
    assert order.total_kobo == 180_000
    assert order.promo_code_snapshot == "SAVE10"


@pytest.mark.django_db
def test_place_campus_batch_creates_batch():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    zone = ZoneFactory(
        name="Moremi", cutoff_lunch=time(23, 59), fee_kobo=5_000
    )
    address = AddressFactory(user=user, kind="campus", zone=zone)
    item = MenuItemFactory(base_price_kobo=200_000)

    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="campus_batch",
        lines_data=[_line(item, qty=1)],
        idempotency_key="idem-batch-1",
    )

    assert order.batch is not None
    assert order.batch.zone_id == zone.id
    assert order.batch.meal_window == "lunch"
    assert order.delivery_fee_kobo == 5_000
    assert order.total_kobo == 205_000


# ---------- Idempotency ----------


@pytest.mark.django_db
def test_place_order_idempotent_on_key():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=100_000)

    order1 = place_order(
        user=user, address_id=address.id, meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[_line(item, qty=1)],
        idempotency_key="idem-dup-1",
    )
    order2 = place_order(
        user=user, address_id=address.id, meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[_line(item, qty=1)],
        idempotency_key="idem-dup-1",
    )

    assert order1.pk == order2.pk
    assert Order.objects.filter(customer=user).count() == 1


# ---------- Validation ----------


@pytest.mark.django_db
def test_place_order_empty_lines():
    user = UserFactory()
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    with pytest.raises(EmptyOrder):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup", lines_data=[],
            idempotency_key="idem-empty-1",
        )


@pytest.mark.django_db
def test_place_order_invalid_meal_window():
    user = UserFactory()
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory()
    with pytest.raises(OrderError):
        place_order(
            user=user, address_id=address.id, meal_window="brunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-bad-window",
        )


@pytest.mark.django_db
def test_place_order_unsupported_delivery():
    user = UserFactory()
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory()
    with pytest.raises(UnsupportedDeliveryMethod):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="relay",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-relay",
        )


@pytest.mark.django_db
def test_place_order_unsupported_payment():
    user = UserFactory()
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory()
    with pytest.raises(UnsupportedPaymentMethod):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            payment_method="hybrid",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-dp",
        )


@pytest.mark.django_db
def test_place_order_address_not_owned_by_user():
    user = UserFactory()
    other = UserFactory()
    other_address = AddressFactory(user=other, kind="off_campus", street="12 X")
    item = MenuItemFactory()
    with pytest.raises(InvalidAddress):
        place_order(
            user=user, address_id=other_address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-wrong-user",
        )


@pytest.mark.django_db
def test_place_order_campus_batch_requires_campus_address():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 500_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory()
    with pytest.raises(DeliveryUnavailable):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="campus_batch",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-off-campus-batch",
        )


@pytest.mark.django_db
def test_place_order_cutoff_passed():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 500_000, source_ref="paystack:1")
    # Set cutoff to a time that's definitely already passed today
    zone = ZoneFactory(
        name="Early Zone", cutoff_lunch=time(0, 0), fee_kobo=0
    )
    address = AddressFactory(user=user, kind="campus", zone=zone)
    item = MenuItemFactory()
    with pytest.raises(CutoffPassed):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="campus_batch",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-cutoff",
        )


@pytest.mark.django_db
def test_place_order_item_not_in_meal_window():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 500_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(meal_windows=["dinner"])
    with pytest.raises(ItemUnavailable):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-wrong-window",
        )


@pytest.mark.django_db
def test_place_order_insufficient_coins():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 10_000, source_ref="paystack:1")  # only 100 naira
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=500_000)
    with pytest.raises(Exception):  # InsufficientFunds from coins service
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(item, qty=1)],
            idempotency_key="idem-broke",
        )


@pytest.mark.django_db
def test_place_order_addon_as_base_rejected():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, 500_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    addon = AddonItemFactory()
    with pytest.raises(OrderError):
        place_order(
            user=user, address_id=address.id, meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[_line(addon, qty=1)],
            idempotency_key="idem-addon-as-base",
        )