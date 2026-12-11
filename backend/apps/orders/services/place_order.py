"""Order placement service.

Dispatches by payment_method:
- wallet: coin basis, in-store prices, reserve coins now, capture at kitchen.
- direct_paystack: card basis, markup applied, Smart Discount folded in,
  order created in DRAFT state; webhook resolves to PLACED.

Smart Pricing engine (Stage 6.5/6.7) computes the card breakdown. Coin
orders bypass the engine — in-store price IS the total.
"""
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.chopsmart.models import (
    Batch,
    MenuItem,
    MenuItemAvailability,
    Payment,
)
from apps.chopsmart.services.coins import reserve
from apps.chopsmart.services.exceptions import CoinsError, PaymentInitError
from apps.chopsmart.services.paystack_client import (
    PAYSTACK_CHANNELS,
    PaystackClient,
    paystack_customer_email,
)
from apps.chopsmart.services.pricing import (
    card_unit_price,
    price_card_cart,
)
from apps.chopsmart.services.promos import apply_promo, validate_and_compute
from apps.core.enums import (
    DeliveryMethod,
    MealWindow,
    MenuKind,
    OrderState,
    PaymentMethod,
    PaymentPurpose,
    PaymentState,
)
from apps.orders.models import Order, OrderLine, OrderLineAddon
from apps.users.models import Address

from .exceptions import (
    CutoffPassed,
    DeliveryUnavailable,
    EmptyOrder,
    InvalidAddress,
    ItemUnavailable,
    OrderError,
    UnsupportedDeliveryMethod,
    UnsupportedPaymentMethod,
)


_SUPPORTED_DELIVERY = {
    DeliveryMethod.CAMPUS_BATCH,
    DeliveryMethod.IN_HOUSE_RIDER,
    DeliveryMethod.SELF_PICKUP,
}

_SUPPORTED_PAYMENT = {PaymentMethod.WALLET, PaymentMethod.DIRECT_PAYSTACK}


# ---------------------------------------------------------------------------
# Validation helpers (unchanged from Stage 5C)
# ---------------------------------------------------------------------------


def _get_address(user, address_id: int) -> Address:
    address = Address.objects.filter(pk=address_id, user=user).first()
    if address is None:
        raise InvalidAddress(f"address {address_id} not found for this user")
    return address


def _get_cutoff(zone, meal_window: str):
    return {
        "breakfast": zone.cutoff_breakfast,
        "lunch": zone.cutoff_lunch,
        "dinner": zone.cutoff_dinner,
    }.get(meal_window)


def _check_cutoff_not_passed(zone, meal_window: str, now) -> None:
    cutoff_time = _get_cutoff(zone, meal_window)
    if cutoff_time is None:
        raise CutoffPassed(
            f"zone '{zone.name}' doesn't serve {meal_window} today"
        )
    today = timezone.localtime(now).date()
    from datetime import datetime
    cutoff_dt = datetime.combine(today, cutoff_time, tzinfo=now.tzinfo)
    if now >= cutoff_dt:
        raise CutoffPassed(
            f"{meal_window} cutoff for {zone.name} was at "
            f"{cutoff_time.isoformat()} — too late"
        )


def _item_available_in_window(item: MenuItem, meal_window: str) -> bool:
    if not item.meal_windows:
        return True
    return meal_window in item.meal_windows


def _item_available_today(item: MenuItem, meal_window: str, today) -> bool:
    if not item.is_available or item.is_archived:
        return False
    row = MenuItemAvailability.objects.filter(
        menu_item=item, date=today, meal_window=meal_window
    ).first()
    if row is None:
        return True
    return row.state == "available"


def _validate_menu_items(line_data, meal_window: str, today) -> dict[int, MenuItem]:
    all_ids: set[int] = set()
    for line in line_data:
        all_ids.add(line["menu_item_id"])
        for addon in line.get("addons", []):
            all_ids.add(addon["menu_item_id"])
    items = {
        i.id: i
        for i in MenuItem.objects.filter(id__in=all_ids, is_archived=False)
        .select_related("default_pack")
    }
    if len(items) != len(all_ids):
        missing = all_ids - set(items.keys())
        raise ItemUnavailable(f"menu items not found: {sorted(missing)}")
    for item_id, item in items.items():
        if not _item_available_in_window(item, meal_window):
            raise ItemUnavailable(f"'{item.name}' is not offered at {meal_window}")
        if not _item_available_today(item, meal_window, today):
            raise ItemUnavailable(f"'{item.name}' is not available right now")
    return items


