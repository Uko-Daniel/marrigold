"""Tests for token_version invalidation."""
from __future__ import annotations

import pytest

from apps.users.auth import decode_token, issue_token
from apps.users.models import User

from tests.factories import UserFactory


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.mark.django_db
def test_user_token_version_default_zero():
    user = UserFactory()
    assert user.token_version == 0


@pytest.mark.django_db
def test_issue_token_includes_token_version():
    user = UserFactory()
    user.token_version = 5
    user.save()

    token, _ = issue_token(user)
    payload = decode_token(token)
    assert payload["token_version"] == 5


@pytest.mark.django_db
def test_role_bearer_accepts_matching_version(client):
    user = UserFactory(role="customer")
    r = client.get("/api/me", **_auth(user))
    assert r.status_code == 200


@pytest.mark.django_db
def test_role_bearer_rejects_stale_token(client):
    user = UserFactory(role="customer")
    # Issue token at version 0
    token, _ = issue_token(user)

    # Bump version (simulating a phone change)
    User.objects.filter(pk=user.pk).update(token_version=1)

    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert r.status_code == 401
    assert "session invalidated" in r.json()["detail"]


@pytest.mark.django_db
def test_role_bearer_accepts_fresh_token_after_bump(client):
    user = UserFactory(role="customer")
    User.objects.filter(pk=user.pk).update(token_version=1)
    user.refresh_from_db()

    token, _ = issue_token(user)
    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert r.status_code == 200


@pytest.mark.django_db
def test_legacy_token_without_version_claim_accepted(client):
    """Tokens issued before token_version was added still work for version-0 users."""
    import jwt
    from django.conf import settings
    from django.utils import timezone

    user = UserFactory(role="customer")
    now = timezone.now()

    # Hand-mint a token WITHOUT token_version (legacy shape)
    payload = {
        "sub": str(user.id),
        "phone": user.phone_number,
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timezone.timedelta(days=30)).timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")

    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    # Legacy token defaults to version 0 → matches user at 0 → OK
    assert r.status_code == 200


@pytest.mark.django_db
def test_phone_change_pending_token_rejected_as_api_token(client):
    """Change tokens carry phone_change_pending=True and are not API tokens."""
    import jwt
    from django.conf import settings
    from django.utils import timezone

    user = UserFactory(role="customer")
    now = timezone.now()
    payload = {
        "sub": str(user.id),
        "phone_change_pending": True,
        "new_phone": "+2348099999999",
        "iat": int(now.timestamp()),
        "exp": int((now + timezone.timedelta(minutes=10)).timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")

    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert r.status_code == 401
    assert "session token cannot be used" in r.json()["detail"]