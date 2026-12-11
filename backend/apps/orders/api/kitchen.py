"""Kitchen-facing endpoints: batches, single-order start, finance, plan meals.

Auth required. Role-gated: kitchen, manager, owner for kitchen ops;
manager/owner only for finance; owner only for ledger.

No `from __future__ import annotations` — required to avoid the
functools.wraps + Ninja annotation bug (see diagnostics.py fix).
"""
from datetime import date as DateType
from uuid import UUID

from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.chopsmart.models import (
    Batch,
    MenuItemAvailability,
    PlanMeal,
)
from apps.chopsmart.services.availability import compute_availability_suggestions
from apps.chopsmart.services.inventory import list_ingredients_with_status
from apps.chopsmart.services.mealplan_ledger import aggregate_votes
from apps.core.enums import (
    BatchState,
    MealWindow,
    MenuAvailabilityState,
    PlanMealState,
)
from apps.orders.models import Order
from apps.orders.services.batches import (
    compute_aggregate,
    mark_batch_dispatched,
    mark_batch_ready,
    start_batch,
    start_order,
)
from apps.orders.services.exceptions import (
    BatchEmpty,
    BatchStateError,
    OrderError,
)
from apps.orders.services.finance import get_ledger_page, get_today_summary
from apps.users.auth import RoleBearer
from apps.users.models import Address

kitchen_router = Router(tags=["kitchen"])

_KITCHEN_ROLES = ("kitchen", "manager", "owner")
_MANAGER_ROLES = ("manager", "owner")

_KITCHEN = RoleBearer(*_KITCHEN_ROLES)
_MANAGER = RoleBearer(*_MANAGER_ROLES)
_OWNER = RoleBearer("owner")


# --- Schemas ---


class BatchOut(Schema):
    id: int
    zone_id: int
    zone_name: str
    meal_window: str
    cutoff_date: str
    state: str
    order_count: int
    started_at: str | None
    ready_at: str | None
    dispatched_at: str | None


class BaseAggregateOut(Schema):
    menu_item_id: int
    name: str
    portion_unit: str
    total_quantity: int


class AddonAggregateOut(Schema):
    menu_item_id: int
    name: str
    total_quantity: int


class IngredientAggregateOut(Schema):
    ingredient_id: int
    name: str
    base_unit: str
    total_quantity: int


class AggregateOut(Schema):
    batch_id: int
    state: str
    order_count: int
    bases: list[BaseAggregateOut]
    addons: list[AddonAggregateOut]
    ingredients: list[IngredientAggregateOut]


class OrderKitchenOut(Schema):
    public_id: str
    state: str
    meal_window: str
    delivery_method: str
    total_kobo: int
    started_at: str | None
    source: str  # 8.3d: "marrigold" | "chowdeck"


class TodaySummaryOut(Schema):
    orders_placed_today_count: int
    orders_placed_today_total_kobo: int
    orders_delivered_today_count: int
    orders_delivered_today_total_kobo: int
    topups_today_kobo: int
    withdrawals_today_kobo: int
    bonus_granted_today_kobo: int
    coins_cash_outstanding_kobo: int
    coins_bonus_outstanding_kobo: int
    coins_meal_plan_outstanding_kobo: int
    coins_reserved_kobo: int
    coins_total_outstanding_kobo: int
    bonus_expiring_7d_kobo: int
    active_batches_count: int
    pending_orders_count: int


# --- Helpers ---


def _batch_to_out(batch: Batch) -> BatchOut:
    return BatchOut(
        id=batch.pk,
        zone_id=batch.zone_id,
        zone_name=batch.zone.name,
        meal_window=batch.meal_window,
        cutoff_date=batch.cutoff_date.isoformat(),
        state=batch.state,
        order_count=batch.orders.count(),
        started_at=batch.started_at.isoformat() if batch.started_at else None,
        ready_at=batch.ready_at.isoformat() if batch.ready_at else None,
        dispatched_at=(
            batch.dispatched_at.isoformat() if batch.dispatched_at else None
        ),
    )


def _order_kitchen_out(order: Order) -> OrderKitchenOut:
    return OrderKitchenOut(
        public_id=str(order.public_id),
        state=order.state,
        meal_window=order.meal_window,
        delivery_method=order.delivery_method,
        total_kobo=order.total_kobo,
        started_at=order.started_at.isoformat() if order.started_at else None,
        source=order.source,
    )