def _price_lines(line_data, items) -> list[dict]:
    """Price lines at in-store (base) prices.

    Does not apply markup. Card unit prices are computed by the caller.
    """
    priced: list[dict] = []
    for line in line_data:
        base = items[line["menu_item_id"]]
        if base.kind == MenuKind.ADDON:
            raise OrderError(
                f"'{base.name}' is an addon and cannot be ordered as a base line"
            )
        qty = line["quantity"]
        base_total = base.base_price_kobo * qty
        addon_total = 0
        priced_addons: list[dict] = []
        for a in line.get("addons", []):
            addon_item = items[a["menu_item_id"]]
            if addon_item.kind != MenuKind.ADDON:
                raise OrderError(
                    f"'{addon_item.name}' is not an addon (kind={addon_item.kind})"
                )
            a_qty = a["quantity"]
            a_total = addon_item.base_price_kobo * a_qty
            addon_total += a_total
            priced_addons.append({
                "addon": addon_item,
                "quantity": a_qty,
                "unit_price": addon_item.base_price_kobo,
                "total": a_total,
            })
        priced.append({
            "base": base,
            "quantity": qty,
            "unit_price_kobo": base.base_price_kobo,
            "line_total_kobo": base_total + addon_total,
            "addons": priced_addons,
        })
    return priced


def _enrich_with_pricing(priced: list[dict]) -> None:
    """Attach pack, base_card_price, card_unit_price on addons, and both
    per-line totals (in-store and card). Mutates ``priced`` in place.
    """
    for p in priced:
        pack = None
        if p["base"].default_pack_id:
            default_pack = p["base"].default_pack
            if default_pack and default_pack.is_active:
                pack = default_pack
        p["pack"] = pack
        p["pack_base_price"] = pack.price_kobo if pack else 0
        p["pack_card_price"] = card_unit_price(pack.price_kobo) if pack else 0
        p["base_card_price"] = card_unit_price(p["base"].base_price_kobo)

        for a in p["addons"]:
            a["card_unit_price"] = card_unit_price(a["addon"].base_price_kobo)
            a["card_total"] = a["card_unit_price"] * a["quantity"]

        p["instore_line_total"] = (
            p["line_total_kobo"] + p["pack_base_price"] * p["quantity"]
        )
        p["card_line_total"] = (
            p["base_card_price"] * p["quantity"]
            + p["pack_card_price"] * p["quantity"]
            + sum(a["card_total"] for a in p["addons"])
        )


