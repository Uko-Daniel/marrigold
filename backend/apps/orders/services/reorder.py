"""Rebuild a cart from a historical order.

Reads the source order's lines and addons, re-prices them against the
CURRENT menu, and returns per-line availability + a ready-to-POST
cart payload for `/api/orders/quote` or `/api/orders`.

Design:
- Only AVAILABLE lines go into `cart_payload`. Unavailable items are
  reported in `lines` so the frontend can show "2 of 3 items available".
- Prices shown are CURRENT (`menu_item.base_price_kobo`). The original
  order's snapshots are not returned — price-change comparison is out
  of scope for v1. `/quote` shows the fresh totals.
- Any order state is reorderable. Drafts, cancellations, refunds — all
  carry line items the customer may want again.
"""
from __future__ import annotations

from datetime import date as DateType

from django.utils import timezone

from apps.chopsmart.models import MenuItem, MenuItemAvailability
from apps.core.enums import MealWindow
from apps.orders.models import Order
from apps.orders.services.exceptions import OrderError


def _check_available(
    menu_item: MenuItem, meal_window: str, target_date: DateType,
) -> tuple[bool, str | None]:
    """Return (available, reason_if_not).

    Mirrors the availability rules in place_order._validate_menu_items,
    but reports rather than raises. Missing menu item is defensive only —
    OrderLine.menu_item is PROTECT, so this should never fire in practice.
    """
    if menu_item is None:
        return False, "menu item no longer exists"
    if menu_item.is_archived:
        return False, "item is archived"
    if not menu_item.is_available:
        return False, "item is currently unavailable"
    if menu_item.meal_windows and meal_window not in menu_item.meal_windows:
        return False, f"not offered at {meal_window}"
    row = MenuItemAvailability.objects.filter(
        menu_item=menu_item, date=target_date, meal_window=meal_window,
    ).first()
    if row is not None and row.state != "available":
        return False, f"marked as {row.state}"
    return True, None


def build_reorder_cart(
    source_order: Order, *, target_date: DateType | None = None,
) -> dict:
    """Build a reorder preview. Returns a dict matching ReorderCartOut."""
    if target_date is None:
        target_date = timezone.localdate()

    meal_window = source_order.meal_window
    if meal_window not in MealWindow.values:
        raise OrderError(
            f"source order has invalid meal_window '{meal_window}'"
        )

    lines_out: list[dict] = []
    cart_lines: list[dict] = []
    available_count = 0

    source_lines = (
        source_order.lines
        .select_related("menu_item")
        .prefetch_related("addons__addon_item")
        .order_by("id")
    )

    for line in source_lines:
        line_avail, line_reason = _check_available(
            line.menu_item, meal_window, target_date,
        )

        addons_out: list[dict] = []
        cart_addons: list[dict] = []
        all_addons_available = True

        for addon in line.addons.all():
            a_avail, a_reason = _check_available(
                addon.addon_item, meal_window, target_date,
            )
            addons_out.append({
                "menu_item_id": addon.addon_item_id,
                "addon_name": (
                    addon.addon_item.name
                    if addon.addon_item else addon.addon_name_snapshot
                ),
                "quantity": addon.quantity,
                "available": a_avail,
                "unavailable_reason": a_reason,
                "current_unit_price_kobo": (
                    addon.addon_item.base_price_kobo
                    if addon.addon_item else 0
                ),
                "current_line_total_kobo": (
                    addon.addon_item.base_price_kobo * addon.quantity
                    if addon.addon_item else 0
                ),
            })
            if a_avail:
                cart_addons.append({
                    "menu_item_id": addon.addon_item_id,
                    "quantity": addon.quantity,
                })
            else:
                all_addons_available = False

        # A line is cart-usable only if the base AND all addons are available.
        line_usable = line_avail and all_addons_available
        if line_usable:
            available_count += 1
            cart_lines.append({
                "menu_item_id": line.menu_item_id,
                "quantity": line.quantity,
                "addons": cart_addons,
            })

        current_unit = (
            line.menu_item.base_price_kobo if line.menu_item else 0
        )
        lines_out.append({
            "menu_item_id": line.menu_item_id,
            "menu_item_name": (
                line.menu_item.name
                if line.menu_item else line.menu_item_name_snapshot
            ),
            "quantity": line.quantity,
            "available": line_usable,
            "unavailable_reason": (
                None
                if line_usable
                else (
                    line_reason
                    if not line_avail
                    else "one or more addons unavailable"
                )
            ),
            "current_unit_price_kobo": current_unit,
            "current_line_total_kobo": current_unit * line.quantity,
            "addons": addons_out,
        })

    total_lines = len(lines_out)
    return {
        "source_order_public_id": str(source_order.public_id),
        "source_meal_window": meal_window,
        "source_delivery_method": source_order.delivery_method,
        "source_address_id": source_order.address_id,
        "source_pricing_basis": source_order.pricing_basis,
        "lines": lines_out,
        "available_line_count": available_count,
        "unavailable_line_count": total_lines - available_count,
        "can_reorder": available_count > 0,
        "cart_payload": {
            "meal_window": meal_window,
            "delivery_method": source_order.delivery_method,
            "address_id": source_order.address_id,
            "lines": cart_lines,
        },
        "target_date": target_date.isoformat(),
    }