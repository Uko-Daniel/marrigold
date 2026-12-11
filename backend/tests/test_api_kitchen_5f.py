"""API tests for Stage 5F kitchen endpoints."""
from __future__ import annotations

from datetime import date, time

import pytest
from django.utils import timezone

from apps.chopsmart.models import MenuItemAvailability
from apps.chopsmart.services.coins import grant_cash
from apps.users.auth import issue_token

from tests.factories import (
    AddressFactory,
    IngredientFactory,
    MenuItemAvailabilityFactory,
    MenuItemFactory,
    RecipeFactory,
    RecipeLineFactory,
    UserFactory,
    ZoneFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _make_kitchen():
    return UserFactory(role="kitchen")


def _make_owner():
    return UserFactory(role="owner")


def _make_manager():
    return UserFactory(role="manager")


# --- /api/kitchen/orders ---


@pytest.mark.django_db
def test_kitchen_orders_requires_kitchen_role(client):
    customer = UserFactory(role="customer")
    r = client.get("/api/kitchen/orders", **_auth(customer))
    assert r.status_code == 403


@pytest.mark.django_db
def test_kitchen_orders_empty(client):
    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/orders", **_auth(kitchen))
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0


@pytest.mark.django_db
def test_kitchen_orders_lists_placed_orders(client):
    from apps.orders.services.place_order import place_order
    customer = UserFactory(role="customer")
    grant_cash(customer, 5_000_000, source_ref="paystack:1")
    address = AddressFactory(user=customer, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=100_000)
    place_order(
        user=customer, address_id=address.id, meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[{"menu_item_id": item.id, "quantity": 1, "addons": []}],
        idempotency_key="k-1",
    )

    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/orders", **_auth(kitchen))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    item_out = body["items"][0]
    assert item_out["customer_phone"] == customer.phone_number
    assert item_out["state"] == "placed"


@pytest.mark.django_db
def test_kitchen_orders_filter_by_state(client):
    from apps.orders.services.place_order import place_order
    customer = UserFactory(role="customer")
    grant_cash(customer, 5_000_000, source_ref="paystack:1")
    address = AddressFactory(user=customer, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=100_000)
    place_order(
        user=customer, address_id=address.id, meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[{"menu_item_id": item.id, "quantity": 1, "addons": []}],
        idempotency_key="k-1",
    )

    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/orders?state=cancelled", **_auth(kitchen))
    assert r.json()["total"] == 0

    r = client.get("/api/kitchen/orders?state=placed", **_auth(kitchen))
    assert r.json()["total"] == 1


@pytest.mark.django_db
def test_kitchen_orders_invalid_state(client):
    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/orders?state=bogus", **_auth(kitchen))
    assert r.status_code == 400


# --- /api/kitchen/availability (GET) ---


@pytest.mark.django_db
def test_availability_requires_kitchen_role(client):
    customer = UserFactory(role="customer")
    r = client.get("/api/kitchen/availability", **_auth(customer))
    assert r.status_code == 403


@pytest.mark.django_db
def test_availability_list(client):
    MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/availability?meal_window=lunch", **_auth(kitchen))
    assert r.status_code == 200
    body = r.json()
    assert body["meal_window"] == "lunch"
    assert any(item["name"] == "Jollof" for item in body["items"])


@pytest.mark.django_db
def test_availability_inference(client):
    item = MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    rice = IngredientFactory(current_stock_qty=0)
    recipe = RecipeFactory(menu_item=item)
    RecipeLineFactory(recipe=recipe, ingredient=rice, qty_per_portion=100)

    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/availability?meal_window=lunch", **_auth(kitchen))
    body = r.json()
    jollof = next(x for x in body["items"] if x["name"] == "Jollof")
    assert jollof["suggested_state"] == "sold_out"
    assert jollof["max_portions"] == 0


@pytest.mark.django_db
def test_availability_invalid_window(client):
    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/availability?meal_window=brunch", **_auth(kitchen))
    assert r.status_code == 400


# --- /api/kitchen/availability (PUT) ---


@pytest.mark.django_db
def test_availability_set_creates_rows(client):
    item = MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    kitchen = _make_kitchen()
    r = client.put(
        "/api/kitchen/availability",
        data={
            "date": "2026-12-06",
            "meal_window": "lunch",
            "items": [
                {"menu_item_id": item.id, "state": "sold_out", "note": "ran out"}
            ],
        },
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["updated"] == 1

    row = MenuItemAvailability.objects.get(
        menu_item=item, date=date(2026, 12, 6), meal_window="lunch"
    )
    assert row.state == "sold_out"
    assert row.set_by_id == kitchen.id
    assert row.note == "ran out"


@pytest.mark.django_db
def test_availability_set_upserts(client):
    item = MenuItemFactory()
    kitchen = _make_kitchen()
    MenuItemAvailabilityFactory(
        menu_item=item,
        date=date(2026, 12, 6),
        meal_window="lunch",
        state="available",
    )
    r = client.put(
        "/api/kitchen/availability",
        data={
            "date": "2026-12-06",
            "meal_window": "lunch",
            "items": [{"menu_item_id": item.id, "state": "sold_out"}],
        },
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    row = MenuItemAvailability.objects.get(
        menu_item=item, date=date(2026, 12, 6), meal_window="lunch"
    )
    assert row.state == "sold_out"


@pytest.mark.django_db
def test_availability_set_invalid_state(client):
    item = MenuItemFactory()
    kitchen = _make_kitchen()
    r = client.put(
        "/api/kitchen/availability",
        data={
            "date": "2026-12-06",
            "meal_window": "lunch",
            "items": [{"menu_item_id": item.id, "state": "wrong"}],
        },
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_availability_set_empty_items(client):
    kitchen = _make_kitchen()
    r = client.put(
        "/api/kitchen/availability",
        data={"date": "2026-12-06", "meal_window": "lunch", "items": []},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400


# --- /api/kitchen/ingredients ---


@pytest.mark.django_db
def test_ingredients_requires_kitchen_role(client):
    customer = UserFactory(role="customer")
    r = client.get("/api/kitchen/ingredients", **_auth(customer))
    assert r.status_code == 403


@pytest.mark.django_db
def test_ingredients_lists_active(client):
    IngredientFactory(name="Rice", current_stock_qty=5000, par_level_qty=1000)
    IngredientFactory(name="Inactive", is_active=False)
    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/ingredients", **_auth(kitchen))
    assert r.status_code == 200
    names = [i["name"] for i in r.json()]
    assert "Rice" in names
    assert "Inactive" not in names


@pytest.mark.django_db
def test_ingredients_low_stock_only(client):
    IngredientFactory(name="Full", current_stock_qty=5000, par_level_qty=1000)
    IngredientFactory(name="Low", current_stock_qty=100, par_level_qty=1000)
    kitchen = _make_kitchen()
    r = client.get(
        "/api/kitchen/ingredients?low_stock_only=true", **_auth(kitchen)
    )
    names = [i["name"] for i in r.json()]
    assert "Low" in names
    assert "Full" not in names


# --- /api/kitchen/finance/ledger ---


@pytest.mark.django_db
def test_ledger_requires_owner(client):
    manager = _make_manager()
    r = client.get("/api/kitchen/finance/ledger", **_auth(manager))
    assert r.status_code == 403

    kitchen = _make_kitchen()
    r = client.get("/api/kitchen/finance/ledger", **_auth(kitchen))
    assert r.status_code == 403


@pytest.mark.django_db
def test_ledger_owner_access_empty(client):
    owner = _make_owner()
    r = client.get("/api/kitchen/finance/ledger", **_auth(owner))
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0


@pytest.mark.django_db
def test_ledger_returns_transactions(client):
    customer = UserFactory(role="customer")
    grant_cash(customer, 500_000, source_ref="paystack:1")
    owner = _make_owner()
    today = timezone.localdate().isoformat()
    r = client.get(
        f"/api/kitchen/finance/ledger?from_date={today}&to_date={today}",
        **_auth(owner),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 1
    assert any(item["kind"] == "grant" for item in body["items"])


@pytest.mark.django_db
def test_ledger_filter_by_kind(client):
    customer = UserFactory(role="customer")
    grant_cash(customer, 500_000, source_ref="paystack:1")
    owner = _make_owner()
    today = timezone.localdate().isoformat()
    r = client.get(
        f"/api/kitchen/finance/ledger?from_date={today}&to_date={today}&kind=grant",
        **_auth(owner),
    )
    body = r.json()
    for item in body["items"]:
        assert item["kind"] == "grant"


@pytest.mark.django_db
def test_ledger_invalid_dates(client):
    owner = _make_owner()
    r = client.get(
        "/api/kitchen/finance/ledger?from_date=2026-12-10&to_date=2026-12-01",
        **_auth(owner),
    )
    assert r.status_code == 400