"""Model-level tests for MealPlan / PlanMeal / MealVote (Stage 7.1)."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.db import IntegrityError, transaction

from tests.factories import (
    MealPlanFactory,
    MealVoteFactory,
    PlanMealFactory,
    UserFactory,
)


# =========================================================================
# MealPlan — creation and constraints
# =========================================================================


@pytest.mark.django_db
def test_create_meal_plan():
    plan = MealPlanFactory()
    assert plan.pk is not None
    assert plan.state == "active"
    assert plan.credits_remaining_kobo == plan.total_credits_kobo
    assert plan.ends_on >= plan.starts_on


@pytest.mark.django_db
def test_meal_plan_unique_plan_ref_per_customer():
    """Same customer cannot reuse a plan_ref, even across meal windows."""
    user = UserFactory()
    MealPlanFactory(customer=user, plan_ref="ref-1", meal_window="lunch")

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MealPlanFactory(
                customer=user, plan_ref="ref-1", meal_window="dinner"
            )


@pytest.mark.django_db
def test_different_customers_can_share_plan_ref():
    """plan_ref is scoped per-customer, not globally unique."""
    MealPlanFactory(plan_ref="ref-1")
    MealPlanFactory(plan_ref="ref-1")  # different customer, no conflict


@pytest.mark.django_db
def test_meal_plan_one_active_per_customer_window():
    user = UserFactory()
    MealPlanFactory(
        customer=user, plan_ref="ref-1", meal_window="lunch", state="active"
    )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MealPlanFactory(
                customer=user, plan_ref="ref-2", meal_window="lunch",
                state="active",
            )


@pytest.mark.django_db
def test_cancelled_plan_allows_new_active():
    """Only ACTIVE plans conflict — cancelled frees the slot."""
    user = UserFactory()
    old = MealPlanFactory(
        customer=user, plan_ref="old", meal_window="lunch", state="active"
    )
    old.state = "cancelled"
    old.save()

    new = MealPlanFactory(
        customer=user, plan_ref="new", meal_window="lunch", state="active"
    )
    assert new.pk is not None


@pytest.mark.django_db
def test_lunch_and_dinner_plans_coexist():
    """One lunch plan + one dinner plan is the design."""
    user = UserFactory()
    lunch = MealPlanFactory(
        customer=user, plan_ref="lunch-1", meal_window="lunch"
    )
    dinner = MealPlanFactory(
        customer=user, plan_ref="dinner-1", meal_window="dinner"
    )
    assert lunch.pk is not None
    assert dinner.pk is not None


@pytest.mark.django_db
def test_credits_remaining_cannot_exceed_total():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MealPlanFactory(
                total_credits_kobo=100_000,
                credits_remaining_kobo=200_000,
            )


@pytest.mark.django_db
def test_ends_on_must_be_after_starts_on():
    today = date.today()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MealPlanFactory(
                starts_on=today,
                ends_on=today - timedelta(days=1),
            )


# =========================================================================
# PlanMeal
# =========================================================================


@pytest.mark.django_db
def test_plan_meal_unique_per_plan_date_window():
    plan = MealPlanFactory()
    PlanMealFactory(plan=plan)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PlanMealFactory(plan=plan)  # same date, same window


@pytest.mark.django_db
def test_plan_meal_committed_amount_must_be_positive():
    plan = MealPlanFactory()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PlanMealFactory(plan=plan, committed_amount_kobo=0)


# =========================================================================
# MealVote
# =========================================================================


@pytest.mark.django_db
def test_meal_vote_unique_per_day_window():
    user = UserFactory()
    today = date.today()
    MealVoteFactory(user=user, date=today, meal_window="lunch")

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MealVoteFactory(user=user, date=today, meal_window="lunch")


@pytest.mark.django_db
def test_meal_vote_different_window_ok():
    user = UserFactory()
    today = date.today()
    MealVoteFactory(user=user, date=today, meal_window="lunch")
    v2 = MealVoteFactory(user=user, date=today, meal_window="dinner")
    assert v2.pk is not None