def _get_batch(batch_id: int) -> Batch:
    batch = (
        Batch.objects
        .select_related("zone")
        .filter(pk=batch_id)
        .first()
    )
    if batch is None:
        raise HttpError(404, "batch not found")
    return batch


# --- Batch endpoints ---


@kitchen_router.get("/batches", auth=_KITCHEN, response=list[BatchOut])
def list_batches(
    request,
    state: str | None = None,
    meal_window: str | None = None,
):
    """List batches, optionally filtered."""
    qs = Batch.objects.select_related("zone").order_by(
        "-cutoff_date", "meal_window"
    )
    if state is not None:
        if state not in BatchState.values:
            raise HttpError(400, f"invalid state '{state}'")
        qs = qs.filter(state=state)
    if meal_window is not None:
        if meal_window not in MealWindow.values:
            raise HttpError(400, f"invalid meal_window '{meal_window}'")
        qs = qs.filter(meal_window=meal_window)
    return [_batch_to_out(b) for b in qs]


@kitchen_router.get("/batches/{batch_id}", auth=_KITCHEN, response=BatchOut)
def get_batch(request, batch_id: int):
    return _batch_to_out(_get_batch(batch_id))


@kitchen_router.get(
    "/batches/{batch_id}/aggregate", auth=_KITCHEN, response=AggregateOut
)
def get_batch_aggregate(request, batch_id: int):
    batch = _get_batch(batch_id)
    agg = compute_aggregate(batch)
    return AggregateOut(
        batch_id=agg["batch_id"],
        state=agg["state"],
        order_count=agg["order_count"],
        bases=[BaseAggregateOut(**b) for b in agg["bases"]],
        addons=[AddonAggregateOut(**a) for a in agg["addons"]],
        ingredients=[IngredientAggregateOut(**i) for i in agg["ingredients"]],
    )


@kitchen_router.post(
    "/batches/{batch_id}/started", auth=_KITCHEN, response=BatchOut
)
def post_batch_started(request, batch_id: int):
    """Transition batch to cooking.

    Materializes chosen plan meals into the batch, captures reservations
    for wallet orders, and consumes plan credits for meal_plan orders.
    """
    batch = _get_batch(batch_id)
    try:
        started = start_batch(batch)
    except (BatchStateError, BatchEmpty, OrderError) as exc:
        raise HttpError(400, str(exc)) from exc
    return _batch_to_out(started)


@kitchen_router.post(
    "/batches/{batch_id}/ready", auth=_KITCHEN, response=BatchOut
)
def post_batch_ready(request, batch_id: int):
    batch = _get_batch(batch_id)
    try:
        updated = mark_batch_ready(batch)
    except (BatchStateError, OrderError) as exc:
        raise HttpError(400, str(exc)) from exc
    return _batch_to_out(updated)


@kitchen_router.post(
    "/batches/{batch_id}/dispatched", auth=_KITCHEN, response=BatchOut
)
def post_batch_dispatched(request, batch_id: int):
    batch = _get_batch(batch_id)
    try:
        updated = mark_batch_dispatched(batch)
    except (BatchStateError, OrderError) as exc:
        raise HttpError(400, str(exc)) from exc
    return _batch_to_out(updated)


# --- Per-order kitchen endpoint (non-batch) ---


@kitchen_router.post(
    "/orders/{public_id}/start",
    auth=_KITCHEN,
    response=OrderKitchenOut,
)
def post_order_start(request, public_id: str):
    """Start a single non-batch order. Captures coins atomically."""
    try:
        uuid_val = UUID(public_id)
    except (ValueError, TypeError):
        raise HttpError(404, "order not found") from None

    order = Order.objects.filter(public_id=uuid_val).first()
    if order is None:
        raise HttpError(404, "order not found")

    try:
        started = start_order(order)
    except (BatchStateError, BatchEmpty, OrderError) as exc:
        raise HttpError(400, str(exc)) from exc

    return _order_kitchen_out(started)


# --- Finance ---


@kitchen_router.get(
    "/finance/today",
    auth=_MANAGER,
    response=TodaySummaryOut,
)
def get_finance_today(request):
    """Manager/owner only. Today's revenue, cash flow, liability, activity."""
    return TodaySummaryOut(**get_today_summary())


# =========================================================================
# Stage 5F: kitchen order list
# =========================================================================


class KitchenOrderOut(Schema):
    public_id: str
    state: str
    meal_window: str
    delivery_method: str
    total_kobo: int
    customer_phone: str
    customer_name: str
    address_label: str
    address_kind: str
    placed_at: str | None
    started_at: str | None
    line_count: int
    source: str  # 8.3d: "marrigold" | "chowdeck"


