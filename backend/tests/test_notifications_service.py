"""Tests for notify() and send_otp().

Auth v2 note (6.10): SMS routing is disabled globally. Tests that need
to exercise the SMS dispatch path pass ``channels_override={"sms": True}``.
Tests for "user has no email" were removed — email is required on every
User at the DB level, so that scenario cannot occur.
"""
from __future__ import annotations

import pytest

from apps.core.enums import NotificationDeliveryStatus, NotificationKind
from apps.notifications.models import Notification
from apps.notifications.services.exceptions import NotificationDeliveryError
from apps.notifications.services.notifications import notify, send_otp
from apps.notifications.services.providers import (
    get_provider,
    register_provider,
)

from tests.factories import (
    CapturingProvider,
    NotificationPreferenceFactory,
    UserFactory,
)


@pytest.fixture(autouse=True)
def _restore_stub_provider():
    original = get_provider()
    yield
    register_provider(original)


_FORCE_SMS = {
    "in_app": True, "sms": True, "email": False, "whatsapp": False,
}


# ---------- notify(): in-app ----------


@pytest.mark.django_db
def test_notify_creates_in_app_row():
    user = UserFactory(
        phone_number="+2348011111111", email="tunde@example.com",
    )
    notif = notify(
        user,
        NotificationKind.ORDER_PLACED,
        context={"order_public_id": "abc12345-6789"},
        link="/orders/abc12345-6789",
    )
    assert notif.pk is not None
    assert notif.user_id == user.id
    assert notif.kind == "order_placed"
    assert "MG-ABC12345" in notif.body
    assert notif.payload == {"order_public_id": "abc12345-6789"}
    assert notif.link == "/orders/abc12345-6789"


@pytest.mark.django_db
def test_notify_missing_context_raises_key_error():
    user = UserFactory()
    with pytest.raises(KeyError):
        notify(user, NotificationKind.ORDER_PLACED, context={})


# ---------- notify(): SMS (forced via channels_override) ----------


@pytest.mark.django_db
def test_notify_sms_skipped_when_opted_out():
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")
    NotificationPreferenceFactory(user=user, sms_enabled=False)

    notif = notify(
        user,
        NotificationKind.ORDER_READY,
        context={"order_public_id": "abc12345"},
        channels_override=_FORCE_SMS,
    )
    assert notif.sms_status == NotificationDeliveryStatus.SKIPPED
    assert provider.sms_calls == []


@pytest.mark.django_db
def test_notify_sms_sent_when_opted_in():
    """SMS routing is off globally; forcing via channels_override exercises
    the dispatch path with opt-in still required."""
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")
    NotificationPreferenceFactory(user=user, sms_enabled=True)

    notif = notify(
        user,
        NotificationKind.ORDER_READY,
        context={"order_public_id": "abc12345"},
        channels_override=_FORCE_SMS,
    )
    assert notif.sms_status == NotificationDeliveryStatus.SENT
    assert len(provider.sms_calls) == 1
    phone, message = provider.sms_calls[0]
    assert phone == "+2348011111111"
    assert "MG-ABC12345" in message
    assert "ready" in message.lower()


@pytest.mark.django_db
def test_notify_sms_skipped_when_routing_disabled():
    """No channels_override + default routing (sms=False) → SMS skipped."""
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")
    NotificationPreferenceFactory(user=user, sms_enabled=True)

    notif = notify(
        user,
        NotificationKind.ORDER_READY,
        context={"order_public_id": "abc12345"},
    )
    assert notif.sms_status == NotificationDeliveryStatus.SKIPPED
    assert provider.sms_calls == []


@pytest.mark.django_db
def test_notify_sms_failure_records_status_does_not_raise():
    provider = CapturingProvider(sms_raises=RuntimeError("termii down"))
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")
    NotificationPreferenceFactory(user=user, sms_enabled=True)

    notif = notify(
        user,
        NotificationKind.ORDER_READY,
        context={"order_public_id": "abc12345"},
        channels_override=_FORCE_SMS,
    )
    assert notif.sms_status == NotificationDeliveryStatus.FAILED
    assert "termii down" in notif.sms_error
    assert notif.sms_attempted_at is not None


