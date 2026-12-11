"""Invariant tests for Stage 3B models.

Covers:
- MenuItem: slug auto-generation, slug stability, slug collision suffix,
  meal_windows default (empty list = "any window").
- Recipe: one-to-one with MenuItem.
- RecipeLine: unique (recipe, ingredient); qty_per_portion > 0.
"""
from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.chopsmart.models import MenuItem, Recipe, RecipeLine

from tests.factories import (
    IngredientFactory,
    MenuItemFactory,
    RecipeFactory,
    RecipeLineFactory,
)


# --- MenuItem: slug ---


@pytest.mark.django_db
def test_slug_auto_generated_from_name():
    item = MenuItemFactory(name="Jollof Rice")
    assert item.slug == "jollof-rice"


@pytest.mark.django_db
def test_slug_stable_on_re_save():
    item = MenuItemFactory(name="Fried Rice")
    original = item.slug
    item.description = "updated"
    item.save()
    assert item.slug == original


@pytest.mark.django_db
def test_slug_collision_gets_suffix():
    a = MenuItemFactory(name="Efo Riro")
    b = MenuItemFactory(name="Efo Riro")
    assert a.slug == "efo-riro"
    assert b.slug == "efo-riro-2"


@pytest.mark.django_db
def test_slug_manually_set_is_respected():
    item = MenuItemFactory(name="Puff Puff", slug="puffpuff-special")
    assert item.slug == "puffpuff-special"


# --- MenuItem: defaults ---


@pytest.mark.django_db
def test_meal_windows_default_is_list():
    item = MenuItem.objects.create(
        name="Plain Rice", category="rice", base_price_kobo=150000
    )
    assert item.meal_windows == []


@pytest.mark.django_db
def test_menu_item_str_is_name():
    item = MenuItemFactory(name="Ofada Rice")
    assert str(item) == "Ofada Rice"


# --- Recipe: one-to-one ---


@pytest.mark.django_db
def test_recipe_is_one_to_one_with_menu_item():
    menu_item = MenuItemFactory()
    RecipeFactory(menu_item=menu_item)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            RecipeFactory(menu_item=menu_item)


@pytest.mark.django_db
def test_recipe_str_includes_menu_item_name():
    recipe = RecipeFactory(menu_item=MenuItemFactory(name="Banga Soup"))
    assert "Banga Soup" in str(recipe)


# --- RecipeLine: constraints ---


@pytest.mark.django_db
def test_recipe_line_unique_ingredient_per_recipe():
    recipe = RecipeFactory()
    ingredient = IngredientFactory()
    RecipeLineFactory(recipe=recipe, ingredient=ingredient)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            RecipeLineFactory(recipe=recipe, ingredient=ingredient)


@pytest.mark.django_db
def test_recipe_line_qty_must_be_positive():
    recipe = RecipeFactory()
    ingredient = IngredientFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            RecipeLine.objects.create(
                recipe=recipe, ingredient=ingredient, qty_per_portion=0
            )


@pytest.mark.django_db
def test_recipe_line_str_includes_context():
    ingredient = IngredientFactory(name="Rice")
    menu_item = MenuItemFactory(name="Jollof")
    recipe = RecipeFactory(menu_item=menu_item)
    line = RecipeLineFactory(recipe=recipe, ingredient=ingredient, qty_per_portion=100)
    assert "Rice" in str(line)
    assert "Jollof" in str(line)