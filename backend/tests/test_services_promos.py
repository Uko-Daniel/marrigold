"""Tests for the promo service."""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.chopsmart.models import PromoRedemption
from apps.chopsmart.services.exceptions import (
    PromoBelowMinOrder,
    PromoExhausted,
    PromoExpired,
    PromoInactive,
    PromoNotFound,
    PromoNotStarted,
    PromoUserLimitReached,
    PromoZoneMismatch,
)
from apps.chopsmart.services.promos import (
    apply_promo,
    compute_discount,
    validate_and_compute,
    validate_promo,
)
from apps.core.enums import PromoKind

from tests.factories import (
    PromoFactory,
    UserFactory,
    ZoneFactory,
)


# ---------- validate_promo: not found / inactive ----------


@pytest.mark.django_db
def test_validate_promo_not_found():
    user = UserFactory()
    with pytest.raises(PromoNotFound):
        validate_promo("DOESNOTEXIST", user, 100000)


@pytest.mark.django_db
def test_validate_promo_empty_code():
    user = UserFactory()
    with pytest.raises(PromoNotFound):
        validate_promo("", user, 100000)


@pytest.mark.django_db
def test_validate_promo_inactive():
    user = UserFactory()
    PromoFactory(code="OFF", is_active=False)
    with pytest.raises(PromoInactive):
        validate_promo("OFF", user, 100000)


@pytest.mark.django_db
def test_validate_promo_case_insensitive():
    user = UserFactory()
    PromoFactory(code="SAVE10")
    promo = validate_promo("save10", user, 200000)
    assert promo.code == "SAVE10"


@pytest.mark.django_db
def test_validate_promo_strips_whitespace():
    user = UserFactory()
    PromoFactory(code="SAVE10")
    promo = validate_promo("  SAVE10  ", user, 200000)
    assert promo.code == "SAVE10"


# ---------- validate_promo: validity window ----------


@pytest.mark.django_db
def test_validate_promo_not_started():
    user = UserFactory()
    PromoFactory(
        code="FUTURE",
        valid_from=timezone.now() + timedelta(days=1),
    )
    with pytest.raises(PromoNotStarted):
        validate_promo("FUTURE", user, 200000)


@pytest.mark.django_db
def test_validate_promo_expired():
    user = UserFactory()
    PromoFactory(
        code="PAST",
        valid_to=timezone.now() - timedelta(days=1),
    )
    with pytest.raises(PromoExpired):
        validate_promo("PAST", user, 200000)


@pytest.mark.django_db
def test_validate_promo_inside_window():
    user = UserFactory()
    PromoFactory(
        code="NOW",
        valid_from=timezone.now() - timedelta(days=1),
        valid_to=timezone.now() + timedelta(days=1),
    )
    promo = validate_promo("NOW", user, 200000)
    assert promo.code == "NOW"


# ---------- validate_promo: subtotal ----------


@pytest.mark.django_db
def test_validate_promo_below_min_order():
    user = UserFactory()
    PromoFactory(code="MIN50K", min_order_kobo=500000)
    with pytest.raises(PromoBelowMinOrder):
        validate_promo("MIN50K", user, 400000)


@pytest.mark.django_db
def test_validate_promo_at_min_order():
    user = UserFactory()
    PromoFactory(code="MIN50K", min_order_kobo=500000)
    promo = validate_promo("MIN50K", user, 500000)
    assert promo.code == "MIN50K"


# ---------- validate_promo: zone scope ----------


@pytest.mark.django_db
def test_validate_promo_zone_mismatch():
    user = UserFactory()
    zone_a = ZoneFactory(name="Zone A")
    zone_b = ZoneFactory(name="Zone B")
    PromoFactory(code="ZONEONLY", zone=zone_a)
    with pytest.raises(PromoZoneMismatch):
        validate_promo("ZONEONLY", user, 200000, zone=zone_b)


@pytest.mark.django_db
def test_validate_promo_zone_match():
    user = UserFactory()
    zone = ZoneFactory()
    PromoFactory(code="ZONEONLY", zone=zone)
    promo = validate_promo("ZONEONLY", user, 200000, zone=zone)
    assert promo.code == "ZONEONLY"


@pytest.mark.django_db
def test_validate_promo_zone_required_when_promo_has_zone():
    user = UserFactory()
    zone = ZoneFactory()
    PromoFactory(code="ZONEONLY", zone=zone)
    # Caller forgot to pass a zone (e.g. self-pickup order)
    with pytest.raises(PromoZoneMismatch):
        validate_promo("ZONEONLY", user, 200000)


@pytest.mark.django_db
def test_validate_promo_no_zone_on_promo_allows_any():
    user = UserFactory()
    zone = ZoneFactory()
    PromoFactory(code="ALLZONES", zone=None)
    promo = validate_promo("ALLZONES", user, 200000, zone=zone)
    assert promo.code == "ALLZONES"


# ---------- validate_promo: usage limits ----------


