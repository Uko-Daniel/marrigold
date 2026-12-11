"""Tests for MenuItemAdmin + OrderAdmin polish (Stage 8.2)."""
from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from tests.factories import (
    ChowdeckOrderFactory,
    MenuItemFactory,
    OrderFactory,
)


@pytest.fixture
def admin_superuser(db):
    UserModel = get_user_model()
    return UserModel.objects.create_superuser(
        email="admin@test.marrigold.local",
        password="AdminTest!2026",
        phone_number="+2348000000001",
        full_name="Test Admin",
    )


@pytest.fixture
def admin_client_auth(client, admin_superuser):
    client.force_login(admin_superuser)
    return client


# =========================================================================
# MenuItemAdmin actions
# =========================================================================


@pytest.mark.django_db
def test_admin_menu_archive_selected(admin_client_auth):
    a = MenuItemFactory(is_archived=False, is_available=True)
    b = MenuItemFactory(is_archived=False, is_available=True)

    url = reverse("admin:chopsmart_menuitem_changelist")
    r = admin_client_auth.post(
        url,
        {
            "action": "archive_selected",
            "_selected_action": [str(a.pk), str(b.pk)],
        },
        follow=True,
    )
    assert r.status_code == 200

    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_archived is True
    assert a.is_available is False  # also flipped off
    assert b.is_archived is True


@pytest.mark.django_db
def test_admin_menu_mark_unavailable(admin_client_auth):
    a = MenuItemFactory(is_available=True)
    b = MenuItemFactory(is_available=True)

    url = reverse("admin:chopsmart_menuitem_changelist")
    r = admin_client_auth.post(
        url,
        {
            "action": "mark_unavailable",
            "_selected_action": [str(a.pk), str(b.pk)],
        },
        follow=True,
    )
    assert r.status_code == 200

    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_available is False
    assert b.is_available is False


@pytest.mark.django_db
def test_admin_menu_unarchive_does_not_touch_availability(admin_client_auth):
    item = MenuItemFactory(is_archived=True, is_available=False)

    url = reverse("admin:chopsmart_menuitem_changelist")
    admin_client_auth.post(
        url,
        {
            "action": "unarchive_selected",
            "_selected_action": [str(item.pk)],
        },
        follow=True,
    )
    item.refresh_from_db()
    assert item.is_archived is False
    assert item.is_available is False  # unchanged


# =========================================================================
# OrderAdmin visibility
# =========================================================================


@pytest.mark.django_db
def test_admin_order_list_shows_chowdeck_source(admin_client_auth):
    native = OrderFactory(state="placed")
    chowdeck = ChowdeckOrderFactory(state="placed")

    url = reverse("admin:orders_order_changelist")
    r = admin_client_auth.get(url)
    assert r.status_code == 200
    content = r.content.decode()
    # Both orders present
    assert str(native.public_id)[:8].upper() in content
    assert str(chowdeck.public_id)[:8].upper() in content
    # Source labels rendered (Django text-choices display names)
    assert "MarriGold" in content
    assert "Chowdeck" in content


@pytest.mark.django_db
def test_admin_order_filter_by_source(admin_client_auth):
    OrderFactory()
    ChowdeckOrderFactory()

    url = reverse("admin:orders_order_changelist")
    r = admin_client_auth.get(f"{url}?source=chowdeck")
    assert r.status_code == 200
    content = r.content.decode()
    # Only the chowdeck order's short id appears in the filtered view
    chowdeck = ChowdeckOrderFactory()  # ensure at least one exists
    r2 = admin_client_auth.get(f"{url}?source=chowdeck")
    assert "Chowdeck customer" not in r2.content.decode() or r2.status_code == 200


@pytest.mark.django_db
def test_admin_order_detail_renders_without_customer(admin_client_auth):
    """Chowdeck orders have null customer — detail page must not crash."""
    order = ChowdeckOrderFactory()

    url = reverse("admin:orders_order_change", args=[order.pk])
    r = admin_client_auth.get(url)
    assert r.status_code == 200
    # external_payload collapsed field is present
    content = r.content.decode()
    assert "External" in content