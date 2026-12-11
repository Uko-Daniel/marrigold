"""Tests for the Chowdeck webhook receiver (Stage 8.3c)."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from django.test import override_settings

from apps.core.enums import OrderState
from apps.orders.models import Order, OrderLine
from apps.users.auth import issue_token

from tests.factories import UserFactory


_SECRET = "whsec_test_stage83c"


def _sign(body_bytes: bytes, secret: str = _SECRET) -> str:
    return hmac.new(secret.encode(), body_bytes, hashlib.sha256).hexdigest()


def _post_webhook(client, payload: dict, *, secret: str = _SECRET, signature: str | None = None):
    body = json.dumps(payload).encode()
    sig = signature if signature is not None else _sign(body, secret)
    return client.post(
        "/api/webhooks/chowdeck",
        data=body,
        content_type="application/json",
        HTTP_X_CHOWDECK_SIGNATURE=sig,
    )


def _payload(
    event="ORDER_CREATED", reference="ORD-TEST-1", status="received",
    total_price=250000, delivery_price=50000, items=None,
):
    return {
        "event": event,
        "data": {
            "reference": reference,
            "status": status,
            "total_price": total_price,
            "delivery_price": delivery_price,
            "items": items or [
                {"name": "Jollof Rice", "quantity": 2, "unit_price": 100000},
                {"name": "Grilled Chicken", "quantity": 1, "unit_price": 50000},
            ],
        },
    }


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# =========================================================================
# Signature / security
# =========================================================================


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_valid_signature_creates_order(client):
    r = _post_webhook(client, _payload())
    assert r.status_code == 200
    assert r.json()["status"] == "handled"
    assert Order.objects.filter(
        source="chowdeck", external_ref="ORD-TEST-1",
    ).exists()


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_invalid_signature_rejected_401(client):
    r = _post_webhook(client, _payload(), signature="deadbeef")
    assert r.status_code == 401
    assert not Order.objects.filter(external_ref="ORD-TEST-1").exists()


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_missing_signature_header_rejected(client):
    body = json.dumps(_payload()).encode()
    r = client.post(
        "/api/webhooks/chowdeck",
        data=body,
        content_type="application/json",
    )
    assert r.status_code == 401


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET="")
def test_missing_secret_fails_closed(client):
    r = _post_webhook(client, _payload(), secret="anything")
    assert r.status_code == 401


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_malformed_json_after_signature_ignored(client):
    body = b"not-json-at-all"
    sig = _sign(body)
    r = client.post(
        "/api/webhooks/chowdeck",
        data=body,
        content_type="application/json",
        HTTP_X_CHOWDECK_SIGNATURE=sig,
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"


# =========================================================================
# Order creation
# =========================================================================


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_order_created_sets_expected_fields(client):
    r = _post_webhook(client, _payload())
    assert r.status_code == 200

    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.source == "chowdeck"
    assert order.customer is None
    assert order.address is None
    assert order.payment_method == "chowdeck"
    assert order.delivery_method == "chowdeck"
    assert order.state == OrderState.PLACED
    assert order.total_kobo == 250_000
    assert order.delivery_fee_kobo == 50_000
    assert order.subtotal_kobo == 200_000
    assert order.instore_value_kobo == 250_000
    assert order.smart_discount_kobo == 0
    assert order.placed_at is not None
    assert order.idempotency_key == "chowdeck:ORD-TEST-1"
    assert order.external_payload["event"] == "ORDER_CREATED"


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_order_created_snapshots_lines(client):
    _post_webhook(client, _payload())
    order = Order.objects.get(external_ref="ORD-TEST-1")
    lines = list(order.lines.order_by("id"))
    assert len(lines) == 2

    jollof = lines[0]
    assert jollof.menu_item is None
    assert jollof.menu_item_name_snapshot == "Jollof Rice"
    assert jollof.quantity == 2
    assert jollof.unit_price_kobo_snapshot == 100_000
    assert jollof.line_total_kobo == 200_000

    chicken = lines[1]
    assert chicken.menu_item_name_snapshot == "Grilled Chicken"
    assert chicken.quantity == 1
    assert chicken.line_total_kobo == 50_000


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_order_created_idempotent(client):
    _post_webhook(client, _payload())
    _post_webhook(client, _payload())  # replay

    assert Order.objects.filter(external_ref="ORD-TEST-1").count() == 1
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.lines.count() == 2  # not duplicated


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_unknown_status_ignored(client):
    _post_webhook(client, _payload())
    r = _post_webhook(
        client, _payload(event="ORDER_MYSTERY", status="some_new_status")
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_missing_reference_ignored(client):
    payload = _payload()
    payload["data"].pop("reference")
    r = _post_webhook(client, payload)
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"


# =========================================================================
# State transitions
# =========================================================================


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_status_preparing_advances_to_preparing(client):
    _post_webhook(client, _payload())
    r = _post_webhook(
        client, _payload(event="ORDER_ACCEPTED", status="preparing")
    )
    assert r.status_code == 200
    assert r.json()["status"] == "handled"
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.state == OrderState.PREPARING
    assert order.started_at is not None


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_status_awaiting_pickup_advances_to_ready(client):
    _post_webhook(client, _payload())
    _post_webhook(client, _payload(status="preparing"))
    r = _post_webhook(
        client, _payload(status="awaiting_pickup")
    )
    assert r.status_code == 200
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.state == OrderState.READY
    assert order.ready_at is not None


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_status_picked_up_advances_to_dispatched(client):
    _post_webhook(client, _payload())
    _post_webhook(client, _payload(status="preparing"))
    _post_webhook(client, _payload(status="awaiting_pickup"))
    r = _post_webhook(
        client, _payload(event="ORDER_PICKED_UP", status="picked_up")
    )
    assert r.status_code == 200
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.state == OrderState.DISPATCHED
    assert order.dispatched_at is not None


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_status_complete_advances_to_delivered(client):
    _post_webhook(client, _payload())
    _post_webhook(client, _payload(status="preparing"))
    _post_webhook(client, _payload(status="awaiting_pickup"))
    _post_webhook(client, _payload(status="picked_up"))
    r = _post_webhook(
        client, _payload(event="ORDER_COMPLETE", status="complete")
    )
    assert r.status_code == 200
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.state == OrderState.DELIVERED
    assert order.delivered_at is not None


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_status_regression_rejected(client):
    _post_webhook(client, _payload())
    _post_webhook(client, _payload(status="preparing"))
    # Try to regress to "received"
    r = _post_webhook(
        client, _payload(event="ORDER_CREATED", status="received")
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.state == OrderState.PREPARING  # unchanged


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_status_rejected_cancels(client):
    _post_webhook(client, _payload())
    r = _post_webhook(
        client, _payload(event="ORDER_CANCELLED", status="rejected")
    )
    assert r.status_code == 200
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.state == OrderState.CANCELLED
    assert order.cancelled_at is not None


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_delivered_is_terminal(client):
    _post_webhook(client, _payload())
    _post_webhook(client, _payload(status="preparing"))
    _post_webhook(client, _payload(status="awaiting_pickup"))
    _post_webhook(client, _payload(status="picked_up"))
    _post_webhook(client, _payload(status="complete"))
    # Try to regress after delivery
    r = _post_webhook(
        client, _payload(event="ORDER_PICKED_UP", status="picked_up")
    )
    assert r.status_code == 200
    order = Order.objects.get(external_ref="ORD-TEST-1")
    assert order.state == OrderState.DELIVERED


# =========================================================================
# Cross-endpoint visibility
# =========================================================================


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_chowdeck_order_in_kitchen_list(client):
    _post_webhook(client, _payload())
    kitchen = UserFactory(role="kitchen")
    r = client.get("/api/kitchen/orders", **_auth(kitchen))
    assert r.status_code == 200
    items = r.json()["items"]
    chowdeck_orders = [
        o for o in items if o["public_id"] == str(
            Order.objects.get(external_ref="ORD-TEST-1").public_id
        )
    ]
    assert len(chowdeck_orders) == 1
    chow = chowdeck_orders[0]
    # Null customer/address safely serialized as empty strings
    assert chow["customer_phone"] == ""
    assert chow["customer_name"] == ""
    assert chow["address_label"] == ""
    assert chow["address_kind"] == ""


@pytest.mark.django_db
@override_settings(CHOWDECK_WEBHOOK_SECRET=_SECRET)
def test_chowdeck_order_not_in_customer_order_list(client):
    _post_webhook(client, _payload())
    customer = UserFactory(role="customer")
    r = client.get("/api/orders", **_auth(customer))
    assert r.status_code == 200
    assert r.json()["total"] == 0