"""Tests for the ?source= filter on /api/kitchen/orders (Stage 8.3e)."""
from __future__ import annotations

import pytest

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
# Filter behaviour
# =========================================================================


@pytest.mark.django_db
def test_no_source_filter_returns_both(client):
    """Default (no source param) returns native + chowdeck together."""
    OrderFactory()
    OrderFactory()
    ChowdeckOrderFactory()
    kitchen = _kitchen()

    r = client.get("/api/kitchen/orders", **_auth(kitchen))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    sources = {o["source"] for o in body["items"]}
    assert sources == {"marrigold", "chowdeck"}


@pytest.mark.django_db
def test_source_filter_marrigold(client):
    OrderFactory()
    OrderFactory()
    ChowdeckOrderFactory()
    kitchen = _kitchen()

    r = client.get(
        "/api/kitchen/orders?source=marrigold", **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert all(o["source"] == "marrigold" for o in body["items"])


@pytest.mark.django_db
def test_source_filter_chowdeck(client):
    OrderFactory()
    ChowdeckOrderFactory()
    ChowdeckOrderFactory()
    ChowdeckOrderFactory()
    kitchen = _kitchen()

    r = client.get(
        "/api/kitchen/orders?source=chowdeck", **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    assert all(o["source"] == "chowdeck" for o in body["items"])


@pytest.mark.django_db
def test_source_filter_empty_result(client):
    OrderFactory()
    kitchen = _kitchen()

    r = client.get(
        "/api/kitchen/orders?source=chowdeck", **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["total"] == 0
    assert r.json()["items"] == []


# =========================================================================
# Validation
# =========================================================================


@pytest.mark.django_db
def test_invalid_source_returns_400(client):
    kitchen = _kitchen()
    r = client.get(
        "/api/kitchen/orders?source=mystery", **_auth(kitchen),
    )
    assert r.status_code == 400
    assert "source" in r.json()["detail"].lower()


# =========================================================================
# Compose with other filters
# =========================================================================


@pytest.mark.django_db
def test_source_composes_with_state_filter(client):
    """source + state are AND-combined, not exclusive."""
    from apps.core.enums import OrderState

    OrderFactory(state=OrderState.PLACED)
    OrderFactory(state=OrderState.PREPARING)
    ChowdeckOrderFactory(state=OrderState.PLACED)
    ChowdeckOrderFactory(state=OrderState.PREPARING)
    kitchen = _kitchen()

    r = client.get(
        "/api/kitchen/orders?source=chowdeck&state=placed",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["source"] == "chowdeck"
    assert body["items"][0]["state"] == "placed"