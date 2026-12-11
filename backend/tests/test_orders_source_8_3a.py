"""Schema-level tests for external order source (Stage 8.3a)."""
from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.core.enums import OrderSource, PaymentMethod
from apps.orders.models import Order, OrderLine

from tests.factories import (
    AddressFactory,
    MenuItemFactory,
    OrderFactory,
    OrderLineFactory,
    UserFactory,
)


# =========================================================================
# Native MarriGold orders — existing behaviour unchanged
# =========================================================================


@pytest.mark.django_db
def test_marrigold_order_defaults():
    order = OrderFactory()
    assert order.source == OrderSource.MARRIGOLD
    assert order.external_ref == ""
    assert order.customer is not None
    assert order.address is not None
    assert order.external_payload == {}


@pytest.mark.django_db
def test_marrigold_idempotency_constraint_still_holds():
    customer = UserFactory()
    OrderFactory(
        customer=customer, idempotency_key="idem-x", source="marrigold",
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            OrderFactory(
                customer=customer, idempotency_key="idem-x",
                source="marrigold",
            )


@pytest.mark.django_db
def test_marrigold_same_idempotency_different_customers_ok():
    OrderFactory(idempotency_key="shared", source="marrigold")
    OrderFactory(idempotency_key="shared", source="marrigold")
    assert Order.objects.filter(idempotency_key="shared").count() == 2


# =========================================================================
# External (Chowdeck) orders
# =========================================================================


@pytest.mark.django_db
def test_chowdeck_order_has_null_customer_and_address():
    order = Order.objects.create(
        customer=None,
        address=None,
        zone=None,
        batch=None,
        source=OrderSource.CHOWDECK,
        external_ref="ORD-TEST123",
        external_payload={"raw": "webhook body"},
        delivery_method="chowdeck",
        meal_window="lunch",
        state="placed",
        payment_method=PaymentMethod.CHOWDECK,
        idempotency_key="chowdeck:ORD-TEST123",
        subtotal_kobo=200_000,
        delivery_fee_kobo=50_000,
        total_kobo=250_000,
        instore_value_kobo=200_000,
        placed_at=None,
    )
    assert order.customer is None
    assert order.address is None
    assert order.source == OrderSource.CHOWDECK
    assert order.external_ref == "ORD-TEST123"
    assert order.payment_method == PaymentMethod.CHOWDECK
    assert order.external_payload == {"raw": "webhook body"}


@pytest.mark.django_db
def test_chowdeck_external_ref_unique_within_source():
    Order.objects.create(
        customer=None, address=None,
        source=OrderSource.CHOWDECK,
        external_ref="ORD-DUP",
        delivery_method="chowdeck", meal_window="lunch",
        state="placed", payment_method=PaymentMethod.CHOWDECK,
        idempotency_key="chowdeck:ORD-DUP",
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Order.objects.create(
                customer=None, address=None,
                source=OrderSource.CHOWDECK,
                external_ref="ORD-DUP",
                delivery_method="chowdeck", meal_window="lunch",
                state="placed", payment_method=PaymentMethod.CHOWDECK,
                idempotency_key="chowdeck:ORD-DUP-2",
            )


@pytest.mark.django_db
def test_empty_external_ref_does_not_collide():
    """Two native orders both have external_ref='' — allowed."""
    OrderFactory(source="marrigold")
    OrderFactory(source="marrigold")
    assert Order.objects.filter(external_ref="").count() == 2


@pytest.mark.django_db
def test_chowdeck_and_marrigold_can_share_ref_value():
    """Same string as external_ref across sources is fine — namespaced by source."""
    OrderFactory(source="marrigold", external_ref="shared-ref")
    Order.objects.create(
        customer=None, address=None,
        source=OrderSource.CHOWDECK,
        external_ref="shared-ref",
        delivery_method="chowdeck", meal_window="lunch",
        state="placed", payment_method=PaymentMethod.CHOWDECK,
        idempotency_key="chowdeck:shared-ref",
    )
    assert Order.objects.filter(external_ref="shared-ref").count() == 2


# =========================================================================
# OrderLine with null menu_item
# =========================================================================


@pytest.mark.django_db
def test_order_line_null_menu_item():
    order = Order.objects.create(
        customer=None, address=None,
        source=OrderSource.CHOWDECK,
        external_ref="ORD-LINE-TEST",
        delivery_method="chowdeck", meal_window="lunch",
        state="placed", payment_method=PaymentMethod.CHOWDECK,
        idempotency_key="chowdeck:ORD-LINE-TEST",
    )
    line = OrderLine.objects.create(
        order=order,
        menu_item=None,
        menu_item_name_snapshot="External Item",
        portion_unit_snapshot="plate",
        quantity=2,
        unit_price_kobo_snapshot=100_000,
        base_unit_price_kobo_snapshot=100_000,
        pack=None,
        pack_price_kobo_snapshot=0,
        line_total_kobo=200_000,
    )
    assert line.menu_item is None
    assert line.menu_item_name_snapshot == "External Item"


@pytest.mark.django_db
def test_marrigold_order_line_still_requires_menu_item():
    order = OrderFactory()
    # Existing pattern still works
    line = OrderLineFactory(order=order)
    assert line.menu_item is not None