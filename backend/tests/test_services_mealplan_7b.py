"""Service-level tests for meal plan commit / choose / swap / cancel / expire."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest
from django.utils import timezone

from apps.chopsmart.models import MealPlan, PlanMeal
from apps.chopsmart.services.coins import get_or_create_wallet
from apps.chopsmart.services.exceptions import (
    InsufficientFunds,
    MealPlanCutoffPassed,
    MealPlanError,
    MealPlanStateError,
)
from apps.chopsmart.services.mealplan_ledger import (
    aggregate_votes,
    cancel_plan,
    choose_meal,
    commit_plan,
    run_plan_expiry_job,
    swap_meal,
)
from apps.core.enums import MealPlanState, PlanMealState

from tests.factories import (
    MealPlanConfigFactory,
    MealPlanFactory,
    MealVoteFactory,
    MenuItemFactory,
    UserFactory,
)


def _funded_user(amount=2_000_000):
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_cash
    grant_cash(user, amount, source_ref=f"setup:{user.id}")
    return user


def _future_date(days=1):
    return timezone.localdate() + timedelta(days=days)


def _before_cutoff():
    """Return a `now` that's before 20:00 Lagos, to allow choosing tomorrow."""
    tz = timezone.get_current_timezone()
    tomorrow = _future_date(1)
    cutoff = timezone.make_aware(
        datetime.combine(tomorrow - timedelta(days=1), time(12, 0, 0)),
        tz,
    )
    return cutoff


# =========================================================================
# commit_plan
# =========================================================================


@pytest.mark.django_db
def test_commit_plan_creates_plan_and_meals():
    user = _funded_user()
    starts = _future_date(1)
    plan = commit_plan(
        user,
        meal_window="lunch",
        meals_count=5,
        starts_on=starts,
        total_credits_kobo=1_500_000,
        plan_ref="p-1",
    )
    assert plan.state == MealPlanState.ACTIVE
    assert plan.ends_on == starts + timedelta(days=4)
    assert plan.credits_remaining_kobo == 1_500_000
    assert plan.meals.count() == 5
    for m in plan.meals.all():
        assert m.committed_amount_kobo == 300_000


@pytest.mark.django_db
def test_commit_plan_drains_cash_and_grants_meal_plan_lot():
    user = _funded_user(amount=2_000_000)
    wallet = get_or_create_wallet(user)
    cash_before = wallet.cash_balance_kobo

    commit_plan(
        user,
        meal_window="lunch",
        meals_count=5,
        starts_on=_future_date(1),
        total_credits_kobo=1_500_000,
        plan_ref="p-1",
    )
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == cash_before - 1_500_000
    assert wallet.meal_plan_balance_kobo == 1_500_000


@pytest.mark.django_db
def test_commit_plan_leaves_bonus_untouched():
    user = UserFactory()
    from apps.chopsmart.services.coins import grant_bonus, grant_cash
    grant_cash(user, 2_000_000, source_ref=f"setup:{user.id}")
    grant_bonus(user, 500_000, source_ref=f"bonus:{user.id}")

    commit_plan(
        user,
        meal_window="lunch",
        meals_count=5,
        starts_on=_future_date(1),
        total_credits_kobo=1_500_000,
        plan_ref="p-1",
    )
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.bonus_balance_kobo == 500_000  # untouched
    assert wallet.cash_balance_kobo == 500_000  # 2m - 1.5m


@pytest.mark.django_db
def test_commit_plan_raises_on_insufficient_cash():
    user = _funded_user(amount=100_000)  # ₦1,000
    with pytest.raises(InsufficientFunds):
        commit_plan(
            user,
            meal_window="lunch",
            meals_count=5,
            starts_on=_future_date(1),
            total_credits_kobo=1_500_000,
            plan_ref="p-1",
        )


@pytest.mark.django_db
def test_commit_plan_raises_on_config_bounds():
    MealPlanConfigFactory(
        meal_window="lunch", min_meals=5, max_meals=25,
        min_days=5, max_days=30,
    )
    user = _funded_user()
    with pytest.raises(MealPlanError, match="meals_count"):
        commit_plan(
            user,
            meal_window="lunch",
            meals_count=3,  # below min 5
            starts_on=_future_date(1),
            total_credits_kobo=900_000,
            plan_ref="p-1",
        )


@pytest.mark.django_db
def test_commit_plan_idempotent_on_plan_ref():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    plan1 = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    plan2 = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    assert plan1.pk == plan2.pk
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == 3_000_000 - 1_500_000  # charged once


@pytest.mark.django_db
def test_commit_plan_rejects_duplicate_active_same_window():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    with pytest.raises(MealPlanStateError):
        commit_plan(
            user, meal_window="lunch", meals_count=5, starts_on=starts,
            total_credits_kobo=1_500_000, plan_ref="p-2",
        )


@pytest.mark.django_db
def test_commit_plan_allows_lunch_and_dinner_coexist():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="lunch-1",
    )
    dinner = commit_plan(
        user, meal_window="dinner", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="dinner-1",
    )
    assert dinner.pk is not None


# =========================================================================
# choose_meal
# =========================================================================


