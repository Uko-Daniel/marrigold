"""Procrastinate App + shared background tasks.

The App is created unconditionally so imports never fail. Tasks are
decorated with `@app.task` — the wrapper only activates when a worker
is running. In dev (`PROCRASTINATE_ENABLED=False`), tasks are plain
functions that can be called directly.

`dispatch_notification_task` is the queued work item used by
`notifications.notify_async` when Procrastinate is enabled. It runs
the actual provider fanout outside the HTTP request.
"""
from __future__ import annotations

import logging
import sys

from django.conf import settings

logger = logging.getLogger(__name__)

if getattr(settings, "PROCRASTINATE_ENABLED", False):
    from procrastinate import App, PsycopgConnector

    _db_url = getattr(settings, "PROCRASTINATE_DATABASE_URL", "") or None
    if not _db_url:
        raise RuntimeError(
            "PROCRASTINATE_ENABLED=1 but PROCRASTINATE_DATABASE_URL is empty. "
            "Set it, or set DATABASE_URL, or disable Procrastinate."
        )

    app = App(
        connector=PsycopgConnector(conninfo=_db_url),
        import_paths=[
            "apps.core.tasks",
            "apps.chopsmart.tasks",
            "apps.notifications.tasks",
        ],
    )
else:
    # No-op App shim: `app.task` decorator is identity, `defer` raises.
    class _NoopApp:
        def task(self, *args, **kwargs):
            # Support both `@app.task` and `@app.task(name=...)`
            if args and callable(args[0]) and not kwargs:
                return args[0]

            def _decorator(fn):
                return fn

            return _decorator

        def periodic(self, *args, **kwargs):
            # Same shape as task decorator
            return self.task(*args, **kwargs)

        async def defer_async(self, *args, **kwargs):
            raise RuntimeError(
                "Procrastinate is disabled (PROCRASTINATE_ENABLED=0). "
                "Set the env var to enqueue real background tasks."
            )

        def with_connector(self, *args, **kwargs):
            return self

    app = _NoopApp()


# ---------------------------------------------------------------------------
# Shared task: dispatch a notification
# ---------------------------------------------------------------------------


@app.task(name="notifications.dispatch")
def dispatch_notification_task(notification_id: int) -> None:
    """Re-run provider dispatch for an existing Notification row.

    Used by ``notify_async`` when Procrastinate is enabled. The row is
    created synchronously in the request (fast); this task does the slow
    provider HTTP calls in a worker process.

    Idempotent-safe: if the notification was already dispatched, running
    again just re-attempts delivery for channels that are still in a
    non-terminal state. The `Notification` row tracks status per channel,
    so a replay of a successfully-dispatched notification is a no-op
    (the provider receives a duplicate only if `sms_status == SENT` on a
    row that a bug forgot to mark — realistic but rare).
    """
    from apps.notifications.models import (
        Notification,
        NotificationPreference,
    )
    from apps.notifications.services.copy import compose
    from apps.notifications.services.notifications import _dispatch

    try:
        notif = Notification.objects.select_related("user").get(
            pk=notification_id
        )
    except Notification.DoesNotExist:
        logger.warning(
            "dispatch_notification_task: notification %s not found",
            notification_id,
        )
        return

    user = notif.user
    try:
        composed = compose(notif.kind, notif.payload or {})
    except Exception as exc:
        logger.warning(
            "dispatch_notification_task: compose failed for notif %s: %s",
            notification_id, exc,
        )
        return

    prefs = NotificationPreference.for_user(user)

    from apps.notifications.services.notifications import ROUTING, DEFAULT_ROUTING

    routing = ROUTING.get(notif.kind, DEFAULT_ROUTING)

    try:
        _dispatch(notif, user, composed, routing, prefs)
    except Exception as exc:
        # _dispatch swallows provider exceptions internally; anything
        # reaching here is unexpected.
        logger.exception(
            "dispatch_notification_task: unexpected failure for notif %s: %s",
            notification_id, exc,
        )