class KitchenOrderListOut(Schema):
    items: list[KitchenOrderOut]
    total: int
    limit: int
    offset: int


@kitchen_router.get(
    "/orders", auth=_KITCHEN, response=KitchenOrderListOut
)
def list_kitchen_orders(
    request,
    state: str | None = None,
    meal_window: str | None = None,
    date: DateType | None = None,
    source: str | None = None,
    limit: int = 50,
    offset: int = 0,
):
    """Kitchen view of orders with customer contact info for delivery.

    Filters:
    - ``state``: any OrderState value.
    - ``meal_window``: any MealWindow value.
    - ``date``: ISO 8601 date — filters by ``created_at`` day (Lagos).
    - ``source``: "marrigold" | "chowdeck" — order origin. Omit to include both.
    """
    if limit < 1 or limit > 200:
        raise HttpError(400, "limit must be between 1 and 200")
    if offset < 0:
        raise HttpError(400, "offset must be >= 0")

    qs = (
        Order.objects
        .select_related("customer", "address")
        .prefetch_related("lines")
        .order_by("-created_at")
    )
    if state is not None:
        from apps.core.enums import OrderState
        if state not in OrderState.values:
            raise HttpError(400, f"invalid state '{state}'")
        qs = qs.filter(state=state)
    if meal_window is not None:
        if meal_window not in MealWindow.values:
            raise HttpError(400, f"invalid meal_window '{meal_window}'")
        qs = qs.filter(meal_window=meal_window)
    if date is not None:
        tz = timezone.get_current_timezone()
        start = timezone.make_aware(
            timezone.datetime.combine(date, timezone.datetime.min.time()), tz
        )
        from datetime import timedelta
        end = start + timedelta(days=1)
        qs = qs.filter(created_at__gte=start, created_at__lt=end)
    if source is not None:
        from apps.core.enums import OrderSource
        if source not in OrderSource.values:
            raise HttpError(400, f"invalid source '{source}'")
        qs = qs.filter(source=source)

    total = qs.count()
    page = list(qs[offset : offset + limit])

    return KitchenOrderListOut(
        items=[
            KitchenOrderOut(
                public_id=str(o.public_id),
                state=o.state,
                meal_window=o.meal_window,
                delivery_method=o.delivery_method,
                total_kobo=o.total_kobo,
                customer_phone=(
                    o.customer.phone_number if o.customer else ""
                ),
                customer_name=(
                    (o.customer.full_name or "") if o.customer else ""
                ),
                address_label=(
                    o.address.label if o.address else ""
                ),
                address_kind=(
                    o.address.kind if o.address else ""
                ),
                placed_at=o.placed_at.isoformat() if o.placed_at else None,
                started_at=o.started_at.isoformat() if o.started_at else None,
                line_count=o.lines.count(),
                source=o.source,
            )
            for o in page
        ],
        total=total,
        limit=limit,
        offset=offset,
    )

# =========================================================================
# Stage 5F: availability
# =========================================================================


class AvailabilitySuggestionOut(Schema):
    menu_item_id: int
    name: str
    current_state: str
    suggested_state: str
    can_infer: bool
    max_portions: int | None


class AvailabilityListOut(Schema):
    date: str
    meal_window: str
    items: list[AvailabilitySuggestionOut]


class AvailabilityItemIn(Schema):
    menu_item_id: int
    state: str
    note: str = ""


class AvailabilitySetIn(Schema):
    date: DateType
    meal_window: str
    items: list[AvailabilityItemIn]


class AvailabilitySetOut(Schema):
    date: str
    meal_window: str
    updated: int


@kitchen_router.get(
    "/availability", auth=_KITCHEN, response=AvailabilityListOut
)
def get_kitchen_availability(
    request,
    date: DateType | None = None,
    meal_window: str = "lunch",
):
    """Chef view: current states + stock inference suggestions."""
    if meal_window not in MealWindow.values:
        raise HttpError(400, f"invalid meal_window '{meal_window}'")
    target_date = date or timezone.localdate()
    suggestions = compute_availability_suggestions(target_date, meal_window)
    return AvailabilityListOut(
        date=target_date.isoformat(),
        meal_window=meal_window,
        items=[AvailabilitySuggestionOut(**s) for s in suggestions],
    )