@pytest.mark.django_db
def test_choose_meal_within_budget_no_delta_charge():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    item = MenuItemFactory(base_price_kobo=200_000)  # ₦2,000 < slot ₦3,000
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    cash_before = wallet.cash_balance_kobo

    now = _before_cutoff()
    pm = choose_meal(plan, starts, item.id, now=now)

    assert pm.state == PlanMealState.CHOSEN
    assert pm.chosen_menu_item_id == item.id
    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == cash_before  # no delta charged


@pytest.mark.django_db
def test_choose_meal_above_budget_charges_delta():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    item = MenuItemFactory(base_price_kobo=400_000)  # ₦4,000 → ₦1,000 delta
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    cash_before = wallet.cash_balance_kobo

    now = _before_cutoff()
    choose_meal(plan, starts, item.id, now=now)

    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == cash_before - 100_000  # ₦1,000


@pytest.mark.django_db
def test_choose_meal_after_cutoff_raises():
    user = _funded_user()
    starts = _future_date(1)
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    item = MenuItemFactory(base_price_kobo=200_000)

    # Force now to be after cutoff
    late = _before_cutoff() + timedelta(hours=12)
    with pytest.raises(MealPlanCutoffPassed):
        choose_meal(plan, starts, item.id, now=late)


# =========================================================================
# swap_meal
# =========================================================================


@pytest.mark.django_db
def test_swap_meal_down_refunds_difference():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    expensive = MenuItemFactory(base_price_kobo=400_000)  # ₦4,000
    cheap = MenuItemFactory(base_price_kobo=200_000)  # ₦2,000

    now = _before_cutoff()
    choose_meal(plan, starts, expensive.id, now=now)

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    cash_after_choose = wallet.cash_balance_kobo

    swap_meal(plan, starts, cheap.id, now=now)

    wallet.refresh_from_db()
    # Refund ₦1,000 (old delta ₦1,000, new delta ₦0)
    assert wallet.cash_balance_kobo == cash_after_choose + 100_000


@pytest.mark.django_db
def test_swap_meal_up_charges_delta_difference():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    cheap = MenuItemFactory(base_price_kobo=200_000)  # no delta
    expensive = MenuItemFactory(base_price_kobo=400_000)  # ₦1,000 delta

    now = _before_cutoff()
    choose_meal(plan, starts, cheap.id, now=now)

    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    cash_after_choose = wallet.cash_balance_kobo

    swap_meal(plan, starts, expensive.id, now=now)

    wallet.refresh_from_db()
    assert wallet.cash_balance_kobo == cash_after_choose - 100_000


# =========================================================================
# cancel_plan
# =========================================================================


@pytest.mark.django_db
def test_cancel_plan_refunds_remaining_and_cancels_meals():
    user = _funded_user(amount=3_000_000)
    starts = _future_date(1)
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=starts,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    cash_before = wallet.cash_balance_kobo
    meal_plan_before = wallet.meal_plan_balance_kobo

    cancel_plan(plan, reason="changed mind")

    wallet.refresh_from_db()
    plan.refresh_from_db()
    assert plan.state == MealPlanState.CANCELLED
    assert wallet.cash_balance_kobo == cash_before + meal_plan_before
    assert wallet.meal_plan_balance_kobo == 0
    for m in plan.meals.all():
        assert m.state == PlanMealState.CANCELLED


@pytest.mark.django_db
def test_cancel_plan_rejects_non_active():
    user = _funded_user()
    plan = MealPlanFactory(customer=user, state="cancelled")
    with pytest.raises(MealPlanStateError):
        cancel_plan(plan)


# =========================================================================
# run_plan_expiry_job
# =========================================================================


@pytest.mark.django_db
def test_run_plan_expiry_refunds_ended_plans():
    user = _funded_user(amount=3_000_000)
    # Plan starts today, ends today + 4.
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5,
        starts_on=timezone.localdate(),
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    wallet = get_or_create_wallet(user)
    wallet.refresh_from_db()
    cash_before = wallet.cash_balance_kobo

    # Fast-forward past ends_on.
    future = timezone.now() + timedelta(days=10)
    stats = run_plan_expiry_job(now=future)

    wallet.refresh_from_db()
    plan.refresh_from_db()
    assert stats["plans_completed"] == 1
    assert plan.state == MealPlanState.COMPLETED
    assert wallet.cash_balance_kobo == cash_before + 1_500_000
    assert wallet.meal_plan_balance_kobo == 0


@pytest.mark.django_db
def test_run_plan_expiry_skips_active_in_range():
    user = _funded_user(amount=3_000_000)
    commit_plan(
        user, meal_window="lunch", meals_count=5,
        starts_on=_future_date(1),
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    stats = run_plan_expiry_job()
    assert stats["plans_completed"] == 0


# =========================================================================
# aggregate_votes
# =========================================================================


@pytest.mark.django_db
def test_aggregate_votes_ranks_by_count():
    tomorrow = _future_date(1)
    a = MenuItemFactory(base_price_kobo=200_000)
    b = MenuItemFactory(base_price_kobo=300_000)
    for _ in range(3):
        MealVoteFactory(date=tomorrow, meal_window="lunch", menu_item=a)
    for _ in range(1):
        MealVoteFactory(date=tomorrow, meal_window="lunch", menu_item=b)

    rows = aggregate_votes(tomorrow, "lunch")
    assert len(rows) == 2
    assert rows[0]["menu_item_id"] == a.id
    assert rows[0]["vote_count"] == 3
    assert rows[1]["vote_count"] == 1