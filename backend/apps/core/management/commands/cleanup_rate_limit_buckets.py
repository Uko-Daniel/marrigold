"""Delete rate-limit buckets older than 24h."""
from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.core.services.rate_limit import cleanup_rate_limit_buckets


class Command(BaseCommand):
    help = "Delete rate-limit buckets whose window ended more than 24h ago."

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours",
            type=int,
            default=24,
            help="Delete buckets older than this many hours (default 24).",
        )

    def handle(self, *args, **opts):
        deleted = cleanup_rate_limit_buckets(older_than_hours=opts["hours"])
        self.stdout.write(
            self.style.SUCCESS(f"buckets_deleted={deleted}")
        )