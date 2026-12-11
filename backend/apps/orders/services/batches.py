"""Batch lifecycle — start cooking, mark ready, mark dispatched.

A batch groups campus_batch orders for one (zone, meal_window, cutoff_date).
Starting the batch is the moment coins actually leave the reservation:
all orders in the batch get their reservations captured atomically.

Stage 7.4: plan-meal orders are materialized into the batch on start.
Plan meals never had a reservation — their coins were spent at plan commit.
`start_batch` handles them via `_consume_plan_credits` instead of `capture`.
"""
from __future__ import annotations

import logging
import hashlib
import hmac
import secrets

from django.conf import settings

from apps.core.services.rate_limit import enforce_rate_limit

from django.db import transaction
from django.utils import timezone

from apps.chopsmart.models import (
    CoinLot,
    CoinReservation,
    CoinWallet,
    Ingredient,
    MealPlan,
    MenuItem,
    PlanMeal,
    RecipeLine,
    Batch,
)
from apps.chopsmart.services.coins import capture, void
from apps.chopsmart.services.exceptions import CoinsError, ReservationError
from apps.core.enums import (
    BatchState,
    CoinKind,
    MealPlanState,
    OrderState,
    OrderSource,
    PaymentMethod,
    PlanMealState,
    ReservationState,
)
from apps.orders.models import Order, OrderLine
from apps.users.models import Address

from .exceptions import BatchEmpty, BatchStateError, OrderError

logger = logging.getLogger(__name__)

_PLAN_MEAL_IDEM_PREFIX = "plan_meal:"


# ---------------------------------------------------------------------------
# Aggregate
# ---------------------------------------------------------------------------


def compute_aggregate(batch: Batch) -> dict:
    """What to cook for this batch.

    Includes orders in placed/preparing/ready/dispatched states
    (i.e. everything committed to this batch, excluding cancellations).

    Plan-meal orders are included — they're regular Order rows in
    `PaymentMethod.MEAL_PLAN` state, with one line each.
    """
    included_states = [
        OrderState.PLACED,
        OrderState.PREPARING,
        OrderState.READY,
        OrderState.DISPATCHED,
    ]
    orders_qs = (
        Order.objects
        .filter(batch=batch, state__in=included_states)
        .prefetch_related(
            "lines__addons",
            "lines__menu_item__recipe__lines__ingredient",
            "lines__addons__addon_item__recipe__lines__ingredient",
        )
    )

    bases: dict[int, dict] = {}
    addons: dict[int, dict] = {}
    ingredient_totals: dict[int, int] = {}
    ingredient_meta: dict[int, Ingredient] = {}

    order_count = 0
    for order in orders_qs:
        order_count += 1
        for line in order.lines.all():
            key = line.menu_item_id
            if key not in bases:
                bases[key] = {
                    "menu_item_id": key,
                    "name": line.menu_item_name_snapshot,
                    "portion_unit": line.portion_unit_snapshot,
                    "total_quantity": 0,
                }
            bases[key]["total_quantity"] += line.quantity

            menu_item = line.menu_item
            if hasattr(menu_item, "recipe"):
                for rl in menu_item.recipe.lines.all():
                    ing_id = rl.ingredient_id
                    qty = rl.qty_per_portion * line.quantity
                    ingredient_totals[ing_id] = ingredient_totals.get(ing_id, 0) + qty
                    ingredient_meta[ing_id] = rl.ingredient

            for addon in line.addons.all():
                akey = addon.addon_item_id
                if akey not in addons:
                    addons[akey] = {
                        "menu_item_id": akey,
                        "name": addon.addon_name_snapshot,
                        "total_quantity": 0,
                    }
                addons[akey]["total_quantity"] += addon.quantity

                addon_menu_item = addon.addon_item
                if hasattr(addon_menu_item, "recipe"):
                    for rl in addon_menu_item.recipe.lines.all():
                        ing_id = rl.ingredient_id
                        qty = rl.qty_per_portion * addon.quantity
                        ingredient_totals[ing_id] = ingredient_totals.get(ing_id, 0) + qty
                        ingredient_meta[ing_id] = rl.ingredient

    return {
        "batch_id": batch.pk,
        "state": batch.state,
        "order_count": order_count,
        "bases": sorted(bases.values(), key=lambda x: x["name"]),
        "addons": sorted(addons.values(), key=lambda x: x["name"]),
        "ingredients": sorted(
            [
                {
                    "ingredient_id": ing_id,
                    "name": ingredient_meta[ing_id].name,
                    "base_unit": ingredient_meta[ing_id].base_unit,
                    "total_quantity": qty,
                }
                for ing_id, qty in ingredient_totals.items()
            ],
            key=lambda x: x["name"],
        ),
    }