# ---------- notify(): email ----------


@pytest.mark.django_db
def test_notify_email_sent_when_enabled():
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(email="tunde@example.com")
    NotificationPreferenceFactory(user=user, email_enabled=True)

    notif = notify(
        user,
        NotificationKind.ORDER_PLACED,
        context={"order_public_id": "abc12345"},
    )
    assert notif.email_status == NotificationDeliveryStatus.SENT
    assert len(provider.email_calls) == 1
    to, _subject, _html, text, from_email = provider.email_calls[0]
    assert to == "tunde@example.com"
    assert "MG-ABC12345" in text
    assert from_email == "kitchen@marrigold.com.ng"


@pytest.mark.django_db
def test_notify_email_uses_noreply_for_money_kinds():
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(email="tunde@example.com")
    NotificationPreferenceFactory(user=user, email_enabled=True)

    notify(
        user,
        NotificationKind.WITHDRAWAL_SUCCEEDED,
        context={"amount_kobo": 500_000},
    )
    assert len(provider.email_calls) == 1
    _, _, _, _, from_email = provider.email_calls[0]
    assert from_email == "noreply@marrigold.com.ng"


@pytest.mark.django_db
def test_notify_email_skipped_when_preference_disabled():
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(email="tunde@example.com")
    NotificationPreferenceFactory(user=user, email_enabled=False)

    notif = notify(
        user,
        NotificationKind.ORDER_PLACED,
        context={"order_public_id": "abc12345"},
    )
    assert notif.email_status == NotificationDeliveryStatus.SKIPPED
    assert provider.email_calls == []


@pytest.mark.django_db
def test_notify_email_failure_records_does_not_raise():
    provider = CapturingProvider(email_raises=RuntimeError("resend 500"))
    register_provider(provider)
    user = UserFactory(email="tunde@example.com")
    NotificationPreferenceFactory(user=user, email_enabled=True)

    notif = notify(
        user,
        NotificationKind.ORDER_PLACED,
        context={"order_public_id": "abc12345"},
    )
    assert notif.email_status == NotificationDeliveryStatus.FAILED
    assert "resend 500" in notif.email_error


# ---------- notify(): WhatsApp (deferred) ----------


@pytest.mark.django_db
def test_notify_whatsapp_skipped_when_routing_disabled():
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory()
    NotificationPreferenceFactory(user=user, whatsapp_enabled=True)

    notif = notify(
        user,
        NotificationKind.ORDER_PLACED,
        context={"order_public_id": "abc12345"},
    )
    assert notif.whatsapp_status == NotificationDeliveryStatus.SKIPPED
    assert provider.whatsapp_calls == []


# ---------- notify(): channels_override ----------


@pytest.mark.django_db
def test_notify_channels_override_forces_attempt():
    provider = CapturingProvider()
    register_provider(provider)
    user = UserFactory(phone_number="+2348011111111")
    NotificationPreferenceFactory(user=user, sms_enabled=True)

    notify(
        user,
        NotificationKind.ORDER_PREPARING,
        context={"order_public_id": "abc12345"},
        channels_override=_FORCE_SMS,
    )
    assert len(provider.sms_calls) == 1


# ---------- send_otp() (SMS still functional, used by /send-otp flows) ----------


@pytest.mark.django_db
def test_send_otp_calls_provider():
    provider = CapturingProvider()
    register_provider(provider)
    send_otp("+2348011111111", "123456")
    assert len(provider.sms_calls) == 1
    phone, message = provider.sms_calls[0]
    assert phone == "+2348011111111"
    assert "123456" in message


@pytest.mark.django_db
def test_send_otp_does_not_create_notification_row():
    provider = CapturingProvider()
    register_provider(provider)
    send_otp("+2348011111111", "123456")
    assert Notification.objects.count() == 0


@pytest.mark.django_db
def test_send_otp_raises_on_failure():
    provider = CapturingProvider(sms_raises=RuntimeError("network down"))
    register_provider(provider)
    with pytest.raises(NotificationDeliveryError, match="OTP SMS failed"):
        send_otp("+2348011111111", "123456")