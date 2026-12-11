"""Tests for cash_only flag on reserve/capture (meal plan purchases)."""
from __future__ import annotations

import pytest

from apps.chopsmart.services.coins import (
    capture,
    grant_bonus,
    grant_cash,
    reserve,
)
from apps.chopsmart.services.exceptions import InsufficientFunds

from tests.factories import UserFactory


@pytest.mark.django_db
def test_reserve_cash_only_ignores_bonus():
    """Has 3000 cash + 5000 bonus. Reserve 4000 cash_only → fails."""
    user = UserFactory()
    grant_cash(user, 3000, source_ref="paystack:1")
    grant_bonus(user, 5000, source_ref="promo:1", expiry_days=30)
    with pytest.raises(InsufficientFunds):
        reserve(user, 4000, ref="plan:abc", cash_only=True)


@pytest.mark.django_db
def test_reserve_cash_only_succeeds_when_cash_sufficient():
    user = UserFactory()
    grant_cash(user, 10000, source_ref="paystack:1")
    grant_bonus(user, 5000, source_ref="promo:1", expiry_days=30)
    res = reserve(user, 4000, ref="plan:abc", cash_only=True)
    assert res.amount_kobo == 4000


@pytest.mark.django_db
def test_capture_cash_only_drains_only_cash():
    """Bonus has earlier expiry (LEFO would drain it first) — cash_only overrides."""
    user = UserFactory()
    grant_bonus(user, 5000, source_ref="promo:1", expiry_days=7)
    grant_cash(user, 10000, source_ref="paystack:1")
    res = reserve(user, 4000, ref="plan:abc", cash_only=True)
    txs = capture(res, cash_only=True)
    assert len(txs) == 1
    assert txs[0].delta_kobo == -4000
    # Confirm the drained lot was cash, not bonus
    assert txs[0].lot.kind == "cash"


@pytest.mark.django_db
def test_capture_cash_only_fails_on_insufficient_cash():
    """Reserve succeeded on total, but capture cash_only fails → atomic rollback."""
    user = UserFactory()
    grant_cash(user, 3000, source_ref="paystack:1")
    grant_bonus(user, 5000, source_ref="promo:1", expiry_days=30)
    # Reserve using total available (4000 <= 8000) — this succeeds
    res = reserve(user, 4000, ref="plan:abc")  # no cash_only
    with pytest.raises(InsufficientFunds):
        capture(res, cash_only=True)