"""Notification service — the single entry point for firing notifications.

Public API:
- ``notify(user, kind, context=...)`` — synchronous fanout. Creates the
  Notification row + dispatches all channels inline. Blocks on provider
  HTTP calls (~300ms). Use for events where the caller is directly waiting.
- ``notify_async(user, kind, context=...)`` — creates the Notification
  row synchronously, dispatches provider calls via a thread pool. Returns
  immediately. Use from ``transaction.on_commit()`` in high-volume paths.
  In tests (pytest in sys.modules), runs fully synchronously.
- ``send_otp(phone, code, ttl_minutes)`` — SMS-only, bypasses the
  Notification model. Raises on failure so the endpoint can return 500.

Neither ``notify()`` nor ``notify_async()`` ever raises for provider
failures — the in-app row is created regardless, and per-channel status
is recorded on the row.
"""
from __future__ import annotations

import logging
import sys
from concurrent.futures import ThreadPoolExecutor

from django.utils import timezone

from apps.core.enums import (
    NotificationDeliveryStatus,
    NotificationKind,
)

from .exceptions import NotificationDeliveryError
from .providers import get_provider

logger = logging.getLogger(__name__)

# Background dispatcher for notify_async in production.
# Replaced by Procrastinate in Stage 6G.
_notify_executor = ThreadPoolExecutor(
    max_workers=5, thread_name_prefix="mg-notify-"
)

# ---------------------------------------------------------------------------
# Routing table
# ---------------------------------------------------------------------------
#
# SMS is DISABLED in production by product decision (6 Dec 2026). Termii
# remains wired, tested, and functional so we can re-enable per-kind by
# flipping a single boolean if the SMS channel is ever required again.
#
# To re-enable SMS for a specific kind: change "sms": False → True on that
# row. To re-enable all: set the value globally and remove this comment.
#
# Email is the sole out-of-app channel for transactional notifications.
# Every customer signup requires a verified email (6.10), so
# ``user.email`` is always non-empty — email delivery is reliable.

DEFAULT_ROUTING = {
    "in_app": True,
    "sms": False,
    "email": False,
    "whatsapp": False,
}

