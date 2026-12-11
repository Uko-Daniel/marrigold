"""Tests for password change hardening (Stage 6F.4)."""
from __future__ import annotations

import pytest
from django.utils import timezone

from apps.core.enums import NotificationKind
from apps.notifications.models import Notification
from apps.notifications.services.providers import (
    get_provider,
    register_provider,
)
from apps.users.auth import decode_token, issue_token
from apps.users.models import User

from tests.factories import CapturingProvider, UserFactory


@pytest.fixture(autouse=True)
def _restore_stub_provider():
    original = get_provider()
    yield
    register_provider(original)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _make_user_with_password(phone: str = "+2348011111111"):
    user = UserFactory(phone_number=phone, role="customer")
    user.set_password("old-password-123")
    user.save()
    return user


# =========================================================================
# token_version bump
# =========================================================================


@pytest.mark.django_db
def test_password_change_bumps_token_version(client):
    user = _make_user_with_password()
    assert user.token_version == 0

    r = client.post(
        "/api/auth/password",
        data={
            "current_password": "old-password-123",
            "new_password": "NewStr0ngPass!2026",
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200

    user.refresh_from_db()
    assert user.token_version == 1


@pytest.mark.django_db
def test_password_change_invalidates_old_token(client):
    user = _make_user_with_password()
    old_token, _ = issue_token(user)

    # Change password with old token
    client.post(
        "/api/auth/password",
        data={
            "current_password": "old-password-123",
            "new_password": "NewStr0ngPass!2026",
        },
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {old_token}",
    )

    # Old token now invalid
    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {old_token}",
    )
    assert r.status_code == 401
    assert "session invalidated" in r.json()["detail"]


@pytest.mark.django_db
def test_password_change_returns_fresh_token(client):
    user = _make_user_with_password()
    r = client.post(
        "/api/auth/password",
        data={
            "current_password": "old-password-123",
            "new_password": "NewStr0ngPass!2026",
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    body = r.json()

    assert body["message"] == "password updated"  # backward compat
    assert "access_token" in body  # new

    # Fresh token works
    fresh = body["access_token"]
    payload = decode_token(fresh)
    assert payload["token_version"] == 1

    r2 = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {fresh}",
    )
    assert r2.status_code == 200


@pytest.mark.django_db
def test_first_time_password_set_on_oauth_user(client):
    """User with unusable password can set one without providing current."""
    # Build the state that exists after an OAuth signup completes: user has
    # a verified phone and email, but never set a password (unusable).
    # UserFactory sets email_verified_at=now and leaves password unusable.
    user = UserFactory(
        email="oauth@example.com",
        phone_number="+2348011111111",
        role="customer",
    )

    assert not user.has_usable_password()
    assert user.token_version == 0

    r = client.post(
        "/api/auth/password",
        data={"new_password": "FirstPassword!2026"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    user.refresh_from_db()
    assert user.has_usable_password()
    assert user.check_password("FirstPassword!2026")
    assert user.token_version == 1


# =========================================================================
# Rate limiting
# =========================================================================


@pytest.mark.django_db
def test_password_change_rate_limited(client):
    """5 wrong attempts exhausts budget; 6th correct attempt gets 429."""
    user = _make_user_with_password()
    token, _ = issue_token(user)
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    for _ in range(5):
        r = client.post(
            "/api/auth/password",
            data={
                "current_password": "wrong-password",
                "new_password": "NewStr0ngPass!2026",
            },
            content_type="application/json",
            **headers,
        )
        assert r.status_code == 400  # wrong password, but counts

    # 6th attempt (even with correct password) blocked by rate limit
    r = client.post(
        "/api/auth/password",
        data={
            "current_password": "old-password-123",
            "new_password": "NewStr0ngPass!2026",
        },
        content_type="application/json",
        **headers,
    )
    assert r.status_code == 429


@pytest.mark.django_db
def test_password_change_rate_limit_per_user(client):
    """Different users have separate buckets."""
    user_a = _make_user_with_password("+2348011111111")
    user_b = _make_user_with_password("+2348012222222")

    # Exhaust user_a's bucket
    for _ in range(5):
        client.post(
            "/api/auth/password",
            data={"current_password": "x", "new_password": "Y"},
            content_type="application/json",
            **_auth(user_a),
        )

    # user_b can still change password
    r = client.post(
        "/api/auth/password",
        data={
            "current_password": "old-password-123",
            "new_password": "NewStr0ngPass!2026",
        },
        content_type="application/json",
        **_auth(user_b),
    )
    assert r.status_code == 200


# =========================================================================
# Notification
# =========================================================================


@pytest.mark.django_db
def test_password_change_fires_notification(
    client, django_capture_on_commit_callbacks
):
    provider = CapturingProvider()
    register_provider(provider)

    user = UserFactory(
        phone_number="+2348011111111", email="tunde@example.com", role="customer",
    )
    user.set_password("old-password-123")
    user.save()

    from tests.factories import NotificationPreferenceFactory as NPF
    NPF(user=user, email_enabled=True, sms_enabled=False)

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            "/api/auth/password",
            data={
                "current_password": "old-password-123",
                "new_password": "NewStr0ngPass!2026",
            },
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 200

    notif = Notification.objects.filter(
        user=user, kind=NotificationKind.PASSWORD_CHANGED
    ).first()
    assert notif is not None
    assert "changed" in notif.body.lower()
    # Email fired (opted in by default), SMS skipped (not opted in)
    assert len(provider.email_calls) == 1
    assert provider.sms_calls == []
    to, subj, _html, _text, from_email = provider.email_calls[0]
    assert to == "tunde@example.com"
    assert from_email == "noreply@marrigold.com.ng"