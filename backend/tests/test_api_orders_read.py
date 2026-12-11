"""Tests for GET /api/orders and GET /api/orders/{public_id}."""
from __future__ import annotations

import pytest

from apps.orders.models import Order
from apps.users.auth import issue_token

from tests.factories import (
    AddressFactory,
    MenuItemFactory,
    OrderFactory,
    OrderLineFactory,
    UserFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# --- Auth ---


@pytest.mark.django_db
def test_list_orders_requires_auth(client):
    r = client.get("/api/orders")
    assert r.status_code == 401


@pytest.mark.django_db
def test_list_orders_customer_only(client):
    kitchen = UserFactory(role="kitchen")
    r = client.get("/api/orders", **_auth(kitchen))
    assert r.status_code == 403


@pytest.mark.django_db
def test_detail_requires_auth(client):
    order = OrderFactory()
    r = client.get(f"/api/orders/{order.public_id}")
    assert r.status_code == 401


@pytest.mark.django_db
def test_detail_customer_only(client):
    kitchen = UserFactory(role="kitchen")
    order = OrderFactory(customer=kitchen)
    r = client.get(f"/api/orders/{order.public_id}", **_auth(kitchen))
    assert r.status_code == 403


# --- List: empty and happy ---


@pytest.mark.django_db
def test_list_orders_empty(client):
    user = UserFactory(role="customer")
    r = client.get("/api/orders", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["limit"] == 20
    assert body["offset"] == 0


@pytest.mark.django_db
def test_list_orders_returns_own_orders(client):
    user = UserFactory(role="customer")
    item = MenuItemFactory(name="Jollof")
    order = OrderFactory(customer=user, total_kobo=200_000)
    OrderLineFactory(
        order=order, menu_item=item,
        menu_item_name_snapshot="Jollof", quantity=1,
        unit_price_kobo_snapshot=200_000, line_total_kobo=200_000,
    )

    r = client.get("/api/orders", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
    item_out = body["items"][0]
    assert item_out["public_id"] == str(order.public_id)
    assert item_out["total_kobo"] == 200_000
    assert item_out["line_count"] == 1
    assert item_out["first_item_name"] == "Jollof"


@pytest.mark.django_db
def test_list_orders_scoped_to_customer(client):
    """Customers never see another customer's orders."""
    user_a = UserFactory(role="customer")
    user_b = UserFactory(role="customer")
    OrderFactory(customer=user_a)
    OrderFactory(customer=user_b)

    r = client.get("/api/orders", **_auth(user_a))
    body = r.json()
    assert body["total"] == 1


@pytest.mark.django_db
def test_list_orders_newest_first(client):
    user = UserFactory(role="customer")
    o1 = OrderFactory(customer=user)
    o2 = OrderFactory(customer=user)

    r = client.get("/api/orders", **_auth(user))
    body = r.json()
    ids = [o["public_id"] for o in body["items"]]
    assert ids[0] == str(o2.public_id)
    assert ids[1] == str(o1.public_id)


# --- List: filters and pagination ---


@pytest.mark.django_db
def test_list_orders_filter_by_state(client):
    user = UserFactory(role="customer")
    OrderFactory(customer=user, state="placed")
    OrderFactory(customer=user, state="delivered")

    r = client.get("/api/orders?state=placed", **_auth(user))
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["state"] == "placed"


@pytest.mark.django_db
def test_list_orders_invalid_state(client):
    user = UserFactory(role="customer")
    r = client.get("/api/orders?state=banana", **_auth(user))
    assert r.status_code == 400


@pytest.mark.django_db
def test_list_orders_pagination(client):
    user = UserFactory(role="customer")
    for _ in range(5):
        OrderFactory(customer=user)

    r1 = client.get("/api/orders?limit=2&offset=0", **_auth(user))
    r2 = client.get("/api/orders?limit=2&offset=2", **_auth(user))
    r3 = client.get("/api/orders?limit=2&offset=4", **_auth(user))

    assert r1.json()["total"] == 5
    assert len(r1.json()["items"]) == 2
    assert len(r2.json()["items"]) == 2
    assert len(r3.json()["items"]) == 1

    ids = {o["public_id"] for o in r1.json()["items"]}
    ids |= {o["public_id"] for o in r2.json()["items"]}
    ids |= {o["public_id"] for o in r3.json()["items"]}
    assert len(ids) == 5  # no overlap across pages


@pytest.mark.django_db
def test_list_orders_limit_out_of_range(client):
    user = UserFactory(role="customer")
    r1 = client.get("/api/orders?limit=0", **_auth(user))
    r2 = client.get("/api/orders?limit=101", **_auth(user))
    assert r1.status_code == 400
    assert r2.status_code == 400


@pytest.mark.django_db
def test_list_orders_negative_offset(client):
    user = UserFactory(role="customer")
    r = client.get("/api/orders?offset=-1", **_auth(user))
    assert r.status_code == 400


# --- Detail ---


@pytest.mark.django_db
def test_order_detail_returns_full_order(client):
    user = UserFactory(role="customer")
    item = MenuItemFactory(name="Jollof")
    order = OrderFactory(
        customer=user,
        subtotal_kobo=200_000,
        total_kobo=200_000,
    )
    OrderLineFactory(
        order=order, menu_item=item,
        menu_item_name_snapshot="Jollof", quantity=2,
        unit_price_kobo_snapshot=100_000, line_total_kobo=200_000,
    )

    r = client.get(f"/api/orders/{order.public_id}", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["public_id"] == str(order.public_id)
    assert body["subtotal_kobo"] == 200_000
    assert body["total_kobo"] == 200_000
    assert len(body["lines"]) == 1
    assert body["lines"][0]["menu_item_name"] == "Jollof"
    assert body["lines"][0]["quantity"] == 2


@pytest.mark.django_db
def test_order_detail_other_customers_order_404(client):
    """Customers can't see other customers' orders — 404, not 403."""
    user_a = UserFactory(role="customer")
    user_b = UserFactory(role="customer")
    order = OrderFactory(customer=user_b)

    r = client.get(f"/api/orders/{order.public_id}", **_auth(user_a))
    assert r.status_code == 404


@pytest.mark.django_db
def test_order_detail_malformed_uuid_404(client):
    user = UserFactory(role="customer")
    r = client.get("/api/orders/not-a-uuid", **_auth(user))
    assert r.status_code == 404


@pytest.mark.django_db
def test_order_detail_missing_order_404(client):
    user = UserFactory(role="customer")
    import uuid
    r = client.get(f"/api/orders/{uuid.uuid4()}", **_auth(user))
    assert r.status_code == 404