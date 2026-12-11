"""Customer-facing order endpoints.

Note: no `from __future__ import annotations` here. Ninja evaluates
type annotations eagerly at decoration time; the future import makes
them strings that break when a decorator like require_roles is applied.
"""
from uuid import UUID
from datetime import date as DateType


from ninja import Router, Schema
from ninja.errors import HttpError
from django.utils import timezone

from apps.core.enums import DeliveryMethod, OrderState
from apps.orders.services.exceptions import ItemUnavailable, OrderError
from apps.users.models import Address
from apps.orders.services.reorder import build_reorder_cart
from apps.orders.services.batches import derive_delivery_code

from apps.chopsmart.services.coins import CoinsError
from apps.chopsmart.services.exceptions import PromoError
from apps.orders.models import Order
from apps.orders.services.place_order import place_order
from apps.users.auth import RoleBearer

orders_router = Router(tags=["orders"])

_CUSTOMER = RoleBearer("customer")


# --- Schemas ---


class AddonIn(Schema):
    menu_item_id: int
    quantity: int


class LineIn(Schema):
    menu_item_id: int
    quantity: int
    addons: list[AddonIn] = []


class PlaceOrderIn(Schema):
    idempotency_key: str
    address_id: int
    meal_window: str
    delivery_method: str
    payment_method: str = "wallet"
    lines: list[LineIn]
    promo_code: str | None = None
    notes: str = ""


class AddonOut(Schema):
    addon_name: str
    quantity: int
    unit_price_kobo: int
    line_total_kobo: int


class OrderLineOut(Schema):
    menu_item_name: str
    portion_unit: str
    quantity: int
    unit_price_kobo: int
    line_total_kobo: int
    addons: list[AddonOut]


class OrderOut(Schema):
    public_id: str
    state: str
    meal_window: str
    delivery_method: str
    payment_method: str
    subtotal_kobo: int
    delivery_fee_kobo: int
    discount_kobo: int
    total_kobo: int
    promo_code: str
    placed_at: str | None
    lines: list[OrderLineOut]
    authorization_url: str | None = None
    payment_reference: str | None = None
    delivery_code: str | None = None


# --- Helpers ---


def _serialize_order(order) -> OrderOut:
    lines = [
        OrderLineOut(
            menu_item_name=line.menu_item_name_snapshot,
            portion_unit=line.portion_unit_snapshot,
            quantity=line.quantity,
            unit_price_kobo=line.unit_price_kobo_snapshot,
            line_total_kobo=line.line_total_kobo,
            addons=[
                AddonOut(
                    addon_name=a.addon_name_snapshot,
                    quantity=a.quantity,
                    unit_price_kobo=a.unit_price_kobo_snapshot,
                    line_total_kobo=a.line_total_kobo,
                )
                for a in line.addons.all()
            ],
        )
        for line in order.lines.all()
    ]
    payment = getattr(order, "_payment", None)
    delivery_code = None
    if (
        order.source == "marrigold"
        and order.state in ("ready", "dispatched")
    ):
        delivery_code = derive_delivery_code(order)
    return OrderOut(
        public_id=str(order.public_id),
        state=order.state,
        meal_window=order.meal_window,
        delivery_method=order.delivery_method,
        payment_method=order.payment_method,
        subtotal_kobo=order.subtotal_kobo,
        delivery_fee_kobo=order.delivery_fee_kobo,
        discount_kobo=order.discount_kobo,
        total_kobo=order.total_kobo,
        promo_code=order.promo_code_snapshot,
        placed_at=order.placed_at.isoformat() if order.placed_at else None,
        lines=lines,
        authorization_url=payment.authorization_url if payment else None,
        payment_reference=payment.reference if payment else None,
        delivery_code=delivery_code,
    )


# --- Endpoint ---


@orders_router.post("", auth=_CUSTOMER, response={201: OrderOut})

def place_order_endpoint(request, payload: PlaceOrderIn):
    user = request.auth
    lines_data = [
        {
            "menu_item_id": line.menu_item_id,
            "quantity": line.quantity,
            "addons": [
                {"menu_item_id": a.menu_item_id, "quantity": a.quantity}
                for a in line.addons
            ],
        }
        for line in payload.lines
    ]
    try:
        order = place_order(
            user=user,
            address_id=payload.address_id,
            meal_window=payload.meal_window,
            delivery_method=payload.delivery_method,
            lines_data=lines_data,
            idempotency_key=payload.idempotency_key,
            promo_code=payload.promo_code,
            payment_method=payload.payment_method,
            notes=payload.notes,
        )
    except OrderError as exc:
        raise HttpError(400, str(exc)) from exc
    except CoinsError as exc:
        raise HttpError(400, str(exc)) from exc
    except PromoError as exc:
        raise HttpError(400, str(exc)) from exc

    return 201, _serialize_order(order)


