"""Smart Pricing engine — pure functions, integer kobo everywhere.

Implements the ChopSmart Smart Pricing spec:
- Card-basis unit price markup (per-item, rounded up)
- Target charge (what to charge so we net S after Paystack fees)
- Paystack fee estimation
- Cart-level card pricing with Smart Discount

Design rules:
- No imports from orders/users/zones (this is a pure module).
- No brand strings (callers supply labels).
- All money is integer kobo.
- All rates are basis points (no floats).
- Settings are read lazily so this module is importable before settings is
  fully populated (breaks circular import with settings validation).
"""
from __future__ import annotations

from dataclasses import dataclass


def _settings():
    """Lazy settings access. Cached by Django after first access."""
    from django.conf import settings
    return settings


# ---------------------------------------------------------------------------
# Primitive math
# ---------------------------------------------------------------------------


def ceil_div(a: int, b: int) -> int:
    """Ceiling integer division. Both args must be positive."""
    return -(-a // b)


def card_unit_price(base_kobo: int) -> int:
    """Card-basis unit price for one line component.

    Applies the markup, rounded UP to the next PRICING_ROUND_STEP_KOBO.

    With defaults (markup 5.5%, step ₦5):
      ₦400 -> ₦425, ₦500 -> ₦530, ₦1,000 -> ₦1,055, ₦4,000 -> ₦4,220
    """
    s = _settings()
    markup_bps = s.PRICING_MARKUP_BPS
    step = s.PRICING_ROUND_STEP_KOBO
    return ceil_div(base_kobo * (10000 + markup_bps), 10000 * step) * step


def target_charge(s_kobo: int) -> int:
    """Charge that nets ``s_kobo`` after Paystack's local card fee.

    Fee model: 1.5% + ₦100 (when charge >= ₦2,500), capped at ₦2,000.
    Solving charge - fee(charge) = s with linear fee (assuming flat applies)
    gives charge = (s + FLAT) * 10000 / (10000 - RATE). Rounded to the
    NEAREST PRICING_ROUND_STEP_KOBO.

    Startup validation enforces that the flat fee applies at the card
    minimum, so this linear approximation is safe over the card range.
    """
    s = _settings()
    flat = s.PAYSTACK_FLAT_KOBO
    rate_bps = s.PAYSTACK_RATE_BPS
    step = s.PRICING_ROUND_STEP_KOBO

    num = (s_kobo + flat) * 10000
    den = 10000 - rate_bps
    # Round to nearest step: floor(x/step + 0.5) * step
    #   = floor((2*num + den*step) / (2*den*step)) * step
    return ((2 * num + den * step) // (2 * den * step)) * step


def paystack_fee(charge_kobo: int) -> int:
    """Estimate Paystack's local-card fee for a charge.

    Rate: 1.5% (floored to kobo) + ₦100 flat when charge >= ₦2,500,
    capped at ₦2,000.

    Uses FLOOR to match the worked examples in the spec. Paystack's actual
    settlement typically rounds down too. If the actual fee differs, the
    webhook compares via ``Payment.actual_fee_kobo`` and logs a Sentry
    warning when it exceeds this estimate by more than the loss limit
    (which happens on foreign cards — they cost more than the local rate).
    """
    s = _settings()
    rate_bps = s.PAYSTACK_RATE_BPS
    flat = s.PAYSTACK_FLAT_KOBO
    threshold = s.PAYSTACK_FLAT_THRESHOLD_KOBO
    cap = s.PAYSTACK_FEE_CAP_KOBO

    fee = (charge_kobo * rate_bps) // 10000
    if charge_kobo >= threshold:
        fee += flat
    return min(fee, cap)


# ---------------------------------------------------------------------------
# Cart-level pricing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CardPricing:
    instore_value: int      # S — value after promo, as if paid with coins
    listed_total: int       # D — sum of marked-up prices, before Smart Discount
    charge: int             # what the customer actually pays on card
    smart_discount: int     # D - charge; 0 or at least 2*step (₦10+)
    expected_fee: int       # estimated Paystack fee
    delta: int              # (charge - expected_fee) - S; + is gain, - is loss
    applied_promo: int      # promo kobo subtracted from both S and D


def price_card_cart(
    lines: list[tuple[int, int]],
    promo_discount_kobo: int = 0,
) -> CardPricing:
    """Price a card cart.

    ``lines`` is a list of ``(base_price_kobo, quantity)`` tuples. The
    caller includes every priced component that should be marked up on
    card: items, addons, combos, packs, delivery. The function does not
    distinguish line types.

    ``promo_discount_kobo`` is computed by the promo service on the
    *in-store* subtotal, then subtracted from both S and D. Customer sees
    the same discount on either payment basis.

    Returned ``charge`` is what to send to Paystack. Callers must enforce
    MIN_ORDER_CARD_KOBO / MAX_ORDER_CARD_KOBO bounds using
    ``instore_value``.
    """
    s_settings = _settings()
    loss_limit = s_settings.PRICING_LOSS_LIMIT_KOBO

    s = sum(base * qty for base, qty in lines) - promo_discount_kobo
    d = sum(card_unit_price(base) * qty for base, qty in lines) - promo_discount_kobo
    c = target_charge(s)

    # If the listed total is within the loss limit above target, charge
    # listed (customer sees what was shown). Otherwise charge target and
    # refund the difference as Smart Discount.
    if d - c <= loss_limit:
        charge = d
    else:
        charge = c

    smart_discount = d - charge
    expected_fee = paystack_fee(charge)
    delta = (charge - expected_fee) - s

    return CardPricing(
        instore_value=s,
        listed_total=d,
        charge=charge,
        smart_discount=smart_discount,
        expected_fee=expected_fee,
        delta=delta,
        applied_promo=promo_discount_kobo,
    )


# ---------------------------------------------------------------------------
# Startup validation
# ---------------------------------------------------------------------------


def validate_config() -> None:
    """Fail-fast validation of pricing settings.

    Called from ``apps.chopsmart.apps.ChopsmartConfig.ready()``. Raises
    ``ImproperlyConfigured`` if any invariant is violated — refuse to boot
    rather than silently lose money.

    Checks:
    1. ``target_charge(MIN_ORDER_CARD_KOBO) >= PAYSTACK_FLAT_THRESHOLD_KOBO``
       (flat fee always applies to card orders; the target_charge formula
       assumes this).
    2. ``MIN_ORDER_CARD_KOBO * (10000 + MARKUP_BPS) / 10000``
       ``>= target_charge(MIN_ORDER_CARD_KOBO) - PRICING_LOSS_LIMIT_KOBO``
       (markup is enough to cover fees at the card minimum).
    3. ``paystack_fee(target_charge(MAX_ORDER_CARD_KOBO)) < PAYSTACK_FEE_CAP_KOBO``
       (fees at the card maximum stay under the cap; otherwise the estimate
       is wrong and delta overestimates).
    """
    from django.core.exceptions import ImproperlyConfigured

    s = _settings()

    min_card = s.MIN_ORDER_CARD_KOBO
    max_card = s.MAX_ORDER_CARD_KOBO
    markup_bps = s.PRICING_MARKUP_BPS
    loss_limit = s.PRICING_LOSS_LIMIT_KOBO
    flat_threshold = s.PAYSTACK_FLAT_THRESHOLD_KOBO
    fee_cap = s.PAYSTACK_FEE_CAP_KOBO

    target_min = target_charge(min_card)
    if target_min < flat_threshold:
        raise ImproperlyConfigured(
            f"Pricing config: target_charge(MIN_ORDER_CARD_KOBO={min_card}) "
            f"= {target_min} < PAYSTACK_FLAT_THRESHOLD_KOBO = {flat_threshold}. "
            f"The flat fee must apply at the card minimum. "
            f"Lower MIN_ORDER_CARD_KOBO or lower PAYSTACK_FLAT_THRESHOLD_KOBO."
        )

    min_markup_revenue = min_card * (10000 + markup_bps) // 10000
    min_target_net = target_min - loss_limit
    if min_markup_revenue < min_target_net:
        raise ImproperlyConfigured(
            f"Pricing config: markup {markup_bps} bps produces only "
            f"{min_markup_revenue} kobo at the card minimum, but "
            f"target_charge requires at least {min_target_net} kobo to stay "
            f"within the loss limit. Increase PRICING_MARKUP_BPS."
        )

    fee_at_max = paystack_fee(target_charge(max_card))
    if fee_at_max >= fee_cap:
        raise ImproperlyConfigured(
            f"Pricing config: fee at max order ({fee_at_max} kobo) hits or "
            f"exceeds PAYSTACK_FEE_CAP_KOBO ({fee_cap}). Lower "
            f"MAX_ORDER_CARD_KOBO or raise PAYSTACK_FEE_CAP_KOBO."
        )