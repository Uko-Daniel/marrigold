"""Tests for /api/me and /api/me/addresses."""
from __future__ import annotations

import pytest

from apps.users.auth import issue_token
from apps.users.models import Address, User

from tests.factories import (
    AddressFactory,
    OrderFactory,
    UserFactory,
    ZoneFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# =========================================================================
# Profile
# =========================================================================


@pytest.mark.django_db
def test_get_me_requires_auth(client):
    r = client.get("/api/me")
    assert r.status_code == 401


@pytest.mark.django_db
def test_get_me_returns_profile(client):
    user = UserFactory(
        full_name="Tunde Adeyemi", email="tunde@example.com", handle="tunde"
    )
    r = client.get("/api/me", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["phone_number"] == user.phone_number
    assert body["full_name"] == "Tunde Adeyemi"
    assert body["handle"] == "tunde"
    assert body["role"] == "customer"


@pytest.mark.django_db
def test_patch_me_updates_full_name_only(client):
    """email is NOT in the update schema under auth v2 — use /email/change/*."""
    user = UserFactory(full_name="Old", email="old@x.com")
    r = client.patch(
        "/api/me",
        data={"full_name": "New Name"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    user.refresh_from_db()
    assert user.full_name == "New Name"
    assert user.email == "old@x.com"  # unchanged


@pytest.mark.django_db
def test_patch_me_email_field_rejected(client):
    """Pydantic schema rejects 'email' as an unknown field."""
    user = UserFactory()
    r = client.patch(
        "/api/me",
        data={"email": "new@x.com"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code in (200, 422)  # depending on Ninja strictness
    user.refresh_from_db()
    assert user.email != "new@x.com"  # never changed via PATCH


@pytest.mark.django_db
def test_patch_me_sets_handle(client):
    user = UserFactory(handle=None)
    r = client.patch(
        "/api/me",
        data={"handle": "tunde_eats"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    user.refresh_from_db()
    assert user.handle == "tunde_eats"


@pytest.mark.django_db
def test_patch_me_handle_lowercased(client):
    user = UserFactory(handle=None)
    r = client.patch(
        "/api/me",
        data={"handle": "TUNDE_EATS"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    user.refresh_from_db()
    assert user.handle == "tunde_eats"


@pytest.mark.django_db
def test_patch_me_handle_validation(client):
    user = UserFactory(handle=None)
    r = client.patch(
        "/api/me",
        data={"handle": "ab"},  # too short
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_patch_me_handle_duplicate(client):
    other = UserFactory(handle="taken")
    user = UserFactory(handle=None)
    r = client.patch(
        "/api/me",
        data={"handle": "taken"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_patch_me_handle_same_value_ok(client):
    user = UserFactory(handle="mine")
    r = client.patch(
        "/api/me",
        data={"handle": "mine"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200


@pytest.mark.django_db
def test_patch_me_clears_handle_with_empty_string(client):
    user = UserFactory(handle="mine")
    r = client.patch(
        "/api/me",
        data={"handle": ""},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    user.refresh_from_db()
    assert user.handle is None


@pytest.mark.django_db
def test_patch_me_ignores_role_and_phone(client):
    """role and phone_number are not in the schema — either ignored or 422."""
    user = UserFactory(role="customer")
    original_phone = user.phone_number
    r = client.patch(
        "/api/me",
        data={"role": "owner", "phone_number": "+2349999999999", "full_name": "X"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code in (200, 422)
    user.refresh_from_db()
    assert user.role == "customer"
    assert user.phone_number == original_phone


# =========================================================================
# Address list
# =========================================================================


@pytest.mark.django_db
def test_list_addresses_requires_auth(client):
    r = client.get("/api/me/addresses")
    assert r.status_code == 401


@pytest.mark.django_db
def test_list_addresses_empty(client):
    user = UserFactory()
    r = client.get("/api/me/addresses", **_auth(user))
    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.django_db
def test_list_addresses_own_only(client):
    user_a = UserFactory()
    user_b = UserFactory()
    AddressFactory(user=user_b, kind="off_campus", street="12 X")
    AddressFactory(user=user_a, kind="off_campus", street="12 Y")

    r = client.get("/api/me/addresses", **_auth(user_a))
    assert r.status_code == 200
    assert len(r.json()) == 1


@pytest.mark.django_db
def test_list_addresses_default_first(client):
    user = UserFactory()
    AddressFactory(user=user, kind="off_campus", street="A", is_default=False)
    AddressFactory(user=user, kind="off_campus", street="B", is_default=True)

    r = client.get("/api/me/addresses", **_auth(user))
    items = r.json()
    assert items[0]["is_default"] is True


# =========================================================================
# Address create
# =========================================================================


@pytest.mark.django_db
def test_create_campus_address(client):
    user = UserFactory()
    zone = ZoneFactory(name="Moremi", is_active=True)
    r = client.post(
        "/api/me/addresses",
        data={"label": "Hostel", "kind": "campus", "zone_id": zone.id},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 201
    body = r.json()
    assert body["zone_id"] == zone.id
    assert body["zone_name"] == "Moremi"


@pytest.mark.django_db
def test_create_campus_address_missing_zone(client):
    user = UserFactory()
    r = client.post(
        "/api/me/addresses",
        data={"label": "Hostel", "kind": "campus"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_create_campus_address_inactive_zone(client):
    user = UserFactory()
    zone = ZoneFactory(is_active=False)
    r = client.post(
        "/api/me/addresses",
        data={"label": "Hostel", "kind": "campus", "zone_id": zone.id},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_create_off_campus_address(client):
    user = UserFactory()
    r = client.post(
        "/api/me/addresses",
        data={
            "label": "Home",
            "kind": "off_campus",
            "street": "12 Bodija Road",
            "landmark": "Near UCH",
            "lat": 7.4,
            "lng": 3.9,
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 201
    body = r.json()
    assert body["street"] == "12 Bodija Road"
    assert body["zone_id"] is None


@pytest.mark.django_db
def test_create_off_campus_address_missing_street(client):
    user = UserFactory()
    r = client.post(
        "/api/me/addresses",
        data={"label": "Home", "kind": "off_campus"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_create_with_default_unsets_previous(client):
    user = UserFactory()
    existing = AddressFactory(
        user=user, kind="off_campus", street="Old", is_default=True
    )
    r = client.post(
        "/api/me/addresses",
        data={
            "label": "New",
            "kind": "off_campus",
            "street": "New street",
            "is_default": True,
        },
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 201
    existing.refresh_from_db()
    assert existing.is_default is False
    new_addr = Address.objects.get(pk=r.json()["id"])
    assert new_addr.is_default is True


# =========================================================================
# Address update
# =========================================================================


@pytest.mark.django_db
def test_patch_address_updates_label(client):
    user = UserFactory()
    addr = AddressFactory(user=user, kind="off_campus", street="X", label="Old")
    r = client.patch(
        f"/api/me/addresses/{addr.id}",
        data={"label": "New label"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    addr.refresh_from_db()
    assert addr.label == "New label"


@pytest.mark.django_db
def test_patch_address_change_kind_campus_to_off_campus(client):
    user = UserFactory()
    zone = ZoneFactory(is_active=True)
    addr = AddressFactory(user=user, kind="campus", zone=zone)
    r = client.patch(
        f"/api/me/addresses/{addr.id}",
        data={"kind": "off_campus", "street": "12 Road"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 200
    addr.refresh_from_db()
    assert addr.kind == "off_campus"
    assert addr.street == "12 Road"
    assert addr.zone_id is None


@pytest.mark.django_db
def test_patch_address_change_to_campus_missing_zone(client):
    user = UserFactory()
    addr = AddressFactory(user=user, kind="off_campus", street="X")
    r = client.patch(
        f"/api/me/addresses/{addr.id}",
        data={"kind": "campus"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_patch_other_users_address_404(client):
    owner = UserFactory()
    other = UserFactory()
    addr = AddressFactory(user=owner, kind="off_campus", street="X")
    r = client.patch(
        f"/api/me/addresses/{addr.id}",
        data={"label": "Hijacked"},
        content_type="application/json",
        **_auth(other),
    )
    assert r.status_code == 404


# =========================================================================
# Address delete
# =========================================================================


@pytest.mark.django_db
def test_delete_address_unused(client):
    user = UserFactory()
    addr = AddressFactory(user=user, kind="off_campus", street="X")
    addr_id = addr.id
    r = client.delete(f"/api/me/addresses/{addr_id}", **_auth(user))
    assert r.status_code == 204
    assert not Address.objects.filter(pk=addr_id).exists()


@pytest.mark.django_db
def test_delete_address_used_in_order_returns_409(client):
    user = UserFactory()
    addr = AddressFactory(user=user, kind="off_campus", street="X")
    OrderFactory(customer=user, address=addr)
    r = client.delete(f"/api/me/addresses/{addr.id}", **_auth(user))
    assert r.status_code == 409


@pytest.mark.django_db
def test_delete_other_users_address_404(client):
    owner = UserFactory()
    other = UserFactory()
    addr = AddressFactory(user=owner, kind="off_campus", street="X")
    r = client.delete(f"/api/me/addresses/{addr.id}", **_auth(other))
    assert r.status_code == 404


# =========================================================================
# Set default
# =========================================================================


@pytest.mark.django_db
def test_set_default_address(client):
    user = UserFactory()
    a1 = AddressFactory(user=user, kind="off_campus", street="A", is_default=True)
    a2 = AddressFactory(user=user, kind="off_campus", street="B", is_default=False)

    r = client.post(
        f"/api/me/addresses/{a2.id}/default", **_auth(user)
    )
    assert r.status_code == 200
    a1.refresh_from_db()
    a2.refresh_from_db()
    assert a1.is_default is False
    assert a2.is_default is True


@pytest.mark.django_db
def test_set_default_idempotent(client):
    user = UserFactory()
    addr = AddressFactory(user=user, kind="off_campus", street="A", is_default=True)
    r = client.post(f"/api/me/addresses/{addr.id}/default", **_auth(user))
    assert r.status_code == 200
    addr.refresh_from_db()
    assert addr.is_default is True


@pytest.mark.django_db
def test_set_default_other_users_address_404(client):
    owner = UserFactory()
    other = UserFactory()
    addr = AddressFactory(user=owner, kind="off_campus", street="X")
    r = client.post(
        f"/api/me/addresses/{addr.id}/default", **_auth(other)
    )
    assert r.status_code == 404
    
# =========================================================================
# Phone number uniqueness
# =========================================================================


@pytest.mark.django_db
def test_user_phone_number_unique_at_model_level():
    """Two User rows cannot share a phone_number."""
    from django.db import IntegrityError, transaction

    UserFactory(phone_number="+2348011111111")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            User.objects.create_user(
                email="other@example.com",          # required now
                phone_number="+2348011111111",
                full_name="Clone",
            )


@pytest.mark.django_db
def test_patch_me_ignores_phone_number_in_payload(client):
    """phone_number is not in the update schema — attempts to set it are ignored."""
    user = UserFactory(phone_number="+2348012345678", role="customer")
    original = user.phone_number

    r = client.patch(
        "/api/me",
        data={
            "phone_number": "+2348099999999",
            "full_name": "Updated Name",
        },
        content_type="application/json",
        **_auth(user),
    )

    assert r.status_code in (200, 422)
    user.refresh_from_db()
    assert user.phone_number == original
    if r.status_code == 200:
        assert user.full_name == "Updated Name"


# =========================================================================
# Email change — dedicated flow
# =========================================================================


def _extract_code(text_body: str) -> str:
    return "".join(
        c for c in text_body.split("verification code is")[1].split(".")[0]
        if c.isdigit()
    )


@pytest.mark.django_db
def test_email_change_request_sends_code(client):
    from tests.factories import CapturingProvider
    from apps.notifications.services.providers import (
        get_provider, register_provider,
    )
    provider = CapturingProvider()
    original = get_provider()
    register_provider(provider)
    try:
        user = UserFactory(email="old@example.com")
        r = client.post(
            "/api/me/email/change/request",
            data={"new_email": "new@example.com"},
            content_type="application/json",
            **_auth(user),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["change_token"]
        assert len(provider.email_calls) == 1
        assert provider.email_calls[0][0] == "new@example.com"
    finally:
        register_provider(original)


@pytest.mark.django_db
def test_email_change_request_rejects_taken_email(client):
    UserFactory(email="taken@example.com")
    user = UserFactory(email="mine@example.com")
    r = client.post(
        "/api/me/email/change/request",
        data={"new_email": "taken@example.com"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 409


@pytest.mark.django_db
def test_email_change_request_rejects_same_email(client):
    user = UserFactory(email="mine@example.com")
    r = client.post(
        "/api/me/email/change/request",
        data={"new_email": "mine@example.com"},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


@pytest.mark.django_db
def test_email_change_confirm_happy_path(client):
    from tests.factories import CapturingProvider
    from apps.notifications.services.providers import (
        get_provider, register_provider,
    )
    provider = CapturingProvider()
    original = get_provider()
    register_provider(provider)
    try:
        user = UserFactory(email="old@example.com")
        req = client.post(
            "/api/me/email/change/request",
            data={"new_email": "new@example.com"},
            content_type="application/json",
            **_auth(user),
        )
        token = req.json()["change_token"]
        _, _, _, text_body, _ = provider.email_calls[0]
        code = _extract_code(text_body)

        r = client.post(
            "/api/me/email/change/confirm",
            data={
                "change_token": token,
                "new_email": "new@example.com",
                "code": code,
            },
            content_type="application/json",
            **_auth(user),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["user"]["email"] == "new@example.com"
        assert body["access_token"]  # fresh JWT for current session

        user.refresh_from_db()
        assert user.email == "new@example.com"
        assert user.email_verified_at is not None
    finally:
        register_provider(original)


@pytest.mark.django_db
def test_email_change_confirm_wrong_code(client):
    from tests.factories import CapturingProvider
    from apps.notifications.services.providers import (
        get_provider, register_provider,
    )
    provider = CapturingProvider()
    original = get_provider()
    register_provider(provider)
    try:
        user = UserFactory(email="old@example.com")
        req = client.post(
            "/api/me/email/change/request",
            data={"new_email": "new@example.com"},
            content_type="application/json",
            **_auth(user),
        )
        token = req.json()["change_token"]

        r = client.post(
            "/api/me/email/change/confirm",
            data={
                "change_token": token,
                "new_email": "new@example.com",
                "code": "000000",
            },
            content_type="application/json",
            **_auth(user),
        )
        assert r.status_code == 400
        user.refresh_from_db()
        assert user.email == "old@example.com"
    finally:
        register_provider(original)