# ---------------------------------------------------------------------------
# Reservation lookup (wallet orders)
# ---------------------------------------------------------------------------


def _find_active_reservation(order: Order) -> CoinReservation | None:
    """Locate the reservation created at placement for this order.

    Convention (set in place_order.py): ref = f"order:{idempotency_key}".
    Returns None if the reservation has expired/been voided.

    Never called for payment_method=MEAL_PLAN — those have no reservation.
    """
    return CoinReservation.objects.select_for_update().filter(
        wallet__user_id=order.customer_id,
        ref=f"order:{order.idempotency_key}",
        state=ReservationState.ACTIVE,
    ).first()


# ---------------------------------------------------------------------------
# Plan-meal materialization
# ---------------------------------------------------------------------------


def _materialize_plan_meals_for_batch(batch: Batch, now) -> int:
    """Turn CHOSEN PlanMeals for this batch into Order rows in PLACED state.

    Only plan meals whose customer has a default campus address in the
    batch's zone are materialized into this batch. Others (off-campus,
    self-pickup) are deferred to a future endpoint — noted as debt.

    Idempotent: idempotency_key = "plan_meal:<plan_meal_id>". Retries after
    a failed credit-consume reset the cancelled Order to PLACED so the
    chef can retry after fixing the underlying issue.

    Returns count of newly created Orders (excludes resets).
    """
    plan_meals = (
        PlanMeal.objects
        .filter(
            date=batch.cutoff_date,
            meal_window=batch.meal_window,
            state=PlanMealState.CHOSEN,
            plan__state=MealPlanState.ACTIVE,
        )
        .select_related("plan__customer", "chosen_menu_item")
    )

    created = 0
    for pm in plan_meals:
        if pm.chosen_menu_item is None:
            continue  # defensive — CHOSEN must have an item
        customer = pm.plan.customer
        address = (
            Address.objects
            .filter(
                user=customer, is_default=True, kind="campus",
                zone=batch.zone,
            )
            .first()
        )
        if address is None:
            continue

        idem_key = f"{_PLAN_MEAL_IDEM_PREFIX}{pm.pk}"
        existing = Order.objects.filter(
            customer=customer, idempotency_key=idem_key,
        ).first()
        if existing is not None:
            if existing.batch_id != batch.pk:
                existing.batch = batch
                existing.save(update_fields=["batch"])
            if existing.state == OrderState.CANCELLED:
                # Retry path: reset to PLACED so the loop can retry credits.
                existing.state = OrderState.PLACED
                existing.cancelled_at = None
                existing.cancellation_reason = ""
                existing.save(
                    update_fields=[
                        "state", "cancelled_at", "cancellation_reason",
                    ]
                )
            continue

        order = Order.objects.create(
            customer=customer,
            address=address,
            zone=batch.zone,
            batch=batch,
            delivery_method="campus_batch",
            meal_window=batch.meal_window,
            state=OrderState.PLACED,
            payment_method=PaymentMethod.MEAL_PLAN,
            pricing_basis="coin",
            idempotency_key=idem_key,
            subtotal_kobo=pm.committed_amount_kobo,
            delivery_fee_kobo=0,
            discount_kobo=0,
            smart_discount_kobo=0,
            instore_value_kobo=pm.committed_amount_kobo,
            total_kobo=pm.committed_amount_kobo,
            promo_code_snapshot="",
            notes=f"meal plan {pm.plan.plan_ref} slot {pm.date.isoformat()}",
            placed_at=now,
        )
        OrderLine.objects.create(
            order=order,
            menu_item=pm.chosen_menu_item,
            menu_item_name_snapshot=pm.chosen_menu_item.name,
            portion_unit_snapshot=pm.chosen_menu_item.portion_unit,
            quantity=1,
            unit_price_kobo_snapshot=pm.committed_amount_kobo,
            base_unit_price_kobo_snapshot=pm.committed_amount_kobo,
            pack=None,
            pack_price_kobo_snapshot=0,
            line_total_kobo=pm.committed_amount_kobo,
        )
        created += 1

    return created


