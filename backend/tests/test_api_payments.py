"""Tests for /api/payments/topup, /{reference}, and /api/webhooks/paystack."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.chopsmart.models import Payment
from apps.chopsmart.services.exceptions import PaymentInitError
from apps.core.enums import PaymentState
from apps.users.auth import issue_token

from tests.factories import (
    FakePaystackClient,
    UserFactory,
    make_paystack_webhook_payload,
)


_WEBHOOK_SECRET = "sk_test_webhook_secret_xyz_32_bytes_long!"


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# ---------- top-up: auth ----------


@pytest.mark.django_db
def test_topup_requires_auth(client):
    r = client.post(
        "/api/payments/topup",
        data={"amount_kobo": 300_000},
        content_type="application/json",
    )
    assert r.status_code == 401


@pytest.mark.django_db
def test_topup_requires_customer_role(client):
    kitchen = UserFactory(role="kitchen")
    r = client.post(
        "/api/payments/topup",
        data={"amount_kobo": 300_000},
        content_type="application/json",
        **_auth(kitchen),
    )
    assert r.status_code == 403


# ---------- top-up: bounds ----------


@pytest.mark.django_db
def test_topup_below_minimum(client):
    user = UserFactory(role="customer")
    r = client.post(
        "/api/payments/topup",
        data={"amount_kobo": 249_999},  # ₦2,499 — just below min
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400
    assert "minimum top-up" in r.json()["detail"]


@pytest.mark.django_db
def test_topup_at_minimum_ok(client):
    user = UserFactory(role="customer")
    with patch(
        "apps.orders.api.payments.PaystackClient", FakePaystackClient
    ), override_settings(PAYSTACK_SECRET_KEY="sk_test_fake"):
        r = client.post(
            "/api/payments/topup",
            data={"amount_kobo": 250_000},  # ₦2,500
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 201


@pytest.mark.django_db
def test_topup_above_maximum(client):
    user = UserFactory(role="customer")
    r = client.post(
        "/api/payments/topup",
        data={"amount_kobo": 999_999_999},
        content_type="application/json",
        **_auth(user),
    )
    assert r.status_code == 400


# ---------- top-up: happy path + fee semantics ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY="sk_test_fake")
def test_topup_creates_payment_with_processing_fee(client):
    """₦2,500 coin top-up → charge ₦2,600, credit ₦2,500."""
    user = UserFactory(role="customer")
    with patch(
        "apps.orders.api.payments.PaystackClient", FakePaystackClient
    ):
        r = client.post(
            "/api/payments/topup",
            data={"amount_kobo": 250_000},
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 201
    body = r.json()
    assert body["coins_kobo"] == 250_000
    assert body["processing_fee_kobo"] == 10_000
    assert body["charge_kobo"] == 260_000
    assert body["amount_kobo"] == 250_000  # backward compat alias
    assert body["state"] == "initiated"
    assert body["authorization_url"] == "https://checkout.paystack.test/abc"

    payment = Payment.objects.get(reference=body["reference"])
    assert payment.customer_id == user.id
    assert payment.amount_kobo == 260_000        # charge
    assert payment.credit_kobo == 250_000        # coins
    assert payment.instore_value_kobo is None    # top-up, no goods
    assert payment.expected_fee_kobo > 0         # fee estimate stored
    assert payment.state == PaymentState.INITIATED
    assert payment.purpose == "topup"


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY="sk_test_fake")
def test_topup_client_ref_idempotent(client):
    user = UserFactory(role="customer")
    with patch(
        "apps.orders.api.payments.PaystackClient", FakePaystackClient
    ):
        r1 = client.post(
            "/api/payments/topup",
            data={"amount_kobo": 250_000, "client_ref": "abc-123"},
            content_type="application/json",
            **_auth(user),
        )
        r2 = client.post(
            "/api/payments/topup",
            data={"amount_kobo": 250_000, "client_ref": "abc-123"},
            content_type="application/json",
            **_auth(user),
        )
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["reference"] == r2.json()["reference"]
    assert r1.json()["charge_kobo"] == r2.json()["charge_kobo"]
    assert Payment.objects.filter(customer=user).count() == 1


@pytest.mark.django_db
def test_topup_init_failure_502(client):
    user = UserFactory(role="customer")

    class Failing:
        def __init__(self, secret_key=None):
            pass

        def initialize_transaction(self, **kwargs):
            raise PaymentInitError("paystack unavailable")

    with patch(
        "apps.orders.api.payments.PaystackClient", Failing
    ), override_settings(PAYSTACK_SECRET_KEY="sk_test_fake"):
        r = client.post(
            "/api/payments/topup",
            data={"amount_kobo": 250_000},
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 502


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY="sk_test_fake")
def test_topup_passes_channels_to_paystack(client):
    """Verify the endpoint passes PAYSTACK_CHANNELS to initialize_transaction."""
    user = UserFactory(role="customer")

    captured = {}

    class Capturing(FakePaystackClient):
        def initialize_transaction(self, **kwargs):
            captured["channels"] = kwargs.get("channels")
            return super().initialize_transaction(**kwargs)

    with patch(
        "apps.orders.api.payments.PaystackClient", Capturing
    ):
        client.post(
            "/api/payments/topup",
            data={"amount_kobo": 250_000},
            content_type="application/json",
            **_auth(user),
        )
    assert captured["channels"] is not None
    assert "card" in captured["channels"]
    assert "bank_transfer" in captured["channels"]


# ---------- payment status ----------


@pytest.mark.django_db
def test_payment_status_own(client):
    user = UserFactory(role="customer")
    from tests.factories import PaymentFactory
    payment = PaymentFactory(customer=user, reference="mg_status_1")
    r = client.get("/api/payments/mg_status_1", **_auth(user))
    assert r.status_code == 200
    assert r.json()["reference"] == "mg_status_1"


@pytest.mark.django_db
def test_payment_status_other_user_404(client):
    user_a = UserFactory(role="customer")
    user_b = UserFactory(role="customer")
    from tests.factories import PaymentFactory
    PaymentFactory(customer=user_b, reference="mg_status_other")
    r = client.get("/api/payments/mg_status_other", **_auth(user_a))
    assert r.status_code == 404


# ---------- webhook ----------


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_webhook_topup_credits_coins_not_charge(client):
    """₦2,500 coin top-up: webhook amount is ₦2,600 (charge), but the
    customer gets 250,000 coins (credit_kobo), not 260,000."""
    user = UserFactory(role="customer")
    from tests.factories import PaymentFactory
    PaymentFactory(
        customer=user, processor="paystack", purpose="topup",
        amount_kobo=260_000, credit_kobo=250_000,
        reference="mg_wh_topup_1",
    )
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {
            "reference": "mg_wh_topup_1",
            "amount": 260_000,
            "status": "success",
            "fees": 13_900,
            "channel": "card",
        },
        secret=_WEBHOOK_SECRET,
    )
    r = client.post(
        "/api/webhooks/paystack",
        data=body,
        content_type="application/json",
        HTTP_X_PAYSTACK_SIGNATURE=sig,
    )
    assert r.status_code == 200
    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 250_000  # coins, not charge

    payment = Payment.objects.get(reference="mg_wh_topup_1")
    assert payment.actual_fee_kobo == 13_900
    assert payment.channel == "card"
    assert payment.coin_lot is not None


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_webhook_endpoint_credits_wallet(client):
    """Existing test path — legacy payment with credit_kobo=0 falls back
    to amount_kobo (still works for pre-6.8 payment rows)."""
    user = UserFactory(role="customer")
    from tests.factories import PaymentFactory
    PaymentFactory(
        customer=user, processor="paystack", purpose="topup",
        amount_kobo=100_000,  # credit_kobo defaults to 0
        reference="mg_wh_1",
    )
    body, sig = make_paystack_webhook_payload(
        "charge.success",
        {"reference": "mg_wh_1", "amount": 100_000, "status": "success"},
        secret=_WEBHOOK_SECRET,
    )
    r = client.post(
        "/api/webhooks/paystack",
        data=body,
        content_type="application/json",
        HTTP_X_PAYSTACK_SIGNATURE=sig,
    )
    assert r.status_code == 200
    wallet = user.coin_wallet
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 100_000  # fallback to amount_kobo


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_webhook_endpoint_bad_signature_401(client):
    body, _ = make_paystack_webhook_payload(
        "charge.success", {"reference": "x"}, secret=_WEBHOOK_SECRET
    )
    r = client.post(
        "/api/webhooks/paystack",
        data=body,
        content_type="application/json",
        HTTP_X_PAYSTACK_SIGNATURE="deadbeef",
    )
    assert r.status_code == 401


@pytest.mark.django_db
@override_settings(PAYSTACK_SECRET_KEY=_WEBHOOK_SECRET)
def test_webhook_endpoint_unknown_event_200(client):
    body, sig = make_paystack_webhook_payload(
        "customer.created", {}, secret=_WEBHOOK_SECRET
    )
    r = client.post(
        "/api/webhooks/paystack",
        data=body,
        content_type="application/json",
        HTTP_X_PAYSTACK_SIGNATURE=sig,
    )
    assert r.status_code == 200
    assert r.json()["handled"] is False