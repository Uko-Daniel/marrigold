"""Chowdeck webhook endpoint.

Mounted at `/api/webhooks` alongside the Paystack webhook router.
Endpoint is unauthenticated; auth is the signature verification inside
the handler. Fail-closed on any signature issue.
"""
from __future__ import annotations

from ninja import Router, Schema
from ninja.errors import HttpError

from .exceptions import ChowdeckSignatureError, ChowdeckWebhookError
from .webhook import handle_chowdeck_webhook

chowdeck_webhook_router = Router(tags=["webhooks"])


class ChowdeckWebhookResultOut(Schema):
    status: str  # "handled" | "ignored"
    event: str = ""
    message: str = ""


@chowdeck_webhook_router.post("/chowdeck", response=ChowdeckWebhookResultOut)
def chowdeck_webhook(request):
    """Receive a Chowdeck order webhook.

    Signature-verified via ``x-chowdeck-signature`` header. Idempotent
    on order reference. Returns 200 with status="handled" or
    status="ignored" (valid but no-op). 401 for signature failures.
    5xx for transient processing errors, so Chowdeck retries.
    """
    raw_body = request.body
    signature = request.headers.get("x-chowdeck-signature", "")

    try:
        result = handle_chowdeck_webhook(raw_body, signature)
    except ChowdeckSignatureError as exc:
        raise HttpError(401, str(exc)) from exc
    except ChowdeckWebhookError as exc:
        raise HttpError(500, str(exc)) from exc

    return result