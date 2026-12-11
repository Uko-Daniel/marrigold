"""Termii SMS provider.

Reference implementation for Nigerian SMS delivery via Termii.
Requires ``settings.TERMII_API_KEY``.

Fields marked ``# UNVERIFIED`` need confirmation against a live Termii
account. Termii sometimes returns HTTP 200 with a body-level error code;
this provider checks both.

⚠️  ChopSmart does NOT handle or secure funds. The host registers their own
Termii account, key, and sender ID. The plugin is a notification dispatcher;
the host owns the SMS rail.
"""
from __future__ import annotations

import httpx
from django.conf import settings

from .exceptions import NotificationDeliveryError
from .providers import NotificationProvider

_REQUEST_TIMEOUT_SECONDS = 15.0


def _normalize_phone(phone: str) -> str:
    """Termii expects ``2348012345678`` (no leading ``+``).

    UNVERIFIED: if the live API rejects numbers without a country code,
    this helper handles the ``+234...`` → ``234...`` common case only.
    """
    return phone.lstrip("+")


class TermiiSMSProvider(NotificationProvider):
    def __init__(self, api_key: str | None = None) -> None:
        self.api_key = (
            api_key or getattr(settings, "TERMII_API_KEY", "")
        ).strip()
        if not self.api_key:
            raise NotificationDeliveryError("TERMII_API_KEY is not configured")
        self.sender_id = getattr(
            settings, "TERMII_SENDER_ID", "MarriGold"
        ).strip()
        self.base_url = getattr(
            settings, "TERMII_BASE_URL", "https://api.ng.termii.com"
        ).rstrip("/")

    def send_sms(self, phone: str, message: str) -> None:
        # UNVERIFIED: Termii's /api/sms/send body shape. Docs show:
        # {api_key, to, from, sms, type: "plain", channel: "generic"}.
        payload = {
            "api_key": self.api_key,
            "to": _normalize_phone(phone),
            "from": self.sender_id,
            "sms": message,
            "type": "plain",
            "channel": "generic",
        }

        try:
            response = httpx.post(
                f"{self.base_url}/api/sms/send",
                json=payload,
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise NotificationDeliveryError(
                f"Termii request failed: {exc}"
            ) from exc

        if response.status_code != 200:
            raise NotificationDeliveryError(
                f"Termii returned {response.status_code}: "
                f"{response.text[:200]}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise NotificationDeliveryError(
                f"Termii returned non-JSON body: {response.text[:200]}"
            ) from exc

        # UNVERIFIED: success body {code: "ok", message_id: "..."}.
        # Error body {code: "error", message: "..."}. If Termii adds more
        # success codes, loosen this check.
        if body.get("code") != "ok":
            raise NotificationDeliveryError(
                f"Termii error: {body.get('message', 'unknown')}"
            )