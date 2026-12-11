"""Tests for refund + two-phase withdrawal. Stage 6A."""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.chopsmart.models import CoinTransaction, Withdrawal
from apps.chopsmart.services import payments
from apps.chopsmart.services.coins import (
    get_or_create_wallet,
    grant_bonus,
    grant_cash,
    refund,
    request_withdrawal,
)
from apps.chopsmart.services.exceptions import (
    InsufficientFunds,
    VelocityLimitExceeded,
    WithdrawalError,
)
from apps.core.enums import (
    CoinSourceKind,
    CoinTransactionKind,
    WithdrawalState,
)

from tests.factories import FakePaymentProcessor, UserFactory


_BANK = {"recipient_code": "RCP_test", "account_number": "0123456789"}


# ---------- refund ----------


@pytest.mark.django_db
def test_refund_creates_cash_lot():
    user = UserFactory()
    lot, created = refund(user, 5000, source_ref="order:abc:refund")
    assert created is True
    assert lot.kind == "cash"
    assert lot.source_kind == CoinSourceKind.ORDER_REFUND
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 5000


@pytest.mark.django_db
def test_refund_is_idempotent():
    user = UserFactory()
    lot1, c1 = refund(user, 5000, source_ref="order:abc:refund")
    lot2, c2 = refund(user, 5000, source_ref="order:abc:refund")
    assert c1 is True and c2 is False
    assert lot1.pk == lot2.pk


# ---------- withdrawal: happy path (sync success) ----------


@pytest.mark.django_db
def test_withdrawal_succeeds_synchronously():
    payments.register_processor(FakePaymentProcessor(status="succeeded"))
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")

    withdrawal, txs = request_withdrawal(
        user, 60000, bank_account=_BANK, ref="w-1"
    )

    assert withdrawal.state == WithdrawalState.SUCCEEDED
    assert withdrawal.amount_kobo == 60000
    assert len(txs) == 1
    assert txs[0].kind == CoinTransactionKind.WITHDRAWAL
    assert txs[0].delta_kobo == -60000

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 40000


@pytest.mark.django_db
def test_withdrawal_pending_keeps_state():
    payments.register_processor(FakePaymentProcessor(status="pending"))
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")

    withdrawal, txs = request_withdrawal(
        user, 60000, bank_account=_BANK, ref="w-p"
    )

    assert withdrawal.state == WithdrawalState.PENDING
    assert withdrawal.external_ref.startswith("fake_")
    # Coins are already debited — available cash decreased
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 40000


@pytest.mark.django_db
def test_withdrawal_does_not_touch_bonus():
    payments.register_processor(FakePaymentProcessor(status="succeeded"))
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")
    grant_bonus(user, 50000, source_ref="promo:1", expiry_days=30)

    request_withdrawal(user, 60000, bank_account=_BANK, ref="w-b")

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 40000
    assert wallet.bonus_balance_kobo == 50000


@pytest.mark.django_db
def test_withdrawal_splits_across_lots():
    payments.register_processor(FakePaymentProcessor(status="succeeded"))
    user = UserFactory()
    grant_cash(user, 30000, source_ref="paystack:a")
    grant_cash(user, 30000, source_ref="paystack:b")

    withdrawal, txs = request_withdrawal(
        user, 50000, bank_account=_BANK, ref="w-split"
    )
    assert len(txs) == 2

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 10000


# ---------- withdrawal: validation ----------


@pytest.mark.django_db
def test_withdrawal_below_minimum_rejected():
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")
    with pytest.raises(WithdrawalError):
        request_withdrawal(user, 100, bank_account=_BANK, ref="w-small")


@pytest.mark.django_db
def test_withdrawal_requires_ref():
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")
    with pytest.raises(WithdrawalError, match="ref"):
        request_withdrawal(user, 60000, bank_account=_BANK, ref="")


