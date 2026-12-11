"""In-app notifications + user channel preferences.

Design:
- A ``Notification`` row IS the in-app channel. If it exists, the
  front end can display it. SMS and email are additional dispatches
  whose status is tracked on the same row.
- ``NotificationPreference`` controls per-user opt-in per channel.
  SMS is opt-in (default off). Email is on by default. WhatsApp is
  opt-in and deferred until Meta approval.
- Notifications are user-facing; OTP is deliberately excluded (it's a
  security artifact, sent directly via SMS, never appears in the feed).
"""
from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.enums import (
    NotificationDeliveryStatus,
    NotificationKind,
)


class Notification(models.Model):
    """A single user-facing notification.

    The row existing === the in-app channel succeeded. SMS/email status
    tracks best-effort dispatch attempts (they never fail this row).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    kind = models.CharField(
        max_length=32, choices=NotificationKind.choices, db_index=True
    )
    title = models.CharField(max_length=120)
    body = models.TextField(help_text="Plain text.")
    payload = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured data for front-end routing (e.g. {'order_id': 42}).",
    )
    link = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Optional deep-link relative path (e.g. '/orders/abc').",
    )

    read_at = models.DateTimeField(null=True, blank=True, db_index=True)
    expires_at = models.DateTimeField(
        null=True, blank=True, db_index=True,
        help_text="Transient notifications (e.g. bonus expiring) get a TTL.",
    )

    sms_status = models.CharField(
        max_length=16,
        choices=NotificationDeliveryStatus.choices,
        default=NotificationDeliveryStatus.SKIPPED,
    )
    sms_attempted_at = models.DateTimeField(null=True, blank=True)
    sms_error = models.CharField(max_length=200, blank=True, default="")

    email_status = models.CharField(
        max_length=16,
        choices=NotificationDeliveryStatus.choices,
        default=NotificationDeliveryStatus.SKIPPED,
    )
    email_attempted_at = models.DateTimeField(null=True, blank=True)
    email_error = models.CharField(max_length=200, blank=True, default="")

    whatsapp_status = models.CharField(
        max_length=16,
        choices=NotificationDeliveryStatus.choices,
        default=NotificationDeliveryStatus.SKIPPED,
    )
    whatsapp_attempted_at = models.DateTimeField(null=True, blank=True)
    whatsapp_error = models.CharField(max_length=200, blank=True, default="")

    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "read_at", "-created_at"]),
            models.Index(fields=["user", "kind", "-created_at"]),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.kind} → {self.user_id}"

    def mark_read(self) -> None:
        if self.read_at is None:
            self.read_at = timezone.now()
            self.save(update_fields=["read_at"])


class NotificationPreference(models.Model):
    """Per-user channel opt-in. One row per user.

    Defaults:
    - ``in_app_enabled``: True (opt-out not exposed yet; row exists for
      completeness and future use).
    - ``email_enabled``: True — email is on by default when the customer
      has an email on file.
    - ``sms_enabled``: False — SMS is opt-in (user's explicit choice).
    - ``whatsapp_enabled``: False — opt-in, deferred channel.
    - ``marketing_email_enabled``: False — strictly opt-in for non-
      transactional email.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    in_app_enabled = models.BooleanField(default=True)
    email_enabled = models.BooleanField(default=True)
    sms_enabled = models.BooleanField(default=False)
    whatsapp_enabled = models.BooleanField(default=False)
    marketing_email_enabled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "notification preference"
        verbose_name_plural = "notification preferences"

    def __str__(self) -> str:
        return f"Prefs for {self.user_id}"

    @classmethod
    def for_user(cls, user) -> "NotificationPreference":
        """Fetch or lazily create the preference row for ``user``."""
        prefs, _ = cls.objects.get_or_create(user=user)
        return prefs