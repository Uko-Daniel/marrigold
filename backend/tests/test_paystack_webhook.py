"""Tests for paystack_webhook."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.chopsmart.models import CoinLot, Payment, Withdrawal
from apps.chopsmart.services.exceptions import (
    WebhookProcessingError,
    WebhookSignatureError,
)
from apps.chopsmart.services.paystack_webhook import (
    handle_webhook,
    verify_signature,
)
from apps.chopsmart.services.coins import grant_cash
from apps.core.enums import (
    CoinSourceKind,
    CoinTransactionKind,
    PaymentState,
    WithdrawalState,
)

from tests.factories import (
    PaymentFactory,
    UserFactory,
    WithdrawalFactory,
    make_paystack_webhook_payload,
)


_WEBHOOK_SECRET = "sk_test_webhook_secret_xyz_32_bytes_long!"


# ---------- Signature ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_verify_signature_good():
    body, sig = make_paystack_webhook_payload(
        "test", {}, secret=_WEBHOOK_SECRET
    )
    assert verify_signature(body, sig) is True


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_verify_signature_bad():
    body = b'{"event":"test","data":{}}'
    assert verify_signature(body, "deadbeef") is False


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY="")
def test_verify_signature_no_secret():
    body = b'{"event":"test","data":{}}'
    assert verify_signature(body, "anything") is False


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_handle_webhook_bad_signature():
    body = b'{"event":"test","data":{}}'
    with pytest.raises(WebhookSignatureError, match="invalid signature"):
        handle_webhook(body, "wrong")


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_handle_webhook_malformed_json():
    body = b"not json"
    import hashlib, hmac as _hmac
    sig = _hmac.new(
        _WEBHOOK_SECRET.encode(), body, hashlib.sha512
    ).hexdigest()
    with pytest.raises(WebhookSignatureError, match="malformed"):
        handle_webhook(body, sig)


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_handle_webhook_unknown_event():
    body, sig = make_paystack_webhook_payload(
        "customer.created", {}, secret=_WEBHOOK_SECRET
    )
    result = handle_webhook(body, sig)
    assert result["handled"] is False
    assert result["event"] == "customer.created"


# ---------- charge.success ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_charge_success_credits_wallet():
    user = UserFactory()
    payment = PaymentFactory(
        customer=user, processor="paystack", amount_kobo=100000,
        reference="mg_charge_ok_1", purpose="topup",
    )
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {
            "reference": "mg_charge_ok_1",
            "amount": 100000,
            "status": "success",
            "id": 123456,
        },
        secret=_WEBHOOK_SECRET,
    )
    result = handle_webhook(body, sig)
    assert result["handled"] is True, f"unexpected webhook result: {result}"

    payment.refresh_from_db()
    assert payment.state == PaymentState.SUCCEEDED
    assert payment.coin_lot_id is not None

    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 100000


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_charge_success_idempotent():
    user = UserFactory()
    payment = PaymentFactory(
        customer=user, processor="paystack", amount_kobo=100000,
        reference="mg_charge_idem_1",
    )
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {"reference": "mg_charge_idem_1", "amount": 100000, "status": "success"},
        secret=_WEBHOOK_SECRET,
    )
    handle_webhook(body, sig)
    handle_webhook(body, sig)  # replay

    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 100000  # not 200000


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_charge_success_amount_mismatch_fails():
    user = UserFactory()
    payment = PaymentFactory(
        customer=user, processor="paystack", amount_kobo=100000,
        reference="mg_charge_mismatch_1",
    )
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {"reference": "mg_charge_mismatch_1", "amount": 50000, "status": "success"},
        secret=_WEBHOOK_SECRET,
    )
    handle_webhook(body, sig)

    payment.refresh_from_db()
    assert payment.state == PaymentState.FAILED
    assert "amount mismatch" in payment.failure_reason
    assert payment.coin_lot_id is None

    # No wallet was created — mismatch path correctly did not credit anything.
    from apps.chopsmart.models import CoinWallet
    assert not CoinWallet.objects.filter(user=user).exists()


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_charge_success_unknown_reference_ignored():
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {"reference": "ghost", "amount": 100000, "status": "success"},
        secret=_WEBHOOK_SECRET,
    )
    result = handle_webhook(body, sig)
    assert result["handled"] is False
    assert "unknown reference" in result["message"]


# ---------- transfer.success ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_transfer_success_resolves_withdrawal():
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:setup")
    withdrawal = WithdrawalFactory(
        wallet=user.coin_wallet,
        amount_kobo=60000,
        state=WithdrawalState.PENDING,
        processor="PaystackProcessor",
        external_ref="TRF_success_1",
    )
    body, sig = make_paystack_webhook_payload(
        "transfer.success",
        {"transfer_code": "TRF_success_1"},
        secret=_WEBHOOK_SECRET,
    )
    result = handle_webhook(body, sig)
    assert result["handled"] is True

    withdrawal.refresh_from_db()
    assert withdrawal.state == WithdrawalState.SUCCEEDED


# ---------- transfer.failed ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_transfer_failed_reverses_withdrawal():
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:setup")
    # Simulate a pending withdrawal that already debited coins
    withdrawal = WithdrawalFactory(
        wallet=user.coin_wallet,
        amount_kobo=60000,
        state=WithdrawalState.PENDING,
        processor="PaystackProcessor",
        external_ref="TRF_failed_1",
    )
    # Debit as if phase 1 completed — mirror the real flow
    from apps.chopsmart.services.coins import _debit_cash_lots
    with __import__("django.db", fromlist=["transaction"]).transaction.atomic():
        wallet = user.coin_wallet
        wallet.refresh_from_db()
        _debit_cash_lots(wallet, 60000, ref_id=str(withdrawal.pk))
        wallet.save(update_fields=["cash_balance_kobo", "updated_at"])

    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 40000  # debited

    body, sig = make_paystack_webhook_payload(
        "transfer.failed",
        {"transfer_code": "TRF_failed_1"},
        secret=_WEBHOOK_SECRET,
    )
    result = handle_webhook(body, sig)
    assert result["handled"] is True

    withdrawal.refresh_from_db()
    assert withdrawal.state == WithdrawalState.FAILED

    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 100000  # reversed

    reversal_lot = CoinLot.objects.get(
        wallet=wallet, source_ref=f"withdrawal_reversal:{withdrawal.pk}"
    )
    assert reversal_lot.granted_kobo == 60000
    assert reversal_lot.source_kind == CoinSourceKind.WITHDRAWAL_REVERSAL


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_transfer_failed_idempotent():
    user = UserFactory()
    grant_cash(user, 100000, source_ref="paystack:setup")
    withdrawal = WithdrawalFactory(
        wallet=user.coin_wallet, amount_kobo=60000,
        state=WithdrawalState.PENDING, processor="PaystackProcessor",
        external_ref="TRF_idem_fail",
    )
    from apps.chopsmart.services.coins import _debit_cash_lots
    from django.db import transaction as _tx
    with _tx.atomic():
        wallet = user.coin_wallet
        wallet.refresh_from_db()
        _debit_cash_lots(wallet, 60000, ref_id=str(withdrawal.pk))
        wallet.save(update_fields=["cash_balance_kobo", "updated_at"])

    body, sig = make_paystack_webhook_payload(
        "transfer.failed", {"transfer_code": "TRF_idem_fail"},
        secret=_WEBHOOK_SECRET,
    )
    handle_webhook(body, sig)
    result2 = handle_webhook(body, sig)  # replay

    assert result2["handled"] is False

    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 100000  # not 160000