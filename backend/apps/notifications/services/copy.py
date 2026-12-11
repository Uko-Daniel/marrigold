"""Centralized notification copy.

Every ``notify(kind, context)`` call routes through ``compose(kind, context)``
to produce a ``title``, ``body``, and ``from_email``. The same ``body`` goes
to SMS and email text — email HTML is the body wrapped in a minimal shell
by the provider.

Copy rules (from the prompts doc):
- Plain on money, cutoffs, refunds, errors.
- Never say "Another spoon?" on a money message.
- SMS body ≤ ~160 chars where possible.
- "Chop well" and "Sharp" only where copy explicitly allows.
- No emoji on money messages.

Adding a new ``NotificationKind`` requires a corresponding case here — a
test enforces coverage.
"""
from __future__ import annotations

from dataclasses import dataclass

from apps.core.enums import NotificationKind


DEFAULT_FROM_EMAIL = "noreply@marrigold.com.ng"
ORDER_FROM_EMAIL = "kitchen@marrigold.com.ng"


@dataclass(frozen=True)
class ComposedMessage:
    title: str
    body: str
    from_email: str


class _MissingContext(KeyError):
    """Raised when a required context field is missing."""


def _need(context: dict, key: str):
    try:
        return context[key]
    except KeyError:
        raise _MissingContext(
            f"notification context missing required key '{key}'"
        ) from None


def _short_id(public_id) -> str:
    """First 8 chars of an order's public_id, uppercase. e.g. 'MG-AB12CD34'."""
    return f"MG-{str(public_id).split('-')[0].upper()}"


def _naira(amount_kobo: int) -> str:
    """₦ symbol + formatted naira, e.g. ₦2,500."""
    naira = amount_kobo // 100
    return f"₦{naira:,}"


def _coins(amount_kobo: int) -> str:
    """Coin count for bonus messages: 1 coin = 100 kobo."""
    return f"{amount_kobo // 100:,}"


# ---------------------------------------------------------------------------
# Per-kind composers
# ---------------------------------------------------------------------------


def _order_placed(c: dict) -> ComposedMessage:
    return ComposedMessage(
        title="Order placed",
        body=(
            f"Your order {_short_id(_need(c, 'order_public_id'))} "
            f"is confirmed. We'll let you know when the kitchen starts."
        ),
        from_email=ORDER_FROM_EMAIL,
    )


def _order_cancelled(c: dict) -> ComposedMessage:
    return ComposedMessage(
        title="Order cancelled",
        body=(
            f"Order {_short_id(_need(c, 'order_public_id'))} "
            f"has been cancelled. Coins are back in your wallet."
        ),
        from_email=ORDER_FROM_EMAIL,
    )


def _order_preparing(c: dict) -> ComposedMessage:
    return ComposedMessage(
        title="Your order is cooking",
        body=(
            f"Order {_short_id(_need(c, 'order_public_id'))} "
            f"just went on the fire. We'll ping you when it's ready."
        ),
        from_email=ORDER_FROM_EMAIL,
    )


def _order_ready(c: dict) -> ComposedMessage:
    return ComposedMessage(
        title="Your order is ready",
        body=(
            f"Order {_short_id(_need(c, 'order_public_id'))} is ready. "
            f"Pick it up or wait for dispatch."
        ),
        from_email=ORDER_FROM_EMAIL,
    )


def _order_dispatched(c: dict) -> ComposedMessage:
    return ComposedMessage(
        title="On the way",
        body=(
            f"Order {_short_id(_need(c, 'order_public_id'))} "
            f"is on its way to you."
        ),
        from_email=ORDER_FROM_EMAIL,
    )


def _order_delivered(c: dict) -> ComposedMessage:
    return ComposedMessage(
        title="Delivered",
        body=(
            f"Order {_short_id(_need(c, 'order_public_id'))} was delivered. "
            f"Enjoy — and tell us how it was."
        ),
        from_email=ORDER_FROM_EMAIL,
    )


def _payment_succeeded(c: dict) -> ComposedMessage:
    amount = _naira(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="Payment received",
        body=f"Payment of {amount} was successful. Your coins are ready.",
        from_email=DEFAULT_FROM_EMAIL,
    )


