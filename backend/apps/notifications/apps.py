"""AppConfig for notifications.

Auto-registers concrete providers on startup *if* their keys are set in
settings. Skips auto-registration when pytest is active so tests stay
deterministic — tests opt in via ``register_provider()`` explicitly.
"""
from __future__ import annotations

import sys

from django.apps import AppConfig


def _build_provider_from_settings():
    """Return a configured provider, or ``None`` if nothing is configured.

    Pure function — reads settings, builds a provider, returns it. Does
    not touch the global provider registry. Extracted so tests can exercise
    the logic without going through ``ready()``.
    """
    from django.conf import settings

    from apps.notifications.services.composite import CompositeProvider
    from apps.notifications.services.resend import ResendEmailProvider
    from apps.notifications.services.termii import TermiiSMSProvider

    sms = None
    email = None

    termii_key = getattr(settings, "TERMII_API_KEY", "").strip()
    if termii_key:
        try:
            sms = TermiiSMSProvider(api_key=termii_key)
        except Exception:
            # Misconfiguration — fall through to no SMS provider.
            sms = None

    resend_key = getattr(settings, "RESEND_API_KEY", "").strip()
    if resend_key:
        try:
            email = ResendEmailProvider(api_key=resend_key)
        except Exception:
            email = None

    if sms is None and email is None:
        return None

    return CompositeProvider(sms_provider=sms, email_provider=email)


class NotificationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.notifications"

    def ready(self) -> None:
        # Do not auto-register under pytest — tests use stubs unless
        # they call register_provider() explicitly.
        if "pytest" in sys.modules:
            return

        provider = _build_provider_from_settings()
        if provider is None:
            return

        from apps.notifications.services.providers import register_provider

        register_provider(provider)