def _get_order_cutoff_ttl(zone, meal_window, today, now):
    from datetime import datetime
    cutoff_time = _get_cutoff(zone, meal_window)
    if cutoff_time is None:
        return 60
    cutoff_dt = datetime.combine(today, cutoff_time, tzinfo=now.tzinfo)
    minutes_until_cutoff = max(0, int((cutoff_dt - now).total_seconds() / 60))
    return minutes_until_cutoff + 60


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def place_order(
    *,
    user,
    address_id: int,
    meal_window: str,
    delivery_method: str,
    lines_data: list[dict],
    idempotency_key: str,
    promo_code: str | None = None,
    payment_method: str = PaymentMethod.WALLET,
    notes: str = "",
) -> Order:
    if not idempotency_key:
        raise OrderError("idempotency_key is required")
    if not lines_data:
        raise EmptyOrder("order has no lines")
    if meal_window not in MealWindow.values:
        raise OrderError(f"invalid meal_window '{meal_window}'")
    if delivery_method not in _SUPPORTED_DELIVERY:
        raise UnsupportedDeliveryMethod(
            f"delivery method '{delivery_method}' is not yet supported"
        )
    if payment_method not in _SUPPORTED_PAYMENT:
        raise UnsupportedPaymentMethod(
            f"payment method '{payment_method}' is not yet supported"
        )
    if payment_method == PaymentMethod.DIRECT_PAYSTACK:
        if not getattr(settings, "PAYSTACK_SECRET_KEY", "").strip():
            raise UnsupportedPaymentMethod(
                "direct_paystack requires PAYSTACK_SECRET_KEY to be configured"
            )

    now = timezone.now()
    today = timezone.localtime(now).date()

    # Fast-path idempotency.
    existing = Order.objects.filter(
        customer=user, idempotency_key=idempotency_key
    ).first()
    if existing is not None:
        if existing.payment_method == PaymentMethod.DIRECT_PAYSTACK:
            payment = Payment.objects.filter(
                customer=user,
                purpose=PaymentPurpose.DIRECT_ORDER,
                order_id=existing.pk,
            ).first()
            if payment is not None:
                existing._payment = payment
        return existing

    # Rate limit.
    from apps.core.services.rate_limit import enforce_rate_limit
    enforce_rate_limit(
        f"order:user:{user.id}", window_seconds=5 * 60, max_attempts=10
    )

    # Address + zone + cutoff.
    address = _get_address(user, address_id)
    zone = None
    delivery_base = 0
    if delivery_method == DeliveryMethod.CAMPUS_BATCH:
        if address.kind != "campus" or address.zone_id is None:
            raise DeliveryUnavailable(
                "campus_batch requires a campus address with a zone"
            )
        zone = address.zone
        if not zone.is_active:
            raise DeliveryUnavailable(f"zone '{zone.name}' is inactive")
        _check_cutoff_not_passed(zone, meal_window, now)
        delivery_base = zone.fee_kobo
    # self_pickup, in_house_rider: delivery_base stays 0.

    # Price lines at in-store prices, then enrich with card prices + packs.
    items = _validate_menu_items(lines_data, meal_window, today)
    priced = _price_lines(lines_data, items)
    _enrich_with_pricing(priced)

    instore_subtotal = sum(p["instore_line_total"] for p in priced)

    # Promo (on in-store subtotal; deducted from both bases).
    promo = None
    promo_discount = 0
    if promo_code:
        promo, promo_discount = validate_and_compute(
            promo_code, user, instore_subtotal, zone=zone, now=now
        )

    # Bounds check (on in-store value after promo, with delivery).
    instore_total = instore_subtotal + delivery_base - promo_discount
    pricing_basis = (
        "coin" if payment_method == PaymentMethod.WALLET else "card"
    )
    if pricing_basis == "coin":
        if instore_total < settings.MIN_ORDER_COINS_KOBO:
            raise OrderError(
                f"minimum coin order is "
                f"{settings.MIN_ORDER_COINS_KOBO // 100} naira in-store value"
            )
    else:
        if instore_total < settings.MIN_ORDER_CARD_KOBO:
            raise OrderError(
                f"minimum card order is "
                f"{settings.MIN_ORDER_CARD_KOBO // 100} naira in-store value"
            )
        if instore_total > settings.MAX_ORDER_CARD_KOBO:
            raise OrderError(
                f"maximum card order is "
                f"{settings.MAX_ORDER_CARD_KOBO // 100} naira in-store value; "
                f"use coins for larger orders"
            )

    # Compute final pricing.
    if pricing_basis == "coin":
        charge = instore_total
        smart_discount = 0
        expected_fee = 0
        delivery_fee = delivery_base
        subtotal = instore_subtotal
        for p in priced:
            p["final_unit_price"] = p["base"].base_price_kobo
            p["final_pack_price"] = p["pack_base_price"]
            p["final_line_total"] = p["instore_line_total"]
    else:
        cart: list[tuple[int, int]] = []
        for p in priced:
            cart.append((p["base"].base_price_kobo, p["quantity"]))
            if p["pack"]:
                cart.append((p["pack"].price_kobo, p["quantity"]))
            for a in p["addons"]:
                cart.append((a["addon"].base_price_kobo, a["quantity"]))
        if delivery_base > 0:
            cart.append((delivery_base, 1))
        pricing = price_card_cart(cart, promo_discount_kobo=promo_discount)
        charge = pricing.charge
        smart_discount = pricing.smart_discount
        expected_fee = pricing.expected_fee
        delivery_fee = (
            card_unit_price(delivery_base) if delivery_base > 0 else 0
        )
        subtotal = sum(p["card_line_total"] for p in priced)
        for p in priced:
            p["final_unit_price"] = p["base_card_price"]
            p["final_pack_price"] = p["pack_card_price"]
            p["final_line_total"] = p["card_line_total"]

    # Dispatch.
    if pricing_basis == "coin":
        return _create_wallet_order(
            user=user, address=address, zone=zone, meal_window=meal_window,
            delivery_method=delivery_method, today=today, now=now,
            priced=priced,
            subtotal_kobo=subtotal, delivery_fee_kobo=delivery_fee,
            discount_kobo=promo_discount, smart_discount_kobo=smart_discount,
            instore_value_kobo=instore_total, total_kobo=charge,
            pricing_basis=pricing_basis, promo=promo,
            idempotency_key=idempotency_key, notes=notes,
        )
    return _create_direct_paystack_order(
        user=user, address=address, zone=zone, meal_window=meal_window,
        delivery_method=delivery_method, priced=priced,
        subtotal_kobo=subtotal, delivery_fee_kobo=delivery_fee,
        discount_kobo=promo_discount, smart_discount_kobo=smart_discount,
        instore_value_kobo=instore_total, total_kobo=charge,
        expected_fee_kobo=expected_fee, pricing_basis=pricing_basis,
        promo=promo, idempotency_key=idempotency_key, notes=notes,
    )


