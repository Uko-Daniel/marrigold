"""API tests for POST /api/orders."""
from __future__ import annotations

import pytest

from apps.users.auth import issue_token

from tests.factories import (
    AddressFactory,
    MenuItemFactory,
    UserFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _payload(address, menu_item, **overrides):
    payload = {
        "idempotency_key": "api-idem-1",
        "address_id": address.id,
        "meal_window": "lunch",
        "delivery_method": "self_pickup",
        "payment_method": "wallet",
        "lines": [{"menu_item_id": menu_item.id, "quantity": 1, "addons": []}],
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_place_order_api_requires_auth(client):
    r = client.post(
        "/api/orders",
        data=_payload(
            AddressFactory(kind="off_campus", street="X"),
            MenuItemFactory(),
        ),
        content_type="application/json",
    )
    assert r.status_code == 401


@pytest.mark.django_db
def test_place_order_api_customer_only(client):
    kitchen = UserFactory(role="kitchen")
    address = AddressFactory(user=kitchen, kind="off_campus", street="X")
    item = MenuItemFactory()
    r = client.post(
        "/api/orders",
        data=_payload(address, item),
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 403


@pytest.mark.django_db
def test_place_order_api_happy(client):
    from apps.chopsmart.services.coins import grant_cash
    user = UserFactory(role="customer")
    grant_cash(user, 1_000_000, source_ref="paystack:setup")
    address = AddressFactory(user=user, kind="off_campus", street="X")
    item = MenuItemFactory(base_price_kobo=250_000)

    r = client.post(
        "/api/orders",
        data=_payload(address, item),
        content_type="application/json",
        **_auth(user),
    )

    assert r.status_code == 201
    body = r.json()
    assert body["state"] == "placed"
    # Coin path: in-store price == total (no markup on wallet orders)
    assert body["total_kobo"] == 250_000
    assert len(body["lines"]) == 1
    assert body["lines"][0]["menu_item_name"] == item.name

@pytest.mark.django_db
def test_place_order_api_with_addons(client):
    from apps.chopsmart.services.coins import grant_cash
    from tests.factories import AddonItemFactory
    user = UserFactory(role="customer")
    grant_cash(user, 1_000_000, source_ref="paystack:setup")
    address = AddressFactory(user=user, kind="off_campus", street="X")
    base = MenuItemFactory(base_price_kobo=100_000)
    addon = AddonItemFactory(name="Beef", base_price_kobo=80_000)

    payload = _payload(address, base, lines=[
        {
            "menu_item_id": base.id,
            "quantity": 2,
            "addons": [{"menu_item_id": addon.id, "quantity": 1}],
        }
    ])
    r = client.post(
        "/api/orders", data=payload, content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 201
    body = r.json()
    assert body["total_kobo"] == 280_000  # 2*100k + 1*80k
    assert body["lines"][0]["addons"][0]["addon_name"] == "Beef"


@pytest.mark.django_db
def test_place_order_api_idempotent(client):
    from apps.chopsmart.services.coins import grant_cash
    user = UserFactory(role="customer")
    grant_cash(user, 1_000_000, source_ref="paystack:setup")
    address = AddressFactory(user=user, kind="off_campus", street="X")
    item = MenuItemFactory(base_price_kobo=100_000)

    payload = _payload(address, item, idempotency_key="same-key")
    r1 = client.post(
        "/api/orders", data=payload, content_type="application/json",
        **_auth(user),
    )
    r2 = client.post(
        "/api/orders", data=payload, content_type="application/json",
        **_auth(user),
    )
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["public_id"] == r2.json()["public_id"]


@pytest.mark.django_db
def test_place_order_api_unsupported_payment(client):
    user = UserFactory(role="customer")
    address = AddressFactory(user=user, kind="off_campus", street="X")
    item = MenuItemFactory()
    payload = _payload(address, item, payment_method="hybrid")
    r = client.post(
        "/api/orders", data=payload, content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_place_order_api_insufficient_coins(client):
    user = UserFactory(role="customer")
    address = AddressFactory(user=user, kind="off_campus", street="X")
    item = MenuItemFactory(base_price_kobo=500_000)
    payload = _payload(address, item)
    r = client.post(
        "/api/orders", data=payload, content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400
    
@pytest.mark.django_db
def test_place_order_api_direct_paystack_returns_url(client):
    from unittest.mock import patch as _patch
    from django.test import override_settings as _override
    from tests.factories import FakePaystackClient

    with _override(PAYSTACK_SECRET_KEY="sk_test_xyz_32_chars_min_1234!"), _patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        user = UserFactory(role="customer")
        address = AddressFactory(user=user, kind="off_campus", street="X")
        item = MenuItemFactory(base_price_kobo=250_000)
        payload = _payload(
            address, item, payment_method="direct_paystack",
            idempotency_key="dp-api",
        )
        r = client.post(
            "/api/orders", data=payload, content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 201
    body = r.json()
    assert body["state"] == "draft"
    assert body["payment_method"] == "direct_paystack"
    assert body["authorization_url"] == "https://checkout.paystack.test/abc"
    assert body["payment_reference"]