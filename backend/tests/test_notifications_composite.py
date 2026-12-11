"""Tests for CompositeProvider."""
from __future__ import annotations

import pytest

from apps.notifications.services.composite import CompositeProvider
from apps.notifications.services.exceptions import NotificationDeliveryError

from tests.factories import CapturingProvider


def test_composite_sms_routes_to_sms_provider():
    sms = CapturingProvider()
    composite = CompositeProvider(sms_provider=sms)
    composite.send_sms("+2348011111111", "hi")
    assert sms.sms_calls == [("+2348011111111", "hi")]


def test_composite_sms_raises_when_not_configured():
    composite = CompositeProvider(email_provider=CapturingProvider())
    with pytest.raises(NotificationDeliveryError, match="SMS provider not configured"):
        composite.send_sms("+2348011111111", "hi")


def test_composite_email_routes_to_email_provider():
    email = CapturingProvider()
    composite = CompositeProvider(email_provider=email)
    composite.send_email("a@b.c", "subj", html="h", text="t")
    assert email.email_calls == [("a@b.c", "subj", "h", "t", None)]


def test_composite_email_raises_when_not_configured():
    composite = CompositeProvider(sms_provider=CapturingProvider())
    with pytest.raises(
        NotificationDeliveryError, match="Email provider not configured"
    ):
        composite.send_email("a@b.c", "subj", html="h", text="t")


def test_composite_whatsapp_routes_to_whatsapp_provider():
    wa = CapturingProvider()
    composite = CompositeProvider(whatsapp_provider=wa)
    composite.send_whatsapp("+2348011111111", "hi")
    assert wa.whatsapp_calls == [("+2348011111111", "hi")]


def test_composite_whatsapp_raises_when_not_configured():
    composite = CompositeProvider()
    with pytest.raises(
        NotificationDeliveryError, match="WhatsApp provider not configured"
    ):
        composite.send_whatsapp("+2348011111111", "hi")


def test_composite_all_channels_configured():
    sms = CapturingProvider()
    email = CapturingProvider()
    wa = CapturingProvider()
    composite = CompositeProvider(
        sms_provider=sms,
        email_provider=email,
        whatsapp_provider=wa,
    )
    composite.send_sms("+2348011111111", "sms-body")
    composite.send_email("a@b.c", "subj", html="h", text="t")
    composite.send_whatsapp("+2348011111111", "wa-body")
    assert sms.sms_calls == [("+2348011111111", "sms-body")]
    assert email.email_calls == [("a@b.c", "subj", "h", "t", None)]
    assert wa.whatsapp_calls == [("+2348011111111", "wa-body")]

def test_composite_sub_provider_exceptions_propagate():
    """If the underlying provider raises, CompositeProvider lets it through."""
    sms = CapturingProvider(sms_raises=RuntimeError("termii down"))
    composite = CompositeProvider(sms_provider=sms)
    with pytest.raises(RuntimeError, match="termii down"):
        composite.send_sms("+2348011111111", "hi")