@pytest.mark.django_db
def test_validate_promo_max_uses_reached():
    user = UserFactory()
    promo = PromoFactory(code="ONCE", max_uses=1, max_uses_per_user=10)
    PromoRedemption.objects.create(promo=promo, user=user, discount_kobo=1000)
    with pytest.raises(PromoExhausted):
        validate_promo("ONCE", UserFactory(), 200000)


@pytest.mark.django_db
def test_validate_promo_user_limit_reached():
    user = UserFactory()
    promo = PromoFactory(code="ONCEPER", max_uses=None, max_uses_per_user=1)
    PromoRedemption.objects.create(promo=promo, user=user, discount_kobo=1000)
    with pytest.raises(PromoUserLimitReached):
        validate_promo("ONCEPER", user, 200000)


@pytest.mark.django_db
def test_validate_promo_user_limit_resets_for_new_user():
    user_a = UserFactory()
    user_b = UserFactory()
    promo = PromoFactory(code="PERUSER", max_uses=None, max_uses_per_user=1)
    PromoRedemption.objects.create(promo=promo, user=user_a, discount_kobo=1000)
    # user_b has not used it — should pass
    validated = validate_promo("PERUSER", user_b, 200000)
    assert validated.code == "PERUSER"


# ---------- compute_discount ----------


@pytest.mark.django_db
def test_compute_discount_percentage():
    promo = PromoFactory(kind=PromoKind.PERCENTAGE, value=10, max_discount_kobo=None)
    assert compute_discount(promo, 200000) == 20000  # 10% of 200000


@pytest.mark.django_db
def test_compute_discount_percentage_capped():
    promo = PromoFactory(
        kind=PromoKind.PERCENTAGE, value=20, max_discount_kobo=10000
    )
    # 20% of 200000 = 40000, capped at 10000
    assert compute_discount(promo, 200000) == 10000


@pytest.mark.django_db
def test_compute_discount_fixed():
    promo = PromoFactory(kind=PromoKind.FIXED, value=50000)
    assert compute_discount(promo, 200000) == 50000


@pytest.mark.django_db
def test_compute_discount_fixed_exceeds_subtotal():
    promo = PromoFactory(kind=PromoKind.FIXED, value=50000)
    # Subtotal 30000 < fixed 50000 → discount capped at subtotal
    assert compute_discount(promo, 30000) == 30000


@pytest.mark.django_db
def test_compute_discount_percentage_exceeds_subtotal():
    """Even a 100% discount can't exceed subtotal (defensive)."""
    promo = PromoFactory(kind=PromoKind.PERCENTAGE, value=100)
    assert compute_discount(promo, 200000) == 200000


# ---------- validate_and_compute ----------


@pytest.mark.django_db
def test_validate_and_compute_happy():
    user = UserFactory()
    PromoFactory(
        code="SAVE10", kind=PromoKind.PERCENTAGE, value=10, min_order_kobo=100000
    )
    promo, discount = validate_and_compute("SAVE10", user, 200000)
    assert promo.code == "SAVE10"
    assert discount == 20000


# ---------- apply_promo ----------


@pytest.mark.django_db
def test_apply_promo_creates_redemption():
    user = UserFactory()
    promo = PromoFactory(code="SAVE10", max_uses=10, max_uses_per_user=2)
    redemption = apply_promo(promo, user, discount_kobo=20000)
    assert redemption.promo_id == promo.id
    assert redemption.user_id == user.id
    assert redemption.discount_kobo == 20000
    assert redemption.order_id is None


@pytest.mark.django_db
def test_apply_promo_with_order_id():
    user = UserFactory()
    promo = PromoFactory()
    redemption = apply_promo(promo, user, discount_kobo=1000, order_id=42)
    assert redemption.order_id == 42


@pytest.mark.django_db
def test_apply_promo_rejects_when_inactive():
    user = UserFactory()
    promo = PromoFactory(code="OFF", is_active=False)
    with pytest.raises(PromoInactive):
        apply_promo(promo, user, discount_kobo=1000)


@pytest.mark.django_db
def test_apply_promo_second_call_rejected_by_user_limit():
    user = UserFactory()
    promo = PromoFactory(code="ONCE", max_uses=None, max_uses_per_user=1)
    apply_promo(promo, user, discount_kobo=1000)
    with pytest.raises(PromoUserLimitReached):
        apply_promo(promo, user, discount_kobo=1000)


@pytest.mark.django_db
def test_apply_promo_different_users_independent():
    user_a = UserFactory()
    user_b = UserFactory()
    promo = PromoFactory(code="PERUSER", max_uses=None, max_uses_per_user=1)
    apply_promo(promo, user_a, discount_kobo=1000)
    apply_promo(promo, user_b, discount_kobo=1000)
    assert PromoRedemption.objects.filter(promo=promo).count() == 2


@pytest.mark.django_db
def test_apply_promo_max_uses_enforced_sequentially():
    """When max_uses=1, first apply succeeds, second (different user) fails."""
    user_a = UserFactory()
    user_b = UserFactory()
    promo = PromoFactory(code="ONCEONLY", max_uses=1, max_uses_per_user=10)
    apply_promo(promo, user_a, discount_kobo=1000)
    with pytest.raises(PromoExhausted):
        apply_promo(promo, user_b, discount_kobo=1000)