ROUTING = {
    NotificationKind.ORDER_PLACED:         {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.ORDER_CANCELLED:      {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.ORDER_PREPARING:      {"in_app": True, "sms": False, "email": False, "whatsapp": False},
    NotificationKind.ORDER_READY:          {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.ORDER_DISPATCHED:     {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.ORDER_DELIVERED:      {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.PAYMENT_SUCCEEDED:    {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.PAYMENT_FAILED:       {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.WITHDRAWAL_SUCCEEDED: {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.WITHDRAWAL_FAILED:    {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.BONUS_EXPIRING_D14:   {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.BONUS_EXPIRING_D3:    {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.BONUS_EXPIRING_D1:    {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
    NotificationKind.BONUS_EXPIRED:        {"in_app": True, "sms": False, "email": False, "whatsapp": False},
    NotificationKind.PASSWORD_CHANGED:     {"in_app": True, "sms": False, "email": True,  "whatsapp": False},
}


# ---------------------------------------------------------------------------
# Internal: provider fanout
# ---------------------------------------------------------------------------


def _dispatch(notif, user, composed, routing, prefs) -> None:
    """Do provider calls and persist per-channel statuses.

    Never raises. Provider failures are logged and recorded on the row.
    Runs inline (in ``notify``) or in a background thread (in ``notify_async``).
    """
    provider = get_provider()

    # SMS
    if routing.get("sms") and prefs.sms_enabled and user.phone_number:
        try:
            provider.send_sms(user.phone_number, composed.body)
            notif.sms_status = NotificationDeliveryStatus.SENT
        except Exception as exc:
            notif.sms_status = NotificationDeliveryStatus.FAILED
            notif.sms_error = str(exc)[:200]
            logger.warning(
                "SMS dispatch failed for notification %s: %s",
                notif.pk, exc,
            )
        notif.sms_attempted_at = timezone.now()
    else:
        notif.sms_status = NotificationDeliveryStatus.SKIPPED

    # Email
    if routing.get("email") and prefs.email_enabled and user.email:
        try:
            provider.send_email(
                user.email,
                composed.title,
                html=composed.body,
                text=composed.body,
                from_email=composed.from_email,
            )
            notif.email_status = NotificationDeliveryStatus.SENT
        except Exception as exc:
            notif.email_status = NotificationDeliveryStatus.FAILED
            notif.email_error = str(exc)[:200]
            logger.warning(
                "Email dispatch failed for notification %s: %s",
                notif.pk, exc,
            )
        notif.email_attempted_at = timezone.now()
    else:
        notif.email_status = NotificationDeliveryStatus.SKIPPED

    # WhatsApp
    if routing.get("whatsapp") and prefs.whatsapp_enabled and user.phone_number:
        try:
            provider.send_whatsapp(user.phone_number, composed.body)
            notif.whatsapp_status = NotificationDeliveryStatus.SENT
        except Exception as exc:
            notif.whatsapp_status = NotificationDeliveryStatus.FAILED
            notif.whatsapp_error = str(exc)[:200]
            logger.warning(
                "WhatsApp dispatch failed for notification %s: %s",
                notif.pk, exc,
            )
        notif.whatsapp_attempted_at = timezone.now()
    else:
        notif.whatsapp_status = NotificationDeliveryStatus.SKIPPED

    notif.save(
        update_fields=[
            "sms_status", "sms_attempted_at", "sms_error",
            "email_status", "email_attempted_at", "email_error",
            "whatsapp_status", "whatsapp_attempted_at", "whatsapp_error",
        ]
    )


def _create_notification_row(user, kind, composed, context, link, expires_at):
    """Lazy imports keep this module importable from models without cycles."""
    from apps.notifications.models import Notification

    return Notification.objects.create(
        user=user,
        kind=kind,
        title=composed.title,
        body=composed.body,
        payload=context,
        link=link,
        expires_at=expires_at,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def notify(
    user,
    kind: str,
    *,
    context: dict,
    link: str = "",
    expires_at=None,
    channels_override: dict | None = None,
):
    """Synchronous notify. Blocks on provider calls.

    Use from places where the caller is directly waiting (order placement
    endpoints, cancellation endpoints). For batch or webhook paths, use
    ``notify_async`` from inside ``transaction.on_commit``.

    Raises ``KeyError`` if ``context`` is missing a required field for this
    kind — that's a code bug, not a runtime error.
    """
    from apps.notifications.models import NotificationPreference
    from .copy import compose

    composed = compose(kind, context)
    routing = channels_override or ROUTING.get(kind, DEFAULT_ROUTING)
    prefs = NotificationPreference.for_user(user)

    notif = _create_notification_row(
        user, kind, composed, context, link, expires_at
    )
    _dispatch(notif, user, composed, routing, prefs)
    return notif


def notify_async(
    user,
    kind: str,
    *,
    context: dict,
    link: str = "",
    expires_at=None,
    channels_override: dict | None = None,
):
    """Create row synchronously, dispatch provider calls asynchronously.

    Three execution modes (in priority order):

    1. **pytest** (`"pytest" in sys.modules`): synchronous. Tests need
       deterministic ordering with on_commit callbacks.
    2. **Procrastinate enabled** (`PROCRASTINATE_ENABLED=1`): in-app row
       created synchronously; provider dispatch deferred to a worker.
       Requires a running Procrastinate worker.
    3. **Default (dev with Procrastinate disabled)**: fully synchronous
       (thread pool removed). Slower but no infrastructure needed.

    The thread pool path from Stage 6D is **gone** — it silently leaked
    threads and had no retry semantics. Procrastinate handles retries.
    """
    from apps.notifications.models import NotificationPreference
    from .copy import compose

    composed = compose(kind, context)
    routing = channels_override or ROUTING.get(kind, DEFAULT_ROUTING)
    prefs = NotificationPreference.for_user(user)

    notif = _create_notification_row(
        user, kind, composed, context, link, expires_at
    )

    if "pytest" in sys.modules:
        # Deterministic: no deferral in tests.
        _dispatch(notif, user, composed, routing, prefs)
        return notif

    from django.conf import settings

    if getattr(settings, "PROCRASTINATE_ENABLED", False):
        from apps.core.tasks import app as task_app

        try:
            task_app.defer_async(
                "notifications.dispatch",
                notification_id=notif.pk,
            )
        except Exception as exc:
            # Queue down → fall back to sync so the notification still
            # goes out. The in-app row already exists, so this just
            # delays SMS/email slightly.
            logger.warning(
                "notify_async: defer failed (%s) — falling back to sync",
                exc,
            )
            _dispatch(notif, user, composed, routing, prefs)
    else:
        # Dev mode with Procrastinate disabled: sync.
        _dispatch(notif, user, composed, routing, prefs)

    return notif

def send_otp(phone: str, code: str, ttl_minutes: int = 5) -> None:
    """Deliver an OTP code via SMS. Raises on provider failure."""
    message = (
        f"Your MarriGold verification code is {code}. "
        f"Valid for {ttl_minutes} minutes."
    )
    try:
        get_provider().send_sms(phone, message)
    except Exception as exc:
        raise NotificationDeliveryError(
            f"OTP SMS failed: {exc}"
        ) from exc
        
def send_email_code(
    to_email: str,
    code: str,
    *,
    purpose: str = "verify",
    ttl_minutes: int = 5,
) -> None:
    """Deliver a verification code via email. Raises on provider failure.

    Used by: signup verification, password reset, phone change.

    Bypasses the Notification model — codes are security artifacts, not
    user-facing feed items. Same design as ``send_otp``.
    """
    templates = {
        "verify": (
            "Verify your MarriGold email",
            "verify your email",
        ),
        "password_reset": (
            "Reset your MarriGold password",
            "reset your password",
        ),
        "phone_change": (
            "Confirm your MarriGold phone change",
            "confirm your phone change",
        ),
    }
    subject, action = templates.get(
        purpose, ("Your MarriGold code", "use this code")
    )

    text_body = (
        f"Your MarriGold verification code is {code}.\n\n"
        f"Use it to {action}. Valid for {ttl_minutes} minutes.\n\n"
        f"If you didn't request this, ignore this email."
    )
    html_body = (
        f"<p>Your MarriGold verification code is <strong>{code}</strong>.</p>"
        f"<p>Use it to {action}. Valid for {ttl_minutes} minutes.</p>"
        f"<p>If you didn't request this, ignore this email.</p>"
    )

    try:
        get_provider().send_email(
            to_email, subject, html=html_body, text=text_body,
        )
    except Exception as exc:
        raise NotificationDeliveryError(
            f"email code failed: {exc}"
        ) from exc