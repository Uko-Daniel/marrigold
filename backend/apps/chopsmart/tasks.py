"""Periodic task wrappers around chopSmart services.

Functions are plain — tests invoke them directly. When Procrastinate is
enabled, each is also registered as a periodic job with a cron schedule.
"""
from __future__ import annotations

from apps.core.tasks import app


@app.task(name="chopsmart.run_expiry_job")
def run_expiry_job_task() -> dict:
    """Expire bonus lots to zero; refund meal-plan lots to cash."""
    from apps.chopsmart.services.coins import run_expiry_job

    return run_expiry_job()


@app.task(name="chopsmart.run_reminder_job")
def run_reminder_job_task() -> int:
    """Fire bonus-expiry reminders (d14/d3/d1)."""
    from apps.chopsmart.services.coins import run_reminder_job

    fired = run_reminder_job()
    return len(fired)


@app.task(name="chopsmart.run_expired_reservations")
def run_expired_reservations_task() -> int:
    """Void reservations whose TTL expired before the kitchen started."""
    from apps.chopsmart.services.coins import run_expired_reservations

    return run_expired_reservations()


# ---------------------------------------------------------------------------
# Periodic schedules — only registered when Procrastinate is enabled.
# Cron format: minute hour day_of_month month day_of_week
# Times are UTC by default. Convert to UTC: Lagos is UTC+1.
# - 6am Lagos = 5am UTC
# - 9am Lagos = 8am UTC
# - 3am Lagos = 2am UTC
# ---------------------------------------------------------------------------

if getattr(app, "periodic", None) is not None:
    # Wrap the same underlying functions as periodic.
    # `@app.periodic` alone also registers the task; we use `periodic(cron=...)`
    # over the already-registered task function.
    try:
        from procrastinate import periodic  # noqa: F401 — only when enabled
    except ImportError:
        pass
    else:
        # 5am UTC daily = 6am Lagos. Expiry sweep.
        app.periodic(cron="0 5 * * *")(
            run_expiry_job_task
        )
        # 8am UTC daily = 9am Lagos. Reminder push.
        app.periodic(cron="0 8 * * *")(
            run_reminder_job_task
        )
        # Every 5 minutes. Reservation TTL sweep.
        app.periodic(cron="*/5 * * * *")(
            run_expired_reservations_task
        )