from __future__ import annotations

from django.db import models
from django.utils import timezone


class Zone(models.Model):
    """An on-campus batch delivery point (hostel or cluster).

    Off-campus customers do not have a Zone; their Address carries
    street/landmark/lat/lng and they are served by in-house riders
    or Chowdeck.
    """

    name = models.CharField(max_length=80, unique=True)

    # Last moment to place an order for each meal window.
    cutoff_breakfast = models.TimeField(null=True, blank=True)
    cutoff_lunch = models.TimeField(null=True, blank=True)
    cutoff_dinner = models.TimeField(null=True, blank=True)

    # Target time the meal should be ready/handed off for each window.
    serve_time_breakfast = models.TimeField(null=True, blank=True)
    serve_time_lunch = models.TimeField(null=True, blank=True)
    serve_time_dinner = models.TimeField(null=True, blank=True)

    fee_kobo = models.PositiveIntegerField(
        default=0,
        help_text="Delivery fee in kobo. 1 coin = 100 kobo.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name