def _consume_plan_credits(order: Order, now) -> None:
    """Decrement plan credits + meal_plan lot for a plan-meal order.

    Idempotent on PlanMeal.state == FULFILLED (retries are safe).
    Raises BatchStateError on state inconsistency so the caller can
    cancel the offending order without rolling back the whole batch.
    """
    if not order.idempotency_key.startswith(_PLAN_MEAL_IDEM_PREFIX):
        raise BatchStateError(
            f"meal_plan order {order.pk} has unexpected idempotency_key"
        )
    pm_id = int(order.idempotency_key[len(_PLAN_MEAL_IDEM_PREFIX):])

    pm = (
        PlanMeal.objects
        .select_for_update()
        .select_related("plan")
        .get(pk=pm_id)
    )
    if pm.state == PlanMealState.FULFILLED:
        return
    if pm.state != PlanMealState.CHOSEN:
        raise BatchStateError(
            f"plan meal {pm.pk} is {pm.state}, expected chosen"
        )

    plan = MealPlan.objects.select_for_update().get(pk=pm.plan_id)
    if plan.state != MealPlanState.ACTIVE:
        raise BatchStateError(
            f"plan {plan.pk} is {plan.state}, cannot fulfil meal"
        )
    if plan.credits_remaining_kobo < pm.committed_amount_kobo:
        raise BatchStateError(
            f"plan {plan.pk} has insufficient credits "
            f"({plan.credits_remaining_kobo} < {pm.committed_amount_kobo})"
        )

    lot = (
        CoinLot.objects
        .select_for_update()
        .filter(
            wallet__user=plan.customer,
            kind=CoinKind.MEAL_PLAN,
            source_ref=plan.plan_ref,
            remaining_kobo__gt=0,
        )
        .first()
    )
    if lot is None:
        raise BatchStateError(f"meal_plan lot missing for plan {plan.pk}")
    if lot.remaining_kobo < pm.committed_amount_kobo:
        raise BatchStateError(
            f"meal_plan lot {lot.pk} has insufficient balance"
        )

    # Decrement plan credits
    plan.credits_remaining_kobo -= pm.committed_amount_kobo
    plan.save(update_fields=["credits_remaining_kobo"])

    # Decrement meal_plan lot + wallet cache
    lot.remaining_kobo -= pm.committed_amount_kobo
    lot.save(update_fields=["remaining_kobo"])

    wallet = CoinWallet.objects.select_for_update().get(pk=lot.wallet_id)
    wallet.meal_plan_balance_kobo -= pm.committed_amount_kobo
    wallet.save(update_fields=["meal_plan_balance_kobo", "updated_at"])

    # Mark the meal fulfilled
    pm.state = PlanMealState.FULFILLED
    pm.fulfilled_at = now
    pm.save(update_fields=["state", "fulfilled_at"])


# ---------------------------------------------------------------------------
# State transitions
# ---------------------------------------------------------------------------


