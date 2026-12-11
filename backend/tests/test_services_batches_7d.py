"""Service tests for kitchen integration with meal plans (Stage 7.4)."""
from __future__ import annotations

from datetime import datetime, timedelta, time

import pytest
from django.utils import timezone

from apps.chopsmart.models import MealPlan, PlanMeal
from apps.chopsmart.services.coins import get_or_create_wallet, grant_cash
from apps.chopsmart.services.mealplan_ledger import choose_meal, commit_plan
from apps.core.enums import (
    BatchState,
    MealPlanState,
    OrderState,
    PaymentMethod,
    PlanMealState,
)
from apps.orders.models import Order
from apps.orders.services.batches import start_batch

from tests.factories import (
    AddressFactory,
    BatchFactory,
    MenuItemFactory,
    UserFactory,
    ZoneFactory,
)


def _tz():
    return timezone.get_current_timezone()


def _before_cutoff(meal_date):
    """Return a `now` at 12:00 the day before the meal (before 20:00 cutoff)."""
    day_before = meal_date - timedelta(days=1)
    return timezone.make_aware(
        datetime.combine(day_before, time(12, 0, 0)), _tz(),
    )


def _setup_plan_meal(
    *, meal_date, meal_window="lunch", committed_per_meal=300_000,
    item_price=250_000,
):
    """Create a funded user with a campus address, a committed plan,
    and a chosen meal for ``meal_date``.
    Returns (plan, plan_meal, item, zone, user)."""
    zone = ZoneFactory(cutoff_lunch=time(23, 59), fee_kobo=0)
    user = UserFactory()
    grant_cash(user, 5_000_000, source_ref=f"setup:{user.id}")
    AddressFactory(
        user=user, kind="campus", zone=zone, is_default=True,
    )

    plan = commit_plan(
        user,
        meal_window=meal_window,
        meals_count=5,
        starts_on=meal_date,
        total_credits_kobo=committed_per_meal * 5,
        plan_ref=f"plan-{user.id}",
    )
    item = MenuItemFactory(base_price_kobo=item_price)
    pm = choose_meal(plan, meal_date, item.id, now=_before_cutoff(meal_date))
    return plan, pm, item, zone, user


# =========================================================================
# Batch materialization
# =========================================================================


@pytest.mark.django_db
def test_start_batch_materializes_chosen_plan_meal():
    meal_date = timezone.localdate() + timedelta(days=1)
    plan, pm, item, zone, user = _setup_plan_meal(meal_date=meal_date)

    batch = BatchFactory(
        zone=zone, meal_window="lunch", cutoff_date=meal_date,
    )

    start_batch(batch)

    # Order was created with MEAL_PLAN payment_method
    order = Order.objects.get(
        customer=user, idempotency_key=f"plan_meal:{pm.pk}",
    )
    assert order.payment_method == PaymentMethod.MEAL_PLAN
    assert order.pricing_basis == "coin"
    assert order.batch_id == batch.pk
    assert order.state == OrderState.PREPARING
    assert order.total_kobo == pm.committed_amount_kobo

    # PlanMeal is fulfilled
    pm.refresh_from_db()
    assert pm.state == PlanMealState.FULFILLED
    assert pm.fulfilled_at is not None


@pytest.mark.django_db
def test_start_batch_consumes_plan_credits_and_lot():
    meal_date = timezone.localdate() + timedelta(days=1)
    plan, pm, item, zone, user = _setup_plan_meal(meal_date=meal_date)

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    plan_cash_before = wallet.cash_balance_kobo
    plan_mp_before = wallet.meal_plan_balance_kobo
    plan.refresh_from_db()
    plan_credits_before = plan.credits_remaining_kobo

    batch = BatchFactory(
        zone=zone, meal_window="lunch", cutoff_date=meal_date,
    )
    start_batch(batch)

    wallet.refresh_from_db()
    plan.refresh_from_db()
    assert wallet.meal_plan_balance_kobo == plan_mp_before - pm.committed_amount_kobo
    assert wallet.cash_balance_kobo == plan_cash_before  # unchanged
    assert plan.credits_remaining_kobo == plan_credits_before - pm.committed_amount_kobo