# ---------------------------------------------------------------------------
# Quote — preview a cart total before placement
# ---------------------------------------------------------------------------


class QuoteAddonIn(Schema):
    menu_item_id: int
    quantity: int


class QuoteLineIn(Schema):
    menu_item_id: int
    quantity: int
    addons: list[QuoteAddonIn] = []


class QuoteIn(Schema):
    meal_window: str
    delivery_method: str
    address_id: int | None = None
    promo_code: str | None = None
    lines: list[QuoteLineIn]


class QuoteAddonOut(Schema):
    menu_item_id: int
    name: str
    quantity: int
    unit_price_kobo: int
    unit_card_price_kobo: int
    line_total_kobo: int
    card_line_total_kobo: int


class QuoteLineOut(Schema):
    menu_item_id: int
    name: str
    portion_unit: str
    quantity: int
    unit_price_kobo: int
    base_card_unit_price_kobo: int
    pack_name: str | None
    pack_price_kobo: int
    pack_card_price_kobo: int
    line_total_kobo: int
    card_line_total_kobo: int
    addons: list[QuoteAddonOut]


class PromoQuoteOut(Schema):
    code: str
    discount_kobo: int
    valid: bool
    error: str | None = None


class BoundsOut(Schema):
    within_bounds: bool
    reason: str | None = None


class QuoteOut(Schema):
    lines: list[QuoteLineOut]
    delivery_fee_kobo: int
    delivery_available: bool
    delivery_unavailable_reason: str | None
    promo: PromoQuoteOut | None

    coin_subtotal_kobo: int
    coin_discount_kobo: int
    coin_total_kobo: int
    coin_bounds: BoundsOut

    card_listed_total_kobo: int
    card_charge_kobo: int
    card_smart_discount_kobo: int
    card_expected_fee_kobo: int
    card_delta_kobo: int
    card_bounds: BoundsOut


@orders_router.post("/quote", auth=_CUSTOMER, response=QuoteOut)
def quote_order(request, payload: QuoteIn):
    """Price a cart without placing it.

    Returns BOTH the coin-basis total (``coin_total_kobo``) and the card-basis
    breakdown (``card_charge_kobo`` + Smart Discount + fee) so the frontend
    can toggle the payment method without a second round-trip.

    Bounds are not enforced — they are returned as flags. Placement still
    enforces bounds server-side. Promo eligibility is validated but not
    consumed (no PromoRedemption row).
    """
    from apps.orders.services.quote import compute_order_quote

    user = request.auth
    now = timezone.now()

    # Address is required only for campus_batch (needed for zone + cutoff).
    address = None
    if payload.address_id is not None:
        address = Address.objects.filter(
            pk=payload.address_id, user=user
        ).select_related("zone").first()
        if address is None:
            raise HttpError(404, "address not found")
    elif payload.delivery_method == DeliveryMethod.CAMPUS_BATCH:
        raise HttpError(400, "campus_batch requires address_id")

    lines_data = [
        {
            "menu_item_id": line.menu_item_id,
            "quantity": line.quantity,
            "addons": [
                {"menu_item_id": a.menu_item_id, "quantity": a.quantity}
                for a in line.addons
            ],
        }
        for line in payload.lines
    ]

    try:
        quote = compute_order_quote(
            user=user,
            address=address,
            meal_window=payload.meal_window,
            delivery_method=payload.delivery_method,
            lines_data=lines_data,
            promo_code=payload.promo_code,
            now=now,
        )
    except (ItemUnavailable, OrderError) as exc:
        raise HttpError(400, str(exc)) from exc

    lines_out: list[QuoteLineOut] = []
    for p in quote.priced:
        addons_out = [
            QuoteAddonOut(
                menu_item_id=a["addon"].id,
                name=a["addon"].name,
                quantity=a["quantity"],
                unit_price_kobo=a["unit_price"],
                unit_card_price_kobo=a["card_unit_price"],
                line_total_kobo=a["total"],
                card_line_total_kobo=a["card_total"],
            )
            for a in p["addons"]
        ]
        lines_out.append(
            QuoteLineOut(
                menu_item_id=p["base"].id,
                name=p["base"].name,
                portion_unit=p["base"].portion_unit,
                quantity=p["quantity"],
                unit_price_kobo=p["base"].base_price_kobo,
                base_card_unit_price_kobo=p["base_card_price"],
                pack_name=p["pack"].name if p["pack"] else None,
                pack_price_kobo=p["pack_base_price"],
                pack_card_price_kobo=p["pack_card_price"],
                line_total_kobo=p["instore_line_total"],
                card_line_total_kobo=p["card_line_total"],
                addons=addons_out,
            )
        )

    promo_out: PromoQuoteOut | None = None
    if payload.promo_code:
        code = (payload.promo_code or "").strip().upper()
        if quote.promo_error is not None:
            promo_out = PromoQuoteOut(
                code=code, discount_kobo=0, valid=False,
                error=quote.promo_error,
            )
        else:
            promo_out = PromoQuoteOut(
                code=quote.promo.code,
                discount_kobo=quote.promo_discount_kobo,
                valid=True,
            )

    return QuoteOut(
        lines=lines_out,
        delivery_fee_kobo=quote.delivery_fee_kobo,
        delivery_available=quote.delivery_available,
        delivery_unavailable_reason=quote.delivery_unavailable_reason,
        promo=promo_out,
        coin_subtotal_kobo=quote.coin_subtotal_kobo,
        coin_discount_kobo=quote.promo_discount_kobo,
        coin_total_kobo=quote.coin_total_kobo,
        coin_bounds=BoundsOut(
            within_bounds=quote.coin_bounds_within,
            reason=quote.coin_bounds_reason,
        ),
        card_listed_total_kobo=quote.card_listed_total_kobo,
        card_charge_kobo=quote.card_charge_kobo,
        card_smart_discount_kobo=quote.card_smart_discount_kobo,
        card_expected_fee_kobo=quote.card_expected_fee_kobo,
        card_delta_kobo=quote.card_delta_kobo,
        card_bounds=BoundsOut(
            within_bounds=quote.card_bounds_within,
            reason=quote.card_bounds_reason,
        ),
    )

