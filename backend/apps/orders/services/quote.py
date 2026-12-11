"""Order quote — price a hypothetical order without touching DB state.

Reuses place_order's private pricing helpers so the totals a customer sees
in the checkout bag match the totals at placement, bit-for-bit.

Unlike place_order, this module:
- does not create orders or reservations
- does not consume promo redemptions (validate-only)
- returns flags for bounds violations and promo errors instead of raising
  (the frontend renders "add ₦500 to check out" inline)

DEBT (Stage 10): place_order has its own copy of the pricing stitching
(bounds thresholds, delivery fee, card cart assembly). Both must be unified
into one code path. Until then, any change to money logic must touch both
files. The private helpers shared via import are the anti-drift guardrail;
the stitching layer is not.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.utils import timezone

from apps.chopsmart.services.exceptions import PromoError
from apps.chopsmart.services.pricing import price_card_cart
from apps.chopsmart.services.promos import validate_and_compute
from apps.core.enums import DeliveryMethod, MealWindow
from apps.orders.services.place_order import (
    _SUPPORTED_DELIVERY,
    _enrich_with_pricing,
    _price_lines,
    _validate_menu_items,
)

from .exceptions import OrderError


@dataclass
class OrderQuote:
    priced: list[dict]

    delivery_fee_kobo: int
    delivery_available: bool
    delivery_unavailable_reason: str | None

    promo: object | None
    promo_discount_kobo: int
    promo_error: str | None

    zone: object | None

    coin_subtotal_kobo: int
    coin_total_kobo: int
    coin_bounds_within: bool
    coin_bounds_reason: str | None

    card_listed_total_kobo: int
    card_charge_kobo: int
    card_smart_discount_kobo: int
    card_expected_fee_kobo: int
    card_delta_kobo: int
    card_bounds_within: bool
    card_bounds_reason: str | None


def compute_order_quote(
    *,
    user,
    address,
    meal_window: str,
    delivery_method: str,
    lines_data: list[dict],
    promo_code: str | None = None,
    now: datetime | None = None,
) -> OrderQuote:
    """Return the quote. Raises on input errors; flags on business rules.

    Raises (via the shared helpers):
      - OrderError for invalid meal_window / delivery_method / empty lines
      - ItemUnavailable (subclass of OrderError) for missing/archived/
        out-of-window menu items
      - OrderError for addon-as-base or non-addon-as-addon

    Flags (no raise):
      - promo_error: set if promo_code given but ineligible
      - delivery_available / delivery_unavailable_reason
      - coin_bounds_within / card_bounds_within
    """
    now = now or timezone.now()
    today = timezone.localtime(now).date()

    if not lines_data:
        raise OrderError("quote has no lines")
    if meal_window not in MealWindow.values:
        raise OrderError(f"invalid meal_window '{meal_window}'")
    if delivery_method not in _SUPPORTED_DELIVERY:
        raise OrderError(f"unsupported delivery_method '{delivery_method}'")

    # ---- Delivery / zone ----
    zone = None
    delivery_base = 0
    delivery_available = True
    delivery_reason = None

    if delivery_method == DeliveryMethod.CAMPUS_BATCH:
        if address is None or address.kind != "campus" or address.zone_id is None:
            delivery_available = False
            delivery_reason = "campus_batch requires a campus address with a zone"
        else:
            zone = address.zone
            if not zone.is_active:
                delivery_available = False
                delivery_reason = f"zone '{zone.name}' is inactive"
            else:
                cutoff_time = {
                    "breakfast": zone.cutoff_breakfast,
                    "lunch": zone.cutoff_lunch,
                    "dinner": zone.cutoff_dinner,
                }.get(meal_window)
                if cutoff_time is None:
                    delivery_available = False
                    delivery_reason = (
                        f"zone '{zone.name}' doesn't serve {meal_window}"
                    )
                else:
                    cutoff_dt = datetime.combine(
                        today, cutoff_time, tzinfo=now.tzinfo
                    )
                    delivery_base = zone.fee_kobo
                    if now >= cutoff_dt:
                        delivery_available = False
                        delivery_reason = (
                            f"{meal_window} cutoff for '{zone.name}' was at "
                            f"{cutoff_time.isoformat()} — too late"
                        )

    # ---- Line pricing (shared helpers = same numbers as place_order) ----
    items = _validate_menu_items(lines_data, meal_window, today)
    priced = _price_lines(lines_data, items)
    _enrich_with_pricing(priced)

    instore_subtotal = sum(p["instore_line_total"] for p in priced)

    # ---- Promo (validate only; redemption is a placement concern) ----
    promo = None
    promo_discount = 0
    promo_error = None
    if promo_code:
        try:
            promo, promo_discount = validate_and_compute(
                promo_code, user, instore_subtotal, zone=zone, now=now
            )
        except PromoError as exc:
            promo_error = str(exc)

    # ---- Totals ----
    instore_total = instore_subtotal + delivery_base - promo_discount

    # Coin bounds: min only
    coin_min = settings.MIN_ORDER_COINS_KOBO
    coin_within = instore_total >= coin_min
    coin_reason = (
        None if coin_within
        else f"minimum coin order is ₦{coin_min // 100:,} in-store value"
    )

    # Card bounds: min + max
    card_min = settings.MIN_ORDER_CARD_KOBO
    card_max = settings.MAX_ORDER_CARD_KOBO
    if instore_total < card_min:
        card_within = False
        card_reason = f"minimum card order is ₦{card_min // 100:,} in-store value"
    elif instore_total > card_max:
        card_within = False
        card_reason = f"maximum card order is ₦{card_max // 100:,}"
    else:
        card_within = True
        card_reason = None

    # Card cart — same assembly as place_order
    cart: list[tuple[int, int]] = []
    for p in priced:
        cart.append((p["base"].base_price_kobo, p["quantity"]))
        if p["pack"]:
            cart.append((p["pack"].price_kobo, p["quantity"]))
        for a in p["addons"]:
            cart.append((a["addon"].base_price_kobo, a["quantity"]))
    if delivery_base > 0:
        cart.append((delivery_base, 1))
    card_pricing = price_card_cart(cart, promo_discount_kobo=promo_discount)

    return OrderQuote(
        priced=priced,
        delivery_fee_kobo=delivery_base,
        delivery_available=delivery_available,
        delivery_unavailable_reason=delivery_reason,
        promo=promo,
        promo_discount_kobo=promo_discount,
        promo_error=promo_error,
        zone=zone,
        coin_subtotal_kobo=instore_subtotal,
        coin_total_kobo=instore_total,
        coin_bounds_within=coin_within,
        coin_bounds_reason=coin_reason,
        card_listed_total_kobo=card_pricing.listed_total,
        card_charge_kobo=card_pricing.charge,
        card_smart_discount_kobo=card_pricing.smart_discount,
        card_expected_fee_kobo=card_pricing.expected_fee,
        card_delta_kobo=card_pricing.delta,
        card_bounds_within=card_within,
        card_bounds_reason=card_reason,
    )