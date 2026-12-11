"""Tests for POST /api/orders/quote.

The most important tests are the consistency ones: quote must produce the
SAME totals as placement. If those fail, we have a money bug.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.chopsmart.services.coins import grant_cash
from apps.users.auth import issue_token

from tests.factories import (
    AddressFactory,
    AddonItemFactory,
    FakePaystackClient,
    MenuItemFactory,
    UserFactory,
    ZoneFactory,
)


_PAYSTACK_KEY = "sk_test_quote_32_chars_min_xyz_abcdefg!"


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# =========================================================================
# Basic shapes
# =========================================================================


@pytest.mark.django_db
def test_quote_basic_self_pickup(client):
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=300_000)  # ₦3,000

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "lines": [{"menu_item_id": item.id, "quantity": 2}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    q = r.json()

    assert q["delivery_fee_kobo"] == 0
    assert q["delivery_available"] is True
    assert q["coin_subtotal_kobo"] == 600_000
    assert q["coin_total_kobo"] == 600_000
    assert q["coin_bounds"]["within_bounds"] is True
    assert q["card_charge_kobo"] > 600_000  # markup applied
    assert q["card_bounds"]["within_bounds"] is True
    assert len(q["lines"]) == 1
    assert q["lines"][0]["quantity"] == 2
    assert q["lines"][0]["unit_price_kobo"] == 300_000


@pytest.mark.django_db
def test_quote_returns_both_bases(client):
    """Frontend must be able to toggle payment method without another call."""
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=300_000)

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "lines": [{"menu_item_id": item.id, "quantity": 1}],
        },
        content_type="application/json",
        **_auth(user),
    )
    q = r.json()
    assert q["coin_total_kobo"] > 0
    assert q["card_charge_kobo"] > 0
    assert q["card_listed_total_kobo"] > 0
    assert q["card_expected_fee_kobo"] > 0


# =========================================================================
# Consistency with placement — the money test
# =========================================================================


@pytest.mark.django_db
def test_quote_matches_placement_card(client):
    """Quote card_charge_kobo MUST equal placed order total_kobo."""
    user = UserFactory()
    grant_cash(user, 2_000_000, source_ref="setup")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=300_000)

    r_quote = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "address_id": address.id,
            "lines": [{"menu_item_id": item.id, "quantity": 2}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r_quote.status_code == 200
    quote = r_quote.json()

    with override_settings(PAYSTACK_SECRET_KEY=_PAYSTACK_KEY), patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        r_place = client.post(
            "/api/orders",
            data={
                "idempotency_key": "quote-consistency-card",
                "address_id": address.id,
                "meal_window": "lunch",
                "delivery_method": "self_pickup",
                "payment_method": "direct_paystack",
                "lines": [{"menu_item_id": item.id, "quantity": 2}],
            },
            content_type="application/json",
            **_auth(user),
        )
    assert r_place.status_code == 201
    order = r_place.json()

    assert quote["card_charge_kobo"] == order["total_kobo"], (
        f"QUOTE CARD BUG: quote says {quote['card_charge_kobo']}, "
        f"placement charged {order['total_kobo']}"
    )


@pytest.mark.django_db
def test_quote_matches_placement_wallet(client):
    """Quote coin_total_kobo MUST equal placed order total_kobo."""
    user = UserFactory()
    grant_cash(user, 2_000_000, source_ref="setup")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=300_000)

    r_quote = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "address_id": address.id,
            "lines": [{"menu_item_id": item.id, "quantity": 2}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r_quote.status_code == 200
    quote = r_quote.json()

    r_place = client.post(
        "/api/orders",
        data={
            "idempotency_key": "quote-consistency-wallet",
            "address_id": address.id,
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "payment_method": "wallet",
            "lines": [{"menu_item_id": item.id, "quantity": 2}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r_place.status_code == 201
    order = r_place.json()

    assert quote["coin_total_kobo"] == order["total_kobo"], (
        f"QUOTE COIN BUG: quote says {quote['coin_total_kobo']}, "
        f"placement charged {order['total_kobo']}"
    )


# =========================================================================
# Promo
# =========================================================================


@pytest.mark.django_db
def test_quote_with_valid_promo(client):
    from tests.factories import PromoFactory

    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=500_000)
    promo = PromoFactory(code="SAVE10", kind="percentage", value=10)

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "promo_code": "SAVE10",
            "lines": [{"menu_item_id": item.id, "quantity": 1}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    q = r.json()
    assert q["promo"] is not None
    assert q["promo"]["valid"] is True
    assert q["promo"]["code"] == "SAVE10"
    assert q["promo"]["discount_kobo"] == 50_000  # 10% of ₦5,000
    assert q["coin_discount_kobo"] == 50_000
    assert q["coin_total_kobo"] == 450_000


@pytest.mark.django_db
def test_quote_with_invalid_promo_returns_flag_not_400(client):
    """Quote is a calculator — bad promo is a flag, not an error."""
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=500_000)

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "promo_code": "NONEXISTENT",
            "lines": [{"menu_item_id": item.id, "quantity": 1}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    q = r.json()
    assert q["promo"] is not None
    assert q["promo"]["valid"] is False
    assert q["promo"]["error"]  # some message
    assert q["promo"]["discount_kobo"] == 0
    assert q["coin_discount_kobo"] == 0
    assert q["coin_total_kobo"] == 500_000  # full price


# =========================================================================
# Bounds — flags not errors
# =========================================================================


@pytest.mark.django_db
def test_quote_below_coin_min(client):
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=50_000)  # ₦500 — below ₦1,000 min

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "lines": [{"menu_item_id": item.id, "quantity": 1}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    q = r.json()
    assert q["coin_bounds"]["within_bounds"] is False
    assert q["coin_bounds"]["reason"]


@pytest.mark.django_db
def test_quote_below_card_min(client):
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=50_000)  # below ₦2,500 card min

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "lines": [{"menu_item_id": item.id, "quantity": 1}],
        },
        content_type="application/json",
        **_auth(user),
    )
    q = r.json()
    assert q["card_bounds"]["within_bounds"] is False
    assert q["card_bounds"]["reason"]


@pytest.mark.django_db
def test_quote_above_card_max(client):
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=1_000_000)  # ₦10,000 each

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "lines": [{"menu_item_id": item.id, "quantity": 6}],  # ₦60,000 total
        },
        content_type="application/json",
        **_auth(user),
    )
    q = r.json()
    assert q["card_bounds"]["within_bounds"] is False
    assert "maximum" in q["card_bounds"]["reason"].lower()


# =========================================================================
# Delivery
# =========================================================================


@pytest.mark.django_db
def test_quote_campus_batch_with_fee(client):
    from datetime import time

    user = UserFactory()
    zone = ZoneFactory(fee_kobo=10_000, cutoff_lunch=time(23, 59))
    address = AddressFactory(user=user, kind="campus", zone=zone)
    item = MenuItemFactory(base_price_kobo=500_000)

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "campus_batch",
            "address_id": address.id,
            "lines": [{"menu_item_id": item.id, "quantity": 1}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    q = r.json()
    assert q["delivery_fee_kobo"] == 10_000
    assert q["delivery_available"] is True
    assert q["coin_total_kobo"] == 510_000  # item + delivery
    # Card total includes marked-up delivery


@pytest.mark.django_db
def test_quote_campus_batch_without_address_returns_400(client):
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=500_000)

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "campus_batch",
            "lines": [{"menu_item_id": item.id, "quantity": 1}],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400
    assert "address_id" in r.json()["detail"].lower()


# =========================================================================
# Addons
# =========================================================================


@pytest.mark.django_db
def test_quote_addons_marked_up_on_card(client):
    user = UserFactory()
    item = MenuItemFactory(base_price_kobo=300_000)
    addon = AddonItemFactory(base_price_kobo=50_000)

    r = client.post(
        "/api/orders/quote",
        data={
            "meal_window": "lunch",
            "delivery_method": "self_pickup",
            "lines": [{
                "menu_item_id": item.id,
                "quantity": 1,
                "addons": [{"menu_item_id": addon.id, "quantity": 2}],
            }],
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    q = r.json()
    line = q["lines"][0]
    assert len(line["addons"]) == 1
    a = line["addons"][0]
    assert a["unit_price_kobo"] == 50_000
    assert a["unit_card_price_kobo"] > 50_000  # markup applied
    assert a["line_total_kobo"] == 100_000  # in-store 2×₦500
    assert a["card_line_total_kobo"] > 100_000