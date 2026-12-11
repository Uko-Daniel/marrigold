"""Schema tests for Stage 6.6 pricing additions.

No behavior — just verifies the new fields exist with correct defaults,
and that Pack / snapshot relationships work as expected.
"""
from __future__ import annotations

import pytest

from apps.chopsmart.models import Pack
from apps.orders.models import Order, OrderLine

from tests.factories import (
    MenuItemFactory,
    OrderFactory,
    OrderLineFactory,
    PackFactory,
    PaymentFactory,
    UserFactory,
)


# =========================================================================
# Pack model
# =========================================================================


@pytest.mark.django_db
def test_pack_creates_with_defaults():
    pack = PackFactory(name="Small pack", price_kobo=10000)
    assert pack.is_active is True
    assert pack.price_kobo == 10000


@pytest.mark.django_db
def test_pack_str():
    pack = PackFactory(name="Family pack", price_kobo=30000)
    assert "Family pack" in str(pack)
    assert "30000" in str(pack)


@pytest.mark.django_db
def test_pack_name_unique():
    from django.db import IntegrityError, transaction
    PackFactory(name="Unique")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PackFactory(name="Unique")


# =========================================================================
# MenuItem.default_pack
# =========================================================================


@pytest.mark.django_db
def test_menu_item_default_pack_nullable():
    item = MenuItemFactory()
    assert item.default_pack is None


@pytest.mark.django_db
def test_menu_item_default_pack_set():
    pack = PackFactory()
    item = MenuItemFactory(default_pack=pack)
    assert item.default_pack_id == pack.id


@pytest.mark.django_db
def test_menu_item_default_pack_prevents_deletion():
    from django.db.models import ProtectedError

    pack = PackFactory()
    MenuItemFactory(default_pack=pack)
    with pytest.raises(ProtectedError):
        pack.delete()


# =========================================================================
# Order pricing fields
# =========================================================================


@pytest.mark.django_db
def test_order_pricing_basis_defaults_to_coin():
    order = OrderFactory()
    assert order.pricing_basis == "coin"


@pytest.mark.django_db
def test_order_pricing_basis_can_be_card():
    order = OrderFactory(pricing_basis="card")
    assert order.pricing_basis == "card"


@pytest.mark.django_db
def test_order_instore_value_defaults_zero():
    order = OrderFactory()
    assert order.instore_value_kobo == 0


@pytest.mark.django_db
def test_order_smart_discount_defaults_zero():
    order = OrderFactory()
    assert order.smart_discount_kobo == 0


# =========================================================================
# OrderLine snapshot fields
# =========================================================================


@pytest.mark.django_db
def test_order_line_base_snapshot_from_factory():
    item = MenuItemFactory(base_price_kobo=200_000)
    line = OrderLineFactory(menu_item=item, quantity=2)
    assert line.base_unit_price_kobo_snapshot == 200_000
    assert line.unit_price_kobo_snapshot == 200_000


@pytest.mark.django_db
def test_order_line_pack_nullable():
    line = OrderLineFactory()
    assert line.pack is None
    assert line.pack_price_kobo_snapshot == 0


@pytest.mark.django_db
def test_order_line_with_pack():
    pack = PackFactory(price_kobo=10000)
    line = OrderLineFactory(pack=pack, pack_price_kobo_snapshot=10000)
    assert line.pack_id == pack.id
    assert line.pack_price_kobo_snapshot == 10000


@pytest.mark.django_db
def test_order_line_pack_prevents_deletion():
    from django.db.models import ProtectedError

    pack = PackFactory()
    OrderLineFactory(pack=pack)
    with pytest.raises(ProtectedError):
        pack.delete()


@pytest.mark.django_db
def test_coin_vs_card_snapshot_divergence():
    """Coin orders: base and unit prices equal. Card orders: base < unit."""
    item = MenuItemFactory(base_price_kobo=100_000)
    coin_line = OrderLineFactory(
        menu_item=item,
        base_unit_price_kobo_snapshot=100_000,
        unit_price_kobo_snapshot=100_000,
    )
    card_line = OrderLineFactory(
        menu_item=item,
        base_unit_price_kobo_snapshot=100_000,
        unit_price_kobo_snapshot=105_500,  # 5.5% markup, rounded
    )
    assert coin_line.base_unit_price_kobo_snapshot == coin_line.unit_price_kobo_snapshot
    assert card_line.base_unit_price_kobo_snapshot < card_line.unit_price_kobo_snapshot


# =========================================================================
# Payment pricing fields
# =========================================================================


@pytest.mark.django_db
def test_payment_credit_kobo_defaults_zero():
    payment = PaymentFactory()
    assert payment.credit_kobo == 0


@pytest.mark.django_db
def test_payment_instore_value_nullable():
    payment = PaymentFactory()
    assert payment.instore_value_kobo is None


@pytest.mark.django_db
def test_payment_expected_fee_defaults_zero():
    payment = PaymentFactory()
    assert payment.expected_fee_kobo == 0


@pytest.mark.django_db
def test_payment_actual_fee_null_until_webhook():
    payment = PaymentFactory()
    assert payment.actual_fee_kobo is None


@pytest.mark.django_db
def test_payment_channel_defaults_empty():
    payment = PaymentFactory()
    assert payment.channel == ""


@pytest.mark.django_db
def test_payment_with_full_pricing_data():
    """Simulates a fully-populated card payment after webhook resolution."""
    payment = PaymentFactory(
        purpose="direct_order",
        amount_kobo=284500,         # charge
        credit_kobo=270000,          # in-store value (goods)
        instore_value_kobo=270000,
        expected_fee_kobo=14267,
        actual_fee_kobo=14250,       # webhook-reported
        channel="card",
    )
    assert payment.amount_kobo == 284500
    assert payment.credit_kobo == 270000
    assert payment.instore_value_kobo == 270000
    assert payment.actual_fee_kobo == 14250
    assert payment.channel == "card"


@pytest.mark.django_db
def test_payment_topup_pricing_shape():
    """Top-up: instore_value null, credit == coin amount, charge = coin + ₦100."""
    payment = PaymentFactory(
        purpose="topup",
        amount_kobo=260000,     # charge: ₦2,500 + ₦100
        credit_kobo=250000,     # coins credited
        instore_value_kobo=None,
        expected_fee_kobo=13900,
        actual_fee_kobo=13900,
        channel="card",
    )
    assert payment.amount_kobo == 260000
    assert payment.credit_kobo == 250000
    assert payment.instore_value_kobo is None
    assert payment.channel == "card"


# =========================================================================
# Integration with existing tests
# =========================================================================


@pytest.mark.django_db
def test_placing_coin_order_still_works():
    """Existing coin orders must not break — new fields default safely."""
    order = OrderFactory(pricing_basis="coin")
    assert order.pricing_basis == "coin"
    assert order.instore_value_kobo == 0
    assert order.smart_discount_kobo == 0