# ---------------------------------------------------------------------------
# Stage 5D: order read endpoints
# ---------------------------------------------------------------------------


class OrderSummaryOut(Schema):
    public_id: str
    state: str
    meal_window: str
    delivery_method: str
    total_kobo: int
    placed_at: str | None
    line_count: int
    first_item_name: str


class OrderListOut(Schema):
    items: list[OrderSummaryOut]
    total: int
    limit: int
    offset: int


def _summarize(order) -> OrderSummaryOut:
    lines = order.lines.all()  # already prefetched
    first_name = lines[0].menu_item_name_snapshot if lines else ""
    return OrderSummaryOut(
        public_id=str(order.public_id),
        state=order.state,
        meal_window=order.meal_window,
        delivery_method=order.delivery_method,
        total_kobo=order.total_kobo,
        placed_at=order.placed_at.isoformat() if order.placed_at else None,
        line_count=len(lines),
        first_item_name=first_name,
    )


@orders_router.get("", auth=_CUSTOMER, response=OrderListOut)
def list_my_orders(
    request,
    state: str | None = None,
    limit: int = 20,
    offset: int = 0,
):
    """List the current customer's orders, newest first.

    Filters:
    - ``state``: order state (e.g. 'placed', 'delivered'). Optional.
    - ``limit``: page size, 1..100. Default 20.
    - ``offset``: pagination offset. Default 0.
    """
    if limit < 1 or limit > 100:
        raise HttpError(400, "limit must be between 1 and 100")
    if offset < 0:
        raise HttpError(400, "offset must be >= 0")
    if state is not None and state not in OrderState.values:
        raise HttpError(400, f"invalid state '{state}'")

    qs = (
        Order.objects
        .filter(customer=request.auth)
        .prefetch_related("lines")
        .order_by("-created_at")
    )
    if state is not None:
        qs = qs.filter(state=state)

    total = qs.count()
    page = qs[offset : offset + limit]
    items = [_summarize(o) for o in page]

    return OrderListOut(items=items, total=total, limit=limit, offset=offset)


@orders_router.get("/{public_id}", auth=_CUSTOMER, response=OrderOut)
def get_my_order(request, public_id: str):
    """Get a single order by public_id, scoped to the current customer."""
    try:
        uuid_val = UUID(public_id)
    except (ValueError, TypeError):
        raise HttpError(404, "order not found") from None

    order = (
        Order.objects
        .filter(customer=request.auth, public_id=uuid_val)
        .prefetch_related("lines__addons")
        .first()
    )
    if order is None:
        raise HttpError(404, "order not found")

    return _serialize_order(order)

# ---------------------------------------------------------------------------
# Stage 5E: status polling + cancel
# ---------------------------------------------------------------------------


class OrderStatusOut(Schema):
    public_id: str
    state: str
    updated_at: str
    cancellable: bool
    delivery_code: str | None = None


class CancelIn(Schema):
    reason: str = ""


@orders_router.get(
    "/{public_id}/status", auth=_CUSTOMER, response=OrderStatusOut
)
def get_order_status(request, public_id: str):
    """Lightweight status for polling. ~200 bytes on the wire."""
    try:
        uuid_val = UUID(public_id)
    except (ValueError, TypeError):
        raise HttpError(404, "order not found") from None

    order = (
        Order.objects
        .filter(customer=request.auth, public_id=uuid_val)
        .only("public_id", "state","source", "updated_at")
        .first()
    )
    
    if order is None:
        raise HttpError(404, "order not found")
    
    delivery_code = None
    if (
        order.source == "marrigold"
        and order.state in ("ready", "dispatched")
    ):
        delivery_code = derive_delivery_code(order)
        
    return OrderStatusOut(
        public_id=str(order.public_id),
        state=order.state,
        updated_at=order.updated_at.isoformat(),
        cancellable=order.state == OrderState.PLACED,
        delivery_code=delivery_code,
    )


