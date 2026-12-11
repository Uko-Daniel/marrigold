"""Tests for TermiiSMSProvider — mock httpx, never hit real Termii."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apps.notifications.services.exceptions import NotificationDeliveryError
from apps.notifications.services.termii import (
    TermiiSMSProvider,
    _normalize_phone,
)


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


def test_missing_key_raises():
    with pytest.raises(NotificationDeliveryError, match="TERMII_API_KEY"):
        TermiiSMSProvider(api_key="")


def test_normalize_phone_strips_plus():
    assert _normalize_phone("+2348012345678") == "2348012345678"
    assert _normalize_phone("2348012345678") == "2348012345678"


def test_send_sms_happy_path():
    provider = TermiiSMSProvider(api_key="tl_test_key_xxx")
    with patch(
        "apps.notifications.services.termii.httpx.post",
        return_value=_ok({"code": "ok", "message_id": "mid_123"}),
    ) as mocked:
        provider.send_sms("+2348011111111", "Your code is 123456")
    call = mocked.call_args
    assert call.kwargs["json"]["to"] == "2348011111111"
    assert call.kwargs["json"]["sms"] == "Your code is 123456"
    assert call.kwargs["json"]["api_key"] == "tl_test_key_xxx"
    assert call.kwargs["json"]["type"] == "plain"
    assert call.kwargs["json"]["channel"] == "generic"


def test_send_sms_http_error_raises():
    import httpx
    provider = TermiiSMSProvider(api_key="tl_test_key_xxx")
    with patch(
        "apps.notifications.services.termii.httpx.post",
        side_effect=httpx.HTTPError("connect timeout"),
    ):
        with pytest.raises(NotificationDeliveryError, match="request failed"):
            provider.send_sms("+2348011111111", "code")


def test_send_sms_non_200_raises():
    provider = TermiiSMSProvider(api_key="tl_test_key_xxx")
    with patch(
        "apps.notifications.services.termii.httpx.post",
        return_value=_err(500, "server error"),
    ):
        with pytest.raises(NotificationDeliveryError, match="500"):
            provider.send_sms("+2348011111111", "code")


def test_send_sms_body_error_code_raises():
    """Termii sometimes returns HTTP 200 with body-level error code."""
    provider = TermiiSMSProvider(api_key="tl_test_key_xxx")
    with patch(
        "apps.notifications.services.termii.httpx.post",
        return_value=_ok({"code": "error", "message": "invalid sender id"}),
    ):
        with pytest.raises(NotificationDeliveryError, match="invalid sender"):
            provider.send_sms("+2348011111111", "code")