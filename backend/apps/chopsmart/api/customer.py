"""Public customer-facing menu endpoints.

No auth. Menu is cacheable; availability varies per (date, meal_window)
and is served inline when both are provided.
"""
from __future__ import annotations

from datetime import date as DateType

from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.chopsmart.models import MenuItem, MenuItemAvailability
from apps.core.enums import MealWindow
from apps.chopsmart.models import MealVote
from apps.users.auth import RoleBearer

menu_router = Router(tags=["menu"])


# --- Schemas ---


class MenuItemOut(Schema):
    id: int
    name: str
    kind: str
    slug: str
    description: str
    category: str
    base_price_kobo: int
    portion_unit: str
    portion_size_grams: int | None = None
    meal_windows: list[str]
    photo_url: str
    availability: str | None = None


class MenuItemDetailOut(MenuItemOut):
    prep_time_minutes: int


# --- Helpers ---


_VALID_WINDOWS = {choice.value for choice in MealWindow}


def _resolve_availability(item: MenuItem, row: MenuItemAvailability | None) -> str:
    """Compute the effective state for a (item, date, window) triple.

    - A row exists → use its state.
    - No row → 'available' if globally available, else 'not_offered'.
    """
    if row is not None:
        return row.state
    return "available" if item.is_available else "not_offered"


def _to_list_out(item: MenuItem, availability: str | None) -> MenuItemOut:
    return MenuItemOut(
        id=item.id,
        name=item.name,
        kind=item.kind,
        slug=item.slug,
        description=item.description,
        category=item.category,
        base_price_kobo=item.base_price_kobo,
        portion_unit=item.portion_unit,
        portion_size_grams=item.portion_size_grams,
        meal_windows=item.meal_windows or [],
        photo_url=item.photo_url,
        availability=availability,
    )


# --- Endpoints ---


@menu_router.get("", response=list[MenuItemOut])
def list_menu(
    request,
    meal_window: str | None = None,
    category: str | None = None,
    kind: str | None = None,
    date: DateType | None = None,
):
    """List menu items.

    Filters:
    - ``meal_window``: 'breakfast' | 'lunch' | 'dinner'. When provided,
      ``date`` defaults to today (Lagos). Availability is included per item.
    - ``category``: exact match.
    - ``date``: ISO 8601 date. Only used when ``meal_window`` is also set.

    Cacheable. Different query params = different cache entries at the edge.
    """
    if meal_window is not None and meal_window not in _VALID_WINDOWS:
        raise HttpError(
            400,
            f"meal_window must be one of {sorted(_VALID_WINDOWS)}",
        )

    qs = (
        MenuItem.objects.filter(is_available=True, is_archived=False)
        .order_by("display_order", "name")
    )
    if category:
        qs = qs.filter(category=category)
    if kind:
            qs = qs.filter(kind=kind)
    items = list(qs)

    if meal_window:
        # meal_windows=[] means "any window"
        items = [
            i for i in items
            if not i.meal_windows or meal_window in i.meal_windows
        ]

    avail_map: dict[int, MenuItemAvailability] = {}
    if meal_window:
        target_date = date or timezone.localdate()
        rows = MenuItemAvailability.objects.filter(
            meal_window=meal_window, date=target_date
        )
        avail_map = {row.menu_item_id: row for row in rows}

    out: list[MenuItemOut] = []
    for item in items:
        if meal_window:
            availability = _resolve_availability(item, avail_map.get(item.id))
            if availability == "not_offered":
                continue  # chef said: don't show today
        else:
            availability = None
        out.append(_to_list_out(item, availability))

    return out


# ---------------------------------------------------------------------------
# Menu votes — one per customer per (date, window)
# ---------------------------------------------------------------------------

_VOTE_AUTH = RoleBearer("customer")


class VoteIn(Schema):
    date: DateType
    meal_window: str
    menu_item_id: int


class VoteOut(Schema):
    date: DateType
    meal_window: str
    menu_item_id: int
    menu_item_name: str


@menu_router.post("/vote", auth=_VOTE_AUTH, response=VoteOut)
def vote_for_menu(request, payload: VoteIn):
    """Vote for a menu item in tomorrow's (or a future) meal window.

    Cutoff: 00:00 Lagos on the target date — you can vote right up until
    midnight before the meal. Voting again for the same (date, window)
    replaces the previous vote.
    """
    user = request.auth
    today = timezone.localdate()

    if payload.meal_window not in _VALID_WINDOWS:
        raise HttpError(400, f"meal_window must be one of {sorted(_VALID_WINDOWS)}")
    if payload.date <= today:
        raise HttpError(400, "date must be strictly in the future")

    item = MenuItem.objects.filter(
        pk=payload.menu_item_id, is_archived=False,
    ).first()
    if item is None:
        raise HttpError(400, "menu item not found")
    if not item.is_available:
        raise HttpError(400, f"'{item.name}' is unavailable")
    if item.meal_windows and payload.meal_window not in item.meal_windows:
        raise HttpError(
            400, f"'{item.name}' is not offered at {payload.meal_window}"
        )

    MealVote.objects.update_or_create(
        user=user,
        date=payload.date,
        meal_window=payload.meal_window,
        defaults={"menu_item": item, "voted_at": timezone.now()},
    )
    return VoteOut(
        date=payload.date,
        meal_window=payload.meal_window,
        menu_item_id=item.id,
        menu_item_name=item.name,
    )


@menu_router.get("/{slug}", response=MenuItemDetailOut)
def get_menu_item(
    request,
    slug: str,
    meal_window: str | None = None,
    date: DateType | None = None,
):
    """Single menu item by slug. Availability included when ``meal_window`` set."""
    if meal_window is not None and meal_window not in _VALID_WINDOWS:
        raise HttpError(
            400,
            f"meal_window must be one of {sorted(_VALID_WINDOWS)}",
        )

    try:
        item = MenuItem.objects.get(slug=slug, is_archived=False)
    except MenuItem.DoesNotExist:
        raise HttpError(404, "menu item not found") from None

    availability: str | None = None
    if meal_window:
        target_date = date or timezone.localdate()
        row = MenuItemAvailability.objects.filter(
            menu_item=item, meal_window=meal_window, date=target_date
        ).first()
        availability = _resolve_availability(item, row)

    return MenuItemDetailOut(
        id=item.id,
        name=item.name,
        kind=item.kind,
        slug=item.slug,
        description=item.description,
        category=item.category,
        base_price_kobo=item.base_price_kobo,
        portion_unit=item.portion_unit,
        portion_size_grams=item.portion_size_grams,
        meal_windows=item.meal_windows or [],
        photo_url=item.photo_url,
        availability=availability,
        prep_time_minutes=item.prep_time_minutes,
    )
    
