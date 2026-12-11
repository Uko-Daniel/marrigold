"""Factories for every model in the project.

Rule: UserFactory always routes through ``create_user()``
(see Bible §2.6 invariant #1 — never ``.objects.create()`` for User).
"""
from __future__ import annotations

import factory
import json
from unittest.mock import MagicMock
from django.contrib.auth import get_user_model

from django.utils import timezone
from apps.core.enums import (
    BaseUnit,
    CoinKind,
    CoinSourceKind,
    CoinTransactionKind,
    PromoKind,
    ReservationState,
    RiderKind,
    RiderVehicle,
    StockReason,
)

from apps.chopsmart.models import (
    Batch,
    CoinLot,
    CoinReservation,
    CoinTransaction,
    CoinWallet,
    Delivery,
    Ingredient,
    MealPlan,
    MealPlanConfig,
    MealVote,
    MenuItem,
    MenuItemAvailability,
    MenuItemComboItem,
    Pack,
    Payment,
    PlanMeal,
    Promo,
    PromoRedemption,
    Recipe,
    RecipeLine,
    Rider,
    StockMovement,
    Withdrawal,
)

from apps.orders.models import Order, OrderLine, OrderLineAddon

from apps.core.enums import BaseUnit, StockReason
from apps.users.models import Address
from apps.zones.models import Zone

from apps.core.enums import NotificationKind
from apps.notifications.models import Notification, NotificationPreference
from apps.notifications.services.providers import NotificationProvider

User = get_user_model()


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = User

    email = factory.Sequence(lambda n: f"user{n}@example.test")
    phone_number = factory.Sequence(lambda n: f"+23481{n:08d}")
    full_name = factory.Faker("name")
    role = "customer"
    # Default to verified. Tests that exercise the unverified path use
    # UnverifiedUserFactory below.
    email_verified_at = factory.LazyFunction(timezone.now)

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        return model_class._default_manager.create_user(*args, **kwargs)


class UnverifiedUserFactory(UserFactory):
    email_verified_at = None


class ZoneFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Zone

    name = factory.Sequence(lambda n: f"Hostel {n}")
    fee_kobo = 5000


class AddressFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Address

    user = factory.SubFactory(UserFactory)
    label = "Home"
    kind = "campus"
    zone = factory.SubFactory(ZoneFactory)


class IngredientFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Ingredient

    name = factory.Sequence(lambda n: f"Ingredient {n}")
    base_unit = BaseUnit.GRAM
    current_stock_qty = 0
    par_level_qty = 0
    unit_cost_kobo = 100


class StockMovementFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = StockMovement

    ingredient = factory.SubFactory(IngredientFactory)
    delta_qty = 100
    reason = StockReason.DELIVERY
    
class PackFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Pack

    name = factory.Sequence(lambda n: f"Pack {n}")
    price_kobo = 10000  # ₦100 default
    is_active = True
    
class MenuItemFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = MenuItem

    name = factory.Sequence(lambda n: f"Dish {n}")
    category = "rice"
    base_price_kobo = 250000
    portion_unit = "spoon"
    meal_windows = factory.LazyFunction(lambda: ["lunch", "dinner"])


class RecipeFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Recipe

    menu_item = factory.SubFactory(MenuItemFactory)
    notes = ""


class RecipeLineFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = RecipeLine

    recipe = factory.SubFactory(RecipeFactory)
    ingredient = factory.SubFactory(IngredientFactory)
    qty_per_portion = 100
    
class PromoFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Promo

    code = factory.Sequence(lambda n: f"SAVE{n:02d}")
    kind = PromoKind.PERCENTAGE
    value = 10
    min_order_kobo = 100000
    max_uses_per_user = 1
    is_active = True


class PromoRedemptionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = PromoRedemption

    promo = factory.SubFactory(PromoFactory)
    user = factory.SubFactory(UserFactory)
    discount_kobo = 5000


class RiderFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Rider

    full_name = factory.Sequence(lambda n: f"Rider {n}")
    phone_number = factory.Sequence(lambda n: f"+23490{n:08d}")
    kind = RiderKind.IN_HOUSE
    vehicle = RiderVehicle.BIKE
    
class OrderFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Order

    customer = factory.SubFactory(UserFactory)
    address = factory.LazyAttribute(lambda o: AddressFactory(user=o.customer))
    delivery_method = "self_pickup"
    meal_window = "lunch"
    state = "draft"
    idempotency_key = factory.Sequence(lambda n: f"idem-{n}")
    
class ChowdeckOrderFactory(factory.django.DjangoModelFactory):
    """Chowdeck-sourced order — no MarriGold customer, external ref."""

    class Meta:
        model = Order

    customer = None
    address = None
    zone = None
    batch = None
    source = "chowdeck"
    external_ref = factory.Sequence(lambda n: f"ORD-TEST-{n}")
    external_payload = factory.LazyFunction(dict)
    delivery_method = "chowdeck"
    meal_window = "lunch"
    state = "placed"
    idempotency_key = factory.LazyAttribute(
        lambda o: f"chowdeck:{o.external_ref}"
    )
    payment_method = "chowdeck"
    pricing_basis = "coin"
    subtotal_kobo = 200_000
    delivery_fee_kobo = 50_000
    total_kobo = 250_000
    instore_value_kobo = 250_000
    smart_discount_kobo = 0
    placed_at = factory.LazyFunction(timezone.now)


class OrderLineFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = OrderLine

    order = factory.SubFactory(OrderFactory)
    menu_item = factory.SubFactory(MenuItemFactory)
    menu_item_name_snapshot = factory.LazyAttribute(lambda o: o.menu_item.name)
    portion_unit_snapshot = factory.LazyAttribute(lambda o: o.menu_item.portion_unit)
    quantity = 2
    unit_price_kobo_snapshot = factory.LazyAttribute(
        lambda o: o.menu_item.base_price_kobo
    )
    base_unit_price_kobo_snapshot = factory.LazyAttribute(
        lambda o: o.menu_item.base_price_kobo
    )
    pack = None
    pack_price_kobo_snapshot = 0
    line_total_kobo = factory.LazyAttribute(
        lambda o: o.quantity * o.menu_item.base_price_kobo
    )


class BatchFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Batch

    zone = factory.SubFactory(ZoneFactory)
    meal_window = "lunch"
    cutoff_date = factory.LazyFunction(timezone.localdate)
    state = "pending"


class DeliveryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Delivery

    state = "unassigned"
    fee_kobo = 5000
    
class MenuItemAvailabilityFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = MenuItemAvailability

    menu_item = factory.SubFactory(MenuItemFactory)
    date = factory.LazyFunction(timezone.localdate)
    meal_window = "lunch"
    state = "available"
    
class CoinWalletFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CoinWallet

    user = factory.SubFactory(UserFactory)


class CoinLotFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CoinLot

    wallet = factory.SubFactory(CoinWalletFactory)
    kind = CoinKind.CASH
    source_kind = CoinSourceKind.TOPUP
    granted_kobo = 10000
    remaining_kobo = 10000
    expires_at = None


class CoinTransactionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CoinTransaction

    wallet = factory.SubFactory(CoinWalletFactory)
    lot = factory.SubFactory(CoinLotFactory)
    kind = CoinTransactionKind.GRANT
    delta_kobo = 10000
    wallet_balance_after_kobo = 10000
    ref_type = "manual"


class CoinReservationFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CoinReservation

    wallet = factory.SubFactory(CoinWalletFactory)
    amount_kobo = 5000
    state = ReservationState.ACTIVE
    ref = factory.Sequence(lambda n: f"res-{n}")
    expires_at = factory.LazyFunction(
        lambda: timezone.now() + timezone.timedelta(minutes=30)
    )
    
