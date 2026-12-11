"""Tests for Stage 5B-menu schema additions."""
from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.chopsmart.models import (
    MealPlanConfig,
    MenuItem,
    MenuItemComboItem,
)
from apps.orders.models import OrderLine, OrderLineAddon
from apps.core.enums import MenuKind

from tests.factories import (
    MenuItemFactory,
    OrderFactory,
    OrderLineFactory,
    UserFactory,
)


# --- MenuItem.kind ---


@pytest.mark.django_db
def test_menu_item_default_kind_is_base():
    item = MenuItemFactory()
    assert item.kind == MenuKind.BASE


@pytest.mark.django_db
def test_menu_item_kind_addon():
    item = MenuItemFactory(kind=MenuKind.ADDON)
    assert item.kind == "addon"


@pytest.mark.django_db
def test_menu_item_kind_combo():
    item = MenuItemFactory(kind=MenuKind.COMBO)
    assert item.kind == "combo"


# --- MenuItemComboItem ---


@pytest.mark.django_db
def test_combo_item_unique_per_combo():
    combo = MenuItemFactory(kind=MenuKind.COMBO)
    base = MenuItemFactory(kind=MenuKind.BASE)
    MenuItemComboItem.objects.create(combo=combo, menu_item=base, quantity=1)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MenuItemComboItem.objects.create(combo=combo, menu_item=base, quantity=2)


@pytest.mark.django_db
def test_combo_item_quantity_positive():
    combo = MenuItemFactory(kind=MenuKind.COMBO)
    base = MenuItemFactory(kind=MenuKind.BASE)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MenuItemComboItem.objects.create(combo=combo, menu_item=base, quantity=0)


@pytest.mark.django_db
def test_combo_item_str():
    combo = MenuItemFactory(name="Jollof Combo", kind=MenuKind.COMBO)
    beef = MenuItemFactory(name="Beef", kind=MenuKind.ADDON)
    ci = MenuItemComboItem.objects.create(combo=combo, menu_item=beef, quantity=1)
    assert "Beef" in str(ci)
    assert "Jollof Combo" in str(ci)


# --- MealPlanConfig ---


@pytest.mark.django_db
def test_meal_plan_config_unique_window():
    MealPlanConfig.objects.create(meal_window="lunch")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MealPlanConfig.objects.create(meal_window="lunch")


@pytest.mark.django_db
def test_meal_plan_config_defaults():
    cfg = MealPlanConfig.objects.create(meal_window="dinner")
    assert cfg.min_meals == 5
    assert cfg.max_meals == 25
    assert cfg.min_days == 5
    assert cfg.max_days == 30
    assert cfg.is_active is True


@pytest.mark.django_db
def test_meal_plan_config_three_windows_ok():
    MealPlanConfig.objects.create(meal_window="breakfast")
    MealPlanConfig.objects.create(meal_window="lunch")
    MealPlanConfig.objects.create(meal_window="dinner")
    assert MealPlanConfig.objects.count() == 3


# --- OrderLine: constraint dropped ---


@pytest.mark.django_db
def test_two_order_lines_same_menu_item_allowed():
    """Constraint dropped — same dish with different addons is fine now."""
    order = OrderFactory()
    item = MenuItemFactory()
    OrderLineFactory(order=order, menu_item=item)
    OrderLineFactory(order=order, menu_item=item)  # no exception
    assert OrderLine.objects.filter(order=order).count() == 2


# --- OrderLineAddon ---


@pytest.mark.django_db
def test_order_line_addon_unique_per_line():
    line = OrderLineFactory()
    addon = MenuItemFactory(kind=MenuKind.ADDON)
    OrderLineAddon.objects.create(
        order_line=line,
        addon_item=addon,
        addon_name_snapshot="Beef",
        quantity=1,
        unit_price_kobo_snapshot=80000,
        line_total_kobo=80000,
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            OrderLineAddon.objects.create(
                order_line=line,
                addon_item=addon,
                addon_name_snapshot="Beef",
                quantity=2,
                unit_price_kobo_snapshot=80000,
                line_total_kobo=160000,
            )


@pytest.mark.django_db
def test_order_line_addon_quantity_positive():
    line = OrderLineFactory()
    addon = MenuItemFactory(kind=MenuKind.ADDON)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            OrderLineAddon.objects.create(
                order_line=line,
                addon_item=addon,
                addon_name_snapshot="Beef",
                quantity=0,
                unit_price_kobo_snapshot=80000,
                line_total_kobo=0,
            )


@pytest.mark.django_db
def test_order_line_addon_str():
    line = OrderLineFactory()
    addon = MenuItemFactory(kind=MenuKind.ADDON)
    a = OrderLineAddon.objects.create(
        order_line=line,
        addon_item=addon,
        addon_name_snapshot="Beef",
        quantity=2,
        unit_price_kobo_snapshot=80000,
        line_total_kobo=160000,
    )
    assert "Beef" in str(a)
    assert "2" in str(a)