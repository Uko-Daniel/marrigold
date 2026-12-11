"""API tests for /api/me/notifications and /api/me/notification-preferences."""
from __future__ import annotations

import pytest
from django.utils import timezone

from apps.core.enums import NotificationKind
from apps.notifications.models import Notification, NotificationPreference
from apps.users.auth import issue_token

from tests.factories import NotificationFactory, UserFactory


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# =========================================================================
# Auth
# =========================================================================


@pytest.mark.django_db
def test_list_requires_auth(client):
    r = client.get("/api/me/notifications")
    assert r.status_code == 401


@pytest.mark.django_db
def test_preferences_requires_auth(client):
    r = client.get("/api/me/notification-preferences")
    assert r.status_code == 401


# =========================================================================
# List
# =========================================================================


@pytest.mark.django_db
def test_list_empty(client):
    user = UserFactory(role="customer")
    r = client.get("/api/me/notifications", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["unread_count"] == 0
    assert body["limit"] == 20
    assert body["offset"] == 0


@pytest.mark.django_db
def test_list_returns_own_only(client):
    u1 = UserFactory(role="customer")
    u2 = UserFactory(role="customer")
    NotificationFactory(user=u1, title="For u1")
    NotificationFactory(user=u2, title="For u2")

    r = client.get("/api/me/notifications", **_auth(u1))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "For u1"
    assert body["unread_count"] == 1


@pytest.mark.django_db
def test_list_newest_first(client):
    user = UserFactory(role="customer")
    n1 = NotificationFactory(user=user, title="Old")
    n2 = NotificationFactory(user=user, title="New")
    r = client.get("/api/me/notifications", **_auth(user))
    titles = [n["title"] for n in r.json()["items"]]
    assert titles == ["New", "Old"]


@pytest.mark.django_db
def test_list_pagination(client):
    user = UserFactory(role="customer")
    for i in range(5):
        NotificationFactory(user=user, title=f"N{i}")

    r = client.get("/api/me/notifications?limit=2&offset=0", **_auth(user))
    body = r.json()
    assert body["total"] == 5
    assert len(body["items"]) == 2

    r = client.get("/api/me/notifications?limit=2&offset=4", **_auth(user))
    body = r.json()
    assert len(body["items"]) == 1


@pytest.mark.django_db
def test_list_unread_filter_true(client):
    user = UserFactory(role="customer")
    NotificationFactory(user=user, title="unread")
    NotificationFactory(user=user, title="read", read_at=timezone.now())

    r = client.get("/api/me/notifications?unread=true", **_auth(user))
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "unread"
    # unread_count is regardless of filter — still 1 here
    assert body["unread_count"] == 1


@pytest.mark.django_db
def test_list_unread_filter_false(client):
    user = UserFactory(role="customer")
    NotificationFactory(user=user, title="unread")
    NotificationFactory(user=user, title="read", read_at=timezone.now())

    r = client.get("/api/me/notifications?unread=false", **_auth(user))
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "read"
    # unread_count is unaffected by filter — still 1
    assert body["unread_count"] == 1


@pytest.mark.django_db
def test_list_kind_filter(client):
    user = UserFactory(role="customer")
    NotificationFactory(user=user, kind=NotificationKind.ORDER_PLACED)
    NotificationFactory(user=user, kind=NotificationKind.ORDER_READY)

    r = client.get(
        f"/api/me/notifications?kind={NotificationKind.ORDER_PLACED}",
        **_auth(user),
    )
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["kind"] == NotificationKind.ORDER_PLACED


@pytest.mark.django_db
def test_list_excludes_expired(client):
    user = UserFactory(role="customer")
    past = timezone.now() - timezone.timedelta(hours=1)
    NotificationFactory(user=user, title="expired", expires_at=past)
    NotificationFactory(user=user, title="active")

    r = client.get("/api/me/notifications", **_auth(user))
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "active"


@pytest.mark.django_db
def test_list_invalid_kind(client):
    user = UserFactory(role="customer")
    r = client.get("/api/me/notifications?kind=not_a_kind", **_auth(user))
    assert r.status_code == 400


@pytest.mark.django_db
def test_list_limit_out_of_bounds(client):
    user = UserFactory(role="customer")
    r1 = client.get("/api/me/notifications?limit=0", **_auth(user))
    r2 = client.get("/api/me/notifications?limit=101", **_auth(user))
    assert r1.status_code == 400
    assert r2.status_code == 400


# =========================================================================
# Mark read
# =========================================================================


@pytest.mark.django_db
def test_mark_single_read(client):
    user = UserFactory(role="customer")
    notif = NotificationFactory(user=user)
    r = client.patch(
        f"/api/me/notifications/{notif.id}/read", **_auth(user)
    )
    assert r.status_code == 200
    body = r.json()
    assert body["read"] is True
    notif.refresh_from_db()
    assert notif.read_at is not None


@pytest.mark.django_db
def test_mark_read_idempotent(client):
    user = UserFactory(role="customer")
    original = timezone.now()
    notif = NotificationFactory(user=user, read_at=original)
    r = client.patch(
        f"/api/me/notifications/{notif.id}/read", **_auth(user)
    )
    assert r.status_code == 200
    notif.refresh_from_db()
    # Timestamp unchanged — no-op on already-read
    assert notif.read_at == original


@pytest.mark.django_db
def test_mark_other_users_notification_404(client):
    u1 = UserFactory(role="customer")
    u2 = UserFactory(role="customer")
    notif = NotificationFactory(user=u2)
    r = client.patch(
        f"/api/me/notifications/{notif.id}/read", **_auth(u1)
    )
    assert r.status_code == 404


# =========================================================================
# Read all
# =========================================================================


@pytest.mark.django_db
def test_read_all_marks_unread(client):
    user = UserFactory(role="customer")
    NotificationFactory(user=user, title="a")
    NotificationFactory(user=user, title="b")
    NotificationFactory(user=user, title="c", read_at=timezone.now())

    r = client.post("/api/me/notifications/read-all", **_auth(user))
    assert r.status_code == 200
    assert r.json()["marked_read"] == 2
    assert (
        Notification.objects.filter(
            user=user, read_at__isnull=True
        ).count()
        == 0
    )


@pytest.mark.django_db
def test_read_all_no_unread(client):
    user = UserFactory(role="customer")
    r = client.post("/api/me/notifications/read-all", **_auth(user))
    assert r.status_code == 200
    assert r.json()["marked_read"] == 0


@pytest.mark.django_db
def test_read_all_only_affects_own(client):
    u1 = UserFactory(role="customer")
    u2 = UserFactory(role="customer")
    NotificationFactory(user=u1)
    other = NotificationFactory(user=u2)

    client.post("/api/me/notifications/read-all", **_auth(u1))
    other.refresh_from_db()
    assert other.read_at is None  # untouched


# =========================================================================
# Preferences
# =========================================================================


@pytest.mark.django_db
def test_get_preferences_defaults(client):
    user = UserFactory(role="customer")
    r = client.get("/api/me/notification-preferences", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["in_app_enabled"] is True
    assert body["email_enabled"] is True
    assert body["sms_enabled"] is False
    assert body["whatsapp_enabled"] is False
    assert body["marketing_email_enabled"] is False


@pytest.mark.django_db
def test_get_preferences_lazy_creates_row(client):
    user = UserFactory(role="customer")
    assert not NotificationPreference.objects.filter(user=user).exists()
    client.get("/api/me/notification-preferences", **_auth(user))
    assert NotificationPreference.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_patch_preferences_partial_update(client):
    user = UserFactory(role="customer")
    # Prime
    NotificationPreference.for_user(user)
    r = client.patch(
        "/api/me/notification-preferences",
        data={"sms_enabled": True},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["sms_enabled"] is True
    assert body["email_enabled"] is True  # unchanged
    assert body["whatsapp_enabled"] is False  # unchanged


@pytest.mark.django_db
def test_patch_preferences_all_fields(client):
    user = UserFactory(role="customer")
    r = client.patch(
        "/api/me/notification-preferences",
        data={
            "sms_enabled": True,
            "whatsapp_enabled": True,
            "email_enabled": False,
            "marketing_email_enabled": True,
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["sms_enabled"] is True
    assert body["whatsapp_enabled"] is True
    assert body["email_enabled"] is False
    assert body["marketing_email_enabled"] is True


@pytest.mark.django_db
def test_patch_preferences_empty_body_no_change(client):
    user = UserFactory(role="customer")
    NotificationPreference.for_user(user)
    r = client.patch(
        "/api/me/notification-preferences",
        data={},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["email_enabled"] is True  # unchanged
    assert body["sms_enabled"] is False


@pytest.mark.django_db
def test_preferences_accessible_by_any_role(client):
    """Kitchen/manager/owner manage their own prefs just like customers."""
    for role in ["customer", "kitchen", "manager", "owner"]:
        user = UserFactory(role=role)
        r = client.get("/api/me/notification-preferences", **_auth(user))
        assert r.status_code == 200, f"role={role} got {r.status_code}"


@pytest.mark.django_db
def test_in_app_enabled_not_patchable(client):
    """in_app_enabled is not in PreferencesIn — attempts are ignored."""
    user = UserFactory(role="customer")
    r = client.patch(
        "/api/me/notification-preferences",
        data={"in_app_enabled": False},
        content_type="application/json",
        **_auth(user),
    )
    # Either 200 with in_app unchanged, or 422 (extra forbidden)
    assert r.status_code in (200, 422)
    prefs = NotificationPreference.for_user(user)
    assert prefs.in_app_enabled is True