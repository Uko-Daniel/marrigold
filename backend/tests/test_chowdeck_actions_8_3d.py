"""Tests for accept/reject/ready actions on Chowdeck orders (Stage 8.3d)."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.chowdeck.client import get_client, reset_stub_for_tests
from apps.chowdeck.exceptions import ChowdeckAuthError, ChowdeckError
from apps.core.enums import OrderState
from apps.orders.models import Order
from apps.users.auth import issue_token

from tests.factories import (
    ChowdeckOrderFactory,
    OrderFactory,
    UserFactory,
)


@pytest.fixture(autouse=True)
def _reset_stub():
    reset_stub_for_tests()
    yield
    reset_stub_for_tests()


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _kitchen():
    return UserFactory(role="kitchen")


# =========================================================================
# accept
# =========================================================================


@pytest.mark.django_db
def test_accept_happy_path(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/accept",
        data={"preparation_duration": 25},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == OrderState.PREPARING
    assert body["source"] == "chowdeck"
    assert body["started_at"] is not None

    order.refresh_from_db()
    assert order.state == OrderState.PREPARING
    assert order.started_at is not None
    assert order.accepted_at is not None

    # Stub recorded the call with correct args
    stub = get_client()
    assert any(
        c["method"] == "accept"
        and c["reference"] == order.external_ref
        and c["preparation_duration"] == 25
        for c in stub.calls
    )


@pytest.mark.django_db
def test_accept_default_preparation_duration(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/accept",
        data={},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    stub = get_client()
    accept_calls = [c for c in stub.calls if c["method"] == "accept"]
    assert accept_calls[0]["preparation_duration"] == 20


@pytest.mark.django_db
def test_accept_rejects_native_order(client):
    order = OrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/accept",
        data={"preparation_duration": 20},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400
    assert "marketplace" in r.json()["detail"].lower()


@pytest.mark.django_db
def test_accept_rejects_wrong_state(client):
    order = ChowdeckOrderFactory(state=OrderState.PREPARING)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/accept",
        data={"preparation_duration": 20},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400
    assert "state" in r.json()["detail"].lower()


@pytest.mark.django_db
def test_accept_api_failure_returns_400_state_unchanged(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    with patch("apps.chowdeck.actions.get_client") as mock_client:
        mock_client.return_value.accept_order.side_effect = ChowdeckAuthError(
            "invalid key"
        )
        r = client.post(
            f"/api/kitchen/orders/{order.public_id}/accept",
            data={"preparation_duration": 20},
            content_type="application/json",
            **_auth(kitchen),
        )

    assert r.status_code == 400
    order.refresh_from_db()
    assert order.state == OrderState.PLACED  # unchanged


@pytest.mark.django_db
def test_accept_requires_auth(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/accept",
        data={"preparation_duration": 20},
        content_type="application/json",
    )
    assert r.status_code == 401


@pytest.mark.django_db
def test_accept_rejects_customer_role(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    customer = UserFactory(role="customer")
    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/accept",
        data={"preparation_duration": 20},
        content_type="application/json",
        **_auth(customer),
    )
    assert r.status_code == 403


# =========================================================================
# reject
# =========================================================================


@pytest.mark.django_db
def test_reject_happy_path(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "out of stock"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["state"] == OrderState.CANCELLED

    order.refresh_from_db()
    assert order.state == OrderState.CANCELLED
    assert order.cancelled_at is not None
    assert "out of stock" in order.cancellation_reason


@pytest.mark.django_db
def test_reject_from_preparing(client):
    """Chef can reject an already-accepted order."""
    order = ChowdeckOrderFactory(state=OrderState.PREPARING)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "kitchen closed early"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    order.refresh_from_db()
    assert order.state == OrderState.CANCELLED


@pytest.mark.django_db
def test_reject_rejects_native_order(client):
    order = OrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "whatever"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400
    assert "marketplace" in r.json()["detail"].lower()


@pytest.mark.django_db
def test_reject_rejects_empty_reason(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "   "},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_reject_rejects_wrong_state(client):
    order = ChowdeckOrderFactory(state=OrderState.READY)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/reject",
        data={"reason": "too late"},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_reject_api_failure_returns_400_state_unchanged(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    with patch("apps.chowdeck.actions.get_client") as mock_client:
        mock_client.return_value.reject_order.side_effect = ChowdeckError(
            "network down"
        )
        r = client.post(
            f"/api/kitchen/orders/{order.public_id}/reject",
            data={"reason": "out of stock"},
            content_type="application/json",
            **_auth(kitchen),
        )

    assert r.status_code == 400
    order.refresh_from_db()
    assert order.state == OrderState.PLACED


# =========================================================================
# ready
# =========================================================================


@pytest.mark.django_db
def test_ready_happy_path_chowdeck(client):
    order = ChowdeckOrderFactory(state=OrderState.PREPARING)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/ready",
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["state"] == OrderState.READY

    order.refresh_from_db()
    assert order.state == OrderState.READY
    assert order.ready_at is not None

    stub = get_client()
    assert any(
        c["method"] == "ready" and c["reference"] == order.external_ref
        for c in stub.calls
    )


@pytest.mark.django_db
def test_ready_happy_path_native(client):
    """Native orders can also go through /ready — fills the single-order gap."""
    order = OrderFactory(state=OrderState.PREPARING)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/ready",
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    order.refresh_from_db()
    assert order.state == OrderState.READY

    # No Chowdeck API call made for native orders
    stub = get_client()
    assert not any(c["method"] == "ready" for c in stub.calls)


@pytest.mark.django_db
def test_ready_rejects_wrong_state(client):
    order = ChowdeckOrderFactory(state=OrderState.PLACED)
    kitchen = _kitchen()

    r = client.post(
        f"/api/kitchen/orders/{order.public_id}/ready",
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_ready_api_failure_returns_400_state_unchanged(client):
    order = ChowdeckOrderFactory(state=OrderState.PREPARING)
    kitchen = _kitchen()

    with patch("apps.chowdeck.actions.get_client") as mock_client:
        mock_client.return_value.mark_ready.side_effect = ChowdeckError(
            "boom"
        )
        r = client.post(
            f"/api/kitchen/orders/{order.public_id}/ready",
            content_type="application/json",
            **_auth(kitchen),
        )

    assert r.status_code == 400
    order.refresh_from_db()
    assert order.state == OrderState.PREPARING