def _create_wallet_order(
    *, user, address, zone, meal_window, delivery_method, today, now,
    priced, subtotal_kobo, delivery_fee_kobo, discount_kobo,
    smart_discount_kobo, instore_value_kobo, total_kobo, pricing_basis,
    promo, idempotency_key, notes,
) -> Order:
    try:
        with transaction.atomic():
            if Order.objects.filter(
                customer=user, idempotency_key=idempotency_key
            ).exists():
                return Order.objects.get(
                    customer=user, idempotency_key=idempotency_key
                )

            ttl_minutes = (
                _get_order_cutoff_ttl(zone, meal_window, today, now)
                if delivery_method == DeliveryMethod.CAMPUS_BATCH
                and zone is not None
                else 60
            )
            reserve(
                user, total_kobo,
                ref=f"order:{idempotency_key}",
                ttl_minutes=ttl_minutes,
            )

            batch = None
            if delivery_method == DeliveryMethod.CAMPUS_BATCH:
                batch, _ = Batch.objects.get_or_create(
                    zone=zone, meal_window=meal_window, cutoff_date=today,
                )

            order = Order.objects.create(
                customer=user, address=address, zone=zone, batch=batch,
                delivery_method=delivery_method, meal_window=meal_window,
                state=OrderState.PLACED,
                payment_method=PaymentMethod.WALLET,
                pricing_basis=pricing_basis,
                idempotency_key=idempotency_key,
                subtotal_kobo=subtotal_kobo,
                delivery_fee_kobo=delivery_fee_kobo,
                discount_kobo=discount_kobo,
                smart_discount_kobo=smart_discount_kobo,
                instore_value_kobo=instore_value_kobo,
                total_kobo=total_kobo,
                promo_code_snapshot=promo.code if promo else "",
                notes=notes, placed_at=now,
            )

            for p in priced:
                line = OrderLine.objects.create(
                    order=order, menu_item=p["base"],
                    menu_item_name_snapshot=p["base"].name,
                    portion_unit_snapshot=p["base"].portion_unit,
                    quantity=p["quantity"],
                    unit_price_kobo_snapshot=p["final_unit_price"],
                    base_unit_price_kobo_snapshot=p["base"].base_price_kobo,
                    pack=p["pack"],
                    pack_price_kobo_snapshot=p["final_pack_price"],
                    line_total_kobo=p["final_line_total"],
                )
                for a in p["addons"]:
                    OrderLineAddon.objects.create(
                        order_line=line, addon_item=a["addon"],
                        addon_name_snapshot=a["addon"].name,
                        quantity=a["quantity"],
                        unit_price_kobo_snapshot=a["unit_price"],
                        line_total_kobo=a["total"],
                    )

            if promo is not None:
                apply_promo(
                    promo, user, discount_kobo=discount_kobo,
                    order_id=order.id,
                )

            from apps.core.enums import NotificationKind
            from apps.notifications.services.notifications import notify_async

            _customer = user
            _pid = str(order.public_id)
            _link = f"/orders/{_pid}"
            transaction.on_commit(
                lambda c=_customer, p=_pid, l=_link: notify_async(
                    c,
                    NotificationKind.ORDER_PLACED,
                    context={"order_public_id": p},
                    link=l,
                )
            )

            return order
    except IntegrityError:
        existing = Order.objects.filter(
            customer=user, idempotency_key=idempotency_key
        ).first()
        if existing is not None:
            return existing
        raise