def start_batch(batch: Batch) -> Batch:
    """Transition PENDING → COOKING. Captures coins for all placed orders.

    Two order types flow through:
    - WALLET orders: capture the reservation from placement (existing path).
    - MEAL_PLAN orders: consume plan credits (no reservation exists).

    Per-order failure mode: if a WALLET order's reservation expired,
    or a MEAL_PLAN order's credits are inconsistent, that individual
    order is cancelled and its side effects rolled back (savepoint).
    If NO orders started, ``BatchEmpty`` is raised after the atomic
    commits, so cancellations persist and the chef can see what failed.
    """
    all_failed = False
    failure_cancelled_count = 0

    with transaction.atomic():
        locked = Batch.objects.select_for_update().get(pk=batch.pk)
        if locked.state != BatchState.PENDING:
            raise BatchStateError(
                f"batch is in state '{locked.state}', expected 'pending'"
            )

        now = timezone.now()
        orders_started = 0
        orders_cancelled = 0

        # Stage 7.4: turn CHOSEN plan meals into PLACED Orders for this batch.
        materialized = _materialize_plan_meals_for_batch(locked, now)
        if materialized:
            logger.info(
                "start_batch %s: materialized %d plan-meal orders",
                locked.pk, materialized,
            )

        placed_orders = list(
            locked.orders.select_for_update().filter(state=OrderState.PLACED)
        )

        for order in placed_orders:
            # --- MEAL_PLAN branch: no reservation, consume credits ---
            if order.payment_method == PaymentMethod.MEAL_PLAN:
                try:
                    with transaction.atomic():  # savepoint so batch survives
                        _consume_plan_credits(order, now)
                except Exception as exc:
                    logger.warning(
                        "start_batch %s: plan-meal order %s failed: %s",
                        locked.pk, order.pk, exc,
                    )
                    order.state = OrderState.CANCELLED
                    order.cancelled_at = now
                    order.cancellation_reason = (
                        f"plan credit consumption failed: {exc}"
                    )
                    order.save(
                        update_fields=[
                            "state", "cancelled_at", "cancellation_reason",
                        ]
                    )
                    orders_cancelled += 1
                    continue

                order.state = OrderState.PREPARING
                order.started_at = now
                order.save(update_fields=["state", "started_at"])
                orders_started += 1

                from apps.core.enums import NotificationKind
                from apps.notifications.services.notifications import notify_async

                _customer = order.customer
                _pid = str(order.public_id)
                _link = f"/orders/{_pid}"
                transaction.on_commit(
                    lambda c=_customer, p=_pid, l=_link: notify_async(
                        c,
                        NotificationKind.ORDER_PREPARING,
                        context={"order_public_id": p},
                        link=l,
                    )
                )
                continue

            # --- WALLET / DIRECT branch: capture reservation ---
            reservation = _find_active_reservation(order)
            if reservation is None:
                order.state = OrderState.CANCELLED
                order.cancelled_at = now
                order.cancellation_reason = "reservation missing or already released"
                order.save(
                    update_fields=["state", "cancelled_at", "cancellation_reason"]
                )
                orders_cancelled += 1
                continue

            if reservation.expires_at <= now:
                try:
                    void(reservation)
                except (ReservationError, CoinsError):
                    pass
                order.state = OrderState.CANCELLED
                order.cancelled_at = now
                order.cancellation_reason = "reservation expired before cooking"
                order.save(
                    update_fields=["state", "cancelled_at", "cancellation_reason"]
                )
                orders_cancelled += 1
                continue

            try:
                capture(reservation)
            except CoinsError:
                order.state = OrderState.CANCELLED
                order.cancelled_at = now
                order.cancellation_reason = "insufficient coins at capture"
                order.save(
                    update_fields=["state", "cancelled_at", "cancellation_reason"]
                )
                orders_cancelled += 1
                continue

            order.state = OrderState.PREPARING
            order.started_at = now
            order.save(update_fields=["state", "started_at"])
            orders_started += 1

            from apps.core.enums import NotificationKind
            from apps.notifications.services.notifications import notify_async

            _customer = order.customer
            _pid = str(order.public_id)
            _link = f"/orders/{_pid}"
            transaction.on_commit(
                lambda c=_customer, p=_pid, l=_link: notify_async(
                    c,
                    NotificationKind.ORDER_PREPARING,
                    context={"order_public_id": p},
                    link=l,
                )
            )

        if orders_started == 0:
            all_failed = True
            failure_cancelled_count = orders_cancelled
        else:
            locked.state = BatchState.COOKING
            locked.started_at = now
            locked.save(update_fields=["state", "started_at"])

    if all_failed:
        raise BatchEmpty(
            f"no capturable orders in batch "
            f"({failure_cancelled_count} cancelled due to expired or missing reservations)"
        )

    locked.refresh_from_db()
    return locked


def mark_batch_ready(batch: Batch) -> Batch:
    """Transition COOKING → READY. Moves all preparing orders to ready."""
    with transaction.atomic():
        locked = Batch.objects.select_for_update().get(pk=batch.pk)
        if locked.state != BatchState.COOKING:
            raise BatchStateError(
                f"batch is in state '{locked.state}', expected 'cooking'"
            )
        now = timezone.now()

        orders_to_update = list(
            locked.orders.select_related("customer").filter(
                state=OrderState.PREPARING
            )
        )
        locked.orders.filter(state=OrderState.PREPARING).update(
            state=OrderState.READY, ready_at=now
        )

        locked.state = BatchState.READY
        locked.ready_at = now
        locked.save(update_fields=["state", "ready_at"])

        from apps.core.enums import NotificationKind
        from apps.notifications.services.notifications import notify_async

        for order in orders_to_update:
            _customer = order.customer
            _pid = str(order.public_id)
            _link = f"/orders/{_pid}"
            transaction.on_commit(
                lambda c=_customer, p=_pid, l=_link: notify_async(
                    c,
                    NotificationKind.ORDER_READY,
                    context={"order_public_id": p},
                    link=l,
                )
            )

        return locked
    

