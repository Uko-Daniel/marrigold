"""Run the expiry job once, synchronously.

Usage:
    python manage.py run_expiry_job

In production this same logic runs nightly via Procrastinate's scheduler.
In dev, trigger it manually when testing.
"""
from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.chopsmart.tasks import run_expiry_job_task


class Command(BaseCommand):
    help = "Expire bonus lots and refund expired meal-plan lots to cash."

    def handle(self, *args, **opts):
        stats = run_expiry_job_task()
        self.stdout.write(
            self.style.SUCCESS(
                f"bonus_expired={stats['bonus_expired']} "
                f"meal_plan_refunded={stats['meal_plan_refunded']}"
            )
        )