class AddonItemFactory(MenuItemFactory):
    kind = "addon"


class ComboItemFactory(MenuItemFactory):
    kind = "combo"


class MenuItemComboComponentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = MenuItemComboItem

    combo = factory.SubFactory(ComboItemFactory)
    menu_item = factory.SubFactory(MenuItemFactory)
    quantity = 1


class OrderLineAddonFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = OrderLineAddon

    order_line = factory.SubFactory(OrderLineFactory)
    addon_item = factory.SubFactory(AddonItemFactory)
    addon_name_snapshot = factory.LazyAttribute(lambda o: o.addon_item.name)
    quantity = 1
    unit_price_kobo_snapshot = factory.LazyAttribute(
        lambda o: o.addon_item.base_price_kobo
    )
    line_total_kobo = factory.LazyAttribute(
        lambda o: o.quantity * o.addon_item.base_price_kobo
    )


class MealPlanConfigFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = MealPlanConfig

    meal_window = "lunch"
    min_meals = 5
    max_meals = 25
    min_days = 5
    max_days = 30
    
import uuid as _uuid

from apps.chopsmart.services.payments import (
    PaymentProcessor,
    TransferResult,
)

class MealPlanFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = MealPlan

    customer = factory.SubFactory(UserFactory)
    plan_ref = factory.Sequence(lambda n: f"plan-ref-{n}")
    meal_window = "lunch"
    total_credits_kobo = 500_000
    credits_remaining_kobo = factory.LazyAttribute(
        lambda o: o.total_credits_kobo
    )
    starts_on = factory.LazyFunction(timezone.localdate)
    ends_on = factory.LazyAttribute(
        lambda o: o.starts_on + timezone.timedelta(days=4)
    )
    state = "active"


class PlanMealFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = PlanMeal

    plan = factory.SubFactory(MealPlanFactory)
    date = factory.LazyFunction(timezone.localdate)
    meal_window = factory.LazyAttribute(lambda o: o.plan.meal_window)
    committed_amount_kobo = factory.LazyAttribute(
        lambda o: max(1, o.plan.total_credits_kobo // 5)
    )
    state = "scheduled"


class MealVoteFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = MealVote

    user = factory.SubFactory(UserFactory)
    date = factory.LazyFunction(timezone.localdate)
    meal_window = "lunch"
    menu_item = factory.SubFactory(MenuItemFactory)


class WithdrawalFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Withdrawal

    wallet = factory.SubFactory(CoinWalletFactory)
    ref = factory.Sequence(lambda n: f"wd-ref-{n}")
    amount_kobo = 100000
    state = "pending"
    bank_account = factory.LazyFunction(
        lambda: {"recipient_code": "RCP_test_stub"}
    )
    processor = "fake"


class FakePaymentProcessor(PaymentProcessor):
    """Test helper — configurable processor.

    - status="succeeded": returns success synchronously.
    - status="pending": returns pending (async, awaiting webhook).
    - status="failed": returns failed status.
    - raises=ExceptionClass: raises immediately.

    ``external_ref`` when provided is used for every call (useful for
    asserting on a specific reference). When ``None`` (default), a fresh
    ``fake_<uuid>`` is generated per ``create_transfer`` call — this matches
    real processor behavior and avoids collisions on the
    ``(processor, external_ref)`` unique constraint.
    """

    def __init__(
        self,
        status: str = "succeeded",
        external_ref: str | None = None,
        raises: Exception | None = None,
    ) -> None:
        self.status = status
        self._fixed_external_ref = external_ref  # None = generate per call
        self.raises = raises
        self.calls: list[dict] = []

    def create_transfer(self, user, amount_kobo, bank_account):
        self.calls.append(
            {
                "user_id": user.pk,
                "amount_kobo": amount_kobo,
                "bank_account": bank_account,
            }
        )
        if self.raises is not None:
            raise self.raises
        ref = self._fixed_external_ref or f"fake_{_uuid.uuid4().hex[:12]}"
        return TransferResult(external_ref=ref, status=self.status)
    
class PaymentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Payment

    customer = factory.SubFactory(UserFactory)
    reference = factory.Sequence(lambda n: f"mg_test_{n}")
    amount_kobo = 100000
    credit_kobo = 0
    state = "initiated"
    purpose = "topup"
    processor = "fake"
    authorization_url = "https://fake.paystack.test/checkout"
    access_code = "fake_access_code"


class FakePaystackClient:
    """Test double for PaystackClient.

    Class-level config lets tests swap in failure modes without
    re-instantiation.
    """

    init_response: dict = {
        "authorization_url": "https://checkout.paystack.test/abc",
        "access_code": "fake_access_abc",
        "reference": None,  # filled in per-call
    }
    init_raises: Exception | None = None
    verify_response: dict = {}

    def __init__(self, secret_key=None):
        pass

    def initialize_transaction(
        self,
        *,
        email,
        amount_kobo,
        reference=None,
        callback_url="",
        metadata=None,
        channels=None,
    ):
        if self.init_raises is not None:
            raise self.init_raises
        response = dict(self.init_response)
        response["reference"] = reference or "mg_fake_ref"
        return response

    def verify_transaction(self, reference):
        return dict(self.verify_response)


def make_paystack_webhook_payload(
    event: str, data: dict, *, secret: str = "sk_test_fake"
) -> tuple[bytes, str]:
    """Return ``(raw_body_bytes, signature_hex)`` for a webhook test.

    Signature uses HMAC SHA512 over the JSON-serialized body using the
    given secret. Test passes the same secret to Django settings via
    ``override_settings``.
    """
    import hashlib
    import hmac

    body_bytes = json.dumps({"event": event, "data": data}).encode("utf-8")
    signature = hmac.new(
        secret.encode("utf-8"), body_bytes, hashlib.sha512
    ).hexdigest()
    return body_bytes, signature

class NotificationPreferenceFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = NotificationPreference

    user = factory.SubFactory(UserFactory)
    in_app_enabled = True
    email_enabled = True
    sms_enabled = False
    whatsapp_enabled = False
    marketing_email_enabled = False


class NotificationFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Notification

    user = factory.SubFactory(UserFactory)
    kind = NotificationKind.ORDER_PLACED
    title = "Order placed"
    body = "Your order has been placed."
    payload = factory.LazyFunction(dict)
    link = ""


class CapturingProvider(NotificationProvider):
    """Test provider — records calls, optionally raises.

    Use:
        provider = CapturingProvider()
        register_provider(provider)
        ... code under test ...
        assert len(provider.sms_calls) == 1
    """

    def __init__(
        self,
        sms_raises: Exception | None = None,
        email_raises: Exception | None = None,
        whatsapp_raises: Exception | None = None,
    ) -> None:
        self.sms_calls: list[tuple[str, str]] = []
        self.email_calls: list[tuple[str, str, str, str, str | None]] = []
        self.whatsapp_calls: list[tuple[str, str]] = []
        self.sms_raises = sms_raises
        self.email_raises = email_raises
        self.whatsapp_raises = whatsapp_raises

    def send_sms(self, phone: str, message: str) -> None:
        if self.sms_raises is not None:
            raise self.sms_raises
        self.sms_calls.append((phone, message))

    def send_email(
        self,
        to: str,
        subject: str,
        *,
        html: str,
        text: str,
        from_email: str | None = None,
    ) -> None:
        if self.email_raises is not None:
            raise self.email_raises
        self.email_calls.append((to, subject, html, text, from_email))

    def send_whatsapp(self, phone: str, message: str) -> None:
        if self.whatsapp_raises is not None:
            raise self.whatsapp_raises
        self.whatsapp_calls.append((phone, message))