# ---------------------------------------------------------------------------
# Stage 10.0b — delivery code + delivered transition
# ---------------------------------------------------------------------------


def derive_delivery_code(order: Order) -> str:
    """Deterministic 4-digit delivery code from the order's public_id.

    HMAC-SHA256 keyed on JWT_SECRET so the code is opaque without the
    secret. No DB column — recomputable on demand. Same order always
    gets the same code, so a lost code can be re-read by the customer
    from their order screen without a re-issue flow.
    """
    secret = settings.JWT_SECRET.encode("utf-8")
    msg = f"delivery_code:{order.public_id}".encode("utf-8")
    digest = hmac.new(secret, msg, hashlib.sha256).digest()
    return f"{int.from_bytes(digest[:4], 'big') % 10000:04d}"


def mark_order_delivered(
    order: Order,
    *,
    code: str | None = None,
    override_reason: str | None = None,
) -> Order:
    """Transition READY or DISPATCHED → DELIVERED.

    Two paths:
    - ``code``: customer-supplied 4-digit handover code. Rate-limited
      (5 attempts/order/15 min).
    - ``override_reason``: staff override when code unavailable. Requires
      a non-empty reason, appended to Order.notes for audit.

    Atomic-with-raise pattern for the wrong-code branch: the rate-limit
    increment MUST commit even when the code is rejected, so we set a
    flag inside the atomic, exit cleanly, then raise outside. Raising
    inside the atomic would roll back the increment and disable the
    rate limiter entirely.

    Chowdeck orders are rejected — they reach DELIVERED only via webhook.
    Idempotent on already-DELIVERED orders.
    """
    if order.source != OrderSource.MARRIGOLD:
        raise OrderError("marketplace orders are delivered by webhook")

    if code is None and not override_reason:
        raise OrderError("either 'code' or 'override_reason' is required")
    if code is not None and override_reason:
        raise OrderError("provide only one of 'code' or 'override_reason'")

    # Override reason validated before atomic — no state to preserve.
    if override_reason is not None:
        reason_check = (override_reason or "").strip()
        if not reason_check:
            raise OrderError("override_reason must be non-empty")
        if len(reason_check) > 200:
            raise OrderError("override_reason must be 200 chars or fewer")

    wrong_code = False
    result_order = None

    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)

        if locked.state == OrderState.DELIVERED:
            return locked  # idempotent, no rate limit consumed

        if locked.state not in (OrderState.READY, OrderState.DISPATCHED):
            raise OrderError(
                f"order is in state '{locked.state}', "
                f"expected 'ready' or 'dispatched'"
            )

        now = timezone.now()

        if code is not None:
            enforce_rate_limit(
                f"delivery_code:{locked.pk}",
                window_seconds=15 * 60,
                max_attempts=5,
            )
            expected = derive_delivery_code(locked)
            if not secrets.compare_digest((code or "").strip(), expected):
                wrong_code = True  # set flag, do NOT raise inside atomic
            else:
                locked.state = OrderState.DELIVERED
                locked.delivered_at = now
                locked.save(update_fields=["state", "delivered_at"])
                result_order = locked
        else:
            reason = override_reason.strip()
            existing_notes = (locked.notes or "").rstrip()
            locked.notes = (
                f"{existing_notes}\nOverride delivery: {reason}"
                if existing_notes
                else f"Override delivery: {reason}"
            )
            locked.state = OrderState.DELIVERED
            locked.delivered_at = now
            locked.save(update_fields=["state", "delivered_at", "notes"])
            result_order = locked

    if wrong_code:
        raise OrderError("invalid delivery code")

    from apps.core.enums import NotificationKind
    from apps.notifications.services.notifications import notify_async

    _customer = result_order.customer
    _pid = str(result_order.public_id)
    _link = f"/orders/{_pid}"
    transaction.on_commit(
        lambda c=_customer, p=_pid, l=_link: notify_async(
            c,
            NotificationKind.ORDER_DELIVERED,
            context={"order_public_id": p},
            link=l,
        )
    )

    return result_order