@pytest.mark.django_db
def test_start_batch_skips_plan_meal_without_campus_address():
    """Off-campus customers don't get materialized into the batch."""
    meal_date = timezone.localdate() + timedelta(days=1)
    zone = ZoneFactory(cutoff_lunch=time(23, 59), fee_kobo=0)
    user = UserFactory()
    grant_cash(user, 5_000_000, source_ref=f"setup:{user.id}")
    AddressFactory(
        user=user, kind="off_campus", street="12 Road", is_default=True,
    )
    plan = commit_plan(
        user,
        meal_window="lunch",
        meals_count=5,
        starts_on=meal_date,
        total_credits_kobo=1_500_000,
        plan_ref=f"plan-{user.id}",
    )
    item = MenuItemFactory(base_price_kobo=250_000)
    pm = choose_meal(plan, meal_date, item.id, now=_before_cutoff(meal_date))

    batch = BatchFactory(
        zone=zone, meal_window="lunch", cutoff_date=meal_date,
    )

    with pytest.raises(Exception):  # BatchEmpty — no orders materialized
        start_batch(batch)

    assert not Order.objects.filter(
        idempotency_key=f"plan_meal:{pm.pk}",
    ).exists()
    pm.refresh_from_db()
    assert pm.state == PlanMealState.CHOSEN  # unchanged


@pytest.mark.django_db
def test_start_batch_handles_mix_of_regular_and_plan_orders():
    """Regular wallet order + plan meal in the same batch → both PREPARING.

    Batch key is (zone, meal_window, cutoff_date), so the plan meal must
    be on the same date as the batch — which is today for a freshly
    placed campus_batch order.
    """
    today = timezone.localdate()

    # Plan user with campus address in zone. Meal on TODAY.
    zone = ZoneFactory(cutoff_lunch=time(23, 59), fee_kobo=0)
    plan_user = UserFactory()
    grant_cash(plan_user, 5_000_000, source_ref=f"setup:{plan_user.id}")
    AddressFactory(user=plan_user, kind="campus", zone=zone, is_default=True)
    plan = commit_plan(
        plan_user,
        meal_window="lunch",
        meals_count=5,
        starts_on=today,
        total_credits_kobo=1_500_000,
        plan_ref=f"plan-{plan_user.id}",
    )
    item = MenuItemFactory(base_price_kobo=250_000)
    # Set CHOSEN directly — choose_meal enforces a cutoff we don't need here.
    pm = PlanMeal.objects.get(plan=plan, date=today)
    pm.chosen_menu_item = item
    pm.chosen_at = timezone.now()
    pm.state = PlanMealState.CHOSEN
    pm.save(update_fields=["chosen_menu_item", "chosen_at", "state"])

    # Regular customer with a placed campus_batch order for today.
    from apps.orders.services.place_order import place_order
    reg_user = UserFactory()
    grant_cash(reg_user, 5_000_000, source_ref=f"setup:{reg_user.id}")
    reg_address = AddressFactory(
        user=reg_user, kind="campus", zone=zone, is_default=True,
    )
    reg_item = MenuItemFactory(base_price_kobo=200_000)
    reg_order = place_order(
        user=reg_user,
        address_id=reg_address.id,
        meal_window="lunch",
        delivery_method="campus_batch",
        lines_data=[{"menu_item_id": reg_item.id, "quantity": 1, "addons": []}],
        idempotency_key="regular-1",
        payment_method=PaymentMethod.WALLET,
    )

    batch = reg_order.batch  # created by place_order, cutoff_date = today
    start_batch(batch)

    reg_order.refresh_from_db()
    assert reg_order.state == OrderState.PREPARING

    plan_order = Order.objects.get(
        customer=plan_user, idempotency_key=f"plan_meal:{pm.pk}",
    )
    assert plan_order.state == OrderState.PREPARING
    assert plan_order.payment_method == PaymentMethod.MEAL_PLAN