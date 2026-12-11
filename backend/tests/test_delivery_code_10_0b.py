"""Tests for delivery code + delivered transition (Stage 10.0b)."""
from __future__ import annotations

import pytest
from django.test import override_settings
from ninja.errors import HttpError

from apps.chopsmart.services.coins import grant_cash
from apps.core.enums import OrderState
from apps.notifications.models import Notification
from apps.orders.services.batches import (
    derive_delivery_code,
    mark_order_delivered,
)
from apps.orders.services.exceptions import OrderError
from apps.users.auth import issue_token

from tests.factories import (
    ChowdeckOrderFactory,
    OrderFactory,
    UserFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _kitchen():
    return UserFactory(role="kitchen")


# =========================================================================
# derive_delivery_code
# =========================================================================


@pytest.mark.django_db
def test_derive_code_deterministic():
    order = OrderFactory()
    assert derive_delivery_code(order) == derive_delivery_code(order)


@pytest.mark.django_db
def test_derive_code_four_digits():
    order = OrderFactory()
    code = derive_delivery_code(order)
    assert len(code) == 4
    assert code.isdigit()


@pytest.mark.django_db
def test_derive_code_differs_per_order():
    a = OrderFactory()
    b = OrderFactory()
    # 4-digit space → collision ~0.01% across 2 orders. Acceptable.
    assert derive_delivery_code(a) != derive_delivery_code(b)


@pytest.mark.django_db
@override_settings(
    JWT_SECRET="different-secret-for-testing-min-32-chars-xyz"
)
def test_derive_code_changes_with_jwt_secret():
    order = OrderFactory()
    original = derive_delivery_code(order)
    with override_settings(
        JWT_SECRET="yet-another-secret-for-testing-32-chars-abc"
    ):
        different = derive_delivery_code(order)
    # Override to the original for clarity — but we compare original vs different
    # (both computed above and in the "different" context).
    # Since 4-digit space, small chance of collision. If it fails, tweak the secrets.
    assert original != different


# =========================================================================
# mark_order_delivered — code path
# =========================================================================


@pytest.mark.django_db
def test_deliver_with_correct_code_from_dispatched():
    order = OrderFactory(state=OrderState.DISPATCHED)
    code = derive_delivery_code(order)

    delivered = mark_order_delivered(order, code=code)

    assert delivered.state == OrderState.DELIVERED
    assert delivered.delivered_at is not None


@pytest.mark.django_db
def test_deliver_with_correct_code_from_ready():
    order = OrderFactory(state=OrderState.READY)
    code = derive_delivery_code(order)

    delivered = mark_order_delivered(order, code=code)
    assert delivered.state == OrderState.DELIVERED


@pytest.mark.django_db
def test_deliver_with_wrong_code_rejected():
    order = OrderFactory(state=OrderState.DISPATCHED)
    correct = derive_delivery_code(order)
    wrong = "0000" if correct != "0000" else "1111"

    with pytest.raises(OrderError, match="invalid delivery code"):
        mark_order_delivered(order, code=wrong)

    order.refresh_from_db()
    assert order.state == OrderState.DISPATCHED  # unchanged
    assert order.delivered_at is None


@pytest.mark.django_db
def test_deliver_rate_limit_after_5_wrong_attempts():
    """Rate-limit increment MUST survive wrong-code rejection."""
    order = OrderFactory(state=OrderState.DISPATCHED)
    correct = derive_delivery_code(order)
    wrong = "0000" if correct != "0000" else "1111"

    for _ in range(5):
        with pytest.raises(OrderError, match="invalid delivery code"):
            mark_order_delivered(order, code=wrong)

    # 6th attempt — even with correct code — blocked by rate limiter
    with pytest.raises(HttpError) as exc:
        mark_order_delivered(order, code=correct)
    assert exc.value.status_code == 429

    # Order still not delivered
    order.refresh_from_db()
    assert order.state == OrderState.DISPATCHED


@pytest.mark.django_db
def test_deliver_idempotent_on_already_delivered():
    order = OrderFactory(state=OrderState.DELIVERED)
    # No code, no override — but idempotent path returns before validation
    delivered = mark_order_delivered(order, code="0000")
    assert delivered.state == OrderState.DELIVERED


# =========================================================================
# mark_order_delivered — override path
# =========================================================================


@pytest.mark.django_db
def test_deliver_override_with_reason():
    order = OrderFactory(state=OrderState.DISPATCHED)

    delivered = mark_order_delivered(
        order, override_reason="customer phone unreachable",
    )

    assert delivered.state == OrderState.DELIVERED
    assert "Override delivery: customer phone unreachable" in delivered.notes


@pytest.mark.django_db
def test_deliver_override_empty_reason_rejected():
    order = OrderFactory(state=OrderState.DISPATCHED)
    with pytest.raises(OrderError, match="override_reason must be non-empty"):
        mark_order_delivered(order, override_reason="   ")


@pytest.mark.django_db
def test_deliver_requires_code_or_override():
    order = OrderFactory(state=OrderState.DISPATCHED)
    with pytest.raises(OrderError, match="either 'code' or 'override_reason'"):
        mark_order_delivered(order)


@pytest.mark.django_db
def test_deliver_rejects_both_code_and_override():
    order = OrderFactory(state=OrderState.DISPATCHED)
    code = derive_delivery_code(order)
    with pytest.raises(OrderError, match="provide only one"):
        mark_order_delivered(order, code=code, override_reason="oops")


# =========================================================================
# mark_order_delivered — guards
# =========================================================================


@pytest.mark.django_db
def test_deliver_rejects_chowdeck_order():
    order = ChowdeckOrderFactory(state=OrderState.DISPATCHED)
    with pytest.raises(OrderError, match="marketplace orders"):
        mark_order_delivered(order, override_reason="whatever")


@pytest.mark.django_db
def test_deliver_rejects_wrong_state():
    order = OrderFactory(state=OrderState.PLACED)
    with pytest.raises(OrderError, match="expected 'ready' or 'dispatched'"):
        mark_order_delivered(order, override_reason="too soon")


# =========================================================================
# Notification
# =========================================================================


@pytest.mark.django_db
def test_deliver_fires_order_delivered_notification(
    django_capture_on_commit_callbacks,
):
    order = OrderFactory(state=OrderState.DISPATCHED)
    code = derive_delivery_code(order)

    with django_capture_on_commit_callbacks(execute=True):
        mark_order_delivered(order, code=code)

    assert Notification.objects.filter(
        user=order.customer, kind="order_delivered",
    ).exists()


# =========================================================================
# Customer exposure of delivery_code
# =========================================================================


@pytest.mark.django_db
def test_delivery_code_exposed_when_dispatched(client):
    order = OrderFactory(state=OrderState.DISPATCHED)
    r = client.get(f"/api/orders/{order.public_id}", **_auth(order.customer))
    assert r.status_code == 200
    body = r.json()
    assert body["delivery_code"] == derive_delivery_code(order)


@pytest.mark.django_db
def test_delivery_code_exposed_when_ready(client):
    order = OrderFactory(state=OrderState.READY)
    r = client.get(f"/api/orders/{order.public_id}", **_auth(order.customer))
    body = r.json()
    assert body["delivery_code"] == derive_delivery_code(order)


@pytest.mark.django_db
def test_delivery_code_not_exposed_when_placed(client):
    order = OrderFactory(state=OrderState.PLACED)
    r = client.get(f"/api/orders/{order.public_id}", **_auth(order.customer))
    body = r.json()
    assert body["delivery_code"] is None


@pytest.mark.django_db
def test_delivery_code_not_exposed_when_cancelled(client):
    order = OrderFactory(state=OrderState.CANCELLED)
    r = client.get(f"/api/orders/{order.public_id}", **_auth(order.customer))
    body = r.json()
    assert body["delivery_code"] is None


# =========================================================================
# Endpoint
# =========================================================================


@pytest.mark.django_db
def test_endpoint_delivered_happy_path(client):
    order = OrderFactory(state=OrderState.DISPATCHED)
    code = derive_delivery_code(order)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/delivered",
        data={"code": code},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["state"] == OrderState.DELIVERED


@pytest.mark.django_db
def test_endpoint_delivered_requires_kitchen(client):
    order = OrderFactory(state=OrderState.DISPATCHED)
    code = derive_delivery_code(order)
    customer = UserFactory(role="customer")

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/delivered",
        data={"code": code},
        content_type="application/json",
        **_auth(customer),
    )
    assert r.status_code == 403


@pytest.mark.django_db
def test_endpoint_delivered_requires_auth(client):
    order = OrderFactory(state=OrderState.DISPATCHED)
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/delivered",
        data={"code": "1234"},
        content_type="application/json",
    )
    assert r.status_code == 401