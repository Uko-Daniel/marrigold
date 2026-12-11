"""Worker entrypoint.

Usage:
    python manage.py run_worker
    python manage.py run_worker --with-scheduler   # also runs periodic jobs

In production, this runs under systemd. In dev, don't run it — the
PROCRASTINATE_ENABLED=0 default means notify_async stays synchronous and
tasks can be triggered manually via `manage.py run_expiry_job` etc.
"""
from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Run the Procrastinate worker."

    def add_arguments(self, parser):
        parser.add_argument(
            "--with-scheduler",
            action="store_true",
            help=(
                "Also run the periodic scheduler (cron). "
                "Only one process should run the scheduler."
            ),
        )

    def handle(self, *args, **opts):
        if not getattr(settings, "PROCRASTINATE_ENABLED", False):
            raise CommandError(
                "PROCRASTINATE_ENABLED is not set. "
                "Enable it and provide a Postgres DATABASE_URL to run a worker."
            )

        from apps.core.tasks import app

        app.run_worker(
            wait=True,
            install_signal_handlers=True,
            listen_notify=True,
            delete_jobs="always" if opts["with_scheduler"] else False,
            with_scheduler=opts["with_scheduler"],
        )