"""Tests for phone change flow (auth v2 — email-code, single-step)."""
from __future__ import annotations

import pytest
from django.utils import timezone

from apps.users.auth import issue_token
from apps.users.models import OTPCode, OTPPurpose
from apps.notifications.services.providers import (
    get_provider,
    register_provider,
)

from tests.factories import CapturingProvider, UserFactory


@pytest.fixture(autouse=True)
def _restore_stub_provider():
    original = get_provider()
    yield
    register_provider(original)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _extract_code(text_body: str) -> str:
    return "".join(
        c for c in text_body.split("verification code is")[1].split(".")[0]
        if c.isdigit()
    )


# =========================================================================
# Request
# =========================================================================


@pytest.mark.django_db
def test_request_requires_auth(client):
    r = client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": "+2348099999999"},
        content_type="application/json",
    )
    assert r.status_code == 401


@pytest.mark.django_db
def test_request_sends_email_code(client):
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(
        phone_number="+2348011111111", email="tunde@example.com",
    )

    r = client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": "+2348099999999"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["change_token"]
    assert body["expires_at"]

    # Email sent, SMS not
    assert len(provider.email_calls) == 1
    to = provider.email_calls[0][0]
    assert to == "tunde@example.com"
    assert provider.sms_calls == []

    # Single OTP row with the new purpose
    assert OTPCode.objects.filter(
        user=user, purpose=OTPPurpose.PHONE_CHANGE
    ).count() == 1


@pytest.mark.django_db
def test_request_rejects_same_phone(client):
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")

    r = client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": "+2348011111111"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400
    assert "must differ" in r.json()["detail"]


@pytest.mark.django_db
def test_request_rejects_taken_phone(client):
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")
    UserFactory(phone_number="+2348099999999")

    r = client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": "+2348099999999"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 409


@pytest.mark.django_db
def test_request_voids_previous_code(client):
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")

    client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": "+2348099999999"},
        content_type="application/json",
        **_auth(user),
    )
    client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": "+2348088888888"},
        content_type="application/json",
        **_auth(user),
    )

    active = OTPCode.objects.filter(
        user=user,
        purpose=OTPPurpose.PHONE_CHANGE,
        consumed_at__isnull=True,
    )
    assert active.count() == 1


@pytest.mark.django_db
def test_request_rate_limited(client):
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")

    for i in range(3):
        r = client.post(
            "/api/auth/phone/change/request",
            data={"new_phone_number": f"+23480999999{i:02d}"},
            content_type="application/json",
            **_auth(user),
        )
        assert r.status_code == 200, f"attempt {i}: {r.json()}"

    r = client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": "+2348099999999"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 429


# =========================================================================
# Confirm
# =========================================================================


def _request_and_get_code(
    client, user, new_phone="+2348099999999"
) -> tuple[str, str]:
    provider = CapturingProvider()
    register_provider(provider)

    r = client.post(
        "/api/auth/phone/change/request",
        data={"new_phone_number": new_phone},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    token = r.json()["change_token"]
    _, _, _, text_body, _ = provider.email_calls[0]
    return token, _extract_code(text_body)


@pytest.mark.django_db
def test_confirm_happy_path(client):
    user = UserFactory(phone_number="+2348011111111")
    token, code = _request_and_get_code(client, user)

    r = client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": token,
            "new_phone_number": "+2348099999999",
            "code": code,
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["phone_number"] == "+2348099999999"
    assert body["access_token"]

    user.refresh_from_db()
    assert user.phone_number == "+2348099999999"
    assert user.token_version == 1


@pytest.mark.django_db
def test_confirm_old_token_invalidated(client):
    user = UserFactory(phone_number="+2348011111111")
    old_token, _ = issue_token(user)
    change_token, code = _request_and_get_code(client, user)

    client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": change_token,
            "new_phone_number": "+2348099999999",
            "code": code,
        },
        content_type="application/json",
        **_auth(user),
    )

    r = client.get(
        "/api/me",
        HTTP_AUTHORIZATION=f"Bearer {old_token}",
    )
    assert r.status_code == 401
    assert "session invalidated" in r.json()["detail"]


@pytest.mark.django_db
def test_confirm_wrong_code(client):
    user = UserFactory(phone_number="+2348011111111")
    token, _ = _request_and_get_code(client, user)

    r = client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": token,
            "new_phone_number": "+2348099999999",
            "code": "000000",
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400
    user.refresh_from_db()
    assert user.phone_number == "+2348011111111"


@pytest.mark.django_db
def test_confirm_attempts_increment(client):
    user = UserFactory(phone_number="+2348011111111")
    token, _ = _request_and_get_code(client, user)

    client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": token,
            "new_phone_number": "+2348099999999",
            "code": "000000",
        },
        content_type="application/json",
        **_auth(user),
    )

    otp = OTPCode.objects.get(user=user, purpose=OTPPurpose.PHONE_CHANGE)
    assert otp.attempts == 1


@pytest.mark.django_db
def test_confirm_expired_code(client):
    user = UserFactory(phone_number="+2348011111111")
    token, code = _request_and_get_code(client, user)

    OTPCode.objects.filter(
        user=user, purpose=OTPPurpose.PHONE_CHANGE
    ).update(expires_at=timezone.now() - timezone.timedelta(seconds=1))

    r = client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": token,
            "new_phone_number": "+2348099999999",
            "code": code,
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_confirm_change_token_user_mismatch(client):
    user_a = UserFactory(phone_number="+2348011111111")
    user_b = UserFactory(phone_number="+2348012222222")

    token, code = _request_and_get_code(client, user_a)

    r = client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": token,
            "new_phone_number": "+2348099999999",
            "code": code,
        },
        content_type="application/json",
        **_auth(user_b),
    )
    assert r.status_code == 401
    assert "does not match" in r.json()["detail"]


@pytest.mark.django_db
def test_confirm_rejects_when_new_phone_claimed_in_race(client):
    user = UserFactory(phone_number="+2348011111111")
    token, code = _request_and_get_code(client, user)

    UserFactory(phone_number="+2348099999999")

    r = client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": token,
            "new_phone_number": "+2348099999999",
            "code": code,
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 409
    user.refresh_from_db()
    assert user.phone_number == "+2348011111111"


@pytest.mark.django_db
def test_confirm_rejects_mismatched_new_phone(client):
    """Token's new_phone must match the payload's new_phone_number."""
    user = UserFactory(phone_number="+2348011111111")
    token, code = _request_and_get_code(
        client, user, new_phone="+2348099999999"
    )

    r = client.post(
        "/api/auth/phone/change/confirm",
        data={
            "change_token": token,
            "new_phone_number": "+2348088888888",
            "code": code,
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400
    assert "does not match" in r.json()["detail"]