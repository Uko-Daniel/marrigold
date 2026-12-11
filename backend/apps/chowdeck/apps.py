"""Chowdeck app config — no signals registered in 8.3a.

Signals for webhook idempotency land in 8.3c. This file exists so
`apps.chowdeck` can be added to `INSTALLED_APPS` without triggering
an import that references modules that don't exist yet.
"""
from __future__ import annotations

from django.apps import AppConfig


class ChowdeckConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.chowdeck"
    verbose_name = "Chowdeck"