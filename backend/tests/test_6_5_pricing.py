"""Tests for the Smart Pricing engine.

Covers:
- Primitive math (ceil_div, card_unit_price, target_charge, paystack_fee)
- All worked examples from the spec (fixed test vectors)
- Property test: loss limit holds across the entire card range
- Markup sufficiency across the entire card range
- Config validation fails on inconsistency
"""
from __future__ import annotations

import random

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from apps.chopsmart.services.pricing import (
    CardPricing,
    card_unit_price,
    ceil_div,
    paystack_fee,
    price_card_cart,
    target_charge,
    validate_config,
)


# =========================================================================
# ceil_div
# =========================================================================


def test_ceil_div_exact():
    assert ceil_div(10, 5) == 2


def test_ceil_div_rounds_up():
    assert ceil_div(11, 5) == 3
    assert ceil_div(14, 5) == 3
    assert ceil_div(15, 5) == 3
    assert ceil_div(16, 5) == 4


# =========================================================================
# card_unit_price — worked examples from spec section 10
# =========================================================================


@pytest.mark.parametrize(
    "base_kobo, expected",
    [
        (40000, 42500),    # ₦400 -> ₦425
        (50000, 53000),    # ₦500 -> ₦530
        (100000, 105500),  # ₦1,000 -> ₦1,055
        (220000, 232500),  # ₦2,200 -> ₦2,325
        (230000, 243000),  # ₦2,300 -> ₦2,430
        (270000, 285000),  # ₦2,700 -> ₦2,850
        (400000, 422000),  # ₦4,000 -> ₦4,220
        (30000, 32000),    # ₦300 (delivery) -> ₦320
        (10000, 11000),    # ₦100 (pack) -> ₦110
    ],
)
@pytest.mark.django_db
def test_card_unit_price_worked_examples(base_kobo, expected):
    assert card_unit_price(base_kobo) == expected


@pytest.mark.django_db
def test_card_unit_price_always_multiple_of_step():
    for base in range(1000, 1_000_000, 1737):  # quasi-random walk
        assert card_unit_price(base) % 500 == 0


@pytest.mark.django_db
def test_card_unit_price_always_at_least_base():
    for base in [1000, 5000, 10000, 50000, 100000, 500000]:
        assert card_unit_price(base) >= base


# =========================================================================
# target_charge — worked examples from spec section 10
# =========================================================================


@pytest.mark.django_db
def test_target_charge_worked_example_2700():
    # Cart: 6 spoons + delivery = S ₦2,700, C ₦2,845
    assert target_charge(270000) == 284500


@pytest.mark.django_db
def test_target_charge_worked_example_2500():
    # Cart: combo ₦2,200 + delivery = S ₦2,500, C ₦2,640
    assert target_charge(250000) == 264000


@pytest.mark.django_db
def test_target_charge_worked_example_6000():
    # Cart: 14 spoons + delivery + pack = S ₦6,000, C ₦6,195
    assert target_charge(600000) == 619500


@pytest.mark.django_db
def test_target_charge_monotonic():
    prev = 0
    for s in range(250000, 5_000_001, 10000):
        c = target_charge(s)
        assert c >= prev, f"target_charge not monotonic at s={s}"
        prev = c


@pytest.mark.django_db
def test_target_charge_is_multiple_of_step():
    for s in range(250000, 5_000_001, 25000):
        assert target_charge(s) % 500 == 0


# =========================================================================
# paystack_fee
# =========================================================================


@pytest.mark.django_db
def test_paystack_fee_under_threshold_no_flat():
    # ₦2,000 charge: only 1.5% applies
    fee = paystack_fee(200000)
    assert fee == 3000  # floor(200000 * 150 / 10000) = 3000


@pytest.mark.django_db
def test_paystack_fee_at_threshold_includes_flat():
    # ₦2,500 charge: 1.5% + ₦100
    fee = paystack_fee(250000)
    assert fee == 3750 + 10000  # 13750