@kitchen_router.put(
    "/availability", auth=_KITCHEN, response=AvailabilitySetOut
)
def set_kitchen_availability(request, payload: AvailabilitySetIn):
    """Chef confirms / overrides availability for a date + window.

    Upserts MenuItemAvailability rows. Writes are recorded with ``set_by``
    and ``inferred_from_stock=False`` (chef action is authoritative).
    """
    if payload.meal_window not in MealWindow.values:
        raise HttpError(400, f"invalid meal_window '{payload.meal_window}'")
    if not payload.items:
        raise HttpError(400, "items list is empty")

    for item_in in payload.items:
        if item_in.state not in MenuAvailabilityState.values:
            raise HttpError(
                400, f"invalid state '{item_in.state}' for item {item_in.menu_item_id}"
            )

    updated = 0
    for item_in in payload.items:
        MenuItemAvailability.objects.update_or_create(
            menu_item_id=item_in.menu_item_id,
            date=payload.date,
            meal_window=payload.meal_window,
            defaults={
                "state": item_in.state,
                "set_by": request.auth,
                "inferred_from_stock": False,
                "note": item_in.note,
            },
        )
        updated += 1

    return AvailabilitySetOut(
        date=payload.date.isoformat(),
        meal_window=payload.meal_window,
        updated=updated,
    )


# =========================================================================
# Stage 5F: ingredients
# =========================================================================


class IngredientOut(Schema):
    id: int
    name: str
    base_unit: str
    current_stock_qty: int
    par_level_qty: int
    unit_cost_kobo: int
    is_low: bool


@kitchen_router.get(
    "/ingredients", auth=_KITCHEN, response=list[IngredientOut]
)
def get_kitchen_ingredients(request, low_stock_only: bool = False):
    rows = list_ingredients_with_status(low_stock_only=low_stock_only)
    return [IngredientOut(**r) for r in rows]


# =========================================================================
# Stage 5F: finance ledger (owner only)
# =========================================================================


class LedgerRowOut(Schema):
    id: int
    created_at: str
    wallet_id: int
    lot_id: int
    kind: str
    delta_kobo: int
    wallet_balance_after_kobo: int
    ref_type: str
    ref_id: str
    notes: str


class LedgerOut(Schema):
    items: list[LedgerRowOut]
    total: int
    limit: int
    offset: int


@kitchen_router.get(
    "/finance/ledger", auth=_OWNER, response=LedgerOut
)
def get_finance_ledger(
    request,
    from_date: DateType | None = None,
    to_date: DateType | None = None,
    kind: str | None = None,
    limit: int = 100,
    offset: int = 0,
):
    """Raw coin ledger, owner only. Defaults to last 7 days."""
    if limit < 1 or limit > 500:
        raise HttpError(400, "limit must be between 1 and 500")
    if offset < 0:
        raise HttpError(400, "offset must be >= 0")

    today = timezone.localdate()
    from_date = from_date or (today - timezone.timedelta(days=6))
    to_date = to_date or today
    if from_date > to_date:
        raise HttpError(400, "from_date must be <= to_date")

    page = get_ledger_page(
        from_date=from_date,
        to_date=to_date,
        kind=kind,
        limit=limit,
        offset=offset,
    )
    return LedgerOut(
        items=[LedgerRowOut(**r) for r in page["items"]],
        total=page["total"],
        limit=page["limit"],
        offset=page["offset"],
    )


# =========================================================================
# Stage 7.4: plan-meal visibility + vote aggregation
# =========================================================================


class PlanMealKitchenOut(Schema):
    plan_meal_id: int
    plan_public_id: str
    plan_ref: str
    customer_phone: str
    customer_name: str
    date: str
    meal_window: str
    committed_amount_kobo: int
    state: str
    chosen_menu_item_id: int | None
    chosen_menu_item_name: str | None
    has_campus_address: bool


class PlanMealKitchenListOut(Schema):
    date: str
    meal_window: str
    items: list[PlanMealKitchenOut]
    total: int


