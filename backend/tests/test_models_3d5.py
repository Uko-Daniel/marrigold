"""Invariant tests for MenuItemAvailability."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.chopsmart.models import MenuItemAvailability

from tests.factories import (
    MenuItemAvailabilityFactory,
    MenuItemFactory,
    UserFactory,
)


@pytest.mark.django_db
def test_default_state_is_available():
    row = MenuItemAvailabilityFactory()
    assert row.state == "available"


@pytest.mark.django_db
def test_default_date_is_today():
    row = MenuItemAvailabilityFactory()
    assert row.date == timezone.localdate()


@pytest.mark.django_db
def test_unique_per_item_date_window():
    item = MenuItemFactory()
    MenuItemAvailabilityFactory(menu_item=item, date=date(2026, 12, 2), meal_window="lunch")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MenuItemAvailabilityFactory(
                menu_item=item, date=date(2026, 12, 2), meal_window="lunch"
            )


@pytest.mark.django_db
def test_same_item_same_date_different_window_ok():
    item = MenuItemFactory()
    MenuItemAvailabilityFactory(menu_item=item, date=date(2026, 12, 2), meal_window="lunch")
    MenuItemAvailabilityFactory(menu_item=item, date=date(2026, 12, 2), meal_window="dinner")


@pytest.mark.django_db
def test_same_item_same_window_different_date_ok():
    item = MenuItemFactory()
    MenuItemAvailabilityFactory(menu_item=item, date=date(2026, 12, 2), meal_window="lunch")
    MenuItemAvailabilityFactory(menu_item=item, date=date(2026, 12, 3), meal_window="lunch")


@pytest.mark.django_db
def test_chef_can_update_state_in_place():
    chef = UserFactory(role="kitchen")
    row = MenuItemAvailabilityFactory(state="available", set_by=chef)

    row.state = "sold_out"
    row.note = "Ran out at 12:30"
    row.save()

    row.refresh_from_db()
    assert row.state == "sold_out"
    assert row.note == "Ran out at 12:30"
    # Only one row exists — this is a state mutation, not an insert.
    assert MenuItemAvailability.objects.filter(pk=row.pk).count() == 1


@pytest.mark.django_db
def test_set_by_nullable_for_inferred_rows():
    row = MenuItemAvailabilityFactory(
        set_by=None, inferred_from_stock=True
    )
    assert row.set_by_id is None
    assert row.inferred_from_stock is True


@pytest.mark.django_db
def test_str_includes_context():
    item = MenuItemFactory(name="Jollof Rice")
    row = MenuItemAvailabilityFactory(
        menu_item=item, date=date(2026, 12, 2), meal_window="lunch", state="sold_out"
    )
    s = str(row)
    assert "Jollof Rice" in s
    assert "2026-12-02" in s
    assert "lunch" in s
    assert "sold_out" in s