@pytest.mark.django_db
def test_paystack_fee_capped():
    # Very large charge hits cap
    fee = paystack_fee(20_000_000)  # ₦200,000
    # 1.5% = 300,000 + 100 flat = way above cap
    assert fee == 200000


@pytest.mark.django_db
def test_paystack_fee_worked_example_284500():
    """Worked example 1: fee on ₦2,845 charge."""
    fee = paystack_fee(284500)
    # floor(284500 * 150 / 10000) = 4267, + 10000 flat = 14267
    assert fee == 14267


@pytest.mark.django_db
def test_paystack_fee_worked_example_topup_2500():
    """Top-up ₦2,500: charge = ₦2,600."""
    fee = paystack_fee(260000)
    # floor(260000 * 150 / 10000) = 3900, + 10000 = 13900
    assert fee == 13900


@pytest.mark.django_db
def test_paystack_fee_worked_example_topup_5000():
    """Top-up ₦5,000: charge = ₦5,100."""
    fee = paystack_fee(510000)
    # floor(510000 * 150 / 10000) = 7650, + 10000 = 17650
    assert fee == 17650


# =========================================================================
# price_card_cart — three worked examples from spec section 10
# =========================================================================


@pytest.mark.django_db
def test_price_card_cart_worked_example_1():
    """6 spoons (₦400 each) + delivery ₦300."""
    result = price_card_cart(
        [(40000, 6), (30000, 1)],
        promo_discount_kobo=0,
    )
    assert result.instore_value == 270000     # S = ₦2,700
    assert result.listed_total == 287000      # D = ₦2,870
    assert result.charge == 284500            # C = ₦2,845
    assert result.smart_discount == 2500      # ₦25
    assert result.delta == 233                # +₦2.33
    assert result.expected_fee == 14267


@pytest.mark.django_db
def test_price_card_cart_worked_example_2():
    """Combo ₦2,200 + delivery ₦300."""
    result = price_card_cart(
        [(220000, 1), (30000, 1)],
        promo_discount_kobo=0,
    )
    assert result.instore_value == 250000
    assert result.listed_total == 264500
    assert result.charge == 264500            # within loss limit → charge D
    assert result.smart_discount == 0
    assert result.delta == 533                # +₦5.33
    assert result.expected_fee == 13967


@pytest.mark.django_db
def test_price_card_cart_worked_example_3():
    """14 spoons + delivery ₦300 + pack ₦100."""
    result = price_card_cart(
        [(40000, 14), (30000, 1), (10000, 1)],
        promo_discount_kobo=0,
    )
    assert result.instore_value == 600000
    assert result.listed_total == 638000
    assert result.charge == 619500
    assert result.smart_discount == 18500     # ₦185
    assert result.delta == 208                # +₦2.08
    assert result.expected_fee == 19292


# =========================================================================
# price_card_cart — with promo
# =========================================================================


@pytest.mark.django_db
def test_price_card_cart_applies_promo_to_both_bases():
    """Promo subtracts from both in-store and listed totals."""
    no_promo = price_card_cart([(40000, 14), (30000, 1)], promo_discount_kobo=0)
    with_promo = price_card_cart([(40000, 14), (30000, 1)], promo_discount_kobo=10000)

    assert with_promo.instore_value == no_promo.instore_value - 10000
    assert with_promo.listed_total == no_promo.listed_total - 10000
    # Charge follows the target formula on the new (lower) S
    assert with_promo.charge == target_charge(with_promo.instore_value)


# =========================================================================
# Property test — the loss limit must hold across the whole card range
# =========================================================================


