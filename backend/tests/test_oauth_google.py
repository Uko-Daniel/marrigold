"""Tests for Google OAuth ID-token flow (auth v2 two-step)."""
from __future__ import annotations

from unittest.mock import patch

import jwt
import pytest
from django.conf import settings
from django.test import override_settings

from apps.users.auth import issue_token
from apps.users.models import User

from tests.factories import UnverifiedUserFactory, UserFactory


_GOOGLE_CLAIMS = {
    "sub": "google-sub-12345",
    "email": "tunde@gmail.com",
    "email_verified": True,
    "name": "Tunde Adeyemi",
}


def _mock_google(claims=None):
    return patch(
        "apps.users.services.oauth.google_id_token.verify_oauth2_token",
        return_value=claims or _GOOGLE_CLAIMS,
    )


# =========================================================================
# Step 1 — /google
# =========================================================================


@pytest.mark.django_db
def test_google_signin_rejects_unconfigured_client_id(client):
    with override_settings(GOOGLE_OAUTH_CLIENT_ID=""):
        r = client.post(
            "/api/auth/oauth/google",
            data={"id_token": "x"},
            content_type="application/json",
        )
    assert r.status_code == 401
    assert "not configured" in r.json()["detail"]


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_signin_rejects_invalid_id_token(client):
    with patch(
        "apps.users.services.oauth.google_id_token.verify_oauth2_token",
        side_effect=ValueError("token expired"),
    ):
        r = client.post(
            "/api/auth/oauth/google",
            data={"id_token": "bad"},
            content_type="application/json",
        )
    assert r.status_code == 401
    assert "token expired" in r.json()["detail"]


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_signin_returns_pending_token_without_db_user(client):
    """Google-verified email → pending JWT. NO user row created yet."""
    with _mock_google():
        r = client.post(
            "/api/auth/oauth/google",
            data={"id_token": "fake-token"},
            content_type="application/json",
        )
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == "tunde@gmail.com"
    assert body["full_name"] == "Tunde Adeyemi"
    assert body["oauth_pending_token"]
    assert body["expires_at"]

    # No DB user yet — the phone has not been supplied
    assert not User.objects.filter(email="tunde@gmail.com").exists()

    claims = jwt.decode(
        body["oauth_pending_token"], settings.JWT_SECRET, algorithms=["HS256"]
    )
    assert claims["oauth_pending"] is True
    assert claims["email"] == "tunde@gmail.com"


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_signin_rejects_already_registered_email(client):
    UserFactory(email="tunde@gmail.com", phone_number="+2348011111111")

    with _mock_google():
        r = client.post(
            "/api/auth/oauth/google",
            data={"id_token": "fake"},
            content_type="application/json",
        )
    assert r.status_code == 409
    assert "already" in r.json()["detail"].lower()


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_signin_rejects_inactive_user(client):
    user = UserFactory(email="tunde@gmail.com")
    user.is_active = False
    user.save()

    with _mock_google():
        r = client.post(
            "/api/auth/oauth/google",
            data={"id_token": "fake"},
            content_type="application/json",
        )
    assert r.status_code == 403
    assert "inactive" in r.json()["detail"].lower()


# =========================================================================
# Step 2 — /complete
# =========================================================================


def _pending_token(client, email=None) -> str:
    claims = dict(_GOOGLE_CLAIMS)
    if email:
        claims["email"] = email
    with _mock_google(claims):
        r = client.post(
            "/api/auth/oauth/google",
            data={"id_token": "fake"},
            content_type="application/json",
        )
    assert r.status_code == 200
    return r.json()["oauth_pending_token"]


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_complete_creates_verified_user(client):
    token = _pending_token(client)

    r = client.post(
        "/api/auth/oauth/complete",
        data={
            "oauth_pending_token": token,
            "phone_number": "+2348011111111",
        },
        content_type="application/json",
    )
    assert r.status_code == 200
    body = r.json()
    assert body["access_token"]
    assert body["user"]["email"] == "tunde@gmail.com"
    assert body["user"]["phone_number"] == "+2348011111111"
    assert body["user"]["email_verified"] is True

    user = User.objects.get(email="tunde@gmail.com")
    assert user.phone_number == "+2348011111111"
    assert user.email_verified_at is not None


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_complete_rejects_phone_taken(client):
    UserFactory(phone_number="+2348011111111")
    token = _pending_token(client)

    r = client.post(
        "/api/auth/oauth/complete",
        data={
            "oauth_pending_token": token,
            "phone_number": "+2348011111111",
        },
        content_type="application/json",
    )
    assert r.status_code == 409
    assert "phone" in r.json()["detail"].lower()


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_complete_rejects_invalid_phone(client):
    token = _pending_token(client)

    r = client.post(
        "/api/auth/oauth/complete",
        data={
            "oauth_pending_token": token,
            "phone_number": "invalid",
        },
        content_type="application/json",
    )
    assert r.status_code == 400


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_complete_rejects_email_taken_in_race(client):
    token = _pending_token(client)
    UserFactory(email="tunde@gmail.com", phone_number="+2348099999999")

    r = client.post(
        "/api/auth/oauth/complete",
        data={
            "oauth_pending_token": token,
            "phone_number": "+2348011111111",
        },
        content_type="application/json",
    )
    assert r.status_code == 409


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_google_complete_rejects_access_token_as_pending(client):
    user = UserFactory()
    access_token, _ = issue_token(user)

    r = client.post(
        "/api/auth/oauth/complete",
        data={
            "oauth_pending_token": access_token,
            "phone_number": "+2348019999999",
        },
        content_type="application/json",
    )
    assert r.status_code == 401
    assert "not an oauth pending token" in r.json()["detail"]


# =========================================================================
# RoleBearer gate
# =========================================================================


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id")
def test_pending_token_rejected_by_role_bearer(client):
    token = _pending_token(client)

    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert r.status_code == 401
    assert "session token cannot be used" in r.json()["detail"]


@pytest.mark.django_db
def test_unverified_user_rejected_by_role_bearer(client):
    """An unverified-email user cannot call authenticated endpoints."""
    user = UnverifiedUserFactory(email="unverified@example.com")

    access_token, _ = issue_token(user)
    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {access_token}",
    )
    assert r.status_code == 403
    assert "email verification required" in r.json()["detail"]