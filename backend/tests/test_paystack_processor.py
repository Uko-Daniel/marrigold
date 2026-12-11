"""Tests for PaystackProcessor — mock httpx, never hit real Paystack."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apps.chopsmart.services.exceptions import WithdrawalProcessorError
from apps.chopsmart.services.paystack_processor import PaystackProcessor

from tests.factories import UserFactory


def _ok_response(body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = body
    resp.text = "{}"
    return resp


def _err_response(status_code: int, text: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.side_effect = ValueError("not json")
    resp.text = text
    return resp


@pytest.mark.django_db
def test_missing_secret_key_raises():
    with pytest.raises(WithdrawalProcessorError, match="PAYSTACK_SECRET_KEY"):
        PaystackProcessor(secret_key="")


@pytest.mark.django_db
def test_missing_recipient_code_raises():
    proc = PaystackProcessor(secret_key="sk_test_xxx")
    user = UserFactory()
    with pytest.raises(WithdrawalProcessorError, match="recipient_code"):
        proc.create_transfer(user, 100000, bank_account={})


@pytest.mark.django_db
def test_happy_path_returns_pending():
    proc = PaystackProcessor(secret_key="sk_test_xxx")
    user = UserFactory()
    fake_body = {
        "status": True,
        "data": {
            "transfer_code": "TRF_abc123",
            "reference": "ref_xyz",
            "status": "pending",
        },
    }
    with patch(
        "apps.chopsmart.services.paystack_processor.httpx.post",
        return_value=_ok_response(fake_body),
    ) as mocked:
        result = proc.create_transfer(
            user, 100000, bank_account={"recipient_code": "RCP_xxx"}
        )
    assert result.external_ref == "TRF_abc123"
    assert result.status == "pending"
    # Verify request payload
    call_kwargs = mocked.call_args.kwargs
    assert call_kwargs["json"]["amount"] == 100000
    assert call_kwargs["json"]["recipient"] == "RCP_xxx"
    assert call_kwargs["headers"]["Authorization"] == "Bearer sk_test_xxx"


@pytest.mark.django_db
def test_http_error_raises():
    import httpx
    proc = PaystackProcessor(secret_key="sk_test_xxx")
    user = UserFactory()
    with patch(
        "apps.chopsmart.services.paystack_processor.httpx.post",
        side_effect=httpx.HTTPError("connection refused"),
    ):
        with pytest.raises(WithdrawalProcessorError, match="request failed"):
            proc.create_transfer(
                user, 100000, bank_account={"recipient_code": "RCP_xxx"}
            )


@pytest.mark.django_db
def test_non_200_raises():
    proc = PaystackProcessor(secret_key="sk_test_xxx")
    user = UserFactory()
    with patch(
        "apps.chopsmart.services.paystack_processor.httpx.post",
        return_value=_err_response(400, "bad request"),
    ):
        with pytest.raises(WithdrawalProcessorError, match="400"):
            proc.create_transfer(
                user, 100000, bank_account={"recipient_code": "RCP_xxx"}
            )


@pytest.mark.django_db
def test_api_status_false_raises():
    proc = PaystackProcessor(secret_key="sk_test_xxx")
    user = UserFactory()
    fake_body = {"status": False, "message": "insufficient balance"}
    with patch(
        "apps.chopsmart.services.paystack_processor.httpx.post",
        return_value=_ok_response(fake_body),
    ):
        with pytest.raises(WithdrawalProcessorError, match="insufficient balance"):
            proc.create_transfer(
                user, 100000, bank_account={"recipient_code": "RCP_xxx"}
            )


@pytest.mark.django_db
def test_missing_transfer_code_raises():
    proc = PaystackProcessor(secret_key="sk_test_xxx")
    user = UserFactory()
    fake_body = {"status": True, "data": {}}
    with patch(
        "apps.chopsmart.services.paystack_processor.httpx.post",
        return_value=_ok_response(fake_body),
    ):
        with pytest.raises(WithdrawalProcessorError, match="no transfer_code"):
            proc.create_transfer(
                user, 100000, bank_account={"recipient_code": "RCP_xxx"}
            )