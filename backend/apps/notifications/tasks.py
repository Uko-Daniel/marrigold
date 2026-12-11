"""Notification tasks registered with Procrastinate.

The actual work is in `apps.core.tasks.dispatch_notification_task`; this
module re-exports it so Procrastinate's import paths can find it under
the notifications namespace.
"""
from __future__ import annotations

from apps.core.tasks import dispatch_notification_task

__all__ = ["dispatch_notification_task"]