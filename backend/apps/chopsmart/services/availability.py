"""Availability service — chef-facing suggestions from inventory.

The chef sees a menu item's current state (set previously for a given
date/window) alongside a suggestion computed from raw ingredient stock.
The chef confirms by writing a ``MenuItemAvailability`` row via the API.
This service just does the inference; the write happens in the endpoint.

Inference algorithm:
    for each menu item available in the window:
        if no recipe: can't infer → suggest 'available'
        else: max_portions = min over recipe lines of
              floor(ingredient.current_stock_qty / line.qty_per_portion)
              if max_portions == 0 → suggest 'sold_out'
              else → suggest 'available'
"""
from __future__ import annotations

from datetime import date as DateType

from apps.chopsmart.models import (
    Ingredient,
    MenuItem,
    MenuItemAvailability,
    RecipeLine,
)
from apps.core.enums import MealWindow, MenuKind


def _compute_max_portions(menu_item: MenuItem) -> int | None:
    """Return max portions from current stock, or None if we can't infer.

    Can't infer when:
    - item has no recipe
    - recipe has no lines
    - any line references an ingredient with qty_per_portion <= 0
    """
    recipe = getattr(menu_item, "recipe", None)
    if recipe is None:
        return None

    lines = list(recipe.lines.all())
    if not lines:
        return None

    max_portions = None
    for rl in lines:
        if rl.qty_per_portion <= 0:
            return None
        available = rl.ingredient.current_stock_qty // rl.qty_per_portion
        if max_portions is None or available < max_portions:
            max_portions = available

    return max_portions if max_portions is not None else 0


def compute_availability_suggestions(
    target_date: DateType, meal_window: str
) -> list[dict]:
    """Build the chef's availability dashboard for (date, window).

    Returns a list of dicts, one per menu item that could be offered today:
        {
            "menu_item_id": int,
            "name": str,
            "current_state": "available" | "sold_out" | "not_offered",
            "suggested_state": "available" | "sold_out",
            "can_infer": bool,
            "max_portions": int | None,
        }

    Kitchen/manager/owner only. Never includes archived or globally
    disabled items. Filters by meal_windows compatibility with the window.
    """
    if meal_window not in MealWindow.values:
        raise ValueError(f"invalid meal_window '{meal_window}'")

    candidate_items = (
        MenuItem.objects.filter(
            is_available=True,
            is_archived=False,
            kind__in=[MenuKind.BASE, MenuKind.COMBO],
        )
        .prefetch_related("recipe__lines__ingredient")
        .order_by("display_order", "name")
    )

    items_in_window = [
        item for item in candidate_items
        if not item.meal_windows or meal_window in item.meal_windows
    ]

    existing_rows = {
        row.menu_item_id: row
        for row in MenuItemAvailability.objects.filter(
            date=target_date, meal_window=meal_window
        )
    }

    out: list[dict] = []
    for item in items_in_window:
        current_row = existing_rows.get(item.id)
        current_state = current_row.state if current_row else "available"

        max_portions = _compute_max_portions(item)
        if max_portions is None:
            suggested_state = "available"
            can_infer = False
        elif max_portions == 0:
            suggested_state = "sold_out"
            can_infer = True
        else:
            suggested_state = "available"
            can_infer = True

        out.append(
            {
                "menu_item_id": item.id,
                "name": item.name,
                "current_state": current_state,
                "suggested_state": suggested_state,
                "can_infer": can_infer,
                "max_portions": max_portions,
            }
        )

    return out