def _create_direct_paystack_order(
    *, user, address, zone, meal_window, delivery_method, priced,
    subtotal_kobo, delivery_fee_kobo, discount_kobo, smart_discount_kobo,
    instore_value_kobo, total_kobo, expected_fee_kobo, pricing_basis,
    promo, idempotency_key, notes,
) -> Order:
    try:
        with transaction.atomic():
            if Order.objects.filter(
                customer=user, idempotency_key=idempotency_key
            ).exists():
                existing = Order.objects.get(
                    customer=user, idempotency_key=idempotency_key
                )
                p = Payment.objects.filter(
                    customer=user,
                    purpose=PaymentPurpose.DIRECT_ORDER,
                    order_id=existing.pk,
                ).first()
                if p is not None:
                    existing._payment = p
                return existing

            order = Order.objects.create(
                customer=user, address=address, zone=zone, batch=None,
                delivery_method=delivery_method, meal_window=meal_window,
                state=OrderState.DRAFT,
                payment_method=PaymentMethod.DIRECT_PAYSTACK,
                pricing_basis=pricing_basis,
                idempotency_key=idempotency_key,
                subtotal_kobo=subtotal_kobo,
                delivery_fee_kobo=delivery_fee_kobo,
                discount_kobo=discount_kobo,
                smart_discount_kobo=smart_discount_kobo,
                instore_value_kobo=instore_value_kobo,
                total_kobo=total_kobo,
                promo_code_snapshot=promo.code if promo else "",
                notes=notes,
            )

            for p in priced:
                line = OrderLine.objects.create(
                    order=order, menu_item=p["base"],
                    menu_item_name_snapshot=p["base"].name,
                    portion_unit_snapshot=p["base"].portion_unit,
                    quantity=p["quantity"],
                    unit_price_kobo_snapshot=p["final_unit_price"],
                    base_unit_price_kobo_snapshot=p["base"].base_price_kobo,
                    pack=p["pack"],
                    pack_price_kobo_snapshot=p["final_pack_price"],
                    line_total_kobo=p["final_line_total"],
                )
                for a in p["addons"]:
                    OrderLineAddon.objects.create(
                        order_line=line, addon_item=a["addon"],
                        addon_name_snapshot=a["addon"].name,
                        quantity=a["quantity"],
                        unit_price_kobo_snapshot=a["card_unit_price"],
                        line_total_kobo=a["card_total"],
                    )

            if promo is not None:
                apply_promo(
                    promo, user, discount_kobo=discount_kobo,
                    order_id=order.id,
                )

            reference = f"mg_order_{uuid.uuid4().hex[:24]}"
            payment = Payment.objects.create(
                customer=user, reference=reference,
                amount_kobo=total_kobo,
                credit_kobo=instore_value_kobo,
                instore_value_kobo=instore_value_kobo,
                expected_fee_kobo=expected_fee_kobo,
                state=PaymentState.INITIATED,
                purpose=PaymentPurpose.DIRECT_ORDER,
                processor="paystack",
                order_id=order.id,
            )

            try:
                client = PaystackClient()
                result = client.initialize_transaction(
                    email=paystack_customer_email(user),
                    amount_kobo=total_kobo,
                    reference=reference,
                    callback_url=getattr(
                        settings, "PAYMENT_CALLBACK_URL", ""
                    ),
                    metadata={
                        "order_id": order.id,
                        "order_public_id": str(order.public_id),
                        "purpose": "direct_order",
                    },
                    channels=PAYSTACK_CHANNELS,
                )
            except PaymentInitError as exc:
                raise OrderError(
                    f"payment processor unavailable: {exc}"
                ) from exc

            payment.authorization_url = result["authorization_url"]
            payment.access_code = result["access_code"]
            payment.save(
                update_fields=["authorization_url", "access_code"]
            )

            order._payment = payment
            return order
    except IntegrityError:
        existing = Order.objects.filter(
            customer=user, idempotency_key=idempotency_key
        ).first()
        if existing is not None:
            return existing
        raise