@kitchen_router.get(
    "/plan-meals", auth=_KITCHEN, response=PlanMealKitchenListOut
)
def list_kitchen_plan_meals(
    request,
    date: DateType | None = None,
    meal_window: str = "lunch",
    state: str | None = None,
):
    """Chosen plan meals for a date + window.

    ``has_campus_address`` is True when the customer has any default
    campus address. Materialization into a specific batch additionally
    requires the address to be in that batch's zone — checked at
    start_batch time, not here.
    """
    if meal_window not in MealWindow.values:
        raise HttpError(400, f"invalid meal_window '{meal_window}'")

    target_date = date or timezone.localdate()
    qs = (
        PlanMeal.objects
        .select_related("plan__customer", "chosen_menu_item")
        .filter(date=target_date, meal_window=meal_window)
        .order_by("plan__customer__full_name", "id")
    )
    if state is not None:
        if state not in PlanMealState.values:
            raise HttpError(400, f"invalid state '{state}'")
        qs = qs.filter(state=state)

    items = list(qs)
    customer_ids = list({pm.plan.customer_id for pm in items})
    campus_user_ids = set(
        Address.objects
        .filter(user_id__in=customer_ids, is_default=True, kind="campus")
        .values_list("user_id", flat=True)
    )

    out: list[PlanMealKitchenOut] = []
    for pm in items:
        item = pm.chosen_menu_item
        out.append(
            PlanMealKitchenOut(
                plan_meal_id=pm.pk,
                plan_public_id=str(pm.plan.public_id),
                plan_ref=pm.plan.plan_ref,
                customer_phone=pm.plan.customer.phone_number,
                customer_name=pm.plan.customer.full_name or "",
                date=pm.date.isoformat(),
                meal_window=pm.meal_window,
                committed_amount_kobo=pm.committed_amount_kobo,
                state=pm.state,
                chosen_menu_item_id=pm.chosen_menu_item_id,
                chosen_menu_item_name=item.name if item else None,
                has_campus_address=pm.plan.customer_id in campus_user_ids,
            )
        )
    return PlanMealKitchenListOut(
        date=target_date.isoformat(),
        meal_window=meal_window,
        items=out,
        total=len(out),
    )


class VoteAggregateOut(Schema):
    menu_item_id: int
    menu_item_name: str
    vote_count: int


class VotesKitchenOut(Schema):
    date: str
    meal_window: str
    items: list[VoteAggregateOut]


@kitchen_router.get("/votes", auth=_KITCHEN, response=VotesKitchenOut)
def get_kitchen_votes(
    request,
    date: DateType | None = None,
    meal_window: str = "lunch",
):
    """Vote tally for a date + window, chef view."""
    if meal_window not in MealWindow.values:
        raise HttpError(400, f"invalid meal_window '{meal_window}'")
    target_date = date or timezone.localdate()
    rows = aggregate_votes(target_date, meal_window)
    return VotesKitchenOut(
        date=target_date.isoformat(),
        meal_window=meal_window,
        items=[
            VoteAggregateOut(
                menu_item_id=r["menu_item_id"],
                menu_item_name=r["menu_item__name"],
                vote_count=r["vote_count"],
            )
            for r in rows
        ],
    )
    
# =========================================================================
# Stage 8.3d: marketplace order actions (accept / reject / ready)
# =========================================================================


class AcceptOrderIn(Schema):
    preparation_duration: int = 20


class RejectOrderIn(Schema):
    reason: str


def _load_order_for_action(public_id: str) -> Order:
    try:
        uuid_val = UUID(public_id)
    except (ValueError, TypeError):
        raise HttpError(404, "order not found") from None
    order = Order.objects.filter(public_id=uuid_val).first()
    if order is None:
        raise HttpError(404, "order not found")
    return order


@kitchen_router.post(
    "/orders/{public_id}/accept",
    auth=_KITCHEN,
    response=OrderKitchenOut,
)
def post_order_accept(request, public_id: str, payload: AcceptOrderIn):
    """Accept a marketplace (Chowdeck) order. PLACED → PREPARING.

    Calls Chowdeck's accept endpoint with the provided preparation
    duration (minutes). Idempotent on concurrent accept.
    """
    from apps.chowdeck.actions import accept_chowdeck_order

    order = _load_order_for_action(public_id)
    try:
        updated = accept_chowdeck_order(
            order, preparation_duration=payload.preparation_duration,
        )
    except OrderError as exc:
        raise HttpError(400, str(exc)) from exc
    return _order_kitchen_out(updated)


@kitchen_router.post(
    "/orders/{public_id}/reject",
    auth=_KITCHEN,
    response=OrderKitchenOut,
)
def post_order_reject(request, public_id: str, payload: RejectOrderIn):
    """Reject an order with a reason.

    Dispatches by source:
    - Chowdeck: calls marketplace API, cancels the order there.
    - Native: voids the reservation, returns coins, fires cancellation
      notification. Only valid at PLACED state — once cooked, use cancel.
    """
    order = _load_order_for_action(public_id)

    try:
        if order.source == "chowdeck":
            from apps.chowdeck.actions import reject_chowdeck_order
            updated = reject_chowdeck_order(order, reason=payload.reason)
        else:
            from apps.orders.services.reject import reject_order
            updated = reject_order(order, reason=payload.reason)
    except OrderError as exc:
        raise HttpError(400, str(exc)) from exc
    return _order_kitchen_out(updated)

