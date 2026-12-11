"""Tests for the management commands — thin wrappers around tasks."""
from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command

from apps.chopsmart.services.coins import grant_bonus
from apps.chopsmart.models import CoinLot
from apps.core.models import RateLimitBucket

from tests.factories import UserFactory

from datetime import timedelta
from django.utils import timezone


@pytest.mark.django_db
def test_run_expiry_job_command():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:cmd-test", expiry_days=7)
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    out = StringIO()
    call_command("run_expiry_job", stdout=out)
    assert "bonus_expired=1" in out.getvalue()


@pytest.mark.django_db
def test_run_reminder_job_command():
    user = UserFactory()
    grant_bonus(user, 5000, source_ref="promo:cmd", expiry_days=2)

    out = StringIO()
    call_command("run_reminder_job", stdout=out)
    assert "reminders_fired=1" in out.getvalue()


@pytest.mark.django_db
def test_run_expired_reservations_command():
    out = StringIO()
    call_command("run_expired_reservations", stdout=out)
    assert "reservations_voided=" in out.getvalue()


@pytest.mark.django_db
def test_cleanup_rate_limit_buckets_command():
    RateLimitBucket.objects.create(
        key="old-key",
        window_start=timezone.now() - timedelta(hours=48),
        window_seconds=900,
        count=5,
    )
    out = StringIO()
    call_command("cleanup_rate_limit_buckets", stdout=out)
    assert "buckets_deleted=1" in out.getvalue()


@pytest.mark.django_db
def test_run_worker_refuses_when_disabled():
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="PROCRASTINATE_ENABLED"):
        call_command("run_worker")