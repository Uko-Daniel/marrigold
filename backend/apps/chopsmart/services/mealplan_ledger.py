"""Meal plan service — commit, choose, swap, cancel, expire, aggregate votes.

Design (locked):
- Cash only. Plan purchases drain cash lots via reserve+capture cash_only.
  Bonus and existing meal_plan coins are never used for a new plan.
- At commit: cash drained, meal_plan lot granted (expires at ends_on + 1d).
  The meal_plan lot IS the plan's credit pool.
- At fulfilment (7.4): kitchen decrements plan.credits_remaining_kobo AND
  the meal_plan lot's remaining_kobo. Not implemented here.
- At cancel / natural end: expire_meal_plan_lot refunds remaining to cash.
- Delta (item priced above slot budget) is charged immediately via
  reserve+capture cash_only. Swap recomputes the delta and refunds or
  charges the difference. Swaps cannot be repeated for free credit.
- Cutoff for choose/swap: 20:00 Lagos the day before (Bible: "8 PM the
  day before"). MealVote cutoff is different (midnight).
"""
from __future__ import annotations

from datetime import date as DateType, datetime, time as TimeType, timedelta

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from apps.chopsmart.models import (
    CoinLot,
    MealPlan,
    MealPlanConfig,
    MealVote,
    MenuItem,
    MenuItemAvailability,
    PlanMeal,
)
from apps.core.enums import (
    CoinKind,
    MealPlanState,
    MealWindow,
    MenuKind,
    PlanMealState,
)

from .coins import capture, expire_meal_plan_lot, grant_meal_plan, refund, reserve
from .exceptions import (
    InsufficientFunds,
    MealPlanConfigError,
    MealPlanCutoffPassed,
    MealPlanError,
    MealPlanNotFound,
    MealPlanStateError,
)


_DEFAULT_CONFIG = {
    "min_meals": 5,
    "max_meals": 25,
    "min_days": 5,
    "max_days": 30,
}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _plan_cutoff(meal_date: DateType) -> datetime:
    """Cutoff for choosing a meal on ``meal_date``: 20:00 Lagos the day before."""
    cutoff_date = meal_date - timedelta(days=1)
    naive = datetime.combine(cutoff_date, TimeType(20, 0, 0))
    return timezone.make_aware(naive, timezone.get_current_timezone())


def _get_config(meal_window: str) -> MealPlanConfig:
    config, _ = MealPlanConfig.objects.get_or_create(
        meal_window=meal_window, defaults=_DEFAULT_CONFIG,
    )
    return config


def _find_meal_plan_lot(plan: MealPlan) -> CoinLot | None:
    return (
        CoinLot.objects.filter(
            wallet__user=plan.customer,
            kind=CoinKind.MEAL_PLAN,
            source_ref=plan.plan_ref,
            remaining_kobo__gt=0,
        )
        .first()
    )


def _validate_menu_item_for_plan(
    menu_item_id: int, meal_window: str, meal_date: DateType,
) -> MenuItem:
    item = MenuItem.objects.filter(pk=menu_item_id, is_archived=False).first()
    if item is None:
        raise MealPlanError(f"menu item {menu_item_id} not found")
    if item.kind == MenuKind.ADDON:
        raise MealPlanError(f"'{item.name}' is an addon and cannot be a meal")
    if item.meal_windows and meal_window not in item.meal_windows:
        raise MealPlanError(f"'{item.name}' is not offered at {meal_window}")
    if not item.is_available:
        raise MealPlanError(f"'{item.name}' is unavailable")
    row = MenuItemAvailability.objects.filter(
        menu_item=item, date=meal_date, meal_window=meal_window,
    ).first()
    if row is not None and row.state != "available":
        raise MealPlanError(
            f"'{item.name}' is not available on {meal_date} ({row.state})"
        )
    return item


def _charge_delta(user, amount_kobo: int, *, ref: str, reason: str) -> None:
    """Charge an incremental delta from cash. Idempotent on ``ref``."""
    if amount_kobo <= 0:
        return
    reservation = reserve(
        user, amount_kobo, ref=ref, ttl_minutes=10, cash_only=True,
    )
    capture(reservation, cash_only=True)


def _refund_delta(user, amount_kobo: int, *, source_ref: str) -> None:
    """Refund a swap-down difference as cash. Idempotent on ``source_ref``."""
    if amount_kobo <= 0:
        return
    refund(user, amount_kobo, source_ref=source_ref, notes="meal plan swap-down refund")


# ---------------------------------------------------------------------------
# Commit
# ---------------------------------------------------------------------------


