"""Integration tests: notifications fire from the right flows.

Every test that triggers an on_commit callback uses
``django_capture_on_commit_callbacks(execute=True)`` from pytest-django.
The pytest-django @django_db fixture wraps tests in a rollback transaction,
which would normally swallow on_commit callbacks. The fixture manually
executes them at context exit.

Auth v2 (6.10): SMS is disabled globally. Tests that historically asserted
"one SMS fired" now assert "no SMS fired, one email fired" — the routing
flip is the contract change, not the code. Tests that need to exercise the
SMS dispatch path use ``channels_override`` to force the channel.
"""
from __future__ import annotations

from datetime import time

import pytest

from apps.chopsmart.services.coins import grant_cash
from apps.core.enums import NotificationKind
from apps.notifications.models import Notification
from apps.notifications.services.providers import (
    get_provider,
    register_provider,
)
from apps.orders.services.place_order import place_order
from apps.users.auth import issue_token
from apps.users.models import OTPCode, User

from tests.factories import (
    AddressFactory,
    CapturingProvider,
    MenuItemFactory,
    NotificationPreferenceFactory,
    UserFactory,
    ZoneFactory,
)


@pytest.fixture(autouse=True)
def _restore_stub_provider():
    original = get_provider()
    yield
    register_provider(original)


def _auth(user):
    token, _ = issue_token(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _extract_code(text_body: str) -> str:
    return "".join(
        c for c in text_body.split("verification code is")[1].split(".")[0]
        if c.isdigit()
    )


# =========================================================================
# Signup verification email
# =========================================================================


@pytest.mark.django_db
def test_signup_sends_verification_email(client):
    provider = CapturingProvider()
    register_provider(provider)

    r = client.post(
        "/api/auth/signup",
        data={
            "email": "newuser@example.com",
            "password": "Str0ngPass!2026",
            "phone_number": "+2348011111111",
            "full_name": "New User",
        },
        content_type="application/json",
    )
    assert r.status_code == 201
    assert len(provider.email_calls) == 1
    to, _, _, text_body, _ = provider.email_calls[0]
    assert to == "newuser@example.com"
    assert "verification code" in text_body.lower()
    assert provider.sms_calls == []
    # OTP row created
    assert OTPCode.objects.filter(email="newuser@example.com").count() == 1
    # User exists but is unverified
    user = User.objects.get(email="newuser@example.com")
    assert user.email_verified_at is None


@pytest.mark.django_db
def test_signup_commits_user_when_email_fails(client):
    """Atomic-with-raise: user + OTP committed, 502 raised outside the block,
    retry with the same email re-arms the account."""
    provider = CapturingProvider(email_raises=RuntimeError("resend down"))
    register_provider(provider)

    r = client.post(
        "/api/auth/signup",
        data={
            "email": "newuser@example.com",
            "password": "Str0ngPass!2026",
            "phone_number": "+2348011111111",
            "full_name": "New User",
        },
        content_type="application/json",
    )
    assert r.status_code == 502

    user = User.objects.get(email="newuser@example.com")
    assert user.email_verified_at is None
    # OTP row was committed alongside the user (retry resends a fresh code)
    assert OTPCode.objects.filter(email="newuser@example.com").count() == 1


# =========================================================================
# Order placed (wallet path, via API)
# =========================================================================


@pytest.mark.django_db
def test_place_wallet_order_fires_notification(
    client, django_capture_on_commit_callbacks
):
    provider = CapturingProvider()
    register_provider(provider)

    user = UserFactory(
        role="customer", phone_number="+2348011111111",
        email="tunde@example.com",
    )
    NotificationPreferenceFactory(
        user=user, sms_enabled=True, email_enabled=True,
    )
    grant_cash(user, 1_000_000, source_ref="paystack:setup")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=200_000)

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            "/api/orders",
            data={
                "idempotency_key": "hook-test-1",
                "address_id": address.id,
                "meal_window": "lunch",
                "delivery_method": "self_pickup",
                "payment_method": "wallet",
                "lines": [
                    {"menu_item_id": item.id, "quantity": 1, "addons": []}
                ],
            },
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 201

    notif = Notification.objects.filter(
        user=user, kind=NotificationKind.ORDER_PLACED
    ).first()
    assert notif is not None
    assert "MG-" in notif.body
    # SMS globally disabled by product decision → 0 SMS
    assert len(provider.sms_calls) == 0
    # Email is the sole out-of-app channel
    assert len(provider.email_calls) == 1
    _, _, _, _, from_email = provider.email_calls[0]
    assert from_email == "kitchen@marrigold.com.ng"


