"""Tests for the inventory service."""
from __future__ import annotations

import pytest

from apps.chopsmart.services.inventory import list_ingredients_with_status

from tests.factories import IngredientFactory


@pytest.mark.django_db
def test_list_ingredients_empty():
    assert list_ingredients_with_status() == []


@pytest.mark.django_db
def test_list_ingredients_returns_active_only():
    IngredientFactory(name="Rice", is_active=True)
    IngredientFactory(name="Archived", is_active=False)
    names = [i["name"] for i in list_ingredients_with_status()]
    assert "Rice" in names
    assert "Archived" not in names


@pytest.mark.django_db
def test_low_stock_flag():
    IngredientFactory(name="Full", current_stock_qty=1000, par_level_qty=500)
    IngredientFactory(name="Low", current_stock_qty=100, par_level_qty=500)
    IngredientFactory(name="NoPar", current_stock_qty=0, par_level_qty=0)
    rows = {r["name"]: r for r in list_ingredients_with_status()}
    assert rows["Full"]["is_low"] is False
    assert rows["Low"]["is_low"] is True
    assert rows["NoPar"]["is_low"] is False  # par=0 means "not tracked"


@pytest.mark.django_db
def test_low_stock_only_filter():
    IngredientFactory(name="Full", current_stock_qty=1000, par_level_qty=500)
    IngredientFactory(name="Low", current_stock_qty=100, par_level_qty=500)
    rows = list_ingredients_with_status(low_stock_only=True)
    names = [r["name"] for r in rows]
    assert "Low" in names
    assert "Full" not in names