def commit_plan(
    user,
    *,
    meal_window: str,
    meals_count: int,
    starts_on: DateType,
    total_credits_kobo: int,
    plan_ref: str,
) -> MealPlan:
    """Create a meal plan: drain cash → grant meal_plan lot → PlanMeal rows.

    Idempotent on ``plan_ref`` (per customer). Retries return the existing
    plan without re-charging.
    """
    if meal_window not in MealWindow.values:
        raise MealPlanError(f"invalid meal_window '{meal_window}'")
    if meals_count <= 0:
        raise MealPlanError("meals_count must be positive")
    if total_credits_kobo <= 0:
        raise MealPlanError("total_credits_kobo must be positive")
    if not plan_ref:
        raise MealPlanError("plan_ref is required")

    per_slot = total_credits_kobo // meals_count
    if per_slot < 100:
        raise MealPlanError(
            f"per-meal amount {per_slot} kobo is too low (min 100 kobo)"
        )

    config = _get_config(meal_window)
    if meals_count < config.min_meals or meals_count > config.max_meals:
        raise MealPlanConfigError(
            f"meals_count must be between {config.min_meals} and "
            f"{config.max_meals} for {meal_window}"
        )
    if meals_count < config.min_days or meals_count > config.max_days:
        raise MealPlanConfigError(
            f"plan duration must be between {config.min_days} and "
            f"{config.max_days} days for {meal_window}"
        )

    ends_on = starts_on + timedelta(days=meals_count - 1)

    # Idempotency: return existing before any wallet work.
    existing = MealPlan.objects.filter(
        customer=user, plan_ref=plan_ref,
    ).first()
    if existing is not None:
        return existing

    # One ACTIVE plan per window (belt + suspenders — DB constraint is the
    # real gate, but raise cleanly here).
    active = MealPlan.objects.filter(
        customer=user, meal_window=meal_window,
        state=MealPlanState.ACTIVE,
    ).first()
    if active is not None:
        raise MealPlanStateError(
            f"you already have an active {meal_window} plan "
            f"(ref {active.plan_ref}) — cancel it first"
        )

    # Drain cash (cash_only), then grant the meal_plan lot.
    reservation = reserve(
        user, total_credits_kobo,
        ref=f"plan_commit:{plan_ref}",
        ttl_minutes=10,
        cash_only=True,
    )
    capture(reservation, cash_only=True)

    # Lot expires the day after the last meal (end-of-day grace).
    expires_at = timezone.make_aware(
        datetime.combine(ends_on + timedelta(days=1), TimeType(0, 0, 1)),
        timezone.get_current_timezone(),
    )
    grant_meal_plan(
        user,
        total_credits_kobo,
        plan_ref=plan_ref,
        expires_at=expires_at,
        notes=f"meal plan commit {plan_ref} ({meal_window})",
    )

    with transaction.atomic():
        plan = MealPlan.objects.create(
            customer=user,
            plan_ref=plan_ref,
            meal_window=meal_window,
            total_credits_kobo=total_credits_kobo,
            credits_remaining_kobo=total_credits_kobo,
            starts_on=starts_on,
            ends_on=ends_on,
            state=MealPlanState.ACTIVE,
        )
        PlanMeal.objects.bulk_create([
            PlanMeal(
                plan=plan,
                date=starts_on + timedelta(days=i),
                meal_window=meal_window,
                committed_amount_kobo=per_slot,
                state=PlanMealState.SCHEDULED,
            )
            for i in range(meals_count)
        ])
    return plan


# ---------------------------------------------------------------------------
# Choose / swap
# ---------------------------------------------------------------------------


def _load_plan_meal_for_edit(
    plan: MealPlan, meal_date: DateType, now: datetime,
) -> PlanMeal:
    if plan.state != MealPlanState.ACTIVE:
        raise MealPlanStateError(
            f"plan is {plan.state}, cannot edit meals"
        )
    if meal_date < plan.starts_on or meal_date > plan.ends_on:
        raise MealPlanError(
            f"date {meal_date} is outside plan range "
            f"({plan.starts_on} .. {plan.ends_on})"
        )
    if now >= _plan_cutoff(meal_date):
        raise MealPlanCutoffPassed(
            f"cutoff for {meal_date} was "
            f"{_plan_cutoff(meal_date).isoformat()}"
        )
    plan_meal = (
        PlanMeal.objects.select_related("chosen_menu_item")
        .filter(plan=plan, date=meal_date, meal_window=plan.meal_window)
        .first()
    )
    if plan_meal is None:
        raise MealPlanError(
            f"no plan meal found for {meal_date} in this plan"
        )
    return plan_meal


def choose_meal(
    plan: MealPlan,
    meal_date: DateType,
    menu_item_id: int,
    *,
    now: datetime | None = None,
) -> PlanMeal:
    """Set the chosen menu item for a plan meal (first choice)."""
    now = now or timezone.now()
    plan_meal = _load_plan_meal_for_edit(plan, meal_date, now)

    if plan_meal.state != PlanMealState.SCHEDULED:
        raise MealPlanStateError(
            f"meal is {plan_meal.state}; use swap_meal to change a choice"
        )

    item = _validate_menu_item_for_plan(
        menu_item_id, plan.meal_window, meal_date,
    )

    delta = max(0, item.base_price_kobo - plan_meal.committed_amount_kobo)
    if delta > 0:
        _charge_delta(
            plan.customer, delta,
            ref=f"plan_choose:{plan.id}:{meal_date.isoformat()}",
            reason=f"choose '{item.name}' for {meal_date}",
        )

    plan_meal.chosen_menu_item = item
    plan_meal.chosen_at = now
    plan_meal.state = PlanMealState.CHOSEN
    plan_meal.save(
        update_fields=["chosen_menu_item", "chosen_at", "state"]
    )
    return plan_meal


