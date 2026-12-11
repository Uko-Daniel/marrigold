"""Chowdeck order management client.

Covers the merchant-scoped order endpoints:
- PUT  /merchant/{merchantRef}/order/{orderRef}/accept  (preparation_duration)
- PUT  /merchant/{merchantRef}/order/{orderRef}/reject  (reason)
- PUT  /merchant/{merchantRef}/order/{orderRef}/ready
- GET  /merchant/{merchantRef}/order/{orderRef}

Webhook signature verification is a standalone function; it only needs
CHOWDECK_WEBHOOK_SECRET (not API_KEY / MERCHANT_REF).

Two clients exist:
- ChowdeckClient — real, requires credentials, raises on any failure.
- StubChowdeckClient — dev default. Logs + records calls, never fails.
  Callers can set ``*_raises`` to simulate failures in tests without HTTP.

``get_client()`` picks one based on settings.

UNVERIFIED markers on the field name `preparation_duration` and the
exact success-body shape for accept/reject/ready. If these differ on
live credentials, only this file changes.
"""
from __future__ import annotations

import hashlib
import hmac
import logging

import httpx
from django.conf import settings

from .exceptions import (
    ChowdeckAuthError,
    ChowdeckError,
    ChowdeckNotFound,
    ChowdeckNotConfigured,
    ChowdeckServerError,
    ChowdeckValidationError,
)

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_SECONDS = 15.0

# Reasonable operational bounds. Enforced client-side so a typo
# (preparation_duration=0 or 9999) fails fast without a network call.
_MIN_PREPARATION_MINUTES = 1
_MAX_PREPARATION_MINUTES = 180


# ---------------------------------------------------------------------------
# Webhook signature verification
# ---------------------------------------------------------------------------


def verify_webhook_signature(raw_body: bytes, signature_header: str) -> bool:
    """Verify the ``x-chowdeck-signature`` header on an inbound webhook.

    Fails closed: returns False if either the secret or the header is
    missing. Callers must reject the request on False — never treat
    "missing secret" as "skip verification".

    HMAC-SHA256 over the raw body, hex-encoded.
    UNVERIFIED: if Chowdeck uses base64 or SHA512, only this function
    changes. Non-UTF8 or empty bodies return False.
    """
    secret = getattr(settings, "CHOWDECK_WEBHOOK_SECRET", "").strip()
    if not secret or not signature_header:
        return False
    if not raw_body:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


# ---------------------------------------------------------------------------
# Real client
# ---------------------------------------------------------------------------


