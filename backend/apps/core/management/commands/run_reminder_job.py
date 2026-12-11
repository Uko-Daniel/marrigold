"""Fire bonus-expiry reminders once."""
from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.chopsmart.tasks import run_reminder_job_task


class Command(BaseCommand):
    help = "Fire bonus-expiry reminders (d14/d3/d1)."

    def handle(self, *args, **opts):
        count = run_reminder_job_task()
        self.stdout.write(
            self.style.SUCCESS(f"reminders_fired={count}")
        )