"""Tests for POST /api/kitchen/menu-items/bulk (Stage 8.2)."""
from __future__ import annotations

import pytest

from apps.users.auth import issue_token

from tests.factories import MenuItemFactory, UserFactory


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _kitchen():
    return UserFactory(role="kitchen")


# =========================================================================
# Happy paths
# =========================================================================


@pytest.mark.django_db
def test_bulk_update_availability(client):
    a = MenuItemFactory(is_available=True)
    b = MenuItemFactory(is_available=True)
    kitchen = _kitchen()

    r = client.post(
        "/api/kitchen/menu-items/bulk",
        data={
            "items": [
                {"id": a.pk, "is_available": False},
                {"id": b.pk, "is_available": False},
            ]
        },
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["updated"] == 2
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_available is False
    assert b.is_available is False


@pytest.mark.django_db
def test_bulk_update_archive_and_display_order(client):
    a = MenuItemFactory(is_archived=False, display_order=10)
    kitchen = _kitchen()

    r = client.post(
        "/api/kitchen/menu-items/bulk",
        data={
            "items": [
                {"id": a.pk, "is_archived": True, "display_order": 99},
            ]
        },
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    a.refresh_from_db()
    assert a.is_archived is True
    assert a.display_order == 99


@pytest.mark.django_db
def test_bulk_update_reports_missing_and_no_fields(client):
    existing = MenuItemFactory(is_available=True)
    kitchen = _kitchen()

    r = client.post(
        "/api/kitchen/menu-items/bulk",
        data={
            "items": [
                {"id": existing.pk, "is_available": False},
                {"id": 999999, "is_available": False},  # not_found
                {"id": existing.pk},  # no fields
            ]
        },
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["updated"] == 1
    assert 999999 in body["not_found"]
    assert existing.pk in body["no_fields"]


# =========================================================================
# Validation / auth
# =========================================================================


@pytest.mark.django_db
def test_bulk_update_rejects_empty_list(client):
    kitchen = _kitchen()
    r = client.post(
        "/api/kitchen/menu-items/bulk",
        data={"items": []},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_bulk_update_rejects_customer_role(client):
    customer = UserFactory(role="customer")
    item = MenuItemFactory()

    r = client.post(
        "/api/kitchen/menu-items/bulk",
        data={"items": [{"id": item.pk, "is_available": False}]},
        content_type="application/json",
        **_auth(customer),
    )
    assert r.status_code == 403


@pytest.mark.django_db
def test_bulk_update_requires_auth(client):
    item = MenuItemFactory()
    r = client.post(
        "/api/kitchen/menu-items/bulk",
        data={"items": [{"id": item.pk, "is_available": False}]},
        content_type="application/json",
    )
    assert r.status_code == 401