@pytest.mark.django_db
def test_place_wallet_order_sends_email_not_sms(
    client, django_capture_on_commit_callbacks
):
    """SMS routing is off globally; email fires regardless of sms_enabled pref."""
    provider = CapturingProvider()
    register_provider(provider)

    user = UserFactory(
        role="customer", phone_number="+2348011111111",
        email="tunde@example.com",
    )
    NotificationPreferenceFactory(
        user=user, sms_enabled=False, email_enabled=True,
    )
    grant_cash(user, 1_000_000, source_ref="paystack:setup")
    address = AddressFactory(user=user, kind="off_campus", street="12 Road")
    item = MenuItemFactory(base_price_kobo=200_000)

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            "/api/orders",
            data={
                "idempotency_key": "hook-test-2",
                "address_id": address.id,
                "meal_window": "lunch",
                "delivery_method": "self_pickup",
                "payment_method": "wallet",
                "lines": [
                    {"menu_item_id": item.id, "quantity": 1, "addons": []}
                ],
            },
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 201

    notif = Notification.objects.get(
        user=user, kind=NotificationKind.ORDER_PLACED
    )
    assert notif.sms_status == "skipped"
    assert notif.email_status == "sent"
    assert provider.sms_calls == []
    assert len(provider.email_calls) == 1


# =========================================================================
# Batch lifecycle
# =========================================================================


def _make_batch_of_three(zone):
    """Helper: 3 customers, each with one campus_batch order in the same zone."""
    users = []
    orders = []
    item = MenuItemFactory(base_price_kobo=100_000)
    for i in range(3):
        u = UserFactory(
            role="customer",
            phone_number=f"+2348022{i:06d}",
            email=f"c{i}@example.com",
        )
        NotificationPreferenceFactory(
            user=u, sms_enabled=True, email_enabled=True,
        )
        grant_cash(u, 1_000_000, source_ref=f"p:{u.id}")
        addr = AddressFactory(user=u, kind="campus", zone=zone)
        order = place_order(
            user=u,
            address_id=addr.id,
            meal_window="lunch",
            delivery_method="campus_batch",
            lines_data=[{"menu_item_id": item.id, "quantity": 1, "addons": []}],
            idempotency_key=f"batch-order-{i}",
            payment_method="wallet",
        )
        users.append(u)
        orders.append(order)
    return users, orders


@pytest.mark.django_db
def test_start_batch_fires_notifications_for_all_orders(
    client, django_capture_on_commit_callbacks
):
    provider = CapturingProvider()
    register_provider(provider)

    zone = ZoneFactory(cutoff_lunch=time(23, 59), fee_kobo=0)
    users, orders = _make_batch_of_three(zone)

    kitchen = UserFactory(role="kitchen")

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            f"/api/kitchen/batches/{orders[0].batch_id}/started",
            **_auth(kitchen),
        )
    assert r.status_code == 200

    for u in users:
        assert Notification.objects.filter(
            user=u, kind=NotificationKind.ORDER_PREPARING
        ).exists()
    # ORDER_PREPARING routing has sms=False → no SMS fired, in-app only
    assert len(provider.sms_calls) == 0


