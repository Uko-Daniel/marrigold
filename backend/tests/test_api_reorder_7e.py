"""Tests for POST /api/orders/{public_id}/reorder-cart (Stage 7.5)."""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.chopsmart.models import MenuItemAvailability
from apps.chopsmart.services.coins import grant_cash
from apps.core.enums import PaymentMethod
from apps.orders.services.place_order import place_order
from apps.users.auth import issue_token

from tests.factories import (
    AddressFactory,
    AddonItemFactory,
    MenuItemFactory,
    UserFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _setup_order_with_lines():
    """Funded user + address + a placed order with 2 lines + 1 addon."""
    user = UserFactory()
    grant_cash(user, 5_000_000, source_ref=f"setup:{user.id}")
    address = AddressFactory(
        user=user, kind="off_campus", street="12 Road", is_default=True,
    )
    item_a = MenuItemFactory(base_price_kobo=300_000)
    item_b = MenuItemFactory(base_price_kobo=200_000)
    addon = AddonItemFactory(base_price_kobo=50_000)

    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[
            {"menu_item_id": item_a.id, "quantity": 2,
             "addons": [{"menu_item_id": addon.id, "quantity": 1}]},
            {"menu_item_id": item_b.id, "quantity": 1, "addons": []},
        ],
        idempotency_key="reorder-source",
        payment_method=PaymentMethod.WALLET,
    )
    return user, order, item_a, item_b, addon


# =========================================================================
# Happy path
# =========================================================================


@pytest.mark.django_db
def test_reorder_happy_path(client):
    user, order, item_a, item_b, addon = _setup_order_with_lines()

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    body = r.json()

    assert body["source_order_public_id"] == str(order.public_id)
    assert body["source_meal_window"] == "lunch"
    assert body["source_delivery_method"] == "self_pickup"
    assert body["source_pricing_basis"] == "coin"
    assert body["can_reorder"] is True
    assert body["available_line_count"] == 2
    assert body["unavailable_line_count"] == 0

    # Both lines in cart payload
    assert len(body["cart_payload"]["lines"]) == 2
    line_a = next(
        l for l in body["cart_payload"]["lines"]
        if l["menu_item_id"] == item_a.id
    )
    assert line_a["quantity"] == 2
    assert len(line_a["addons"]) == 1
    assert line_a["addons"][0]["menu_item_id"] == addon.id


@pytest.mark.django_db
def test_reorder_preserves_addons(client):
    user, order, _, _, addon = _setup_order_with_lines()

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    body = r.json()
    line_with_addon = next(
        l for l in body["lines"] if l["addons"]
    )
    assert line_with_addon["addons"][0]["menu_item_id"] == addon.id
    assert line_with_addon["addons"][0]["quantity"] == 1
    assert line_with_addon["addons"][0]["available"] is True


# =========================================================================
# Current prices
# =========================================================================


@pytest.mark.django_db
def test_reorder_reflects_current_prices(client):
    user, order, item_a, _, _ = _setup_order_with_lines()

    # Bump price on item_a after the source order
    item_a.base_price_kobo = 350_000
    item_a.save(update_fields=["base_price_kobo"])

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    body = r.json()
    line_a = next(
        l for l in body["lines"] if l["menu_item_id"] == item_a.id
    )
    assert line_a["current_unit_price_kobo"] == 350_000
    assert line_a["current_line_total_kobo"] == 700_000  # 2 × 350k


# =========================================================================
# Availability filters
# =========================================================================


@pytest.mark.django_db
def test_reorder_excludes_archived_items(client):
    user, order, item_a, _, _ = _setup_order_with_lines()
    item_a.is_archived = True
    item_a.save(update_fields=["is_archived"])

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    body = r.json()

    assert body["available_line_count"] == 1
    assert body["unavailable_line_count"] == 1
    assert body["can_reorder"] is True

    # Archived item excluded from cart payload
    cart_item_ids = [l["menu_item_id"] for l in body["cart_payload"]["lines"]]
    assert item_a.id not in cart_item_ids

    # But reported in lines with reason
    archived_line = next(
        l for l in body["lines"] if l["menu_item_id"] == item_a.id
    )
    assert archived_line["available"] is False
    assert "archived" in archived_line["unavailable_reason"].lower()


@pytest.mark.django_db
def test_reorder_excludes_sold_out_items(client):
    user, order, item_a, _, _ = _setup_order_with_lines()
    today = timezone.localdate()
    MenuItemAvailability.objects.create(
        menu_item=item_a, date=today, meal_window="lunch",
        state="sold_out",
    )

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    body = r.json()

    line_a = next(
        l for l in body["lines"] if l["menu_item_id"] == item_a.id
    )
    assert line_a["available"] is False
    assert "sold_out" in line_a["unavailable_reason"]


@pytest.mark.django_db
def test_reorder_all_unavailable_returns_empty_cart(client):
    user, order, item_a, item_b, addon = _setup_order_with_lines()
    for item in (item_a, item_b, addon):
        item.is_archived = True
        item.save(update_fields=["is_archived"])

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    body = r.json()
    assert body["can_reorder"] is False
    assert body["available_line_count"] == 0
    assert body["unavailable_line_count"] == 2
    assert body["cart_payload"]["lines"] == []


@pytest.mark.django_db
def test_reorder_unavailable_addon_blocks_line(client):
    """Line is unusable if any addon is unavailable — partial addon lists
    would change the customer's intended order silently."""
    user, order, _, _, addon = _setup_order_with_lines()
    addon.is_archived = True
    addon.save(update_fields=["is_archived"])

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    body = r.json()

    # Only the non-addon line is usable now
    assert body["available_line_count"] == 1

    line_with_addon = next(l for l in body["lines"] if l["addons"])
    assert line_with_addon["available"] is False
    assert "addon" in line_with_addon["unavailable_reason"].lower()


# =========================================================================
# Access control
# =========================================================================


@pytest.mark.django_db
def test_reorder_requires_auth(client):
    user, order, _, _, _ = _setup_order_with_lines()

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
    )
    assert r.status_code == 401


@pytest.mark.django_db
def test_reorder_other_users_order_returns_404(client):
    owner, order, _, _, _ = _setup_order_with_lines()
    other = UserFactory()

    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(other),
    )
    assert r.status_code == 404


@pytest.mark.django_db
def test_reorder_bad_uuid_returns_404(client):
    user = UserFactory()

    r = client.post(
        "/api/orders/not-a-uuid/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 404


# =========================================================================
# Date override
# =========================================================================


@pytest.mark.django_db
def test_reorder_checks_availability_for_supplied_date(client):
    user, order, item_a, _, _ = _setup_order_with_lines()
    tomorrow = timezone.localdate() + timedelta(days=1)
    MenuItemAvailability.objects.create(
        menu_item=item_a, date=tomorrow, meal_window="lunch",
        state="sold_out",
    )

    # Today: item still available
    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart",
        content_type="application/json",
        **_auth(user),
    )
    line_a_today = next(
        l for l in r.json()["lines"] if l["menu_item_id"] == item_a.id
    )
    assert line_a_today["available"] is True

    # Tomorrow: item flagged sold out
    r = client.post(
        f"/api/orders/{order.public_id}/reorder-cart?date={tomorrow.isoformat()}",
        content_type="application/json",
        **_auth(user),
    )
    line_a_tomorrow = next(
        l for l in r.json()["lines"] if l["menu_item_id"] == item_a.id
    )
    assert line_a_tomorrow["available"] is False