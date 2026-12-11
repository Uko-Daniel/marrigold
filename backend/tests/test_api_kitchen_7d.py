"""API tests for /api/kitchen/plan-meals and /api/kitchen/votes."""
from __future__ import annotations

from datetime import datetime, timedelta, time

import pytest
from django.utils import timezone

from apps.chopsmart.services.coins import grant_cash
from apps.chopsmart.services.mealplan_ledger import choose_meal, commit_plan
from apps.users.auth import issue_token

from tests.factories import (
    AddressFactory,
    MealVoteFactory,
    MenuItemFactory,
    UserFactory,
    ZoneFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _tomorrow():
    return timezone.localdate() + timedelta(days=1)


def _before_cutoff(meal_date):
    day_before = meal_date - timedelta(days=1)
    return timezone.make_aware(
        datetime.combine(day_before, time(12, 0, 0)),
        timezone.get_current_timezone(),
    )


@pytest.mark.django_db
def test_kitchen_plan_meals_lists_chosen(client):
    zone = ZoneFactory(cutoff_lunch=time(23, 59), fee_kobo=0)
    user = UserFactory()
    grant_cash(user, 5_000_000, source_ref=f"s:{user.id}")
    AddressFactory(user=user, kind="campus", zone=zone, is_default=True)
    meal_date = _tomorrow()
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=meal_date,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    item = MenuItemFactory(base_price_kobo=250_000)
    choose_meal(plan, meal_date, item.id, now=_before_cutoff(meal_date))

    kitchen = UserFactory(role="kitchen")
    r = client.get(
        f"/api/kitchen/plan-meals?date={meal_date.isoformat()}&meal_window=lunch",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["chosen_menu_item_name"] == item.name
    assert body["items"][0]["has_campus_address"] is True
    assert body["items"][0]["state"] == "chosen"


@pytest.mark.django_db
def test_kitchen_plan_meals_filters_by_state(client):
    """Date filter scopes to one PlanMeal — filter by state refines within it.

    Plan starts tomorrow and covers 5 days. For TOMORROW's date there is
    exactly one PlanMeal row (the one chosen in setup). No scheduled meals
    exist for that specific date.
    """
    zone = ZoneFactory(cutoff_lunch=time(23, 59), fee_kobo=0)
    user = UserFactory()
    grant_cash(user, 5_000_000, source_ref=f"s:{user.id}")
    AddressFactory(user=user, kind="campus", zone=zone, is_default=True)
    meal_date = _tomorrow()
    plan = commit_plan(
        user, meal_window="lunch", meals_count=5, starts_on=meal_date,
        total_credits_kobo=1_500_000, plan_ref="p-1",
    )
    item = MenuItemFactory(base_price_kobo=250_000)
    choose_meal(plan, meal_date, item.id, now=_before_cutoff(meal_date))

    kitchen = UserFactory(role="kitchen")

    # Filtering by scheduled → 0 (nothing scheduled for tomorrow)
    r = client.get(
        f"/api/kitchen/plan-meals?date={meal_date.isoformat()}&meal_window=lunch&state=scheduled",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["total"] == 0

    # Filtering by chosen → 1 (the one from setup)
    r = client.get(
        f"/api/kitchen/plan-meals?date={meal_date.isoformat()}&meal_window=lunch&state=chosen",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["chosen_menu_item_name"] == item.name


@pytest.mark.django_db
def test_kitchen_votes_returns_tally(client):
    tomorrow = _tomorrow()
    a = MenuItemFactory(base_price_kobo=200_000)
    b = MenuItemFactory(base_price_kobo=300_000)
    for _ in range(3):
        MealVoteFactory(date=tomorrow, meal_window="lunch", menu_item=a)
    MealVoteFactory(date=tomorrow, meal_window="lunch", menu_item=b)

    kitchen = UserFactory(role="kitchen")
    r = client.get(
        f"/api/kitchen/votes?date={tomorrow.isoformat()}&meal_window=lunch",
        **_auth(kitchen),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["items"][0]["menu_item_id"] == a.id
    assert body["items"][0]["vote_count"] == 3
    assert body["items"][1]["vote_count"] == 1


@pytest.mark.django_db
def test_kitchen_votes_requires_kitchen_role(client):
    customer = UserFactory(role="customer")
    r = client.get("/api/kitchen/votes", **_auth(customer))
    assert r.status_code == 403