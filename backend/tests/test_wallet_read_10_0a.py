"""Tests for wallet read endpoints (Stage 10.0a)."""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.chopsmart.models import CoinLot, CoinTransaction
from apps.chopsmart.services.coins import (
    capture,
    get_or_create_wallet,
    grant_bonus,
    grant_cash,
    grant_meal_plan,
    refund,
    reserve,
)
from apps.users.auth import issue_token

from tests.factories import UserFactory


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _funded_user():
    user = UserFactory()
    grant_cash(user, 1_000_000, source_ref="setup:topup")
    return user


# =========================================================================
# /api/me/wallet — balance
# =========================================================================


@pytest.mark.django_db
def test_wallet_requires_auth(client):
    r = client.get("/api/me/wallet")
    assert r.status_code == 401


@pytest.mark.django_db
def test_wallet_zero_balances_new_user(client):
    user = UserFactory()
    r = client.get("/api/me/wallet", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["cash_balance_kobo"] == 0
    assert body["bonus_balance_kobo"] == 0
    assert body["meal_plan_balance_kobo"] == 0
    assert body["reserved_kobo"] == 0
    assert body["available_kobo"] == 0
    assert body["total_balance_kobo"] == 0


@pytest.mark.django_db
def test_wallet_reflects_all_three_kinds(client):
    user = UserFactory()
    grant_cash(user, 1_000_000, source_ref="t:1")
    grant_bonus(user, 300_000, source_ref="b:1")
    grant_meal_plan(
        user, 500_000,
        plan_ref="plan-1",
        expires_at=timezone.now() + timedelta(days=30),
    )

    r = client.get("/api/me/wallet", **_auth(user))
    body = r.json()
    assert body["cash_balance_kobo"] == 1_000_000
    assert body["bonus_balance_kobo"] == 300_000
    assert body["meal_plan_balance_kobo"] == 500_000
    assert body["total_balance_kobo"] == 1_800_000


@pytest.mark.django_db
def test_wallet_available_accounts_for_reserved(client):
    user = UserFactory()
    grant_cash(user, 1_000_000, source_ref="t:1")
    reserve(user, 300_000, ref="hold-1", ttl_minutes=30)

    r = client.get("/api/me/wallet", **_auth(user))
    body = r.json()
    assert body["cash_balance_kobo"] == 1_000_000
    assert body["reserved_kobo"] == 300_000
    assert body["available_kobo"] == 700_000


# =========================================================================
# /api/me/wallet/lots
# =========================================================================


@pytest.mark.django_db
def test_lots_requires_auth(client):
    r = client.get("/api/me/wallet/lots")
    assert r.status_code == 401


@pytest.mark.django_db
def test_lots_returns_active_lots_by_default(client):
    user = UserFactory()
    grant_cash(user, 100_000, source_ref="t:1")
    grant_bonus(user, 50_000, source_ref="b:1")

    r = client.get("/api/me/wallet/lots", **_auth(user))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    kinds = {lot["kind"] for lot in body["items"]}
    assert kinds == {"cash", "bonus"}


@pytest.mark.django_db
def test_lots_excludes_expired_by_default(client):
    user = UserFactory()
    grant_bonus(user, 100_000, source_ref="b:expired")
    # Force expiry
    CoinLot.objects.filter(
        wallet__user=user, kind="bonus"
    ).update(expires_at=timezone.now() - timedelta(hours=1))

    r = client.get("/api/me/wallet/lots", **_auth(user))
    assert r.json()["total"] == 0


@pytest.mark.django_db
def test_lots_excludes_fully_spent_by_default(client):
    user = UserFactory()
    grant_cash(user, 100_000, source_ref="t:1")
    reservation = reserve(user, 100_000, ref="full-spend", ttl_minutes=30)
    capture(reservation)

    r = client.get("/api/me/wallet/lots", **_auth(user))
    # The lot has remaining_kobo=0 → excluded by default
    assert r.json()["total"] == 0


@pytest.mark.django_db
def test_lots_include_expired_flag_shows_all(client):
    user = UserFactory()
    grant_bonus(user, 100_000, source_ref="b:expired")
    CoinLot.objects.filter(
        wallet__user=user, kind="bonus"
    ).update(
        expires_at=timezone.now() - timedelta(hours=1),
        remaining_kobo=0,
    )

    r = client.get(
        "/api/me/wallet/lots?include_expired=true", **_auth(user),
    )
    assert r.json()["total"] == 1


# =========================================================================
# /api/me/wallet/transactions
# =========================================================================


@pytest.mark.django_db
def test_transactions_requires_auth(client):
    r = client.get("/api/me/wallet/transactions")
    assert r.status_code == 401


@pytest.mark.django_db
def test_transactions_friendly_labels(client):
    user = UserFactory()
    grant_cash(user, 100_000, source_ref="t:1")  # → "Wallet top-up"
    grant_cash(
        user, 50_000, source_ref="", source_kind="manual_grant",
    )  # → "Bonus from support"
    refund(user, 30_000, source_ref="refund:1")  # → "Order refund"

    r = client.get("/api/me/wallet/transactions", **_auth(user))
    body = r.json()
    labels = [tx["label"] for tx in body["items"]]
    assert "Wallet top-up" in labels
    assert "Bonus from support" in labels
    assert "Order refund" in labels


@pytest.mark.django_db
def test_transactions_never_expose_internal_fields(client):
    user = UserFactory()
    grant_cash(
        user, 100_000, source_ref="t:1", notes="internal note here",
    )

    r = client.get("/api/me/wallet/transactions", **_auth(user))
    body = r.json()
    tx = body["items"][0]

    # Exact shape — no extra keys
    expected_keys = {
        "id", "kind", "delta_kobo", "wallet_balance_after_kobo",
        "label", "created_at",
    }
    assert set(tx.keys()) == expected_keys

    # Internal fields never leak
    for forbidden in (
        "notes", "created_by", "override_by", "ref_type", "ref_id",
    ):
        assert forbidden not in tx

    # And the note string itself doesn't appear anywhere in the payload
    import json as _json
    assert "internal note here" not in _json.dumps(body)


@pytest.mark.django_db
def test_transactions_filter_by_kind(client):
    user = UserFactory()
    grant_cash(user, 100_000, source_ref="t:1")
    reservation = reserve(user, 50_000, ref="spend-1", ttl_minutes=30)
    capture(reservation)

    r = client.get(
        "/api/me/wallet/transactions?kind=spend", **_auth(user),
    )
    body = r.json()
    assert body["total"] >= 1
    assert all(tx["kind"] == "spend" for tx in body["items"])


# =========================================================================
# /api/wallet/terms — public
# =========================================================================


@pytest.mark.django_db
def test_wallet_terms_no_auth_required(client):
    r = client.get("/api/wallet/terms")
    assert r.status_code == 200


@pytest.mark.django_db
@override_settings(
    BONUS_COIN_EXPIRY_DAYS=42,
    WITHDRAWAL_MIN_KOBO=123456,
    WITHDRAWAL_MAX_PER_DAY=7,
    WITHDRAWAL_CAP_30D_KOBO=9_999_999,
    MIN_TOPUP_KOBO=234_567,
    TOPUP_PROCESSING_FEE_KOBO=12_345,
)
def test_wallet_terms_values_from_settings(client):
    r = client.get("/api/wallet/terms")
    body = r.json()
    assert body["bonus_expiry_days"] == 42
    assert body["withdrawal_min_kobo"] == 123456
    assert body["withdrawal_max_per_day"] == 7
    assert body["withdrawal_cap_30d_kobo"] == 9_999_999
    assert body["topup_min_kobo"] == 234_567
    assert body["topup_fee_kobo"] == 12_345
    assert "wallet" in body["card_cancelled_policy"].lower()