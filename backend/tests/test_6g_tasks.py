"""Tests for background task functions — invoked directly, no worker needed."""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.chopsmart.models import CoinLot
from apps.chopsmart.services.coins import grant_bonus, grant_cash
from apps.chopsmart.tasks import (
    run_expired_reservations_task,
    run_expiry_job_task,
    run_reminder_job_task,
)
from apps.core.models import RateLimitBucket
from apps.core.services.rate_limit import (
    cleanup_rate_limit_buckets,
    enforce_rate_limit,
)

from tests.factories import UserFactory


# =========================================================================
# run_expiry_job_task
# =========================================================================


@pytest.mark.django_db
def test_expiry_task_returns_stats():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=7)
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    stats = run_expiry_job_task()
    assert stats == {"bonus_expired": 1, "meal_plan_refunded": 0}


@pytest.mark.django_db
def test_expiry_task_idempotent():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=7)
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    run_expiry_job_task()
    stats2 = run_expiry_job_task()
    assert stats2["bonus_expired"] == 0


# =========================================================================
# run_reminder_job_task
# =========================================================================


@pytest.mark.django_db
def test_reminder_task_returns_count():
    user = UserFactory()
    grant_bonus(user, 5000, source_ref="promo:x", expiry_days=2)
    count = run_reminder_job_task()
    assert count == 1


@pytest.mark.django_db
def test_reminder_task_zero_when_none_expiring():
    count = run_reminder_job_task()
    assert count == 0


# =========================================================================
# run_expired_reservations_task
# =========================================================================


@pytest.mark.django_db
def test_expired_reservations_task():
    from apps.chopsmart.models import CoinReservation
    from apps.chopsmart.services.coins import reserve

    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="r-1")
    CoinReservation.objects.filter(pk=res.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    count = run_expired_reservations_task()
    assert count == 1


# =========================================================================
# cleanup_rate_limit_buckets
# =========================================================================


@pytest.mark.django_db
def test_cleanup_deletes_old_buckets():
    # Create one old bucket
    RateLimitBucket.objects.create(
        key="old-key",
        window_start=timezone.now() - timedelta(hours=48),
        window_seconds=900,
        count=5,
    )
    # Create one recent bucket
    enforce_rate_limit("recent-key", window_seconds=900, max_attempts=5)

    deleted = cleanup_rate_limit_buckets(older_than_hours=24)
    assert deleted == 1
    assert not RateLimitBucket.objects.filter(key="old-key").exists()
    assert RateLimitBucket.objects.filter(key="recent-key").exists()


@pytest.mark.django_db
def test_cleanup_nothing_to_delete():
    deleted = cleanup_rate_limit_buckets(older_than_hours=24)
    assert deleted == 0