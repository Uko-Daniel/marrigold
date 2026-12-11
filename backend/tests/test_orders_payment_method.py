"""Tests for Order.payment_method."""
from __future__ import annotations

import pytest

from tests.factories import OrderFactory


@pytest.mark.django_db
def test_payment_method_default_wallet():
    order = OrderFactory()
    assert order.payment_method == "wallet"


@pytest.mark.django_db
def test_payment_method_choices():
    for pm in ["wallet", "direct_paystack", "hybrid"]:
        order = OrderFactory(payment_method=pm)
        assert order.payment_method == pm