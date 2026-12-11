"""Composite provider — routes each channel to its own sub-provider.

Lets the host configure Termii without Resend, Resend without Termii,
or both together. Each channel is independent:
- ``send_sms`` calls ``sms_provider`` if set, else raises (send_otp
  requires it; notify() catches and records failure).
- ``send_email`` calls ``email_provider`` if set, else raises.
- ``send_whatsapp`` calls ``whatsapp_provider`` if set, else raises.
"""
from __future__ import annotations

from .exceptions import NotificationDeliveryError
from .providers import NotificationProvider


class CompositeProvider(NotificationProvider):
    def __init__(
        self,
        *,
        sms_provider: NotificationProvider | None = None,
        email_provider: NotificationProvider | None = None,
        whatsapp_provider: NotificationProvider | None = None,
    ) -> None:
        self.sms_provider = sms_provider
        self.email_provider = email_provider
        self.whatsapp_provider = whatsapp_provider

    def send_sms(self, phone: str, message: str) -> None:
        if self.sms_provider is None:
            raise NotificationDeliveryError("SMS provider not configured")
        self.sms_provider.send_sms(phone, message)

    def send_email(
        self,
        to: str,
        subject: str,
        *,
        html: str,
        text: str,
        from_email: str | None = None,
    ) -> None:
        if self.email_provider is None:
            raise NotificationDeliveryError("Email provider not configured")
        self.email_provider.send_email(
            to, subject, html=html, text=text, from_email=from_email
        )

    def send_whatsapp(self, phone: str, message: str) -> None:
        if self.whatsapp_provider is None:
            raise NotificationDeliveryError("WhatsApp provider not configured")
        self.whatsapp_provider.send_whatsapp(phone, message)