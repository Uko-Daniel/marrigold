"""Tests for the coins service — grant path only.

Stage 4A. No spend, no refund, no withdrawal, no expiry — those come in
sub-stages 4B–4F.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.chopsmart.models import CoinLot, CoinTransaction, CoinWallet
from apps.chopsmart.services.coins import (
    get_or_create_wallet,
    grant_bonus,
    grant_cash,
    grant_meal_plan,
)
from apps.chopsmart.services.exceptions import InvalidAmount, InvalidExpiry
from apps.core.enums import CoinKind, CoinSourceKind, CoinTransactionKind

from tests.factories import UserFactory


# --- Helper ---


def _assert_cache_matches_lots(wallet: CoinWallet) -> None:
    """Invariant: wallet cache == sum of live lots, per kind."""
    wallet.refresh_from_db()
    by_kind = {"cash": 0, "bonus": 0, "meal_plan": 0}
    for lot in wallet.lots.all():
        by_kind[lot.kind] += lot.remaining_kobo
    assert wallet.cash_balance_kobo == by_kind["cash"], "cash cache drift"
    assert wallet.bonus_balance_kobo == by_kind["bonus"], "bonus cache drift"
    assert wallet.meal_plan_balance_kobo == by_kind["meal_plan"], "meal_plan cache drift"


# --- Wallet creation ---


@pytest.mark.django_db
def test_get_or_create_wallet_creates_on_first_call():
    user = UserFactory()
    assert not CoinWallet.objects.filter(user=user).exists()
    wallet = get_or_create_wallet(user)
    assert wallet.pk is not None
    assert wallet.user_id == user.id


@pytest.mark.django_db
def test_get_or_create_wallet_returns_existing():
    user = UserFactory()
    w1 = get_or_create_wallet(user)
    w2 = get_or_create_wallet(user)
    assert w1.pk == w2.pk


# --- grant_cash ---


@pytest.mark.django_db
def test_grant_cash_creates_lot_and_transaction():
    user = UserFactory()
    lot, created = grant_cash(user, 10000, source_ref="paystack:abc")
    assert created is True
    assert lot.kind == CoinKind.CASH
    assert lot.granted_kobo == 10000
    assert lot.remaining_kobo == 10000
    assert lot.expires_at is None
    assert lot.source_kind == CoinSourceKind.TOPUP

    tx = CoinTransaction.objects.get(lot=lot)
    assert tx.kind == CoinTransactionKind.GRANT
    assert tx.delta_kobo == 10000
    assert tx.wallet_balance_after_kobo == 10000


@pytest.mark.django_db
def test_grant_cash_updates_wallet_cache():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    grant_cash(user, 5000, source_ref="paystack:2")
    wallet = get_or_create_wallet(user)
    assert wallet.cash_balance_kobo == 15000
    _assert_cache_matches_lots(wallet)


@pytest.mark.django_db
def test_grant_cash_is_idempotent_on_source_ref():
    user = UserFactory()
    lot1, created1 = grant_cash(user, 10000, source_ref="paystack:abc")
    lot2, created2 = grant_cash(user, 10000, source_ref="paystack:abc")
    assert created1 is True
    assert created2 is False
    assert lot1.pk == lot2.pk

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 10000  # not doubled
    assert CoinTransaction.objects.filter(lot=lot1).count() == 1


@pytest.mark.django_db
def test_grant_cash_different_source_ref_creates_new_lot():
    user = UserFactory()
    lot1, _ = grant_cash(user, 10000, source_ref="paystack:a")
    lot2, _ = grant_cash(user, 5000, source_ref="paystack:b")
    assert lot1.pk != lot2.pk
    wallet = get_or_create_wallet(user)
    assert wallet.cash_balance_kobo == 15000


@pytest.mark.django_db
def test_grant_cash_empty_source_ref_allows_multiple_grants():
    user = UserFactory()
    lot1, c1 = grant_cash(user, 1000, source_ref="")
    lot2, c2 = grant_cash(user, 1000, source_ref="")
    assert c1 is True and c2 is True
    assert lot1.pk != lot2.pk
    wallet = get_or_create_wallet(user)
    assert wallet.cash_balance_kobo == 2000


@pytest.mark.django_db
def test_grant_cash_rejects_zero_and_negative():
    user = UserFactory()
    with pytest.raises(InvalidAmount):
        grant_cash(user, 0)
    with pytest.raises(InvalidAmount):
        grant_cash(user, -500)


# --- grant_bonus ---


@pytest.mark.django_db
def test_grant_bonus_uses_default_expiry():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, source_ref="promo:WELCOME")
    assert lot.kind == CoinKind.BONUS
    assert lot.expires_at is not None
    delta = lot.expires_at - timezone.now()
    # Default 60 days ± a small margin
    assert timedelta(days=59, hours=23) < delta < timedelta(days=60, hours=1)


@pytest.mark.django_db
@override_settings(BONUS_COIN_EXPIRY_DAYS=14)
def test_grant_bonus_respects_global_setting():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000)
    delta = lot.expires_at - timezone.now()
    assert timedelta(days=13, hours=23) < delta < timedelta(days=14, hours=1)


@pytest.mark.django_db
def test_grant_bonus_expiry_override():
    user = UserFactory()
    lot, _ = grant_bonus(user, 5000, expiry_days=7)
    delta = lot.expires_at - timezone.now()
    assert timedelta(days=6, hours=23) < delta < timedelta(days=7, hours=1)


@pytest.mark.django_db
def test_grant_bonus_rejects_nonpositive_days():
    user = UserFactory()
    with pytest.raises(InvalidExpiry):
        grant_bonus(user, 5000, expiry_days=0)
    with pytest.raises(InvalidExpiry):
        grant_bonus(user, 5000, expiry_days=-1)


@pytest.mark.django_db
def test_grant_bonus_updates_wallet_cache():
    user = UserFactory()
    grant_bonus(user, 3000, source_ref="promo:A")
    grant_bonus(user, 2000, source_ref="promo:B")
    wallet = get_or_create_wallet(user)
    assert wallet.bonus_balance_kobo == 5000
    _assert_cache_matches_lots(wallet)


# --- grant_meal_plan ---


@pytest.mark.django_db
def test_grant_meal_plan_requires_future_expiry():
    user = UserFactory()
    past = timezone.now() - timedelta(days=1)
    with pytest.raises(InvalidExpiry):
        grant_meal_plan(user, 20000, plan_ref="plan:1", expires_at=past)


@pytest.mark.django_db
def test_grant_meal_plan_succeeds():
    user = UserFactory()
    future = timezone.now() + timedelta(days=7)
    lot, created = grant_meal_plan(
        user, 20000, plan_ref="plan:1", expires_at=future
    )
    assert created is True
    assert lot.kind == CoinKind.MEAL_PLAN
    assert lot.expires_at == future
    wallet = get_or_create_wallet(user)
    assert wallet.meal_plan_balance_kobo == 20000
    _assert_cache_matches_lots(wallet)


@pytest.mark.django_db
def test_grant_meal_plan_naive_datetime_is_coerced_to_utc():
    user = UserFactory()
    from datetime import datetime
    naive = datetime.utcnow() + timedelta(days=7)
    lot, _ = grant_meal_plan(user, 10000, plan_ref="plan:x", expires_at=naive)
    assert lot.expires_at.tzinfo is not None


# --- Mixed-kind independence ---


@pytest.mark.django_db
def test_mixed_grants_keep_balances_independent():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    grant_bonus(user, 3000, source_ref="promo:1")
    grant_meal_plan(
        user,
        20000,
        plan_ref="plan:1",
        expires_at=timezone.now() + timedelta(days=7),
    )
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 10000
    assert wallet.bonus_balance_kobo == 3000
    assert wallet.meal_plan_balance_kobo == 20000
    assert wallet.total_balance_kobo == 33000
    assert wallet.available_kobo == 33000  # no reservations yet
    _assert_cache_matches_lots(wallet)