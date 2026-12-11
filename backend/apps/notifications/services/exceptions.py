"""Notification service exceptions."""
from __future__ import annotations


class NotificationError(Exception):
    """Base for notification errors."""


class NotificationDeliveryError(NotificationError):
    """A provider failed to deliver a message (SMS, email, WhatsApp).

    Usually raised from ``send_otp`` when delivery is critical. Regular
    ``notify()`` calls catch this internally and record the failure on
    the Notification row.
    """