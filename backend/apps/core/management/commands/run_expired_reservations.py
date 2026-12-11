"""Void reservations whose TTL expired."""
from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.chopsmart.tasks import run_expired_reservations_task


class Command(BaseCommand):
    help = "Void expired reservations (coins returned to available balance)."

    def handle(self, *args, **opts):
        count = run_expired_reservations_task()
        self.stdout.write(
            self.style.SUCCESS(f"reservations_voided={count}")
        )