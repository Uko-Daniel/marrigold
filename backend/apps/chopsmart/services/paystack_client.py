"""Paystack transaction init — inbound payments (top-ups, direct orders).

Different from ``paystack_processor.py`` (which handles outbound transfers).
This client calls Paystack to create a checkout URL the customer pays on.
Webhook reconciles the success.

Requires ``settings.PAYSTACK_SECRET_KEY``.

All fields marked ``# UNVERIFIED`` need confirmation against the sandbox
before production.
"""
from __future__ import annotations

import uuid

import httpx
from django.conf import settings

from .exceptions import PaymentInitError

_PAYSTACK_BASE_URL = "https://api.paystack.co"
_REQUEST_TIMEOUT_SECONDS = 30.0


# Channels we offer on every card-basis Paystack checkout.
# Bank transfer / USSD / QR / Apple Pay all use the same fee model as
# local cards (approx). When this changes, adjust PRICING_MARKUP_BPS too.
PAYSTACK_CHANNELS = [
    "card",
    "bank",
    "bank_transfer",
    "ussd",
    "qr",
    "apple_pay",
]


def paystack_customer_email(user) -> str:
    """Return the email to send to Paystack.

    Customers sign up with phone, not email. Paystack requires an email
    field for transaction init. Synthesize a placeholder when the customer
    hasn't provided one. Recorded as debt — replace with required email
    at signup in a later stage.
    """
    if user.email:
        return user.email
    digits = "".join(c for c in user.phone_number if c.isdigit())
    return f"{digits}@no-email.marrigold.local"


class PaystackClient:
    """Wraps Paystack's transaction initialize + verify endpoints."""

    def __init__(self, secret_key: str | None = None) -> None:
        self.secret_key = (
            secret_key or getattr(settings, "PAYSTACK_SECRET_KEY", "")
        ).strip()
        if not self.secret_key:
            raise PaymentInitError("PAYSTACK_SECRET_KEY is not configured")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.secret_key}",
            "Content-Type": "application/json",
        }

    def initialize_transaction(
        self,
        *,
        email: str,
        amount_kobo: int,
        reference: str | None = None,
        callback_url: str = "",
        metadata: dict | None = None,
        channels: list[str] | None = None,
    ) -> dict:
        """Create a Paystack transaction. Returns
        ``{"authorization_url": str, "access_code": str, "reference": str}``.
        """
        ref = reference or f"mg_{uuid.uuid4().hex[:20]}"
        payload = {
            "email": email,
            "amount": amount_kobo,
            "reference": ref,
            "callback_url": callback_url or getattr(
                settings, "PAYMENT_CALLBACK_URL", ""
            ),
        }
        if metadata:
            payload["metadata"] = metadata
        if channels:
            # UNVERIFIED: Paystack accepts this as documented. Confirm against
            # sandbox on first live transaction. Removing it reverts to
            # Paystack's default channel set.
            payload["channels"] = channels
        try:
            response = httpx.post(
                f"{_PAYSTACK_BASE_URL}/transaction/initialize",
                json=payload,
                headers=self._headers(),
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise PaymentInitError(f"Paystack request failed: {exc}") from exc

        if response.status_code != 200:
            raise PaymentInitError(
                f"Paystack returned {response.status_code}: "
                f"{response.text[:200]}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise PaymentInitError(
                f"non-JSON response: {response.text[:200]}"
            ) from exc

        if not body.get("status"):
            raise PaymentInitError(
                f"Paystack error: {body.get('message', 'unknown')}"
            )

        data = body.get("data", {})
        auth_url = data.get("authorization_url", "")
        access_code = data.get("access_code", "")
        returned_ref = data.get("reference", ref)

        if not auth_url:
            raise PaymentInitError("Paystack returned no authorization_url")

        return {
            "authorization_url": auth_url,
            "access_code": access_code,
            "reference": returned_ref,
        }

    def verify_transaction(self, reference: str) -> dict:
        """Verify a transaction. Fallback when webhook can't reach us.

        Returns the raw ``data`` dict from Paystack.
        """
        try:
            response = httpx.get(
                f"{_PAYSTACK_BASE_URL}/transaction/verify/{reference}",
                headers=self._headers(),
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise PaymentInitError(f"verify request failed: {exc}") from exc

        if response.status_code != 200:
            raise PaymentInitError(
                f"Paystack verify returned {response.status_code}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise PaymentInitError("non-JSON verify response") from exc

        if not body.get("status"):
            raise PaymentInitError(
                f"verify error: {body.get('message', 'unknown')}"
            )

        return body.get("data", {})