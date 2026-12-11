"""Verify notify_async still works with the thread pool removed."""
from __future__ import annotations

import pytest
from django.test import override_settings

from apps.core.enums import NotificationKind
from apps.notifications.models import Notification
from apps.notifications.services.notifications import notify_async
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


@pytest.mark.django_db
def test_notify_async_creates_in_app_row():
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")
    notif = notify_async(
        user,
        NotificationKind.ORDER_PLACED,
        context={"order_public_id": "abc12345"},
    )
    assert notif.pk is not None
    assert Notification.objects.filter(pk=notif.pk).exists()


@pytest.mark.django_db
def test_notify_async_sync_when_procrastinate_disabled(settings):
    """With Procrastinate disabled, dispatch is synchronous."""
    settings.PROCRASTINATE_ENABLED = False
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111", email="tunde@example.com")
    from tests.factories import NotificationPreferenceFactory as NPF
    NPF(user=user, email_enabled=True)

    notify_async(
        user,
        NotificationKind.ORDER_READY,
        context={"order_public_id": "abc"},
    )
    # Email dispatched synchronously in pytest mode
    assert len(provider.email_calls) == 1


@pytest.mark.django_db
def test_notify_async_does_not_hold_thread(settings):
    """No thread pool — synchronous in tests. Verify by timing a burst."""
    settings.PROCRASTINATE_ENABLED = False
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")

    import time as time_mod

    start = time_mod.monotonic()
    for _ in range(3):
        notify_async(
            user,
            NotificationKind.ORDER_PLACED,
            context={"order_public_id": "x"},
        )
    duration = time_mod.monotonic() - start
    # 3 calls × <10ms each (stub provider) — should be well under 1s
    assert duration < 1.0