class ChowdeckClient:
    """Real Chowdeck client. Raises on any failure."""

    def __init__(
        self,
        api_key: str | None = None,
        merchant_ref: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.api_key = (
            api_key if api_key is not None
            else getattr(settings, "CHOWDECK_API_KEY", "")
        ).strip()
        self.merchant_ref = (
            merchant_ref if merchant_ref is not None
            else getattr(settings, "CHOWDECK_MERCHANT_REF", "")
        ).strip()
        self.base_url = (
            base_url if base_url is not None
            else getattr(settings, "CHOWDECK_BASE_URL", "https://api.chowdeck.com")
        ).rstrip("/")

        if not self.api_key:
            raise ChowdeckNotConfigured(
                "CHOWDECK_API_KEY is not configured"
            )
        if not self.merchant_ref:
            raise ChowdeckNotConfigured(
                "CHOWDECK_MERCHANT_REF is not configured"
            )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _order_url(self, order_reference: str, action: str = "") -> str:
        base = (
            f"{self.base_url}/merchant/{self.merchant_ref}/order/"
            f"{order_reference}"
        )
        return f"{base}/{action}" if action else base

    def _request(
        self, method: str, url: str, payload: dict | None = None,
    ) -> dict:
        """Single HTTP entry point. Maps every response to either a dict
        or a specific exception subclass. Never returns None.
        """
        try:
            response = httpx.request(
                method,
                url,
                json=payload,
                headers=self._headers(),
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise ChowdeckError(
                f"Chowdeck request failed: {exc}"
            ) from exc

        status = response.status_code

        if status in (200, 201, 204):
            # 204/empty-body successes return an empty dict — callers
            # for reject/ready treat this as "void success".
            if not response.content:
                return {}
            try:
                return response.json()
            except ValueError as exc:
                raise ChowdeckError(
                    f"Chowdeck returned non-JSON on {status}: "
                    f"{response.text[:200]}"
                ) from exc

        if status in (401, 403):
            raise ChowdeckAuthError(
                f"Chowdeck auth failed ({status}): {response.text[:200]}"
            )
        if status == 404:
            raise ChowdeckNotFound(
                f"Chowdeck order not found: {response.text[:200]}"
            )
        if status == 400:
            raise ChowdeckValidationError(
                f"Chowdeck rejected request ({status}): {response.text[:200]}"
            )
        if 500 <= status < 600:
            raise ChowdeckServerError(
                f"Chowdeck server error ({status}): {response.text[:200]}"
            )
        raise ChowdeckError(
            f"Chowdeck returned {status}: {response.text[:200]}"
        )

    # --- Public methods ---

    def accept_order(
        self, order_reference: str, *, preparation_duration: int,
    ) -> dict:
        """Accept a received order. Returns the order state dict.

        ``preparation_duration`` is minutes (Chowdeck's field name).
        UNVERIFIED: exact field name.
        """
        if not order_reference:
            raise ChowdeckValidationError("order_reference is required")
        if not (
            _MIN_PREPARATION_MINUTES
            <= preparation_duration
            <= _MAX_PREPARATION_MINUTES
        ):
            raise ChowdeckValidationError(
                f"preparation_duration must be "
                f"{_MIN_PREPARATION_MINUTES}-{_MAX_PREPARATION_MINUTES} minutes, "
                f"got {preparation_duration}"
            )
        return self._request(
            "PUT",
            self._order_url(order_reference, "accept"),
            {"preparation_duration": preparation_duration},
        )

    def reject_order(self, order_reference: str, *, reason: str) -> None:
        """Reject a received order. Returns None on success."""
        if not order_reference:
            raise ChowdeckValidationError("order_reference is required")
        if not reason or not reason.strip():
            raise ChowdeckValidationError("reason is required and must be non-empty")
        self._request(
            "PUT",
            self._order_url(order_reference, "reject"),
            {"reason": reason.strip()},
        )

    def mark_ready(self, order_reference: str) -> None:
        """Signal the order is ready for pickup. Returns None on success."""
        if not order_reference:
            raise ChowdeckValidationError("order_reference is required")
        self._request(
            "PUT",
            self._order_url(order_reference, "ready"),
            {},
        )

    def get_order(self, order_reference: str) -> dict:
        """Fetch current state of an order. Returns the raw payload dict."""
        if not order_reference:
            raise ChowdeckValidationError("order_reference is required")
        return self._request(
            "GET",
            self._order_url(order_reference),
        )


# ---------------------------------------------------------------------------
# Stub client (dev / test without credentials)
# ---------------------------------------------------------------------------


class StubChowdeckClient:
    """Dev default. Records calls, returns canned responses, never fails.

    Tests can inject failure behavior via ``*_raises`` without touching
    the network. Callers must not depend on specific success shapes —
    only that dicts are returned (for ``get_order``/``accept_order``) or
    None (for ``reject_order``/``mark_ready``).
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.accept_raises: Exception | None = None
        self.reject_raises: Exception | None = None
        self.ready_raises: Exception | None = None
        self.get_raises: Exception | None = None
        self.accept_return: dict = {
            "reference": "", "status": "preparing",
        }
        self.get_return: dict = {
            "reference": "", "status": "received",
        }

    def accept_order(
        self, order_reference: str, *, preparation_duration: int,
    ) -> dict:
        self.calls.append({
            "method": "accept",
            "reference": order_reference,
            "preparation_duration": preparation_duration,
        })
        if self.accept_raises is not None:
            raise self.accept_raises
        return {**self.accept_return, "reference": order_reference}

    def reject_order(self, order_reference: str, *, reason: str) -> None:
        self.calls.append({
            "method": "reject",
            "reference": order_reference,
            "reason": reason,
        })
        if self.reject_raises is not None:
            raise self.reject_raises

    def mark_ready(self, order_reference: str) -> None:
        self.calls.append({
            "method": "ready",
            "reference": order_reference,
        })
        if self.ready_raises is not None:
            raise self.ready_raises

    def get_order(self, order_reference: str) -> dict:
        self.calls.append({
            "method": "get",
            "reference": order_reference,
        })
        if self.get_raises is not None:
            raise self.get_raises
        return {**self.get_return, "reference": order_reference}


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


_stub_singleton: StubChowdeckClient | None = None


def _get_stub_singleton() -> StubChowdeckClient:
    """One stub instance per process so .calls accumulate across the app
    lifetime. Tests can clear via ``_stub_singleton.calls.clear()``.
    """
    global _stub_singleton
    if _stub_singleton is None:
        _stub_singleton = StubChowdeckClient()
    return _stub_singleton


def get_client():
    """Return the real client when configured, else the shared stub.

    The stub is returned when API_KEY or MERCHANT_REF is empty — safe
    default for dev/test. Prod must set both or no sync/webhook flow
    will actually reach Chowdeck.
    """
    api_key = getattr(settings, "CHOWDECK_API_KEY", "").strip()
    merchant_ref = getattr(settings, "CHOWDECK_MERCHANT_REF", "").strip()
    if not api_key or not merchant_ref:
        return _get_stub_singleton()
    return ChowdeckClient()


def reset_stub_for_tests() -> None:
    """Clear the stub singleton's accumulated calls. Test-only helper."""
    global _stub_singleton
    _stub_singleton = None