def _payment_failed(c: dict) -> ComposedMessage:
    amount = _naira(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="Payment failed",
        body=(
            f"Payment of {amount} didn't go through. "
            f"Please try again or use a different method."
        ),
        from_email=DEFAULT_FROM_EMAIL,
    )


def _withdrawal_succeeded(c: dict) -> ComposedMessage:
    amount = _naira(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="Withdrawal sent",
        body=(
            f"{amount} has been sent to your bank account. "
            f"It should arrive shortly."
        ),
        from_email=DEFAULT_FROM_EMAIL,
    )


def _withdrawal_failed(c: dict) -> ComposedMessage:
    amount = _naira(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="Withdrawal failed",
        body=(
            f"{amount} withdrawal failed. Coins have been returned to "
            f"your wallet. Please check your bank details."
        ),
        from_email=DEFAULT_FROM_EMAIL,
    )


def _bonus_expiring_d14(c: dict) -> ComposedMessage:
    coins = _coins(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="Bonus coins expiring",
        body=(
            f"You have {coins} bonus coins expiring in 14 days. "
            f"Use them before they go!"
        ),
        from_email=DEFAULT_FROM_EMAIL,
    )


def _bonus_expiring_d3(c: dict) -> ComposedMessage:
    coins = _coins(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="3 days left",
        body=f"{coins} bonus coins expire in 3 days. Order now!",
        from_email=DEFAULT_FROM_EMAIL,
    )


def _bonus_expiring_d1(c: dict) -> ComposedMessage:
    coins = _coins(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="Expiring tomorrow",
        body=f"{coins} bonus coins expire tomorrow. Don't let them go!",
        from_email=DEFAULT_FROM_EMAIL,
    )


def _bonus_expired(c: dict) -> ComposedMessage:
    coins = _coins(_need(c, "amount_kobo"))
    return ComposedMessage(
        title="Bonus coins expired",
        body=(
            f"{coins} bonus coins expired today. "
            f"Top up anytime to keep earning."
        ),
        from_email=DEFAULT_FROM_EMAIL,
    )

def _password_changed(c: dict) -> ComposedMessage:
    return ComposedMessage(
        title="Password changed",
        body=(
            "Your MarriGold password was changed. "
            "If this wasn't you, contact support immediately."
        ),
        from_email=DEFAULT_FROM_EMAIL,
    )

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


_COMPOSERS = {
    NotificationKind.ORDER_PLACED: _order_placed,
    NotificationKind.ORDER_CANCELLED: _order_cancelled,
    NotificationKind.ORDER_PREPARING: _order_preparing,
    NotificationKind.ORDER_READY: _order_ready,
    NotificationKind.ORDER_DISPATCHED: _order_dispatched,
    NotificationKind.ORDER_DELIVERED: _order_delivered,
    NotificationKind.PAYMENT_SUCCEEDED: _payment_succeeded,
    NotificationKind.PAYMENT_FAILED: _payment_failed,
    NotificationKind.WITHDRAWAL_SUCCEEDED: _withdrawal_succeeded,
    NotificationKind.WITHDRAWAL_FAILED: _withdrawal_failed,
    NotificationKind.BONUS_EXPIRING_D14: _bonus_expiring_d14,
    NotificationKind.BONUS_EXPIRING_D3: _bonus_expiring_d3,
    NotificationKind.BONUS_EXPIRING_D1: _bonus_expiring_d1,
    NotificationKind.BONUS_EXPIRED: _bonus_expired,
    NotificationKind.PASSWORD_CHANGED: _password_changed,
}


def compose(kind: str, context: dict) -> ComposedMessage:
    """Produce the rendered ``ComposedMessage`` for ``kind``.

    Raises ``KeyError`` if a required context field is missing — callers
    should provide the documented shape. A test enforces all kinds.
    """
    composer = _COMPOSERS.get(kind)
    if composer is None:
        raise ValueError(f"no composer registered for kind '{kind}'")
    return composer(context)


def all_kinds() -> list[str]:
    """All kinds this module knows how to compose. Used by coverage tests."""
    return list(_COMPOSERS.keys())