"""Invariant tests for Stage 3E coin models.

Structural tests only — Stage 4 tests the service layer (drain,
reserve/capture, expiry jobs).
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.chopsmart.models import (
    CoinLot,
    CoinReservation,
    CoinTransaction,
    CoinWallet,
)

from tests.factories import (
    CoinLotFactory,
    CoinReservationFactory,
    CoinTransactionFactory,
    CoinWalletFactory,
    UserFactory,
)


# --- CoinWallet ---


@pytest.mark.django_db
def test_wallet_one_per_user():
    user = UserFactory()
    CoinWalletFactory(user=user)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CoinWalletFactory(user=user)


@pytest.mark.django_db
def test_wallet_balances_default_zero():
    wallet = CoinWalletFactory()
    assert wallet.cash_balance_kobo == 0
    assert wallet.bonus_balance_kobo == 0
    assert wallet.meal_plan_balance_kobo == 0
    assert wallet.reserved_kobo == 0


@pytest.mark.django_db
def test_wallet_available_kobo():
    wallet = CoinWalletFactory(
        cash_balance_kobo=10000,
        bonus_balance_kobo=5000,
        meal_plan_balance_kobo=2000,
        reserved_kobo=3000,
    )
    assert wallet.total_balance_kobo == 17000
    assert wallet.available_kobo == 14000


# --- CoinLot ---


@pytest.mark.django_db
def test_cash_lot_must_have_no_expiry():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CoinLotFactory(kind="cash", expires_at=timezone.now())


@pytest.mark.django_db
def test_bonus_lot_can_have_expiry():
    expiry = timezone.now() + timedelta(days=60)
    lot = CoinLotFactory(kind="bonus", expires_at=expiry)
    assert lot.expires_at is not None


@pytest.mark.django_db
def test_meal_plan_lot_can_have_expiry():
    lot = CoinLotFactory(
        kind="meal_plan", expires_at=timezone.now() + timedelta(days=7)
    )
    assert lot.expires_at is not None


@pytest.mark.django_db
def test_lot_remaining_cannot_exceed_granted():
    wallet = CoinWalletFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CoinLot.objects.create(
                wallet=wallet,
                kind="cash",
                source_kind="topup",
                granted_kobo=10000,
                remaining_kobo=20000,
            )


@pytest.mark.django_db
def test_lot_default_granted_equal_remaining():
    lot = CoinLotFactory(granted_kobo=15000, remaining_kobo=15000)
    assert lot.granted_kobo == 15000
    assert lot.remaining_kobo == 15000


# --- CoinTransaction ---


@pytest.mark.django_db
def test_transaction_links_to_lot_and_wallet():
    wallet = CoinWalletFactory()
    lot = CoinLotFactory(wallet=wallet)
    tx = CoinTransactionFactory(wallet=wallet, lot=lot)
    assert tx.wallet_id == wallet.id
    assert tx.lot_id == lot.id
    assert list(lot.transactions.all()) == [tx]
    assert list(wallet.transactions.all()) == [tx]


@pytest.mark.django_db
def test_transaction_signed_delta():
    tx_credit = CoinTransactionFactory(delta_kobo=5000)
    tx_debit = CoinTransactionFactory(delta_kobo=-3000)
    assert tx_credit.delta_kobo == 5000
    assert tx_debit.delta_kobo == -3000


# --- CoinReservation ---


@pytest.mark.django_db
def test_reservation_default_active():
    res = CoinReservationFactory()
    assert res.state == "active"
    assert res.resolved_at is None


@pytest.mark.django_db
def test_reservation_unique_per_wallet_ref():
    wallet = CoinWalletFactory()
    CoinReservationFactory(wallet=wallet, ref="order-abc")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CoinReservationFactory(wallet=wallet, ref="order-abc")


@pytest.mark.django_db
def test_reservation_same_ref_different_wallets_ok():
    w1 = CoinWalletFactory()
    w2 = CoinWalletFactory()
    CoinReservationFactory(wallet=w1, ref="order-abc")
    CoinReservationFactory(wallet=w2, ref="order-abc")