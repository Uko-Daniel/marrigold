"""Tests for the finance dashboard."""
from __future__ import annotations

import pytest

from apps.chopsmart.services.coins import grant_bonus, grant_cash
from apps.core.enums import OrderState
from apps.orders.services.finance import get_today_summary
from apps.users.auth import issue_token

from tests.factories import (
    CoinTransactionFactory,
    OrderFactory,
    UserFactory,
)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.mark.django_db
def test_finance_summary_empty():
    summary = get_today_summary()
    assert summary["orders_placed_today_count"] == 0
    assert summary["topups_today_kobo"] == 0
    assert summary["coins_total_outstanding_kobo"] == 0
    assert summary["active_batches_count"] == 0


@pytest.mark.django_db
def test_finance_counts_topups():
    user = UserFactory(role="customer")
    grant_cash(user, 500_000, source_ref="paystack:a")
    summary = get_today_summary()
    assert summary["topups_today_kobo"] == 500_000


@pytest.mark.django_db
def test_finance_counts_bonus_granted():
    user = UserFactory(role="customer")
    grant_bonus(user, 100_000, source_ref="promo:x", expiry_days=30)
    summary = get_today_summary()
    assert summary["bonus_granted_today_kobo"] == 100_000


@pytest.mark.django_db
def test_finance_counts_orders_placed():
    user = UserFactory(role="customer")
    OrderFactory(customer=user, total_kobo=200_000, state=OrderState.PLACED)
    OrderFactory(customer=user, total_kobo=150_000, state=OrderState.PLACED)
    summary = get_today_summary()
    assert summary["orders_placed_today_count"] == 2
    assert summary["orders_placed_today_total_kobo"] == 350_000


@pytest.mark.django_db
def test_finance_outstanding_liability():
    user_a = UserFactory(role="customer")
    user_b = UserFactory(role="customer")
    grant_cash(user_a, 500_000, source_ref="a")
    grant_bonus(user_b, 200_000, source_ref="b", expiry_days=30)
    summary = get_today_summary()
    assert summary["coins_cash_outstanding_kobo"] == 500_000
    assert summary["coins_bonus_outstanding_kobo"] == 200_000
    assert summary["coins_total_outstanding_kobo"] == 700_000


@pytest.mark.django_db
def test_finance_counts_withdrawals():
    user = UserFactory(role="customer")
    grant_cash(user, 500_000, source_ref="a")
    from apps.chopsmart.services.coins import request_withdrawal
    from apps.chopsmart.services import payments
    from apps.chopsmart.services.coins import request_withdrawal
    from tests.factories import FakePaymentProcessor
    payments.register_processor(FakePaymentProcessor(status="succeeded"))
    request_withdrawal(
        user, 100_000, bank_account={"recipient_code": "RCP_x"}, ref="w-test"
    )
    summary = get_today_summary()
    assert summary["withdrawals_today_kobo"] == 100_000


# --- API ---


@pytest.mark.django_db
def test_finance_api_requires_manager(client):
    user = UserFactory(role="customer")
    r = client.get("/api/kitchen/finance/today", **_auth(user))
    assert r.status_code == 403

    kitchen = UserFactory(role="kitchen")
    r = client.get("/api/kitchen/finance/today", **_auth(kitchen))
    assert r.status_code == 403


@pytest.mark.django_db
def test_finance_api_owner_access(client):
    owner = UserFactory(role="owner")
    r = client.get("/api/kitchen/finance/today", **_auth(owner))
    assert r.status_code == 200
    body = r.json()
    assert "orders_placed_today_count" in body
    assert "coins_total_outstanding_kobo" in body


@pytest.mark.django_db
def test_finance_api_manager_access(client):
    manager = UserFactory(role="manager")
    r = client.get("/api/kitchen/finance/today", **_auth(manager))
    assert r.status_code == 200