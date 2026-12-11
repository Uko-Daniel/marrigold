"""Tests for the notification copy composer."""
from __future__ import annotations

import pytest

from apps.core.enums import NotificationKind
from apps.notifications.services.copy import (
    DEFAULT_FROM_EMAIL,
    ORDER_FROM_EMAIL,
    ComposedMessage,
    all_kinds,
    compose,
)


_ORDER_CONTEXT = {"order_public_id": "abc12345-6789-def0"}
_MONEY_CONTEXT = {"amount_kobo": 250_000}  # ₦2,500 / 2,500 coins


# ---------- Coverage ----------


def test_all_kinds_have_a_composer():
    """Every NotificationKind must have a composer. Adding a new enum
    without a composer breaks this test — by design."""
    for kind in NotificationKind.values:
        assert kind in all_kinds(), f"no composer for {kind}"


def test_all_kinds_compose_without_error():
    """Every kind composes cleanly with its documented context shape."""
    order_kinds = {
        NotificationKind.ORDER_PLACED,
        NotificationKind.ORDER_CANCELLED,
        NotificationKind.ORDER_PREPARING,
        NotificationKind.ORDER_READY,
        NotificationKind.ORDER_DISPATCHED,
        NotificationKind.ORDER_DELIVERED,
    }
    for kind in NotificationKind.values:
        context = _ORDER_CONTEXT if kind in order_kinds else _MONEY_CONTEXT
        result = compose(kind, context)
        assert isinstance(result, ComposedMessage)
        assert result.title
        assert result.body
        assert result.from_email


def test_unknown_kind_raises():
    with pytest.raises(ValueError, match="no composer registered"):
        compose("not_a_real_kind", {})


# ---------- Order kinds use kitchen@ ----------


@pytest.mark.parametrize(
    "kind",
    [
        NotificationKind.ORDER_PLACED,
        NotificationKind.ORDER_CANCELLED,
        NotificationKind.ORDER_PREPARING,
        NotificationKind.ORDER_READY,
        NotificationKind.ORDER_DISPATCHED,
        NotificationKind.ORDER_DELIVERED,
    ],
)
def test_order_kinds_use_kitchen_sender(kind):
    result = compose(kind, _ORDER_CONTEXT)
    assert result.from_email == ORDER_FROM_EMAIL


# ---------- Non-order kinds use noreply@ ----------


@pytest.mark.parametrize(
    "kind",
    [
        NotificationKind.PAYMENT_SUCCEEDED,
        NotificationKind.PAYMENT_FAILED,
        NotificationKind.WITHDRAWAL_SUCCEEDED,
        NotificationKind.WITHDRAWAL_FAILED,
        NotificationKind.BONUS_EXPIRING_D14,
        NotificationKind.BONUS_EXPIRING_D3,
        NotificationKind.BONUS_EXPIRING_D1,
        NotificationKind.BONUS_EXPIRED,
    ],
)
def test_money_kinds_use_noreply_sender(kind):
    result = compose(kind, _MONEY_CONTEXT)
    assert result.from_email == DEFAULT_FROM_EMAIL


# ---------- Copy content rules ----------


def test_order_placed_contains_short_id():
    result = compose(NotificationKind.ORDER_PLACED, _ORDER_CONTEXT)
    assert "MG-ABC12345" in result.body


def test_order_ready_mentions_ready():
    result = compose(NotificationKind.ORDER_READY, _ORDER_CONTEXT)
    assert "ready" in result.body.lower()


def test_withdrawal_succeeded_formats_naira():
    result = compose(
        NotificationKind.WITHDRAWAL_SUCCEEDED,
        {"amount_kobo": 500_000},
    )
    assert "₦5,000" in result.body


def test_withdrawal_failed_mentions_return():
    result = compose(
        NotificationKind.WITHDRAWAL_FAILED,
        {"amount_kobo": 100_000},
    )
    assert "returned" in result.body.lower()


def test_bonus_expiring_uses_coin_count():
    result = compose(
        NotificationKind.BONUS_EXPIRING_D3,
        {"amount_kobo": 500_000},  # 500_000 kobo ÷ 100 = 5,000 coins
    )
    # The copy says "5,000 bonus coins expire in 3 days" —
    # assert the formatted coin count is present, and "coins" is present.
    assert "5,000" in result.body
    assert "coins" in result.body


def test_payment_failed_plain_no_marketing():
    result = compose(
        NotificationKind.PAYMENT_FAILED,
        {"amount_kobo": 250_000},
    )
    body_lower = result.body.lower()
    assert "chop well" not in body_lower
    assert "😋" not in result.body
    assert "👍" not in result.body


def test_money_kinds_have_no_emoji():
    """Emoji allowed in marketing, never on money messages."""
    money_kinds = [
        NotificationKind.PAYMENT_SUCCEEDED,
        NotificationKind.PAYMENT_FAILED,
        NotificationKind.WITHDRAWAL_SUCCEEDED,
        NotificationKind.WITHDRAWAL_FAILED,
    ]
    for kind in money_kinds:
        result = compose(kind, _MONEY_CONTEXT)
        # Simple emoji detection — non-ASCII outside common punctuation
        # (currency symbols ₦ are allowed)
        for ch in result.body:
            if ord(ch) > 0x1F000:  # emoji range
                pytest.fail(f"{kind} contains emoji: {ch!r}")


def test_missing_context_raises_key_error():
    with pytest.raises(KeyError, match="order_public_id"):
        compose(NotificationKind.ORDER_PLACED, {})


def test_short_id_formats_first_segment_uppercase():
    result = compose(
        NotificationKind.ORDER_PLACED,
        {"order_public_id": "deadbeef-1234-5678"},
    )
    assert "MG-DEADBEEF" in result.body


def test_sms_length_reasonable():
    """Most SMS bodies should fit in 2 segments (320 chars). A few
    may exceed 160 (single segment) — that's fine, cost of clarity."""
    for kind in NotificationKind.values:
        context = (
            _ORDER_CONTEXT
            if kind.startswith("order_")
            else _MONEY_CONTEXT
        )
        result = compose(kind, context)
        assert len(result.body) <= 320, (
            f"{kind} body is {len(result.body)} chars — over 2 segments"
        )