def mark_batch_dispatched(batch: Batch) -> Batch:
    """Transition READY → DISPATCHED. Moves all ready orders to dispatched."""
    with transaction.atomic():
        locked = Batch.objects.select_for_update().get(pk=batch.pk)
        if locked.state != BatchState.READY:
            raise BatchStateError(
                f"batch is in state '{locked.state}', expected 'ready'"
            )
        now = timezone.now()

        orders_to_update = list(
            locked.orders.select_related("customer").filter(
                state=OrderState.READY
            )
        )
        locked.orders.filter(state=OrderState.READY).update(
            state=OrderState.DISPATCHED, dispatched_at=now
        )

        locked.state = BatchState.DISPATCHED
        locked.dispatched_at = now
        locked.save(update_fields=["state", "dispatched_at"])

        from apps.core.enums import NotificationKind
        from apps.notifications.services.notifications import notify_async

        for order in orders_to_update:
            _customer = order.customer
            _pid = str(order.public_id)
            _link = f"/orders/{_pid}"
            transaction.on_commit(
                lambda c=_customer, p=_pid, l=_link: notify_async(
                    c,
                    NotificationKind.ORDER_DISPATCHED,
                    context={"order_public_id": p},
                    link=l,
                )
            )

        return locked


# ---------------------------------------------------------------------------
# Per-order start (for non-batch orders)
# ---------------------------------------------------------------------------


def start_order(order: Order) -> Order:
    """Transition a single non-batch order PLACED → PREPARING.

    Used for self_pickup and in_house_rider orders that aren't batched.
    Captures the reservation atomically.

    MEAL_PLAN orders are not supported here — they belong in batches.
    Off-campus plan meals (future) will need their own path.
    """
    expired_reservation = None

    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.state != OrderState.PLACED:
            raise BatchStateError(
                f"order is in state '{locked.state}', expected 'placed'"
            )
        if locked.batch_id is not None:
            raise BatchStateError(
                "order belongs to a batch — start the batch instead"
            )
        if locked.payment_method == PaymentMethod.MEAL_PLAN:
            raise BatchStateError(
                "meal_plan orders must be started via the batch path"
            )

        reservation = _find_active_reservation(locked)
        if reservation is None:
            raise BatchEmpty(
                "reservation missing or already released; order cannot be started"
            )

        if reservation.expires_at <= timezone.now():
            expired_reservation = reservation
        else:
            try:
                capture(reservation)
            except CoinsError as exc:
                raise BatchEmpty(f"capture failed: {exc}") from exc

            now = timezone.now()
            locked.state = OrderState.PREPARING
            locked.started_at = now
            locked.save(update_fields=["state", "started_at"])

            from apps.core.enums import NotificationKind
            from apps.notifications.services.notifications import notify_async

            _customer = locked.customer
            _pid = str(locked.public_id)
            _link = f"/orders/{_pid}"
            transaction.on_commit(
                lambda c=_customer, p=_pid, l=_link: notify_async(
                    c,
                    NotificationKind.ORDER_PREPARING,
                    context={"order_public_id": p},
                    link=l,
                )
            )

    if expired_reservation is not None:
        try:
            void(expired_reservation)
        except (ReservationError, CoinsError):
            pass
        raise BatchEmpty(
            "reservation expired before kitchen start; order must be cancelled"
        )

    return locked

def mark_order_ready(order: Order) -> Order:
    """Transition a single non-batch order PREPARING → READY.

    The native equivalent of mark_chowdeck_order_ready. No external API
    call — pure state transition + notification.

    Idempotent on already-ready orders (returns current state without
    re-firing the notification).
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.state == OrderState.READY:
            return locked
        if locked.state != OrderState.PREPARING:
            raise BatchStateError(
                f"order is in state '{locked.state}', expected 'preparing'"
            )

        now = timezone.now()
        locked.state = OrderState.READY
        locked.ready_at = now
        locked.save(update_fields=["state", "ready_at"])

        from apps.core.enums import NotificationKind
        from apps.notifications.services.notifications import notify_async

        _customer = locked.customer
        _pid = str(locked.public_id)
        _link = f"/orders/{_pid}"
        transaction.on_commit(
            lambda c=_customer, p=_pid, l=_link: notify_async(
                c,
                NotificationKind.ORDER_READY,
                context={"order_public_id": p},
                link=l,
            )
        )

        return locked