@kitchen_router.post(
    "/orders/{public_id}/ready",
    auth=_KITCHEN,
    response=OrderKitchenOut,
)
def post_order_ready(request, public_id: str):
    """Mark an order ready for pickup. PREPARING → READY.

    Dispatches by source:
    - Chowdeck order: notifies Chowdeck's rider dispatch via mark_ready.
    - Native order: state transition only (existing behaviour available
      previously only for batch orders; now also for single orders).
    """
    from apps.chowdeck.actions import mark_chowdeck_order_ready
    from apps.orders.services.batches import mark_order_ready

    order = _load_order_for_action(public_id)

    try:
        if order.source == "chowdeck":
            updated = mark_chowdeck_order_ready(order)
        else:
            updated = mark_order_ready(order)
    except (OrderError, BatchStateError) as exc:
        raise HttpError(400, str(exc)) from exc

    return _order_kitchen_out(updated)

# =========================================================================
# Stage 8.2: bulk menu-item update (chef quick toggles)
# =========================================================================


class BulkMenuItemUpdateIn(Schema):
    id: int
    is_available: bool | None = None
    is_archived: bool | None = None
    display_order: int | None = None


class BulkMenuItemUpdateRequest(Schema):
    items: list[BulkMenuItemUpdateIn]


class BulkMenuItemUpdateOut(Schema):
    updated: int
    not_found: list[int]
    no_fields: list[int]


@kitchen_router.post(
    "/menu-items/bulk",
    auth=_KITCHEN,
    response=BulkMenuItemUpdateOut,
)
def post_menu_items_bulk(request, payload: BulkMenuItemUpdateRequest):
    """Bulk toggle availability / archive / display_order for menu items.

    Chef-facing quick-edit. Per-item updates, partial success allowed —
    missing IDs are reported in ``not_found``, items with no updatable
    fields in ``no_fields``. Updated items are counted in ``updated``.

    Only ``is_available``, ``is_archived``, and ``display_order`` are
    editable. Prices, names, and other fields require the full admin.
    """
    from apps.chopsmart.models import MenuItem

    if not payload.items:
        raise HttpError(400, "items list is empty")
    if len(payload.items) > 200:
        raise HttpError(400, "at most 200 items per request")

    requested_ids = [row.id for row in payload.items]
    existing = {
        item.pk: item
        for item in MenuItem.objects.filter(pk__in=requested_ids)
    }

    updated = 0
    not_found: list[int] = []
    no_fields: list[int] = []

    for row in payload.items:
        item = existing.get(row.id)
        if item is None:
            not_found.append(row.id)
            continue

        update_fields: list[str] = []
        if row.is_available is not None:
            item.is_available = row.is_available
            update_fields.append("is_available")
        if row.is_archived is not None:
            item.is_archived = row.is_archived
            update_fields.append("is_archived")
        if row.display_order is not None:
            item.display_order = row.display_order
            update_fields.append("display_order")

        if not update_fields:
            no_fields.append(row.id)
            continue

        item.save(update_fields=update_fields)
        updated += 1

    return BulkMenuItemUpdateOut(
        updated=updated,
        not_found=not_found,
        no_fields=no_fields,
    )
    
# =========================================================================
# Stage 10.0b — deliver-by-code
# =========================================================================


class DeliveredIn(Schema):
    code: str | None = None
    override_reason: str | None = None


@kitchen_router.post(
    "/orders/{public_id}/delivered",
    auth=_KITCHEN,
    response=OrderKitchenOut,
)
def post_order_delivered(request, public_id: str, payload: DeliveredIn):
    """Mark a native order delivered via handover code or staff override.

    Chowdeck orders are delivered by webhook — using this endpoint on
    one returns 400.
    """
    from apps.orders.services.batches import mark_order_delivered

    order = _load_order_for_action(public_id)
    try:
        updated = mark_order_delivered(
            order,
            code=payload.code,
            override_reason=payload.override_reason,
        )
    except OrderError as exc:
        raise HttpError(400, str(exc)) from exc
    return _order_kitchen_out(updated)