@pytest.mark.django_db
def test_withdrawal_insufficient_cash():
    user = UserFactory()
    grant_cash(user, 30000, source_ref="paystack:1")
    with pytest.raises(InsufficientFunds):
        request_withdrawal(user, 60000, bank_account=_BANK, ref="w-broke")


# ---------- withdrawal: idempotency ----------


@pytest.mark.django_db
def test_withdrawal_idempotent_on_ref():
    payments.register_processor(FakePaymentProcessor(status="succeeded"))
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")

    w1, txs1 = request_withdrawal(
        user, 60000, bank_account=_BANK, ref="w-idem"
    )
    w2, txs2 = request_withdrawal(
        user, 60000, bank_account=_BANK, ref="w-idem"
    )

    assert w1.pk == w2.pk
    assert len(txs1) == len(txs2)

    # Balance debited only ONCE
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 40000


# ---------- withdrawal: velocity ----------


@pytest.mark.django_db
def test_withdrawal_daily_limit():
    payments.register_processor(FakePaymentProcessor(status="succeeded"))
    user = UserFactory()
    grant_cash(user, 500000, source_ref="paystack:1")

    request_withdrawal(user, 60000, bank_account=_BANK, ref="w-d1")
    request_withdrawal(user, 60000, bank_account=_BANK, ref="w-d2")
    with pytest.raises(VelocityLimitExceeded):
        request_withdrawal(user, 60000, bank_account=_BANK, ref="w-d3")


@pytest.mark.django_db
def test_withdrawal_override_bypasses_daily_limit():
    payments.register_processor(FakePaymentProcessor(status="succeeded"))
    user = UserFactory()
    manager = UserFactory(role="manager")
    grant_cash(user, 500000, source_ref="paystack:1")

    request_withdrawal(user, 60000, bank_account=_BANK, ref="w-o1")
    request_withdrawal(user, 60000, bank_account=_BANK, ref="w-o2")
    w, txs = request_withdrawal(
        user, 60000, bank_account=_BANK, ref="w-o3", override_by=manager
    )
    assert w.state == WithdrawalState.SUCCEEDED
    assert any("override" in (tx.notes or "") for tx in txs)


# ---------- withdrawal: processor failure → reversal ----------


@pytest.mark.django_db
def test_withdrawal_processor_raises_reverses():
    payments.register_processor(
        FakePaymentProcessor(raises=RuntimeError("bank unreachable"))
    )
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")

    withdrawal, txs = request_withdrawal(
        user, 60000, bank_account=_BANK, ref="w-fail"
    )

    assert withdrawal.state == WithdrawalState.FAILED
    assert "bank unreachable" in withdrawal.failure_reason

    # Balance restored via reversal
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 100000

    # Reversal transaction exists
    reversal = CoinTransaction.objects.filter(
        wallet=wallet,
        ref_type="grant",
        ref_id=f"withdrawal_reversal:{withdrawal.pk}",
    ).first()
    assert reversal is not None
    assert reversal.delta_kobo == 60000


@pytest.mark.django_db
def test_withdrawal_processor_returns_failed_reverses():
    payments.register_processor(FakePaymentProcessor(status="failed"))
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")

    withdrawal, txs = request_withdrawal(
        user, 60000, bank_account=_BANK, ref="w-fail-status"
    )

    assert withdrawal.state == WithdrawalState.FAILED
    assert "failed" in withdrawal.failure_reason
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 100000


@pytest.mark.django_db
def test_withdrawal_failed_state_terminal_for_ref():
    """Same ref after failed → returns failed Withdrawal, no re-attempt."""
    payments.register_processor(
        FakePaymentProcessor(raises=RuntimeError("down"))
    )
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:1")

    w1, _ = request_withdrawal(user, 60000, bank_account=_BANK, ref="w-term")
    assert w1.state == WithdrawalState.FAILED

    # Same ref returns the failed one; doesn't call processor again
    w2, _ = request_withdrawal(user, 60000, bank_account=_BANK, ref="w-term")
    assert w2.pk == w1.pk
    assert w2.state == WithdrawalState.FAILED