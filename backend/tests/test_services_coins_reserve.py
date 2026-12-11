"""Tests for the coins service — reserve / capture / void lifecycle.

Stage 4B. The most dangerous batch in the project — if capture is wrong,
money is lost. Every path tested explicitly.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.chopsmart.models import (
    CoinLot,
    CoinReservation,
    CoinTransaction,
    CoinWallet,
)
from apps.chopsmart.services.coins import (
    capture,
    get_or_create_wallet,
    grant_bonus,
    grant_cash,
    reserve,
    run_expired_reservations,
    void,
)
from apps.chopsmart.services.exceptions import (
    InsufficientFunds,
    InvalidAmount,
    ReservationError,
)
from apps.core.enums import ReservationState

from tests.factories import UserFactory


# ==========================================================================
# reserve
# ==========================================================================


@pytest.mark.django_db
def test_reserve_creates_active_reservation():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="order-1")
    assert res.state == ReservationState.ACTIVE
    assert res.amount_kobo == 3000
    assert res.ref == "order-1"
    assert res.expires_at > timezone.now()


@pytest.mark.django_db
def test_reserve_increments_wallet_reserved():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    reserve(user, 3000, ref="r1")
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.reserved_kobo == 3000
    assert wallet.available_kobo == 7000


@pytest.mark.django_db
def test_reserve_rejects_insufficient_funds():
    user = UserFactory()
    grant_cash(user, 1000, source_ref="paystack:1")
    with pytest.raises(InsufficientFunds):
        reserve(user, 5000, ref="r1")


@pytest.mark.django_db
def test_reserve_rejects_zero_and_negative():
    user = UserFactory()
    grant_cash(user, 1000, source_ref="paystack:1")
    with pytest.raises(InvalidAmount):
        reserve(user, 0, ref="r1")
    with pytest.raises(InvalidAmount):
        reserve(user, -100, ref="r1")


@pytest.mark.django_db
def test_reserve_idempotent_on_active_ref():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res1 = reserve(user, 3000, ref="order-1")
    res2 = reserve(user, 3000, ref="order-1")
    assert res1.pk == res2.pk
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.reserved_kobo == 3000  # not doubled


@pytest.mark.django_db
def test_reserve_raises_on_ref_already_captured():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="order-1")
    capture(res)
    with pytest.raises(ReservationError):
        reserve(user, 3000, ref="order-1")


@pytest.mark.django_db
def test_reserve_multiple_stack():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    reserve(user, 3000, ref="r1")
    reserve(user, 2000, ref="r2")
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.reserved_kobo == 5000
    assert wallet.available_kobo == 5000


@pytest.mark.django_db
def test_reserve_voids_expired_first():
    """If an expired ACTIVE reservation exists, reserve sweeps it first."""
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    old = reserve(user, 3000, ref="old")
    # Manually expire it
    CoinReservation.objects.filter(pk=old.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    # Fresh reserve should void the old and succeed
    reserve(user, 2000, ref="new")
    old.refresh_from_db()
    assert old.state == ReservationState.VOIDED
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.reserved_kobo == 2000


# ==========================================================================
# capture
# ==========================================================================


@pytest.mark.django_db
def test_capture_drains_single_lot():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="r1")
    txs = capture(res)

    assert len(txs) == 1
    tx = txs[0]
    assert tx.kind == "spend"
    assert tx.delta_kobo == -3000
    assert tx.ref_id == "r1"

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 7000
    assert wallet.reserved_kobo == 0
    assert wallet.available_kobo == 7000


@pytest.mark.django_db
def test_capture_sets_reservation_state():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="r1")
    capture(res)
    res.refresh_from_db()
    assert res.state == ReservationState.CAPTURED
    assert res.resolved_at is not None


@pytest.mark.django_db
def test_capture_lefo_bonus_before_cash():
    """Bonus lot expiring soon must be drained before cash (never expires)."""
    user = UserFactory()
    # Cash lot: no expiry
    grant_cash(user, 10000, source_ref="paystack:1")
    # Bonus lot: expires in 30 days
    grant_bonus(user, 5000, source_ref="promo:1", expiry_days=30)

    res = reserve(user, 3000, ref="r1")
    txs = capture(res)

    # Only the bonus lot should have been drained
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.bonus_balance_kobo == 2000  # 5000 - 3000
    assert wallet.cash_balance_kobo == 10000  # untouched


@pytest.mark.django_db
def test_capture_lefo_order_by_expiry():
    """Two bonus lots — the one expiring sooner drains first."""
    user = UserFactory()
    grant_bonus(user, 3000, source_ref="promo:short", expiry_days=7)
    grant_bonus(user, 3000, source_ref="promo:long", expiry_days=60)

    res = reserve(user, 2000, ref="r1")
    txs = capture(res)

    # Short-expiry lot should be drained
    short_lot = CoinLot.objects.get(source_ref="promo:short")
    long_lot = CoinLot.objects.get(source_ref="promo:long")
    assert short_lot.remaining_kobo == 1000  # 3000 - 2000
    assert long_lot.remaining_kobo == 3000  # untouched


@pytest.mark.django_db
def test_capture_splits_across_lots():
    """Reservation exceeds one lot — drains across multiple."""
    user = UserFactory()
    grant_bonus(user, 1000, source_ref="promo:a", expiry_days=7)
    grant_bonus(user, 1000, source_ref="promo:b", expiry_days=14)
    grant_cash(user, 1000, source_ref="paystack:1")

    res = reserve(user, 2500, ref="r1")
    txs = capture(res)

    assert len(txs) == 3  # one tx per lot
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    # 1000 + 1000 bonus + 500 from cash = 2500 spent
    assert wallet.bonus_balance_kobo == 0
    assert wallet.cash_balance_kobo == 500


@pytest.mark.django_db
def test_capture_fails_if_lot_expires_during_hold():
    """Lot expires between reserve and capture → InsufficientFunds."""
    user = UserFactory()
    grant_bonus(user, 5000, source_ref="promo:1", expiry_days=7)

    res = reserve(user, 5000, ref="r1")

    # Manually expire the lot
    CoinLot.objects.filter(wallet=get_or_create_wallet(user)).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    with pytest.raises(InsufficientFunds):
        capture(res)

    # Rollback: reservation still ACTIVE, wallet unchanged
    res.refresh_from_db()
    assert res.state == ReservationState.ACTIVE


@pytest.mark.django_db
def test_capture_raises_on_non_active():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="r1")
    void(res)
    with pytest.raises(ReservationError):
        capture(res)


# ==========================================================================
# void
# ==========================================================================


@pytest.mark.django_db
def test_void_releases_reserved():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="r1")
    void(res)

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.reserved_kobo == 0
    assert wallet.cash_balance_kobo == 10000  # untouched
    res.refresh_from_db()
    assert res.state == ReservationState.VOIDED


@pytest.mark.django_db
def test_void_raises_on_captured():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 3000, ref="r1")
    capture(res)
    with pytest.raises(ReservationError):
        void(res)


# ==========================================================================
# run_expired_reservations
# ==========================================================================


@pytest.mark.django_db
def test_run_expired_voids_old_reservations():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    r1 = reserve(user, 3000, ref="r1")
    r2 = reserve(user, 2000, ref="r2")
    # Expire both
    CoinReservation.objects.filter(pk__in=[r1.pk, r2.pk]).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    count = run_expired_reservations()
    assert count == 2

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.reserved_kobo == 0


@pytest.mark.django_db
def test_run_expired_respects_wallet_scope():
    user_a = UserFactory()
    user_b = UserFactory()
    grant_cash(user_a, 10000, source_ref="paystack:a")
    grant_cash(user_b, 10000, source_ref="paystack:b")
    ra = reserve(user_a, 3000, ref="ra")
    rb = reserve(user_b, 3000, ref="rb")
    CoinReservation.objects.filter(pk__in=[ra.pk, rb.pk]).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    wallet_a = get_or_create_wallet(user_a)
    count = run_expired_reservations(wallet=wallet_a)
    assert count == 1
    ra.refresh_from_db()
    rb.refresh_from_db()
    assert ra.state == ReservationState.VOIDED
    assert rb.state == ReservationState.ACTIVE  # not swept


# ==========================================================================
# Reservation is protected from spend by other paths
# ==========================================================================


@pytest.mark.django_db
def test_reserved_coins_block_new_reserve():
    """If wallet has 5000 and one reservation of 3000, next reserve of 3000 fails."""
    user = UserFactory()
    grant_cash(user, 5000, source_ref="paystack:1")
    reserve(user, 3000, ref="r1")
    with pytest.raises(InsufficientFunds):
        reserve(user, 3000, ref="r2")
    # But a reserve of 2000 succeeds
    reserve(user, 2000, ref="r3")