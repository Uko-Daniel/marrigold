"""Tests for cancel, batch lifecycle, and per-order start."""
from __future__ import annotations

from datetime import time

import pytest
from django.utils import timezone

from apps.chopsmart.models import Batch, CoinReservation
from apps.chopsmart.services.coins import (
    grant_cash,
    reserve,
)
from apps.core.enums import OrderState, ReservationState
from apps.orders.models import Order
from apps.orders.services.batches import (
    compute_aggregate,
    mark_batch_dispatched,
    mark_batch_ready,
    start_batch,
    start_order,
)
from apps.orders.services.cancel_order import cancel_order
from apps.orders.services.exceptions import (
    BatchEmpty,
    BatchStateError,
    CannotCancel,
)
from apps.orders.services.place_order import place_order
from apps.users.auth import issue_token

from tests.factories import (
    AddonItemFactory,
    AddressFactory,
    MenuItemFactory,
    OrderFactory,
    UserFactory,
    ZoneFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _make_placed_campus_order(user, qty=1):
    """Helper: place a campus_batch order end-to-end."""
    grant_cash(user, 5_000_000, source_ref=f"paystack:{user.id}")
    zone = ZoneFactory(
        name=f"Z-{user.id}",
        cutoff_lunch=time(23, 59),
        fee_kobo=0,
    )
    address = AddressFactory(user=user, kind="campus", zone=zone)
    item = MenuItemFactory(base_price_kobo=100_000)
    return place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="campus_batch",
        lines_data=[{"menu_item_id": item.id, "quantity": qty, "addons": []}],
        idempotency_key=f"idem-{user.id}-{qty}",
    )


# --- Cancel ---


@pytest.mark.django_db
def test_cancel_placed_order():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)

    cancelled = cancel_order(order, reason="changed mind")
    assert cancelled.state == OrderState.CANCELLED
    assert cancelled.cancelled_at is not None
    assert "changed mind" in cancelled.cancellation_reason


@pytest.mark.django_db
def test_cancel_voids_reservation():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    reservation = CoinReservation.objects.get(
        ref=f"order:{order.idempotency_key}"
    )
    assert reservation.state == ReservationState.ACTIVE

    cancel_order(order)

    reservation.refresh_from_db()
    assert reservation.state == ReservationState.VOIDED


@pytest.mark.django_db
def test_cancel_idempotent():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    c1 = cancel_order(order)
    c2 = cancel_order(order)
    assert c1.pk == c2.pk
    assert c1.state == OrderState.CANCELLED


@pytest.mark.django_db
def test_cancel_preparing_order_fails():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    start_batch(order.batch)
    order.refresh_from_db()
    assert order.state == OrderState.PREPARING
    with pytest.raises(CannotCancel):
        cancel_order(order)


# --- Batch lifecycle ---


@pytest.mark.django_db
def test_start_batch_captures_coins():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    initial_wallet = order.customer.coin_wallet
    initial_wallet.refresh_from_db()
    cash_before = initial_wallet.cash_balance_kobo

    start_batch(order.batch)

    order.refresh_from_db()
    assert order.state == OrderState.PREPARING
    initial_wallet.refresh_from_db()
    # 100k kobo was spent
    assert initial_wallet.cash_balance_kobo == cash_before - 100_000


@pytest.mark.django_db
def test_start_batch_cancels_orders_with_expired_reservations():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    # Force expiry of the reservation
    CoinReservation.objects.filter(
        wallet__user=user,
        ref=f"order:{order.idempotency_key}",
    ).update(expires_at=timezone.now() - timezone.timedelta(seconds=1))

    with pytest.raises(BatchEmpty):
        start_batch(order.batch)

    order.refresh_from_db()
    assert order.state == OrderState.CANCELLED


@pytest.mark.django_db
def test_start_batch_rejects_non_pending():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    start_batch(order.batch)
    with pytest.raises(BatchStateError):
        start_batch(order.batch)


