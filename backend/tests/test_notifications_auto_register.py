"""Tests for apps.ready() provider auto-registration logic."""
from __future__ import annotations

import pytest
from django.test import override_settings

from apps.notifications.apps import _build_provider_from_settings
from apps.notifications.services.composite import CompositeProvider
from apps.notifications.services.resend import ResendEmailProvider
from apps.notifications.services.termii import TermiiSMSProvider


@override_settings(TERMII_API_KEY="", RESEND_API_KEY="")
def test_build_provider_none_when_no_keys():
    assert _build_provider_from_settings() is None


@override_settings(TERMII_API_KEY="tl_key", RESEND_API_KEY="")
def test_build_provider_sms_only():
    provider = _build_provider_from_settings()
    assert isinstance(provider, CompositeProvider)
    assert isinstance(provider.sms_provider, TermiiSMSProvider)
    assert provider.email_provider is None


@override_settings(TERMII_API_KEY="", RESEND_API_KEY="re_key")
def test_build_provider_email_only():
    provider = _build_provider_from_settings()
    assert isinstance(provider, CompositeProvider)
    assert provider.sms_provider is None
    assert isinstance(provider.email_provider, ResendEmailProvider)


@override_settings(TERMII_API_KEY="tl_key", RESEND_API_KEY="re_key")
def test_build_provider_both():
    provider = _build_provider_from_settings()
    assert isinstance(provider.sms_provider, TermiiSMSProvider)
    assert isinstance(provider.email_provider, ResendEmailProvider)