@orders_router.post(
    "/{public_id}/cancel", auth=_CUSTOMER, response=OrderOut
)
def cancel_my_order(request, public_id: str, payload: CancelIn):
    """Cancel a placed order. Void reservation, no charge. Idempotent."""
    try:
        uuid_val = UUID(public_id)
    except (ValueError, TypeError):
        raise HttpError(404, "order not found") from None

    order = (
        Order.objects
        .filter(customer=request.auth, public_id=uuid_val)
        .first()
    )
    if order is None:
        raise HttpError(404, "order not found")

    from apps.orders.services.cancel_order import cancel_order

    try:
        cancelled = cancel_order(order, reason=payload.reason)
    except OrderError as exc:
        raise HttpError(400, str(exc)) from exc

    # Refetch with prefetches for the serializer
    cancelled = (
        Order.objects
        .prefetch_related("lines__addons")
        .get(pk=cancelled.pk)
    )
    return _serialize_order(cancelled)

# ---------------------------------------------------------------------------
# Reorder — rebuild cart from a historical order
# ---------------------------------------------------------------------------


class ReorderAddonOut(Schema):
    menu_item_id: int
    addon_name: str
    quantity: int
    available: bool
    unavailable_reason: str | None
    current_unit_price_kobo: int
    current_line_total_kobo: int


class ReorderLineOut(Schema):
    menu_item_id: int
    menu_item_name: str
    quantity: int
    available: bool
    unavailable_reason: str | None
    current_unit_price_kobo: int
    current_line_total_kobo: int
    addons: list[ReorderAddonOut]


class CartAddonOut(Schema):
    menu_item_id: int
    quantity: int


class CartLineOut(Schema):
    menu_item_id: int
    quantity: int
    addons: list[CartAddonOut]


class CartPayloadOut(Schema):
    meal_window: str
    delivery_method: str
    address_id: int
    lines: list[CartLineOut]


class ReorderCartOut(Schema):
    source_order_public_id: str
    source_meal_window: str
    source_delivery_method: str
    source_address_id: int
    source_pricing_basis: str
    target_date: str
    lines: list[ReorderLineOut]
    available_line_count: int
    unavailable_line_count: int
    can_reorder: bool
    cart_payload: CartPayloadOut


@orders_router.post(
    "/{public_id}/reorder-cart",
    auth=_CUSTOMER,
    response=ReorderCartOut,
)
def reorder_cart(
    request,
    public_id: str,
    date: DateType | None = None,
):
    """Rebuild a cart from a historical order.

    Returns CURRENT prices and availability, plus a ``cart_payload`` that
    can be POSTed directly to ``/api/orders/quote`` or ``/api/orders``
    without further transformation.

    ``date`` defaults to today. Pass it to check availability for a
    future meal window — the batch key includes date.
    """
    from apps.orders.services.exceptions import OrderError as OE

    try:
        uuid_val = UUID(public_id)
    except (ValueError, TypeError):
        raise HttpError(404, "order not found") from None

    order = (
        Order.objects
        .filter(customer=request.auth, public_id=uuid_val)
        .first()
    )
    if order is None:
        raise HttpError(404, "order not found")

    try:
        payload = build_reorder_cart(order, target_date=date)
    except OE as exc:
        raise HttpError(400, str(exc)) from exc

    return ReorderCartOut(
        source_order_public_id=payload["source_order_public_id"],
        source_meal_window=payload["source_meal_window"],
        source_delivery_method=payload["source_delivery_method"],
        source_address_id=payload["source_address_id"],
        source_pricing_basis=payload["source_pricing_basis"],
        target_date=payload["target_date"],
        lines=[ReorderLineOut(**l) for l in payload["lines"]],
        available_line_count=payload["available_line_count"],
        unavailable_line_count=payload["unavailable_line_count"],
        can_reorder=payload["can_reorder"],
        cart_payload=CartPayloadOut(
            meal_window=payload["cart_payload"]["meal_window"],
            delivery_method=payload["cart_payload"]["delivery_method"],
            address_id=payload["cart_payload"]["address_id"],
            lines=[
                CartLineOut(
                    menu_item_id=l["menu_item_id"],
                    quantity=l["quantity"],
                    addons=[
                        CartAddonOut(**a) for a in l["addons"]
                    ],
                )
                for l in payload["cart_payload"]["lines"]
            ],
        ),
    )