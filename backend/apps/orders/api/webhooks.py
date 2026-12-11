"""Paystack webhook receiver.

This router is deliberately outside ``/api/`` — mounted at
``/webhooks/paystack`` so that:
- Caddy can route it without auth middleware
- Cloudflare's rate limiting can be relaxed for Paystack IPs
- It's visually distinct from authenticated API surface

Signature verification is the auth mechanism.
"""
from django.http import HttpRequest
from ninja import Router
from ninja.errors import HttpError

from apps.chopsmart.services.exceptions import (
    WebhookProcessingError,
    WebhookSignatureError,
)
from apps.chopsmart.services.paystack_webhook import handle_webhook

webhooks_router = Router(tags=["webhooks"])


@webhooks_router.post("/paystack")
def paystack_webhook(request: HttpRequest):
    """Receive a Paystack event.

    Returns:
    - 200 on handled or benign-ignored events (Paystack does not retry).
    - 401 on signature failure (Paystack will retry — but a permanent
      signature failure means the secret is misconfigured; retries won't
      help but they're harmless).
    - 500 on processing failure (Paystack retries with backoff).
    """
    raw_body = request.body
    signature = request.headers.get("x-paystack-signature", "")

    try:
        result = handle_webhook(raw_body, signature)
    except WebhookSignatureError as exc:
        raise HttpError(401, str(exc)) from exc
    except WebhookProcessingError as exc:
        # 500 → Paystack retries. Reversal errors and transient DB
        # failures land here.
        raise HttpError(500, str(exc)) from exc

    # Always 200 for anything else — Paystack treats non-2xx as "retry"
    # and we don't want retries for ignored events or already-handled
    # replays.
    return result