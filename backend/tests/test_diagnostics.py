"""Tests for the /_diag/* diagnostic endpoints.

These verify what we could not curl-verify because of the placeholder
password flow. Tests mint tokens directly via issue_token().
"""
from __future__ import annotations

import pytest

from apps.users.auth import issue_token

from tests.factories import (
    MenuItemFactory,
    PromoFactory,
    RiderFactory,
    UserFactory,
)


def _auth(user) -> dict[str, str]:
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# --- menu-items: owner, manager, kitchen allowed; customer blocked ---


@pytest.mark.django_db
def test_diag_menu_items_requires_auth(client):
    r = client.get("/api/_diag/menu-items")
    assert r.status_code == 401


@pytest.mark.django_db
def test_diag_menu_items_customer_forbidden(client):
    customer = UserFactory(role="customer")
    r = client.get("/api/_diag/menu-items", **_auth(customer))
    assert r.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["owner", "manager", "kitchen"])
def test_diag_menu_items_staff_allowed(client, role):
    MenuItemFactory(name="Jollof Rice")
    staff = UserFactory(role=role)
    r = client.get("/api/_diag/menu-items", **_auth(staff))
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body, list)
    assert any(item["name"] == "Jollof Rice" for item in body)


@pytest.mark.django_db
def test_diag_menu_items_excludes_archived(client):
    MenuItemFactory(name="Visible")
    MenuItemFactory(name="Hidden", is_archived=True)
    owner = UserFactory(role="owner")
    r = client.get("/api/_diag/menu-items", **_auth(owner))
    assert r.status_code == 200
    names = [m["name"] for m in r.json()]
    assert "Visible" in names
    assert "Hidden" not in names


# --- promos: owner, manager allowed; kitchen and customer blocked ---


@pytest.mark.django_db
def test_diag_promos_requires_auth(client):
    r = client.get("/api/_diag/promos")
    assert r.status_code == 401


@pytest.mark.django_db
def test_diag_promos_kitchen_forbidden(client):
    kitchen = UserFactory(role="kitchen")
    r = client.get("/api/_diag/promos", **_auth(kitchen))
    assert r.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["owner", "manager"])
def test_diag_promos_staff_allowed(client, role):
    PromoFactory(code="TEST10")
    staff = UserFactory(role=role)
    r = client.get("/api/_diag/promos", **_auth(staff))
    assert r.status_code == 200
    codes = [p["code"] for p in r.json()]
    assert "TEST10" in codes


# --- riders: owner, manager allowed; kitchen and customer blocked ---


@pytest.mark.django_db
def test_diag_riders_requires_auth(client):
    r = client.get("/api/_diag/riders")
    assert r.status_code == 401


@pytest.mark.django_db
def test_diag_riders_kitchen_forbidden(client):
    kitchen = UserFactory(role="kitchen")
    r = client.get("/api/_diag/riders", **_auth(kitchen))
    assert r.status_code == 403


@pytest.mark.django_db
def test_diag_riders_owner_allowed(client):
    RiderFactory(full_name="Bike Rider")
    owner = UserFactory(role="owner")
    r = client.get("/api/_diag/riders", **_auth(owner))
    assert r.status_code == 200
    names = [x["full_name"] for x in r.json()]
    assert "Bike Rider" in names