@pytest.mark.django_db
def test_property_loss_limit_holds_over_range():
    """For random carts across the real menu (spoons, drinks, combos, packs,
    delivery) with S in [₦2,500, ₦50,000], the restaurant never loses or
    gains more than ₦10, the charge is a multiple of ₦5, and the Smart
    Discount is either 0 or at least ₦15.
    """
    random.seed(42)
    menu_pool = [
        (40000, "spoon"),   # ₦400
        (40000, "spoon"),
        (50000, "drink"),   # ₦500
        (270000, "combo"),  # ₦2,700
        (400000, "premium"),# ₦4,000
        (30000, "addon"),   # ₦300
        (10000, "pack"),    # ₦100
    ]
    tested = 0
    for _ in range(5000):
        n = random.randint(3, 20)
        cart = [random.choice(menu_pool) for _ in range(n)]
        if random.random() < 0.5:
            cart.append((30000, "delivery"))

        s = sum(b for b, _ in cart)
        if not (250000 <= s <= 5_000_000):
            continue
        tested += 1

        lines = [(b, 1) for b, _ in cart]
        result = price_card_cart(lines)

        assert abs(result.delta) <= 1000, (
            f"loss limit exceeded: S={s} D={result.listed_total} "
            f"C={result.charge} delta={result.delta}"
        )
        assert result.charge % 500 == 0, (
            f"charge not a multiple of ₦5: {result.charge}"
        )
        assert result.charge >= 250000, (
            f"charge below card minimum: {result.charge}"
        )
        assert result.smart_discount == 0 or result.smart_discount >= 1500, (
            f"smart discount in [1, 1499] range: {result.smart_discount}"
        )

    assert tested >= 500, f"property test only covered {tested} carts"


# =========================================================================
# Markup sufficiency across the whole card range
# =========================================================================


@pytest.mark.django_db
def test_markup_sufficient_for_every_card_value():
    """For every S in the card range, the listed total must be at least
    target_charge(S) - loss_limit. Otherwise the markup would be insufficient
    to hit the target charge without exceeding the loss limit.
    """
    for s in range(250000, 5_000_001, 1000):  # ₦10 steps through the range
        d = card_unit_price(s)  # single-line cart at base = s
        c = target_charge(s)
        assert d >= c - 1000, (
            f"markup insufficient at S={s}: D={d} < C={c} - 1000"
        )


# =========================================================================
# Config validation
# =========================================================================


@pytest.mark.django_db
def test_validate_config_happy_with_defaults():
    """Default settings pass validation."""
    validate_config()  # no exception


@pytest.mark.django_db
@override_settings(PAYSTACK_FLAT_THRESHOLD_KOBO=999_999)
def test_validate_config_bad_threshold():
    """If flat fee threshold is above target_charge(min), boot fails."""
    with pytest.raises(ImproperlyConfigured, match="flat fee must apply"):
        validate_config()


@pytest.mark.django_db
@override_settings(PRICING_MARKUP_BPS=50)  # 0.5% — way too small
def test_validate_config_bad_markup():
    """If markup is too small to cover fees at the card minimum, boot fails."""
    with pytest.raises(ImproperlyConfigured, match="Increase PRICING_MARKUP_BPS"):
        validate_config()


@pytest.mark.django_db
@override_settings(MAX_ORDER_CARD_KOBO=500_000_000)  # ₦5M — fee would hit cap
def test_validate_config_bad_max():
    """If fee at the card max hits the cap, boot fails."""
    with pytest.raises(ImproperlyConfigured, match="PAYSTACK_FEE_CAP_KOBO"):
        validate_config()


# =========================================================================
# Return type
# =========================================================================


@pytest.mark.django_db
def test_price_card_cart_returns_dataclass():
    result = price_card_cart([(40000, 1)])
    assert isinstance(result, CardPricing)
    # All money fields are ints
    for field in [
        "instore_value", "listed_total", "charge",
        "smart_discount", "expected_fee", "delta", "applied_promo",
    ]:
        assert isinstance(getattr(result, field), int), (
            f"{field} is not int: {type(getattr(result, field))}"
        )