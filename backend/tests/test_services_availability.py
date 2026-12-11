"""Tests for the availability inference service."""
from __future__ import annotations

from datetime import date

import pytest

from apps.chopsmart.models import MenuItemAvailability
from apps.chopsmart.services.availability import (
    compute_availability_suggestions,
)
from apps.core.enums import BaseUnit

from tests.factories import (
    IngredientFactory,
    MenuItemAvailabilityFactory,
    MenuItemFactory,
    RecipeFactory,
    RecipeLineFactory,
    UserFactory,
)


@pytest.mark.django_db
def test_suggestion_no_recipe_returns_available():
    MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    suggestions = compute_availability_suggestions(date(2026, 12, 6), "lunch")
    jollof = next(s for s in suggestions if s["name"] == "Jollof")
    assert jollof["can_infer"] is False
    assert jollof["suggested_state"] == "available"
    assert jollof["max_portions"] is None


@pytest.mark.django_db
def test_suggestion_recipe_zero_stock_is_sold_out():
    item = MenuItemFactory(name="Egusi", meal_windows=["lunch"])
    rice = IngredientFactory(name="Egusi seed", current_stock_qty=0)
    recipe = RecipeFactory(menu_item=item)
    RecipeLineFactory(recipe=recipe, ingredient=rice, qty_per_portion=100)

    suggestions = compute_availability_suggestions(date(2026, 12, 6), "lunch")
    egusi = next(s for s in suggestions if s["name"] == "Egusi")
    assert egusi["can_infer"] is True
    assert egusi["suggested_state"] == "sold_out"
    assert egusi["max_portions"] == 0


@pytest.mark.django_db
def test_suggestion_recipe_stock_available():
    item = MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    rice = IngredientFactory(current_stock_qty=5000)
    recipe = RecipeFactory(menu_item=item)
    RecipeLineFactory(recipe=recipe, ingredient=rice, qty_per_portion=100)

    suggestions = compute_availability_suggestions(date(2026, 12, 6), "lunch")
    jollof = next(s for s in suggestions if s["name"] == "Jollof")
    assert jollof["can_infer"] is True
    assert jollof["suggested_state"] == "available"
    assert jollof["max_portions"] == 50  # 5000 // 100


@pytest.mark.django_db
def test_suggestion_min_of_multiple_lines():
    item = MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    rice = IngredientFactory(current_stock_qty=5000)  # 5000//100 = 50
    oil = IngredientFactory(current_stock_qty=200)   # 200//20 = 10
    recipe = RecipeFactory(menu_item=item)
    RecipeLineFactory(recipe=recipe, ingredient=rice, qty_per_portion=100)
    RecipeLineFactory(recipe=recipe, ingredient=oil, qty_per_portion=20)

    suggestions = compute_availability_suggestions(date(2026, 12, 6), "lunch")
    jollof = next(s for s in suggestions if s["name"] == "Jollof")
    assert jollof["max_portions"] == 10  # min(50, 10)


@pytest.mark.django_db
def test_suggestion_respects_meal_windows():
    MenuItemFactory(name="Lunch Only", meal_windows=["lunch"])
    MenuItemFactory(name="Dinner Only", meal_windows=["dinner"])
    MenuItemFactory(name="Any Time", meal_windows=[])

    suggestions = compute_availability_suggestions(date(2026, 12, 6), "lunch")
    names = [s["name"] for s in suggestions]
    assert "Lunch Only" in names
    assert "Any Time" in names
    assert "Dinner Only" not in names


@pytest.mark.django_db
def test_suggestion_excludes_archived():
    MenuItemFactory(name="Active", is_available=True, is_archived=False)
    MenuItemFactory(name="Archived", is_archived=True)
    suggestions = compute_availability_suggestions(date(2026, 12, 6), "lunch")
    names = [s["name"] for s in suggestions]
    assert "Active" in names
    assert "Archived" not in names


@pytest.mark.django_db
def test_suggestion_current_state_reflects_existing_row():
    item = MenuItemFactory(name="Jollof", meal_windows=["lunch"])
    chef = UserFactory(role="kitchen")
    MenuItemAvailabilityFactory(
        menu_item=item,
        date=date(2026, 12, 6),
        meal_window="lunch",
        state="not_offered",
        set_by=chef,
    )
    suggestions = compute_availability_suggestions(date(2026, 12, 6), "lunch")
    jollof = next(s for s in suggestions if s["name"] == "Jollof")
    assert jollof["current_state"] == "not_offered"
    # No recipe → can't infer → suggested = available
    assert jollof["suggested_state"] == "available"