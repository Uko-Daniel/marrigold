"""Tests for Notification and NotificationPreference models."""
from __future__ import annotations

import pytest
from django.utils import timezone

from apps.core.enums import NotificationKind
from apps.notifications.models import Notification, NotificationPreference

from tests.factories import (
    NotificationFactory,
    NotificationPreferenceFactory,
    UserFactory,
)


# ---------- NotificationPreference ----------


@pytest.mark.django_db
def test_prefs_defaults_sms_off_email_on():
    prefs = NotificationPreferenceFactory()
    assert prefs.in_app_enabled is True
    assert prefs.email_enabled is True
    assert prefs.sms_enabled is False
    assert prefs.whatsapp_enabled is False
    assert prefs.marketing_email_enabled is False


@pytest.mark.django_db
def test_prefs_for_user_creates_lazily():
    user = UserFactory()
    assert not NotificationPreference.objects.filter(user=user).exists()
    prefs = NotificationPreference.for_user(user)
    assert prefs.user_id == user.id
    # Second call returns same row
    prefs2 = NotificationPreference.for_user(user)
    assert prefs2.pk == prefs.pk


@pytest.mark.django_db
def test_prefs_one_per_user():
    from django.db import IntegrityError, transaction
    user = UserFactory()
    NotificationPreferenceFactory(user=user)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            NotificationPreferenceFactory(user=user)


# ---------- Notification ----------


@pytest.mark.django_db
def test_notification_creates_with_defaults():
    notif = NotificationFactory()
    assert notif.read_at is None
    assert notif.sms_status == "skipped"
    assert notif.email_status == "skipped"
    assert notif.whatsapp_status == "skipped"
    assert notif.payload == {}
    assert notif.created_at is not None


@pytest.mark.django_db
def test_notification_mark_read_idempotent():
    notif = NotificationFactory()
    assert notif.read_at is None
    notif.mark_read()
    first_read = notif.read_at
    assert first_read is not None
    # Second mark_read does not change timestamp
    notif.mark_read()
    assert notif.read_at == first_read


@pytest.mark.django_db
def test_notification_str():
    notif = NotificationFactory(kind=NotificationKind.ORDER_READY)
    s = str(notif)
    assert "order_ready" in s


@pytest.mark.django_db
def test_notification_cascade_on_user_delete():
    user = UserFactory()
    NotificationFactory(user=user)
    assert Notification.objects.filter(user=user).count() == 1
    user.delete()
    assert Notification.objects.filter(user_id=user.id).count() == 0


@pytest.mark.django_db
def test_notification_kind_choices():
    """All enum values can be used."""
    for kind in NotificationKind.values:
        n = NotificationFactory(kind=kind)
        assert n.kind == kind


@pytest.mark.django_db
def test_notification_expires_at_nullable():
    notif = NotificationFactory(expires_at=None)
    assert notif.expires_at is None
    # Can set explicit future expiry
    future = timezone.now() + timezone.timedelta(days=30)
    notif.expires_at = future
    notif.save(update_fields=["expires_at"])
    notif.refresh_from_db()
    assert notif.expires_at is not None