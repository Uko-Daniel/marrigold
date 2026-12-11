"""Tests for chef-initiated rejection of native orders (Stage 10.1)."""
from __future__ import annotations

import pytest

from apps.chopsmart.services.coins import (
    get_or_create_wallet,
    grant_cash,
)
from apps.core.enums import OrderState
from apps.notifications.models import Notification
from apps.orders.services.batches import start_order
from apps.orders.services.place_order import place_order
from apps.users.auth import issue_token

from tests.factories import (
    AddressFactory,
    MenuItemFactory,
    OrderFactory,
    UserFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _kitchen():
    return UserFactory(role="kitchen")


def _setup_wallet_order(*, amount_kobo=100_000):
    """Funded user + address + placed wallet order."""
    user = UserFactory()
    grant_cash(user, 500_000, source_ref=f"setup:{user.id}")
    address = AddressFactory(
        user=user, kind="off_campus", street="12 Road", is_default=True,
    )
    item = MenuItemFactory(base_price_kobo=amount_kobo)
    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[
            {"menu_item_id": item.id, "quantity": 1, "addons": []}
        ],
        idempotency_key=f"reject-test-{user.id}",
        payment_method="wallet",
    )
    return user, order


# =========================================================================
# Reject at PLACED — voids reservation
# =========================================================================


@pytest.mark.django_db
def test_reject_native_at_placed_voids_reservation(client):
    user, order = _setup_wallet_order()
    assert order.state == OrderState.PLACED

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 500_000
    assert wallet.reserved_kobo == 100_000

    kitchen = _kitchen()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "out of jollof"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200

    order.refresh_from_db()
    wallet.refresh_from_db()
    assert order.state == OrderState.CANCELLED
    assert "kitchen rejected: out of jollof" in order.cancellation_reason
    assert wallet.reserved_kobo == 0
    assert wallet.cash_balance_kobo == 500_000  # untouched — void, not refund

@pytest.mark.django_db
def test_reject_native_at_placed_fires_cancelled_notification(
    client, django_capture_on_commit_callbacks
):
    user, order = _setup_wallet_order()
    kitchen = _kitchen()

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            f"/api/kitchen/orders/{order.public_id}/reject",
            data={"reason": "test"},
            content_type="application/json",
            **_auth(kitchen),
        )
    assert r.status_code == 200
    assert Notification.objects.filter(
        user=user, kind="order_cancelled",
    ).exists()


# =========================================================================
# Reject at PREPARING — refunds captured coins as new cash lot
# =========================================================================


@pytest.mark.django_db
def test_reject_native_at_preparing_refunds_wallet(client):
    user, order = _setup_wallet_order()
    # Transition to PREPARING — captures the reservation
    start_order(order)
    order.refresh_from_db()
    assert order.state == OrderState.PREPARING

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    # Coins captured: cash_balance dropped, reserved zero
    assert wallet.cash_balance_kobo == 400_000
    assert wallet.reserved_kobo == 0

    kitchen = _kitchen()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "burner broke"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200

    order.refresh_from_db()
    wallet.refresh_from_db()
    assert order.state == OrderState.CANCELLED
    assert "kitchen rejected: burner broke" in order.cancellation_reason
    # Coins refunded as fresh cash lot
    assert wallet.cash_balance_kobo == 500_000
    assert wallet.reserved_kobo == 0


@pytest.mark.django_db
def test_reject_native_at_preparing_creates_new_cash_lot(client):
    user, order = _setup_wallet_order()
    start_order(order)

    kitchen = _kitchen()
    client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "test"},
        content_type="application/json",
        **_auth(kitchen),
    )

    from apps.chopsmart.models import CoinLot
    # Original lot for the order is still there (fully spent), plus a new
    # refund lot with 100k remaining.
    refund_lots = CoinLot.objects.filter(
        wallet__user=user,
        source_ref=f"reject:{order.idempotency_key}",
    )
    assert refund_lots.count() == 1
    lot = refund_lots.first()
    assert lot.kind == "cash"
    assert lot.granted_kobo == 100_000
    assert lot.remaining_kobo == 100_000


@pytest.mark.django_db
def test_reject_native_at_preparing_idempotent(client):
    """Double reject — refund runs once, no double-credit."""
    user, order = _setup_wallet_order()
    start_order(order)
    kitchen = _kitchen()

    r1 = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "first"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r1.status_code == 200

    r2 = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "second"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r2.status_code == 200  # idempotent return, not an error

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 500_000  # refunded once, not twice
    # Cancellation reason from FIRST reject preserved
    order.refresh_from_db()
    assert "first" in order.cancellation_reason


# =========================================================================
# Meal plan orders — rejected with clear error
# =========================================================================


@pytest.mark.django_db
def test_reject_native_at_preparing_meal_plan_returns_400(client):
    """Meal plan orders need cancel-plan flow, not chef reject."""
    order = OrderFactory(
        state=OrderState.PREPARING,
        source="marrigold",
        payment_method="meal_plan",
        pricing_basis="coin",
    )
    kitchen = _kitchen()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "test"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400
    assert "meal plan" in r.json()["detail"].lower()
    order.refresh_from_db()
    assert order.state == OrderState.PREPARING  # unchanged


# =========================================================================
# Guards
# =========================================================================


@pytest.mark.django_db
def test_reject_native_rejects_ready_state(client):
    order = OrderFactory(state=OrderState.READY)
    kitchen = _kitchen()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "too late"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400
    assert "placed" in r.json()["detail"].lower() or "preparing" in r.json()["detail"].lower()


@pytest.mark.django_db
def test_reject_native_rejects_delivered_state(client):
    order = OrderFactory(state=OrderState.DELIVERED)
    kitchen = _kitchen()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "too late"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_reject_native_rejects_empty_reason(client):
    user, order = _setup_wallet_order()
    kitchen = _kitchen()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "   "},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400
    assert "reason" in r.json()["detail"].lower()


@pytest.mark.django_db
def test_reject_native_rejects_chowdeck_order(client):
    """Chowdeck orders must go through the marketplace reject path."""
    from tests.factories import ChowdeckOrderFactory
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "test"},
        content_type="application/json",
        **_auth(kitchen),
    )
    # Endpoint dispatches by source — Chowdeck path calls the marketplace.
    # With empty CHOWDECK_API_KEY it's a stub, so it succeeds.
    assert r.status_code == 200


@pytest.mark.django_db
def test_reject_native_requires_kitchen_role(client):
    user, order = _setup_wallet_order()
    customer = UserFactory(role="customer")
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "test"},
        content_type="application/json",
        **_auth(customer),
    )
    assert r.status_code == 403


@pytest.mark.django_db
def test_reject_native_requires_auth(client):
    user, order = _setup_wallet_order()
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "test"},
        content_type="application/json",
    )
    assert r.status_code == 401