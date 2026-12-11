"""Tests for run_expiry_job and run_reminder_job. Stage 4C."""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.chopsmart.models import CoinLot, CoinTransaction
from apps.chopsmart.services.coins import (
    get_or_create_wallet,
    grant_bonus,
    grant_cash,
    grant_meal_plan,
    run_expiry_job,
    run_reminder_job,
)
from apps.core.enums import CoinSourceKind, CoinTransactionKind

from tests.factories import UserFactory


# ---------- run_expiry_job: bonus ----------


@pytest.mark.django_db
def test_expiry_job_zeroes_expired_bonus():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=7)
    # Force the lot to be already expired
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    stats = run_expiry_job()
    assert stats["bonus_expired"] == 1

    lot.refresh_from_db()
    assert lot.remaining_kobo == 0
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.bonus_balance_kobo == 0

    tx = CoinTransaction.objects.get(
        lot=lot, kind=CoinTransactionKind.EXPIRE
    )
    assert tx.delta_kobo == -5000


@pytest.mark.django_db
def test_expiry_job_skips_unexpired_bonus():
    user = UserFactory()
    grant_bonus(user, 5000, source_ref="promo:x", expiry_days=7)
    stats = run_expiry_job()
    assert stats["bonus_expired"] == 0
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.bonus_balance_kobo == 5000


@pytest.mark.django_db
def test_expiry_job_is_idempotent_for_bonus():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=7)
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    run_expiry_job()
    stats_second = run_expiry_job()
    assert stats_second["bonus_expired"] == 0


# ---------- run_expiry_job: meal plan ----------


@pytest.mark.django_db
def test_expiry_job_refunds_expired_meal_plan_to_cash():
    user = UserFactory()
    lot, _ = grant_meal_plan(
        user, 20000, plan_ref="plan:x",
        expires_at=timezone.now() + timedelta(days=7),
    )
    # Force expiry
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    stats = run_expiry_job()
    assert stats["meal_plan_refunded"] == 1

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.meal_plan_balance_kobo == 0
    assert wallet.cash_balance_kobo == 20000

    # The new cash lot exists
    new_lot = CoinLot.objects.get(
        wallet=wallet, source_kind=CoinSourceKind.MEAL_PLAN_REFUND
    )
    assert new_lot.kind == "cash"
    assert new_lot.remaining_kobo == 20000
    assert new_lot.expires_at is None


@pytest.mark.django_db
def test_expiry_job_handles_mixed_kinds():
    user = UserFactory()
    b, _ = grant_bonus(user, 3000, source_ref="promo:b", expiry_days=7)
    m, _ = grant_meal_plan(
        user, 10000, plan_ref="plan:m",
        expires_at=timezone.now() + timedelta(days=7),
    )
    past = timezone.now() - timedelta(seconds=1)
    CoinLot.objects.filter(pk__in=[b.pk, m.pk]).update(expires_at=past)

    stats = run_expiry_job()
    assert stats["bonus_expired"] == 1
    assert stats["meal_plan_refunded"] == 1

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.bonus_balance_kobo == 0
    assert wallet.meal_plan_balance_kobo == 0
    assert wallet.cash_balance_kobo == 10000


@pytest.mark.django_db
def test_expiry_job_does_not_touch_cash():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    run_expiry_job()
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 10000


# ---------- run_reminder_job ----------


@pytest.mark.django_db
def test_reminder_fires_d14_at_10_days():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=10)
    fired = run_reminder_job()
    assert lot in fired
    lot.refresh_from_db()
    assert "d14" in lot.notifications_sent


@pytest.mark.django_db
def test_reminder_fires_d3_at_2_days():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=2)
    fired = run_reminder_job()
    lot.refresh_from_db()
    assert "d3" in lot.notifications_sent
    assert "d14" not in lot.notifications_sent  # did not fire late d14


@pytest.mark.django_db
def test_reminder_fires_d1_at_hours_out():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=1)
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() + timedelta(hours=12)
    )
    run_reminder_job()
    lot.refresh_from_db()
    assert "d1" in lot.notifications_sent


@pytest.mark.django_db
def test_reminder_does_not_refire():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=10)
    run_reminder_job()
    fired_second = run_reminder_job()
    assert lot not in fired_second


@pytest.mark.django_db
def test_reminder_progression():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:x", expiry_days=10)
    # First run: fires d14
    run_reminder_job()
    lot.refresh_from_db()
    assert "d14" in lot.notifications_sent

    # Simulate the lot entering the d3 window
    CoinLot.objects.filter(pk=lot.pk).update(
        expires_at=timezone.now() + timedelta(days=2)
    )
    run_reminder_job()
    lot.refresh_from_db()
    assert "d14" in lot.notifications_sent
    assert "d3" in lot.notifications_sent


@pytest.mark.django_db
def test_reminder_skips_cash_lots():
    user = UserFactory()
    lot, _ = grant_cash(user, 5000, source_ref="paystack:1")
    run_reminder_job()
    lot.refresh_from_db()
    assert not lot.notifications_sent