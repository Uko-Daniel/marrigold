"""Tests for the Promo.value DB constraint.

Ensures percentage promos are bounded 1..100 at the database layer.
"""
from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.chopsmart.models import Promo
from apps.core.enums import PromoKind

from tests.factories import PromoFactory


@pytest.mark.django_db
def test_percentage_value_100_allowed():
    promo = PromoFactory(kind=PromoKind.PERCENTAGE, value=100)
    assert promo.value == 100


@pytest.mark.django_db
def test_percentage_value_1_allowed():
    promo = PromoFactory(kind=PromoKind.PERCENTAGE, value=1)
    assert promo.value == 1


@pytest.mark.django_db
def test_percentage_value_50_allowed():
    promo = PromoFactory(kind=PromoKind.PERCENTAGE, value=50)
    assert promo.value == 50


@pytest.mark.django_db
def test_percentage_value_0_rejected():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PromoFactory(kind=PromoKind.PERCENTAGE, value=0)


@pytest.mark.django_db
def test_percentage_value_101_rejected():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PromoFactory(kind=PromoKind.PERCENTAGE, value=101)


@pytest.mark.django_db
def test_percentage_value_150_rejected():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PromoFactory(kind=PromoKind.PERCENTAGE, value=150)


@pytest.mark.django_db
def test_fixed_value_large_allowed():
    """Fixed-kobo promos have no upper bound — any positive int is valid."""
    promo = PromoFactory(kind=PromoKind.FIXED, value=500_000)  # ₦5,000
    assert promo.value == 500_000


@pytest.mark.django_db
def test_update_percentage_to_invalid_rejected():
    promo = PromoFactory(kind=PromoKind.PERCENTAGE, value=50)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Promo.objects.filter(pk=promo.pk).update(value=200)


@pytest.mark.django_db
def test_update_fixed_to_any_positive_ok():
    promo = PromoFactory(kind=PromoKind.FIXED, value=1000)
    Promo.objects.filter(pk=promo.pk).update(value=999_999)
    promo.refresh_from_db()
    assert promo.value == 999_999