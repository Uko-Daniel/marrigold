"""Inventory read service for the kitchen dashboard."""
from __future__ import annotations

from apps.chopsmart.models import Ingredient


def list_ingredients_with_status(*, low_stock_only: bool = False) -> list[dict]:
    """Return all active ingredients with a low-stock flag.

    ``is_low`` is True when ``par_level_qty > 0`` AND
    ``current_stock_qty < par_level_qty``.

    ``low_stock_only=True`` filters to those items.
    """
    qs = Ingredient.objects.filter(is_active=True).order_by("name")

    out: list[dict] = []
    for ing in qs:
        is_low = ing.par_level_qty > 0 and ing.current_stock_qty < ing.par_level_qty
        if low_stock_only and not is_low:
            continue
        out.append(
            {
                "id": ing.id,
                "name": ing.name,
                "base_unit": ing.base_unit,
                "current_stock_qty": ing.current_stock_qty,
                "par_level_qty": ing.par_level_qty,
                "unit_cost_kobo": ing.unit_cost_kobo,
                "is_low": is_low,
            }
        )
    return out