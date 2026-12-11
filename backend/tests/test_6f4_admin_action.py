"""Tests for the admin logout_everywhere action."""
from __future__ import annotations

import pytest
from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory
from django.utils import timezone
from django.contrib.messages.storage.fallback import FallbackStorage

from apps.users.admin import UserAdmin
from apps.users.auth import decode_token, issue_token
from apps.users.models import User

from tests.factories import UserFactory

def _admin_request_with_messages(rf_request, user):
    """Attach message storage to a RequestFactory request.

    The admin action calls ``self.message_user``, which needs
    ``request._messages`` from MessageMiddleware. RequestFactory doesn't
    install middleware, so we wire it manually here.
    """
    rf_request.user = user
    rf_request.session = {}
    rf_request._messages = FallbackStorage(rf_request)
    return rf_request

@pytest.mark.django_db
def test_logout_everywhere_bumps_token_version():
    admin_user = UserFactory(role="owner", is_staff=True, is_superuser=True)
    target_a = UserFactory()
    target_b = UserFactory()

    # Both start at version 0
    assert target_a.token_version == 0
    assert target_b.token_version == 0

    site = AdminSite()
    model_admin = UserAdmin(User, site)
    request = _admin_request_with_messages(
        RequestFactory().post("/admin/users/user/"), admin_user
    )

    qs = User.objects.filter(pk__in=[target_a.pk, target_b.pk])

    # Invoke action
    model_admin.logout_everywhere(request, qs)

    target_a.refresh_from_db()
    target_b.refresh_from_db()
    assert target_a.token_version == 1
    assert target_b.token_version == 1


@pytest.mark.django_db
def test_logout_everywhere_invalidates_tokens(client):
    admin_user = UserFactory(role="owner", is_staff=True, is_superuser=True)
    target = UserFactory(role="customer")
    token, _ = issue_token(target)

    # Token works before action
    r = client.get("/api/me", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert r.status_code == 200

    site = AdminSite()
    model_admin = UserAdmin(User, site)
    request = _admin_request_with_messages(
        RequestFactory().post("/admin/users/user/"), admin_user
    )

    qs = User.objects.filter(pk=target.pk)
    model_admin.logout_everywhere(request, qs)

    # Token now invalidated
    r = client.get("/api/me", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert r.status_code == 401
    assert "session invalidated" in r.json()["detail"]


@pytest.mark.django_db
def test_logout_everywhere_excludes_acting_admin():
    """The admin running the action is not logged out themselves."""
    admin_user = UserFactory(role="owner", is_staff=True, is_superuser=True)
    other_user = UserFactory()

    site = AdminSite()
    model_admin = UserAdmin(User, site)
    request = _admin_request_with_messages(
        RequestFactory().post("/admin/users/user/"), admin_user
    )

    # Admin selects both themselves and another user
    qs = User.objects.filter(pk__in=[admin_user.pk, other_user.pk])
    model_admin.logout_everywhere(request, qs)

    admin_user.refresh_from_db()
    other_user.refresh_from_db()
    assert admin_user.token_version == 0  # unchanged (self-excluded)
    assert other_user.token_version == 1  # bumped


@pytest.mark.django_db
def test_logout_everywhere_increments_not_resets():
    """Running the action twice bumps twice — not back to 0."""
    admin_user = UserFactory(role="owner", is_staff=True, is_superuser=True)
    target = UserFactory()
    User.objects.filter(pk=target.pk).update(token_version=5)
    target.refresh_from_db()

    site = AdminSite()
    model_admin = UserAdmin(User, site)
    request = _admin_request_with_messages(
        RequestFactory().post("/admin/users/user/"), admin_user
    )

    qs = User.objects.filter(pk=target.pk)
    model_admin.logout_everywhere(request, qs)
    model_admin.logout_everywhere(request, qs)

    target.refresh_from_db()
    assert target.token_version == 7  # 5 + 1 + 1