def swap_meal(
    plan: MealPlan,
    meal_date: DateType,
    menu_item_id: int,
    *,
    now: datetime | None = None,
) -> PlanMeal:
    """Change a chosen menu item. Refunds or charges the delta."""
    now = now or timezone.now()
    plan_meal = _load_plan_meal_for_edit(plan, meal_date, now)

    if plan_meal.state != PlanMealState.CHOSEN:
        raise MealPlanStateError(
            f"meal is {plan_meal.state}; use choose_meal for a first pick"
        )
    if plan_meal.chosen_menu_item_id == menu_item_id:
        return plan_meal  # idempotent no-op

    new_item = _validate_menu_item_for_plan(
        menu_item_id, plan.meal_window, meal_date,
    )

    old_price = plan_meal.chosen_menu_item.base_price_kobo
    old_delta = max(0, old_price - plan_meal.committed_amount_kobo)
    new_delta = max(0, new_item.base_price_kobo - plan_meal.committed_amount_kobo)
    diff = new_delta - old_delta

    if diff > 0:
        _charge_delta(
            plan.customer, diff,
            ref=f"plan_swap:{plan.id}:{meal_date.isoformat()}:{new_item.id}",
            reason=f"swap to '{new_item.name}' for {meal_date}",
        )
    elif diff < 0:
        _refund_delta(
            plan.customer, -diff,
            source_ref=f"plan_swap_refund:{plan.id}:{meal_date.isoformat()}",
        )

    plan_meal.chosen_menu_item = new_item
    plan_meal.chosen_at = now
    plan_meal.save(update_fields=["chosen_menu_item", "chosen_at"])
    return plan_meal


# ---------------------------------------------------------------------------
# Cancel / expire
# ---------------------------------------------------------------------------


def cancel_plan(plan: MealPlan, *, reason: str = "") -> MealPlan:
    """Cancel a plan early. Refund remaining credits as a fresh cash lot."""
    with transaction.atomic():
        locked = MealPlan.objects.select_for_update().get(pk=plan.pk)
        if locked.state != MealPlanState.ACTIVE:
            raise MealPlanStateError(
                f"plan is {locked.state}, cannot cancel"
            )
        locked.state = MealPlanState.CANCELLED
        locked.cancelled_at = timezone.now()
        locked.save(update_fields=["state", "cancelled_at"])

        PlanMeal.objects.filter(
            plan=locked,
            state__in=[PlanMealState.SCHEDULED, PlanMealState.CHOSEN],
        ).update(state=PlanMealState.CANCELLED)

        lot = _find_meal_plan_lot(locked)
        if lot is not None:
            note = f"plan cancelled" + (f": {reason}" if reason else "")
            expire_meal_plan_lot(lot, reason=note)
    return locked


def run_plan_expiry_job(*, now: datetime | None = None) -> dict[str, int]:
    """Auto-refund plans whose ``ends_on`` has passed."""
    now = now or timezone.now()
    today = timezone.localdate(now)

    stats = {"plans_completed": 0}
    expired_ids = list(
        MealPlan.objects
        .filter(state=MealPlanState.ACTIVE, ends_on__lt=today)
        .values_list("id", flat=True)
    )
    for plan_id in expired_ids:
        with transaction.atomic():
            locked = MealPlan.objects.select_for_update().get(pk=plan_id)
            if locked.state != MealPlanState.ACTIVE:
                continue
            lot = _find_meal_plan_lot(locked)
            if lot is not None:
                expire_meal_plan_lot(lot, reason="plan ended")
            PlanMeal.objects.filter(
                plan=locked,
                state__in=[PlanMealState.SCHEDULED, PlanMealState.CHOSEN],
            ).update(state=PlanMealState.CANCELLED)
            locked.state = MealPlanState.COMPLETED
            locked.completed_at = now
            locked.save(update_fields=["state", "completed_at"])
            stats["plans_completed"] += 1
    return stats


# ---------------------------------------------------------------------------
# Vote aggregation
# ---------------------------------------------------------------------------


def aggregate_votes(
    meal_date: DateType, meal_window: str,
) -> list[dict]:
    """Return menu items ranked by vote count for (date, window)."""
    if meal_window not in MealWindow.values:
        raise MealPlanError(f"invalid meal_window '{meal_window}'")
    rows = (
        MealVote.objects.filter(date=meal_date, meal_window=meal_window)
        .values("menu_item_id", "menu_item__name")
        .annotate(vote_count=Count("id"))
        .order_by("-vote_count", "menu_item__name")
    )
    return list(rows)