@pytest.mark.django_db
def test_mark_ready_fires_notifications(
    client, django_capture_on_commit_callbacks
):
    provider = CapturingProvider()
    register_provider(provider)

    zone = ZoneFactory(cutoff_lunch=time(23, 59), fee_kobo=0)
    users, orders = _make_batch_of_three(zone)
    kitchen = UserFactory(role="kitchen")

    with django_capture_on_commit_callbacks(execute=True):
        client.post(
            f"/api/kitchen/batches/{orders[0].batch_id}/started",
            **_auth(kitchen),
        )
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            f"/api/kitchen/batches/{orders[0].batch_id}/ready",
            **_auth(kitchen),
        )
    assert r.status_code == 200

    for u in users:
        assert Notification.objects.filter(
            user=u, kind=NotificationKind.ORDER_READY
        ).exists()
    # ORDER_READY routing has sms=False (global disable) → 0 SMS
    assert len(provider.sms_calls) == 0
    # Email fires for all 3 users (email routing True on ORDER_READY)
    assert len(provider.email_calls) == 3


# =========================================================================
# Cancellation
# =========================================================================


@pytest.mark.django_db
def test_cancel_placed_order_fires_notification(
    client, django_capture_on_commit_callbacks
):
    provider = CapturingProvider()
    register_provider(provider)

    user = UserFactory(
        role="customer", phone_number="+2348011111111",
        email="t@example.com",
    )
    NotificationPreferenceFactory(user=user, sms_enabled=True)
    grant_cash(user, 1_000_000, source_ref="p:setup")
    address = AddressFactory(user=user, kind="off_campus", street="X")
    item = MenuItemFactory(base_price_kobo=200_000)

    with django_capture_on_commit_callbacks(execute=True):
        order = place_order(
            user=user,
            address_id=address.id,
            meal_window="lunch",
            delivery_method="self_pickup",
            lines_data=[{"menu_item_id": item.id, "quantity": 1, "addons": []}],
            idempotency_key="cancel-test",
            payment_method="wallet",
        )

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            f"/api/orders/{order.public_id}/cancel",
            data={"reason": "changed mind"},
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 200

    assert Notification.objects.filter(
        user=user, kind=NotificationKind.ORDER_CANCELLED
    ).exists()


@pytest.mark.django_db
def test_cancel_draft_order_does_not_fire_notification(
    client, django_capture_on_commit_callbacks
):
    """Draft cancellation is a same-session undo — no notification."""
    from django.test import override_settings
    from unittest.mock import patch
    from tests.factories import FakePaystackClient

    user = UserFactory(
        role="customer", phone_number="+2348011111111",
        email="t@example.com",
    )
    NotificationPreferenceFactory(user=user, sms_enabled=True)
    address = AddressFactory(user=user, kind="off_campus", street="X")
    item = MenuItemFactory(base_price_kobo=250_000)

    with override_settings(
        PAYSTACK_SECRET_KEY="sk_test_hook_test_32_chars_min_xyz!"
    ), patch(
        "apps.orders.services.place_order.PaystackClient",
        FakePaystackClient,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            order = place_order(
                user=user,
                address_id=address.id,
                meal_window="lunch",
                delivery_method="self_pickup",
                lines_data=[
                    {"menu_item_id": item.id, "quantity": 1, "addons": []}
                ],
                idempotency_key="draft-cancel-test",
                payment_method="direct_paystack",
            )

    # No order_placed notification fired (draft)
    assert not Notification.objects.filter(
        user=user, kind=NotificationKind.ORDER_PLACED
    ).exists()

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            f"/api/orders/{order.public_id}/cancel",
            data={},
            content_type="application/json",
            **_auth(user),
        )
    assert r.status_code == 200

    # No order_cancelled notification either (draft branch)
    assert not Notification.objects.filter(
        user=user, kind=NotificationKind.ORDER_CANCELLED
    ).exists()