@pytest.mark.django_db
def test_mark_batch_ready():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    start_batch(order.batch)
    batch = mark_batch_ready(order.batch)
    assert batch.state == "ready"
    order.refresh_from_db()
    assert order.state == OrderState.READY


@pytest.mark.django_db
def test_mark_batch_dispatched():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    start_batch(order.batch)
    mark_batch_ready(order.batch)
    batch = mark_batch_dispatched(order.batch)
    assert batch.state == "dispatched"
    order.refresh_from_db()
    assert order.state == OrderState.DISPATCHED


@pytest.mark.django_db
def test_mark_batch_ready_rejects_pending():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    with pytest.raises(BatchStateError):
        mark_batch_ready(order.batch)


# --- Per-order start (non-batch) ---


@pytest.mark.django_db
def test_start_order_self_pickup():
    user = UserFactory(role="customer")
    grant_cash(user, 1_000_000, source_ref="paystack:1")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=200_000)
    order = place_order(
        user=user,
        address_id=address.id,
        meal_window="lunch",
        delivery_method="self_pickup",
        lines_data=[{"menu_item_id": item.id, "quantity": 1, "addons": []}],
        idempotency_key="sp-1",
    )

    started = start_order(order)
    assert started.state == OrderState.PREPARING


@pytest.mark.django_db
def test_start_order_rejects_batched_order():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    with pytest.raises(BatchStateError):
        start_order(order)


# --- Aggregate ---


@pytest.mark.django_db
def test_aggregate_empty_batch():
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    # Cancel the only order
    cancel_order(order)
    agg = compute_aggregate(order.batch)
    assert agg["order_count"] == 0
    assert agg["bases"] == []


@pytest.mark.django_db
def test_aggregate_multiple_orders():
    user_a = UserFactory(role="customer")
    user_b = UserFactory(role="customer")
    zone = ZoneFactory(name="Shared", cutoff_lunch=time(23, 59), fee_kobo=0)

    grant_cash(user_a, 1_000_000, source_ref="pa")
    grant_cash(user_b, 1_000_000, source_ref="pb")
    addr_a = AddressFactory(user=user_a, kind="campus", zone=zone)
    addr_b = AddressFactory(user=user_b, kind="campus", zone=zone)

    jollof = MenuItemFactory(name="Jollof", base_price_kobo=100_000)
    beef = AddonItemFactory(name="Beef", base_price_kobo=80_000)

    place_order(
        user=user_a, address_id=addr_a.id, meal_window="lunch",
        delivery_method="campus_batch",
        lines_data=[{
            "menu_item_id": jollof.id, "quantity": 3,
            "addons": [{"menu_item_id": beef.id, "quantity": 2}],
        }],
        idempotency_key="a-1",
    )
    place_order(
        user=user_b, address_id=addr_b.id, meal_window="lunch",
        delivery_method="campus_batch",
        lines_data=[{
            "menu_item_id": jollof.id, "quantity": 2,
            "addons": [{"menu_item_id": beef.id, "quantity": 1}],
        }],
        idempotency_key="b-1",
    )

    batch = Batch.objects.get(zone=zone, meal_window="lunch")
    agg = compute_aggregate(batch)

    assert agg["order_count"] == 2
    jollof_agg = next(b for b in agg["bases"] if b["name"] == "Jollof")
    assert jollof_agg["total_quantity"] == 5  # 3 + 2
    beef_agg = next(a for a in agg["addons"] if a["name"] == "Beef")
    assert beef_agg["total_quantity"] == 3  # 2 + 1


# --- API: cancel + status ---


