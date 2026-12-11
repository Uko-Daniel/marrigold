"""Resend email provider.

Requires ``settings.RESEND_API_KEY``. Sends transactional email via
Resend's REST API (``POST /emails``).

Fields marked ``# UNVERIFIED`` need confirmation against a live account.
"""
from __future__ import annotations

import httpx
from django.conf import settings

from .exceptions import NotificationDeliveryError
from .providers import NotificationProvider

_REQUEST_TIMEOUT_SECONDS = 15.0


class ResendEmailProvider(NotificationProvider):
    def __init__(self, api_key: str | None = None) -> None:
        self.api_key = (
            api_key or getattr(settings, "RESEND_API_KEY", "")
        ).strip()
        if not self.api_key:
            raise NotificationDeliveryError("RESEND_API_KEY is not configured")
        self.from_email = getattr(
            settings, "RESEND_FROM_EMAIL", "noreply@marrigold.ng"
        ).strip()
        self.base_url = getattr(
            settings, "RESEND_BASE_URL", "https://api.resend.com"
        ).rstrip("/")

    def send_email(
        self,
        to: str,
        subject: str,
        *,
        html: str,
        text: str,
        from_email: str | None = None,
    ) -> None:
        # UNVERIFIED: Resend /emails body shape. Docs show:
        # {from, to, subject, html, text} with 'to' as array or string.
        sender = (from_email or self.from_email).strip()
        payload = {
            "from": sender,
            "to": [to],
            "subject": subject,
            "html": html,
            "text": text,
        }

        try:
            response = httpx.post(
                f"{self.base_url}/emails",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise NotificationDeliveryError(
                f"Resend request failed: {exc}"
            ) from exc

        if response.status_code not in (200, 201):
            raise NotificationDeliveryError(
                f"Resend returned {response.status_code}: "
                f"{response.text[:200]}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise NotificationDeliveryError(
                f"Resend returned non-JSON body: {response.text[:200]}"
            ) from exc

        # UNVERIFIED: success body {id: "..."}.
        if not body.get("id"):
            raise NotificationDeliveryError(
                f"Resend response missing 'id': {response.text[:200]}"
            )