"""Tests for ResendEmailProvider — mock httpx, never hit real Resend."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apps.notifications.services.exceptions import NotificationDeliveryError
from apps.notifications.services.resend import ResendEmailProvider


def _ok(body: dict, status: int = 200) -> MagicMock:
    r = MagicMock()
    r.status_code = status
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
    with pytest.raises(NotificationDeliveryError, match="RESEND_API_KEY"):
        ResendEmailProvider(api_key="")


def test_send_email_happy_path():
    provider = ResendEmailProvider(api_key="re_test_xxx")
    with patch(
        "apps.notifications.services.resend.httpx.post",
        return_value=_ok({"id": "email_abc123"}, status=200),
    ) as mocked:
        provider.send_email(
            "tunde@example.com",
            "Order placed",
            html="<p>Confirmed</p>",
            text="Confirmed",
        )
    call = mocked.call_args
    assert call.kwargs["json"]["to"] == ["tunde@example.com"]
    assert call.kwargs["json"]["subject"] == "Order placed"
    assert call.kwargs["json"]["html"] == "<p>Confirmed</p>"
    assert call.kwargs["json"]["text"] == "Confirmed"
    assert call.kwargs["headers"]["Authorization"] == "Bearer re_test_xxx"


def test_send_email_accepts_201():
    provider = ResendEmailProvider(api_key="re_test_xxx")
    with patch(
        "apps.notifications.services.resend.httpx.post",
        return_value=_ok({"id": "email_xyz"}, status=201),
    ):
        provider.send_email("a@b.c", "subj", html="h", text="t")


def test_send_email_http_error_raises():
    import httpx
    provider = ResendEmailProvider(api_key="re_test_xxx")
    with patch(
        "apps.notifications.services.resend.httpx.post",
        side_effect=httpx.HTTPError("timeout"),
    ):
        with pytest.raises(NotificationDeliveryError, match="request failed"):
            provider.send_email("a@b.c", "subj", html="h", text="t")


def test_send_email_non_2xx_raises():
    provider = ResendEmailProvider(api_key="re_test_xxx")
    with patch(
        "apps.notifications.services.resend.httpx.post",
        return_value=_err(422, '{"message":"invalid from"}'),
    ):
        with pytest.raises(NotificationDeliveryError, match="422"):
            provider.send_email("a@b.c", "subj", html="h", text="t")


def test_send_email_missing_id_raises():
    provider = ResendEmailProvider(api_key="re_test_xxx")
    with patch(
        "apps.notifications.services.resend.httpx.post",
        return_value=_ok({}),  # no id
    ):
        with pytest.raises(NotificationDeliveryError, match="missing 'id'"):
            provider.send_email("a@b.c", "subj", html="h", text="t")