@pytest.mark.django_db
def test_api_cancel_placed_order(client):
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)

    r = client.post(
        f"/api/orders/{order.public_id}/cancel",
        data={"reason": "changed mind"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    assert r.json()["state"] == "cancelled"


@pytest.mark.django_db
def test_api_cancel_other_customers_order_404(client):
    user_a = UserFactory(role="customer")
    user_b = UserFactory(role="customer")
    order = _make_placed_campus_order(user_b)

    r = client.post(
        f"/api/orders/{order.public_id}/cancel",
        data={},
        content_type="application/json",
        **_auth(user_a),
    )
    assert r.status_code == 404


@pytest.mark.django_db
def test_api_status_returns_state(client):
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)

    r = client.get(f"/api/orders/{order.public_id}/status", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "placed"
    assert body["cancellable"] is True


@pytest.mark.django_db
def test_api_status_not_cancellable_when_preparing(client):
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    start_batch(order.batch)

    r = client.get(f"/api/orders/{order.public_id}/status", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "preparing"
    assert body["cancellable"] is False


# --- API: kitchen batch + per-order ---


@pytest.mark.django_db
def test_api_kitchen_requires_role(client):
    customer = UserFactory(role="customer")
    r = client.get("/api/kitchen/batches", **_auth(customer))
    assert r.status_code == 403


@pytest.mark.django_db
def test_api_kitchen_list_batches(client):
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    kitchen = UserFactory(role="kitchen")

    r = client.get("/api/kitchen/batches", **_auth(kitchen))
    assert r.status_code == 200
    assert len(r.json()) >= 1


@pytest.mark.django_db
def test_api_kitchen_aggregate(client):
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user, qty=3)
    kitchen = UserFactory(role="kitchen")

    r = client.get(
        f"/api/kitchen/batches/{order.batch_id}/aggregate",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["order_count"] == 1
    assert any(b["total_quantity"] == 3 for b in body["bases"])


@pytest.mark.django_db
def test_api_kitchen_started_captures(client):
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    kitchen = UserFactory(role="kitchen")

    r = client.post(
        f"/api/kitchen/batches/{order.batch_id}/started",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["state"] == "cooking"


@pytest.mark.django_db
def test_api_kitchen_full_lifecycle(client):
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)
    kitchen = UserFactory(role="kitchen")

    r1 = client.post(
        f"/api/kitchen/batches/{order.batch_id}/started", **_auth(kitchen)
    )
    r2 = client.post(
        f"/api/kitchen/batches/{order.batch_id}/ready", **_auth(kitchen)
    )
    r3 = client.post(
        f"/api/kitchen/batches/{order.batch_id}/dispatched", **_auth(kitchen)
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 200
    assert r3.json()["state"] == "dispatched"
    
@pytest.mark.django_db
def test_start_batch_voids_expired_reservation():
    """When a reservation is expired at batch-start, it must be voided
    (coins released immediately) and the order cancelled."""
    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)

    # Force expiry of the reservation (state stays ACTIVE, sweep not run)
    CoinReservation.objects.filter(
        wallet__user=user,
        ref=f"order:{order.idempotency_key}",
    ).update(expires_at=timezone.now() - timezone.timedelta(seconds=1))

    with pytest.raises(BatchEmpty):
        start_batch(order.batch)

    order.refresh_from_db()
    assert order.state == OrderState.CANCELLED

    # Reservation must be voided, not left dangling
    reservation = CoinReservation.objects.get(
        wallet__user=user,
        ref=f"order:{order.idempotency_key}",
    )
    assert reservation.state == ReservationState.VOIDED


@pytest.mark.django_db
def test_capture_rejects_expired_reservation():
    """Direct test of the new capture() guard."""
    from apps.chopsmart.services.coins import capture as coins_capture
    from apps.chopsmart.services.exceptions import ReservationError

    user = UserFactory(role="customer")
    order = _make_placed_campus_order(user)

    reservation = CoinReservation.objects.get(
        wallet__user=user,
        ref=f"order:{order.idempotency_key}",
    )
    CoinReservation.objects.filter(pk=reservation.pk).update(
        expires_at=timezone.now() - timezone.timedelta(seconds=1)
    )
    reservation.refresh_from_db()

    with pytest.raises(ReservationError):
        coins_capture(reservation)