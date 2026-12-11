"""Invariant tests for Stage 3D models.

Covers:
- Order: public_id UUID, state default, idempotency uniqueness per customer
- OrderLine: snapshot preservation, unique menu_item per order, positive qty
- Batch: unique per (zone, meal_window, cutoff_date), defaults
- Delivery: defaults, nullable rider
"""
from __future__ import annotations

from datetime import date

import pytest
from django.db import IntegrityError, transaction

from apps.chopsmart.models import Batch, Delivery
from apps.orders.models import Order, OrderLine

from tests.factories import (
    BatchFactory,
    DeliveryFactory,
    MenuItemFactory,
    OrderFactory,
    OrderLineFactory,
    PromoRedemptionFactory,
    RiderFactory,
    UserFactory,
    ZoneFactory,
)


# --- Order: identity ---


@pytest.mark.django_db
def test_order_public_id_is_uuid():
    order = OrderFactory()
    assert order.public_id is not None
    assert len(str(order.public_id)) == 36  # UUID with dashes


@pytest.mark.django_db
def test_order_public_id_unique():
    a = OrderFactory()
    b = OrderFactory()
    assert a.public_id != b.public_id


@pytest.mark.django_db
def test_order_state_defaults_to_draft():
    order = OrderFactory()
    assert order.state == "draft"


@pytest.mark.django_db
def test_order_money_defaults_zero():
    order = OrderFactory()
    assert order.subtotal_kobo == 0
    assert order.delivery_fee_kobo == 0
    assert order.discount_kobo == 0
    assert order.total_kobo == 0


@pytest.mark.django_db
def test_order_str_contains_public_id_and_state():
    order = OrderFactory()
    s = str(order)
    assert str(order.public_id) in s
    assert "draft" in s


# --- Order: idempotency ---


@pytest.mark.django_db
def test_order_idempotency_unique_per_customer():
    customer = UserFactory()
    OrderFactory(customer=customer, idempotency_key="abc-123")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            OrderFactory(customer=customer, idempotency_key="abc-123")


@pytest.mark.django_db
def test_order_idempotency_reusable_across_customers():
    c1 = UserFactory()
    c2 = UserFactory()
    OrderFactory(customer=c1, idempotency_key="shared-key")
    OrderFactory(customer=c2, idempotency_key="shared-key")
    # no exception raised — this is the multi-customer case


# --- Order: relations ---


@pytest.mark.django_db
def test_order_links_to_promo_redemption():
    redemption = PromoRedemptionFactory()
    order = OrderFactory(promo_redemption=redemption)
    assert order.promo_redemption_id == redemption.id


@pytest.mark.django_db
def test_order_links_to_delivery():
    delivery = DeliveryFactory()
    order = OrderFactory(delivery=delivery)
    assert order.delivery_id == delivery.id


# --- OrderLine: snapshots ---


@pytest.mark.django_db
def test_order_line_snapshots_preserved_after_menu_change():
    menu_item = MenuItemFactory(name="Jollof", base_price_kobo=250000)
    line = OrderLineFactory(menu_item=menu_item, quantity=2)

    assert line.menu_item_name_snapshot == "Jollof"
    assert line.unit_price_kobo_snapshot == 250000
    assert line.line_total_kobo == 500000

    # Change the menu — snapshots must not move.
    menu_item.name = "Renamed Jollof"
    menu_item.base_price_kobo = 999_999
    menu_item.save()

    line.refresh_from_db()
    assert line.menu_item_name_snapshot == "Jollof"
    assert line.unit_price_kobo_snapshot == 250000
    assert line.line_total_kobo == 500000


# --- OrderLine: constraints ---


@pytest.mark.django_db
def test_order_line_quantity_must_be_positive():
    order = OrderFactory()
    menu_item = MenuItemFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            OrderLine.objects.create(
                order=order,
                menu_item=menu_item,
                menu_item_name_snapshot="X",
                portion_unit_snapshot="spoon",
                quantity=0,
                unit_price_kobo_snapshot=1000,
                line_total_kobo=0,
            )


@pytest.mark.django_db
def test_order_line_same_menu_item_different_orders_ok():
    menu_item = MenuItemFactory()
    OrderLineFactory(menu_item=menu_item)
    OrderLineFactory(menu_item=menu_item)
    # no exception — uniqueness is per (order, menu_item), not global


# --- Batch ---


@pytest.mark.django_db
def test_batch_unique_per_zone_window_date():
    zone = ZoneFactory()
    BatchFactory(zone=zone, meal_window="lunch", cutoff_date=date(2026, 12, 2))
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            BatchFactory(zone=zone, meal_window="lunch", cutoff_date=date(2026, 12, 2))


@pytest.mark.django_db
def test_batch_same_zone_different_window_ok():
    zone = ZoneFactory()
    BatchFactory(zone=zone, meal_window="lunch", cutoff_date=date(2026, 12, 2))
    BatchFactory(zone=zone, meal_window="dinner", cutoff_date=date(2026, 12, 2))


@pytest.mark.django_db
def test_batch_same_zone_window_different_date_ok():
    zone = ZoneFactory()
    BatchFactory(zone=zone, meal_window="lunch", cutoff_date=date(2026, 12, 2))
    BatchFactory(zone=zone, meal_window="lunch", cutoff_date=date(2026, 12, 3))


@pytest.mark.django_db
def test_batch_state_defaults_pending():
    batch = BatchFactory()
    assert batch.state == "pending"


@pytest.mark.django_db
def test_batch_totals_defaults_to_empty_dict():
    batch = BatchFactory()
    assert batch.batch_totals == {}


@pytest.mark.django_db
def test_batch_str_contains_zone_window_date():
    zone = ZoneFactory(name="Moremi")
    batch = BatchFactory(zone=zone, meal_window="lunch", cutoff_date=date(2026, 12, 2))
    s = str(batch)
    assert "Moremi" in s
    assert "lunch" in s
    assert "2026-12-02" in s


# --- Delivery ---


@pytest.mark.django_db
def test_delivery_state_defaults_unassigned():
    d = DeliveryFactory()
    assert d.state == "unassigned"


@pytest.mark.django_db
def test_delivery_rider_nullable():
    d = DeliveryFactory(rider=None)
    assert d.rider_id is None


@pytest.mark.django_db
def test_delivery_with_rider():
    rider = RiderFactory(full_name="Bisi")
    d = DeliveryFactory(rider=rider)
    assert d.rider_id == rider.id
    assert list(rider.deliveries.all()) == [d]


@pytest.mark.django_db
def test_delivery_external_ids_default_empty():
    d = DeliveryFactory()
    assert d.chowdeck_external_id == ""
    assert d.relay_external_id == ""


@pytest.mark.django_db
def test_delivery_str_contains_pk_and_state():
    d = DeliveryFactory()
    s = str(d)
    assert str(d.pk) in s
    assert "Unassigned" in s