# =========================================================================
# Withdrawal webhooks
# =========================================================================


@pytest.mark.django_db
def test_webhook_transfer_success_fires_notification(
    client, django_capture_on_commit_callbacks
):
    from django.test import override_settings
    from tests.factories import WithdrawalFactory, make_paystack_webhook_payload
    from apps.core.enums import WithdrawalState

    provider = CapturingProvider()
    register_provider(provider)

    user = UserFactory(
        role="customer", phone_number="+2348011111111",
        email="t@example.com",
    )
    NotificationPreferenceFactory(
        user=user, sms_enabled=True, email_enabled=True,
    )
    grant_cash(user, 500_000, source_ref="p:setup")

    WithdrawalFactory(
        wallet=user.coin_wallet,
        amount_kobo=100_000,
        state=WithdrawalState.PENDING,
        processor="PaystackProcessor",
        external_ref="TRF_hook_test_1",
    )

    secret = "sk_test_webhook_32_chars_min_xyz_!"
    body, sig = make_paystack_webhook_payload(
        "transfer.success",
        {"transfer_code": "TRF_hook_test_1"},
        secret=secret,
    )

    with override_settings(PAYSTACK_SECRET_KEY=secret):
        with django_capture_on_commit_callbacks(execute=True):
            r = client.post(
                "/api/webhooks/paystack",
                data=body,
                content_type="application/json",
                HTTP_X_PAYSTACK_SIGNATURE=sig,
            )
    assert r.status_code == 200

    notif = Notification.objects.filter(
        user=user, kind=NotificationKind.WITHDRAWAL_SUCCEEDED
    ).first()
    assert notif is not None
    assert "₦1,000" in notif.body
    # Email fired (money kind → noreply@ sender)
    assert len(provider.email_calls) == 1
    assert provider.sms_calls == []


@pytest.mark.django_db
def test_webhook_transfer_failed_fires_notification(
    client, django_capture_on_commit_callbacks
):
    from django.test import override_settings
    from tests.factories import WithdrawalFactory, make_paystack_webhook_payload
    from apps.chopsmart.services.coins import _debit_cash_lots
    from apps.core.enums import WithdrawalState
    from django.db import transaction as _tx

    provider = CapturingProvider()
    register_provider(provider)

    user = UserFactory(
        role="customer", phone_number="+2348011111111",
        email="t@example.com",
    )
    NotificationPreferenceFactory(
        user=user, sms_enabled=True, email_enabled=True,
    )
    grant_cash(user, 500_000, source_ref="p:setup")

    withdrawal = WithdrawalFactory(
        wallet=user.coin_wallet,
        amount_kobo=100_000,
        state=WithdrawalState.PENDING,
        processor="PaystackProcessor",
        external_ref="TRF_hook_fail_1",
    )
    # Debit as if phase 1 completed
    with _tx.atomic():
        w = user.coin_wallet
        w.refresh_from_db()
        _debit_cash_lots(w, 100_000, ref_id=str(withdrawal.pk))
        w.save(update_fields=["cash_balance_kobo", "updated_at"])

    secret = "sk_test_webhook_32_chars_min_xyz_!"
    body, sig = make_paystack_webhook_payload(
        "transfer.failed",
        {"transfer_code": "TRF_hook_fail_1"},
        secret=secret,
    )

    with override_settings(PAYSTACK_SECRET_KEY=secret):
        with django_capture_on_commit_callbacks(execute=True):
            r = client.post(
                "/api/webhooks/paystack",
                data=body,
                content_type="application/json",
                HTTP_X_PAYSTACK_SIGNATURE=sig,
            )
    assert r.status_code == 200

    notif = Notification.objects.filter(
        user=user, kind=NotificationKind.WITHDRAWAL_FAILED
    ).first()
    assert notif is not None
    # SMS globally disabled → email fires instead
    assert len(provider.sms_calls) == 0
    assert len(provider.email_calls) == 1