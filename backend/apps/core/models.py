"""Shared models for the core app."""
from __future__ import annotations

from django.db import models


class RateLimitBucket(models.Model):
    """One fixed-window rate limit counter.

    A bucket is keyed by ``(key, window_start)``. Within one window, ``count``
    is the number of attempts. When ``count >= max_attempts``, further
    attempts in the same window are rejected.

    Buckets are append-only-ish: we update ``count`` in place, but never
    delete manually. Cleanup happens in Stage 6G via a scheduled job that
    removes buckets older than 2× their window.
    """

    key = models.CharField(
        max_length=200,
        db_index=True,
        help_text=(
            "Opaque identifier: e.g. 'login:+2348012345678', "
            "'topup:user:42', 'order:user:42'."
        ),
    )
    window_start = models.DateTimeField(
        db_index=True,
        help_text="Aligned start of the current window (Lagos-local floored).",
    )
    window_seconds = models.PositiveIntegerField(
        help_text="Window length in seconds. Stored so cleanup can filter.",
    )
    count = models.PositiveIntegerField(
        default=0, help_text="Attempts so far in this window."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-window_start"]
        constraints = [
            models.UniqueConstraint(
                fields=["key", "window_start"],
                name="core_rate_limit_bucket_unique_key_window",
            ),
        ]
        indexes = [
            models.Index(fields=["window_start", "window_seconds"]),
        ]

    def __str__(self) -> str:
        return f"{self.key} [{self.window_start.isoformat()}] = {self.count}"