"""Tests for PaystackClient — mock httpx, never hit real Paystack."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apps.chopsmart.services.exceptions import PaymentInitError
from apps.chopsmart.services.paystack_client import (
    PaystackClient,
    paystack_customer_email,
)

from tests.factories import UserFactory


def _ok(body: dict) -> MagicMock:
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = body
    r.text = "{}"
    return r


def _err(status: int, text: str) -> MagicMock:
    r = MagicMock()
    r.status_code = status
    r.json.side_effect = ValueError("bad json")
    r.text = text
    return r


@pytest.mark.django_db
def test_missing_secret_key_raises():
    with pytest.raises(PaymentInitError, match="PAYSTACK_SECRET_KEY"):
        PaystackClient(secret_key="")


@pytest.mark.django_db
def test_customer_email_from_user_email():
    user = UserFactory(email="tunde@example.com", phone_number="+2348012345678")
    assert paystack_customer_email(user) == "tunde@example.com"


from unittest.mock import Mock
from apps.chopsmart.services.paystack_client import paystack_customer_email


def test_customer_email_synthesized_from_phone():
    """Auth v2 requires email on every User, so this branch is unreachable
    in production. Kept as a defensive fallback for legacy data."""
    fake_user = Mock(email="", phone_number="+2348012345678")
    assert paystack_customer_email(fake_user) == (
        "2348012345678@no-email.marrigold.local"
    )


@pytest.mark.django_db
def test_initialize_success():
    client = PaystackClient(secret_key="sk_test_xxx")
    fake = {
        "status": True,
        "data": {
            "authorization_url": "https://checkout.paystack.test/abc",
            "access_code": "AC_abc",
            "reference": "mg_ref_1",
        },
    }
    with patch(
        "apps.chopsmart.services.paystack_client.httpx.post",
        return_value=_ok(fake),
    ) as mocked:
        result = client.initialize_transaction(
            email="tunde@example.com",
            amount_kobo=100000,
            reference="mg_ref_1",
        )
    assert result["authorization_url"] == "https://checkout.paystack.test/abc"
    assert result["access_code"] == "AC_abc"
    assert result["reference"] == "mg_ref_1"
    payload = mocked.call_args.kwargs["json"]
    assert payload["amount"] == 100000
    assert payload["email"] == "tunde@example.com"


@pytest.mark.django_db
def test_initialize_http_error():
    import httpx
    client = PaystackClient(secret_key="sk_test_xxx")
    with patch(
        "apps.chopsmart.services.paystack_client.httpx.post",
        side_effect=httpx.HTTPError("conn refused"),
    ):
        with pytest.raises(PaymentInitError, match="request failed"):
            client.initialize_transaction(
                email="x@y.z", amount_kobo=100000
            )


@pytest.mark.django_db
def test_initialize_non_200():
    client = PaystackClient(secret_key="sk_test_xxx")
    with patch(
        "apps.chopsmart.services.paystack_client.httpx.post",
        return_value=_err(400, "bad"),
    ):
        with pytest.raises(PaymentInitError, match="400"):
            client.initialize_transaction(
                email="x@y.z", amount_kobo=100000
            )


@pytest.mark.django_db
def test_initialize_api_status_false():
    client = PaystackClient(secret_key="sk_test_xxx")
    with patch(
        "apps.chopsmart.services.paystack_client.httpx.post",
        return_value=_ok({"status": False, "message": "duplicate reference"}),
    ):
        with pytest.raises(PaymentInitError, match="duplicate reference"):
            client.initialize_transaction(
                email="x@y.z", amount_kobo=100000
            )


@pytest.mark.django_db
def test_initialize_missing_auth_url():
    client = PaystackClient(secret_key="sk_test_xxx")
    with patch(
        "apps.chopsmart.services.paystack_client.httpx.post",
        return_value=_ok({"status": True, "data": {}}),
    ):
        with pytest.raises(PaymentInitError, match="no authorization_url"):
            client.initialize_transaction(
                email="x@y.z", amount_kobo=100000
            )


@pytest.mark.django_db
def test_verify_success():
    client = PaystackClient(secret_key="sk_test_xxx")
    with patch(
        "apps.chopsmart.services.paystack_client.httpx.get",
        return_value=_ok({"status": True, "data": {"status": "success", "amount": 100000}}),
    ):
        data = client.verify_transaction("mg_ref_1")
    assert data["status"] == "success"