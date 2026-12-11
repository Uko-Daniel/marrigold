"""Invariant tests for Stage 3A models.

Covers:
- Zone name uniqueness
- Address: campus requires zone; off-campus requires street; one default per user
- StockMovement: sign-by-reason DB check constraint
"""
from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.chopsmart.models import StockMovement
from apps.core.enums import BaseUnit, StockReason
from apps.users.models import Address

from tests.factories import (
    AddressFactory,
    IngredientFactory,
    UserFactory,
    ZoneFactory,
)


# --- Zone ---


@pytest.mark.django_db
def test_zone_str_is_name():
    zone = ZoneFactory(name="Moremi Hall")
    assert str(zone) == "Moremi Hall"


@pytest.mark.django_db
def test_zone_unique_name():
    ZoneFactory(name="Moremi Hall")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            ZoneFactory(name="Moremi Hall")


# --- Address ---


@pytest.mark.django_db
def test_campus_address_requires_zone():
    user = UserFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Address.objects.create(
                user=user, label="Home", kind="campus", zone=None
            )


@pytest.mark.django_db
def test_off_campus_address_requires_street():
    user = UserFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Address.objects.create(
                user=user, label="Home", kind="off_campus", street=""
            )


@pytest.mark.django_db
def test_off_campus_address_with_street_succeeds():
    user = UserFactory()
    address = Address.objects.create(
        user=user, label="Home", kind="off_campus", street="12 Bodija Road"
    )
    assert address.pk is not None


@pytest.mark.django_db
def test_only_one_default_address_per_user():
    user = UserFactory()
    AddressFactory(user=user, is_default=True)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AddressFactory(user=user, is_default=True)


@pytest.mark.django_db
def test_two_users_can_each_have_default():
    user_a = UserFactory()
    user_b = UserFactory()
    AddressFactory(user=user_a, is_default=True)
    AddressFactory(user=user_b, is_default=True)
    # No exception — this is the multi-user case, not a constraint violation.


# --- Ingredient ---


@pytest.mark.django_db
def test_ingredient_defaults_and_str():
    ing = IngredientFactory(name="Rice", base_unit=BaseUnit.GRAM)
    assert ing.current_stock_qty == 0
    assert ing.unit_cost_kobo == 100
    assert str(ing) == "Rice (g)"


# --- StockMovement sign constraints ---


@pytest.mark.django_db
def test_delivery_must_be_positive():
    ing = IngredientFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StockMovement.objects.create(
                ingredient=ing, delta_qty=-10, reason=StockReason.DELIVERY
            )


@pytest.mark.django_db
def test_consumed_must_be_negative():
    ing = IngredientFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StockMovement.objects.create(
                ingredient=ing, delta_qty=10, reason=StockReason.CONSUMED
            )


@pytest.mark.django_db
def test_losses_must_be_negative():
    ing = IngredientFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StockMovement.objects.create(
                ingredient=ing, delta_qty=10, reason=StockReason.LOSSES
            )


@pytest.mark.django_db
def test_adjustment_allows_either_sign():
    ing = IngredientFactory()
    StockMovement.objects.create(
        ingredient=ing, delta_qty=10, reason=StockReason.ADJUSTMENT
    )
    StockMovement.objects.create(
        ingredient=ing, delta_qty=-5, reason=StockReason.ADJUSTMENT
    )
    assert StockMovement.objects.filter(ingredient=ing).count() == 2