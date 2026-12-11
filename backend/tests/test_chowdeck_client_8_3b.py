"""Tests for ChowdeckClient + verify_webhook_signature (Stage 8.3b)."""
from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from django.test import override_settings
from httpx import Response

from apps.chowdeck.client import (
    ChowdeckClient,
    StubChowdeckClient,
    get_client,
    reset_stub_for_tests,
    verify_webhook_signature,
)
from apps.chowdeck.exceptions import (
    ChowdeckAuthError,
    ChowdeckError,
    ChowdeckNotFound,
    ChowdeckNotConfigured,
    ChowdeckServerError,
    ChowdeckValidationError,
)


# =========================================================================
# Signature verification
# =========================================================================


@override_settings(CHOWDECK_WEBHOOK_SECRET="whsec_test_secret_xyz")
def test_verify_webhook_signature_valid():
    body = json.dumps({"event": "ORDER_CREATED", "payload": {"reference": "X"}}).encode()
    expected = hmac.new(
        b"whsec_test_secret_xyz", body, hashlib.sha256
    ).hexdigest()
    assert verify_webhook_signature(body, expected) is True


@override_settings(CHOWDECK_WEBHOOK_SECRET="whsec_test_secret_xyz")
def test_verify_webhook_signature_invalid():
    body = b'{"event":"ORDER_CREATED"}'
    assert verify_webhook_signature(body, "deadbeef") is False


@override_settings(CHOWDECK_WEBHOOK_SECRET="whsec_test_secret_xyz")
def test_verify_webhook_signature_missing_header():
    assert verify_webhook_signature(b'{"event":"X"}', "") is False


@override_settings(CHOWDECK_WEBHOOK_SECRET="")
def test_verify_webhook_signature_missing_secret_fails_closed():
    body = b'{"event":"ORDER_CREATED"}'
    # Even with a plausible hex header, missing secret → False.
    header = hmac.new(b"", body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature(body, header) is False


@override_settings(CHOWDECK_WEBHOOK_SECRET="whsec_test_secret_xyz")
def test_verify_webhook_signature_empty_body_returns_false():
    assert verify_webhook_signature(b"", "abc") is False


# =========================================================================
# Client construction
# =========================================================================


def test_client_raises_when_api_key_missing():
    with pytest.raises(ChowdeckNotConfigured, match="API_KEY"):
        ChowdeckClient(api_key="", merchant_ref="mg-001")


def test_client_raises_when_merchant_ref_missing():
    with pytest.raises(ChowdeckNotConfigured, match="MERCHANT_REF"):
        ChowdeckClient(api_key="sk_test_xxx", merchant_ref="")


def test_client_constructs_with_credentials():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    assert client.api_key == "sk_test_xxx"
    assert client.merchant_ref == "mg-001"
    assert client.base_url == "https://api.chowdeck.com"


# =========================================================================
# get_client() selection
# =========================================================================


@pytest.mark.django_db
@override_settings(CHOWDECK_API_KEY="", CHOWDECK_MERCHANT_REF="")
def test_get_client_returns_stub_without_credentials():
    reset_stub_for_tests()
    client = get_client()
    assert isinstance(client, StubChowdeckClient)


@pytest.mark.django_db
@override_settings(
    CHOWDECK_API_KEY="sk_test_xxx", CHOWDECK_MERCHANT_REF="mg-001",
)
def test_get_client_returns_real_with_credentials():
    client = get_client()
    assert isinstance(client, ChowdeckClient)


# =========================================================================
# accept_order
# =========================================================================


def test_accept_order_happy_path():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(
            200, json={"reference": "ORD-X", "status": "preparing"},
        )
        result = client.accept_order("ORD-X", preparation_duration=20)

    assert result == {"reference": "ORD-X", "status": "preparing"}
    mock_req.assert_called_once()
    call = mock_req.call_args
    assert call.args[0] == "PUT"
    assert call.args[1].endswith("/merchant/mg-001/order/ORD-X/accept")
    assert call.kwargs["json"] == {"preparation_duration": 20}
    assert call.kwargs["headers"]["Authorization"] == "Bearer sk_test_xxx"


def test_accept_order_rejects_bad_preparation_duration():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with pytest.raises(ChowdeckValidationError, match="preparation_duration"):
        client.accept_order("ORD-X", preparation_duration=0)
    with pytest.raises(ChowdeckValidationError, match="preparation_duration"):
        client.accept_order("ORD-X", preparation_duration=9999)


def test_accept_order_maps_401_to_auth_error():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(401, text="invalid token")
        with pytest.raises(ChowdeckAuthError):
            client.accept_order("ORD-X", preparation_duration=20)


# =========================================================================
# reject_order
# =========================================================================


def test_reject_order_happy_path():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(204)
        client.reject_order("ORD-X", reason="out of stock")

    call = mock_req.call_args
    assert call.args[0] == "PUT"
    assert call.args[1].endswith("/merchant/mg-001/order/ORD-X/reject")
    assert call.kwargs["json"] == {"reason": "out of stock"}


def test_reject_order_rejects_empty_reason():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with pytest.raises(ChowdeckValidationError, match="reason"):
        client.reject_order("ORD-X", reason="")
    with pytest.raises(ChowdeckValidationError, match="reason"):
        client.reject_order("ORD-X", reason="   ")


# =========================================================================
# mark_ready
# =========================================================================


def test_mark_ready_happy_path():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(200, json={})
        client.mark_ready("ORD-X")

    call = mock_req.call_args
    assert call.args[0] == "PUT"
    assert call.args[1].endswith("/merchant/mg-001/order/ORD-X/ready")


# =========================================================================
# get_order
# =========================================================================


def test_get_order_happy_path():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    payload = {"reference": "ORD-X", "status": "received", "total_price": 250000}
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(200, json=payload)
        result = client.get_order("ORD-X")

    assert result == payload
    call = mock_req.call_args
    assert call.args[0] == "GET"
    assert call.args[1].endswith("/merchant/mg-001/order/ORD-X")


def test_get_order_maps_404_to_not_found():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(404, text="not found")
        with pytest.raises(ChowdeckNotFound):
            client.get_order("ORD-UNKNOWN")


# =========================================================================
# Error mapping
# =========================================================================


def test_500_maps_to_server_error():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(500, text="boom")
        with pytest.raises(ChowdeckServerError):
            client.get_order("ORD-X")


def test_non_json_success_body_raises():
    client = ChowdeckClient(api_key="sk_test_xxx", merchant_ref="mg-001")
    with patch("httpx.request") as mock_req:
        mock_req.return_value = Response(
            200, content=b"<html>not json</html>",
            headers={"Content-Type": "text/html"},
        )
        with pytest.raises(ChowdeckError, match="non-JSON"):
            client.get_order("ORD-X")


# =========================================================================
# Stub client behavior
# =========================================================================


def test_stub_records_calls():
    stub = StubChowdeckClient()
    stub.accept_order("ORD-A", preparation_duration=15)
    stub.reject_order("ORD-B", reason="bad")
    stub.mark_ready("ORD-C")
    stub.get_order("ORD-D")
    assert [c["method"] for c in stub.calls] == [
        "accept", "reject", "ready", "get",
    ]
    assert stub.calls[0]["preparation_duration"] == 15
    assert stub.calls[1]["reason"] == "bad"


def test_stub_respects_raises_override():
    stub = StubChowdeckClient()
    stub.accept_raises = ChowdeckServerError("simulated")
    with pytest.raises(ChowdeckServerError):
        stub.accept_order("ORD-X", preparation_duration=10)