"""Invariant tests for Stage 3C models.

Covers:
- Promo: code uniqueness, str, default flags
- PromoRedemption: str format, redemptions reverse relation
- Rider: str, enum kinds/vehicles, nullable home_zone
"""
from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.chopsmart.models import Promo, PromoRedemption, Rider
from apps.core.enums import PromoKind, RiderKind, RiderVehicle

from tests.factories import (
    PromoFactory,
    PromoRedemptionFactory,
    RiderFactory,
    UserFactory,
    ZoneFactory,
)


# --- Promo ---


@pytest.mark.django_db
def test_promo_str_is_code():
    promo = PromoFactory(code="SAVE10")
    assert str(promo) == "SAVE10"


@pytest.mark.django_db
def test_promo_code_unique():
    PromoFactory(code="ONLYONE")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PromoFactory(code="ONLYONE")


@pytest.mark.django_db
def test_promo_defaults():
    promo = Promo.objects.create(
        code="DEFAULTS", kind=PromoKind.PERCENTAGE, value=5
    )
    assert promo.is_active is True
    assert promo.max_uses is None
    assert promo.max_uses_per_user == 1
    assert promo.min_order_kobo == 0
    assert promo.zone is None


@pytest.mark.django_db
def test_promo_can_target_a_zone():
    zone = ZoneFactory(name="Moremi Hall")
    promo = PromoFactory(zone=zone)
    assert promo.zone_id == zone.id
    assert list(zone.promos.all()) == [promo]


@pytest.mark.django_db
def test_promo_fixed_kind():
    promo = PromoFactory(code="FLAT500", kind=PromoKind.FIXED, value=50000)
    assert promo.kind == PromoKind.FIXED
    assert promo.value == 50000


# --- PromoRedemption ---


@pytest.mark.django_db
def test_promo_redemption_str_and_reverse_relation():
    user = UserFactory()
    promo = PromoFactory(code="ONCE")
    redemption = PromoRedemptionFactory(
        promo=promo, user=user, discount_kobo=5000
    )
    assert str(redemption).endswith(str(user.id))
    assert "ONCE" in str(redemption)
    assert list(promo.redemptions.all()) == [redemption]


@pytest.mark.django_db
def test_promo_redemption_counts_per_user():
    user = UserFactory()
    promo = PromoFactory()
    PromoRedemptionFactory(promo=promo, user=user)
    PromoRedemptionFactory(promo=promo, user=user)
    assert PromoRedemption.objects.filter(promo=promo, user=user).count() == 2


# --- Rider ---


@pytest.mark.django_db
def test_rider_str_includes_kind_label():
    rider = RiderFactory(full_name="Bisi", kind=RiderKind.IN_HOUSE)
    assert "Bisi" in str(rider)
    assert "In-house" in str(rider)


@pytest.mark.django_db
def test_rider_campus_runner_kind():
    rider = RiderFactory(kind=RiderKind.CAMPUS_RUNNER, vehicle=RiderVehicle.WALKING)
    assert rider.kind == RiderKind.CAMPUS_RUNNER
    assert rider.vehicle == RiderVehicle.WALKING


@pytest.mark.django_db
def test_rider_home_zone_nullable():
    rider = RiderFactory(home_zone=None)
    assert rider.home_zone_id is None


@pytest.mark.django_db
def test_rider_home_zone_set():
    zone = ZoneFactory(name="Queens Hall")
    rider = RiderFactory(home_zone=zone)
    assert rider.home_zone_id == zone.id
    assert list(zone.riders.all()) == [rider]