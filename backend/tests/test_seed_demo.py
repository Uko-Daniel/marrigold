"""Tests for the seed_demo management command."""
from __future__ import annotations

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.chopsmart.models import (
    MealPlan,
    MealPlanConfig,
    MenuItem,
    Pack,
    Promo,
)
from apps.chopsmart.services.coins import get_or_create_wallet
from apps.orders.models import Order
from apps.users.models import Address, User
from apps.zones.models import Zone


def _counts():
    return {
        "zones": Zone.objects.count(),
        "packs": Pack.objects.count(),
        "menu_items": MenuItem.objects.count(),
        "promos": Promo.objects.count(),
        "users": User.objects.filter(
            email__endswith="@seed.marrigold.local"
        ).count(),
        "orders": Order.objects.count(),
        "meal_plans": MealPlan.objects.count(),
    }


@pytest.mark.django_db
def test_seed_creates_all_entities():
    call_command("seed_demo", "--quiet")

    assert Zone.objects.filter(
        name__in=["Moremi", "Independence", "Awo"]
    ).count() == 3
    assert Pack.objects.filter(name__in=["Small", "Family"]).count() == 2
    assert MenuItem.objects.filter(kind="base").count() == 12
    assert MenuItem.objects.filter(kind="addon").count() == 4
    assert MenuItem.objects.filter(kind="combo").count() == 2
    assert Promo.objects.filter(
        code__in=["WELCOME10", "SAVE500", "EXPIRED20", "MORE15"]
    ).count() == 4
    assert User.objects.filter(
        email__endswith="@seed.marrigold.local"
    ).count() == 6
    assert MealPlanConfig.objects.count() == 3


@pytest.mark.django_db
def test_seed_is_idempotent():
    call_command("seed_demo", "--quiet")
    first = _counts()
    call_command("seed_demo", "--quiet")
    second = _counts()
    assert first == second


@pytest.mark.django_db
def test_seed_creates_orders_in_all_states():
    call_command("seed_demo", "--quiet")
    states = set(Order.objects.values_list("state", flat=True))
    expected = {
        "placed", "preparing", "ready",
        "dispatched", "delivered", "cancelled",
    }
    assert expected.issubset(states), (
        f"missing states: {expected - states}"
    )


@pytest.mark.django_db
def test_seed_no_superuser_created():
    call_command("seed_demo", "--quiet")
    assert not User.objects.filter(is_superuser=True).exists()


@pytest.mark.django_db
def test_seed_funds_all_customer_wallets():
    call_command("seed_demo", "--quiet")
    customers = User.objects.filter(
        role="customer", email__endswith="@seed.marrigold.local",
    )
    assert customers.count() == 4
    for c in customers:
        wallet = get_or_create_wallet(c)
        assert wallet.cash_balance_kobo > 0, (
            f"{c.email} has empty wallet"
        )


@pytest.mark.django_db
def test_seed_creates_meal_plan_for_chidi():
    call_command("seed_demo", "--quiet")
    plan = MealPlan.objects.filter(
        plan_ref="seed:plan:chidi-dinner",
    ).first()
    assert plan is not None
    assert plan.meals.count() == 5
    assert plan.meals.filter(state="scheduled").count() == 5
    assert plan.credits_remaining_kobo == plan.total_credits_kobo


@pytest.mark.django_db
def test_seed_skip_orders_skips_orders_and_meal_plans():
    call_command("seed_demo", "--quiet", "--skip-orders")
    assert Order.objects.count() == 0
    assert MealPlan.objects.count() == 0
    # But menu + users are still seeded
    assert MenuItem.objects.filter(kind="base").count() == 12
    assert User.objects.filter(
        email__endswith="@seed.marrigold.local"
    ).count() == 6


@pytest.mark.django_db
def test_seed_promos_have_expected_shapes():
    call_command("seed_demo", "--quiet")

    welcome = Promo.objects.get(code="WELCOME10")
    assert welcome.kind == "percentage"
    assert welcome.value == 10
    assert welcome.is_active is True

    save = Promo.objects.get(code="SAVE500")
    assert save.kind == "fixed_kobo"
    assert save.value == 50_000

    expired = Promo.objects.get(code="EXPIRED20")
    assert expired.is_active is True
    assert expired.valid_to is not None
    assert expired.valid_to < timezone.now()

    more = Promo.objects.get(code="MORE15")
    assert more.zone is not None
    assert more.zone.name == "Moremi"


@pytest.mark.django_db
def test_seed_rerun_after_state_advance_does_not_duplicate():
    """Manual state changes survive a rerun without creating new rows."""
    call_command("seed_demo", "--quiet")
    order_ids_before = set(Order.objects.values_list("id", flat=True))
    order_count_before = len(order_ids_before)

    # Advance one placed order manually (simulating chef action)
    placed = Order.objects.filter(state="placed").first()
    if placed is not None:
        placed.state = "preparing"
        placed.save(update_fields=["state"])

    call_command("seed_demo", "--quiet")

    order_ids_after = set(Order.objects.values_list("id", flat=True))
    assert order_ids_after == order_ids_before
    assert len(order_ids_after) == order_count_before