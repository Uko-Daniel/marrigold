"""Order lifecycle (MarriGold-specific)."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.chopsmart.models import (
    Batch,
    Delivery,
    MenuItem,
    Promo,
    PromoRedemption,
)
from apps.core.enums import (
    DeliveryMethod,
    MealWindow,
    OrderSource,
    OrderState,
    PaymentMethod,
    PricingBasis,
)


class Order(models.Model):
    """One customer order.

    MarriGold orders (default): `customer` and `address` are non-null,
    `source="marrigold"`, `external_ref=""`.

    Chowdeck orders: `customer` and `address` are null, `source="chowdeck"`,
    `external_ref` holds Chowdeck's `ORDER_REF`. Customer name/phone and
    address live in `external_payload` (raw webhook JSON).
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="orders",
        null=True,
        blank=True,
        help_text=(
            "Null for marketplace orders (Chowdeck) — the customer is not "
            "a MarriGold user. Customer contact lives in `external_payload`."
        ),
    )
    address = models.ForeignKey(
        "users.Address",
        on_delete=models.PROTECT,
        related_name="orders",
        null=True,
        blank=True,
        help_text=(
            "Null for marketplace orders — delivery is managed by the "
            "marketplace (e.g. Chowdeck riders)."
        ),
    )
    zone = models.ForeignKey(
        "zones.Zone",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="orders",
        help_text="Set for campus_batch orders. Null otherwise.",
    )
    batch = models.ForeignKey(
        Batch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders",
    )
    delivery = models.OneToOneField(
        Delivery,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order",
    )
    promo = models.ForeignKey(
        Promo,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="orders",
    )
    promo_redemption = models.OneToOneField(
        PromoRedemption,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order",
    )

    # --- 8.3: external order source ---
    source = models.CharField(
        max_length=16,
        choices=OrderSource.choices,
        default=OrderSource.MARRIGOLD,
        db_index=True,
        help_text=(
            "Order origin. `marrigold` = native order with a MarriGold "
            "customer. `chowdeck` = marketplace order ingested via webhook."
        ),
    )
    external_ref = models.CharField(
        max_length=80,
        blank=True,
        default="",
        db_index=True,
        help_text=(
            "External order reference (e.g. Chowdeck ORDER_REF). "
            "Blank for native MarriGold orders."
        ),
    )
    external_payload = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Raw webhook payload or API snapshot from the external source. "
            "Empty for native orders."
        ),
    )

    delivery_method = models.CharField(
        max_length=20, choices=DeliveryMethod.choices, db_index=True
    )
    meal_window = models.CharField(max_length=16, choices=MealWindow.choices)
    state = models.CharField(
        max_length=16, choices=OrderState.choices,
        default=OrderState.DRAFT, db_index=True,
    )

    idempotency_key = models.CharField(max_length=64, db_index=True)
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.WALLET,
        db_index=True,
    )

    subtotal_kobo = models.PositiveIntegerField(default=0)
    delivery_fee_kobo = models.PositiveIntegerField(default=0)
    discount_kobo = models.PositiveIntegerField(default=0)
    total_kobo = models.PositiveIntegerField(default=0)
    pricing_basis = models.CharField(
        max_length=8,
        choices=PricingBasis.choices,
        default=PricingBasis.COIN,
        db_index=True,
        help_text=(
            "coin = wallet-paid, total_kobo is the in-store value. "
            "card = Paystack-paid, total_kobo is the charge; "
            "instore_value_kobo + smart_discount_kobo capture the breakdown."
        ),
    )
    instore_value_kobo = models.PositiveIntegerField(
        default=0,
        help_text="In-store value after promo, before markup or Smart Discount.",
    )
    smart_discount_kobo = models.PositiveIntegerField(
        default=0,
        help_text="Amount saved vs listed (card orders only). Zero for coin.",
    )

    promo_code_snapshot = models.CharField(max_length=40, blank=True, default="")
    notes = models.TextField(blank=True, default="")

    placed_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.CharField(max_length=200, blank=True, default="")

    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Native orders: unique idempotency_key per customer.
            models.UniqueConstraint(
                fields=["customer", "idempotency_key"],
                condition=models.Q(customer__isnull=False),
                name="orders_unique_idempotency_per_customer",
            ),
            # External orders: unique (source, external_ref). Empty refs are
            # excluded so native orders don't collide on "".
            models.UniqueConstraint(
                fields=["source", "external_ref"],
                condition=~models.Q(external_ref=""),
                name="orders_unique_source_external_ref",
            ),
        ]
        indexes = [
            models.Index(fields=["customer", "state"]),
            models.Index(fields=["state", "created_at"]),
            models.Index(fields=["source", "state"]),
        ]

    def __str__(self) -> str:
        return f"Order {self.public_id} ({self.state})"


class OrderLine(models.Model):
    """Frozen line item in an order.

    `menu_item` is null for external-source orders — the marketplace item
    has no MarriGold MenuItem. Name, unit, and price live in the snapshot
    fields (`menu_item_name_snapshot`, `portion_unit_snapshot`,
    `unit_price_kobo_snapshot`, `base_unit_price_kobo_snapshot`).
    """

    order = models.ForeignKey(
        Order, on_delete=models.CASCADE, related_name="lines"
    )
    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="order_lines",
        help_text=(
            "Null for external-source order lines (marketplace items have "
            "no MarriGold MenuItem). Snapshot fields carry the real data."
        ),
    )
    menu_item_name_snapshot = models.CharField(max_length=80)
    portion_unit_snapshot = models.CharField(max_length=20)
    quantity = models.PositiveSmallIntegerField()
    unit_price_kobo_snapshot = models.PositiveIntegerField()
    base_unit_price_kobo_snapshot = models.PositiveIntegerField(
        default=0,
        help_text=(
            "In-store price per unit. Equals unit_price_kobo_snapshot for "
            "coin orders; on card orders, unit_price is the marked-up price."
        ),
    )
    pack = models.ForeignKey(
        "chopsmart.Pack",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="order_lines",
        help_text="Container/pack used for this line. Null = no pack.",
    )
    pack_price_kobo_snapshot = models.PositiveIntegerField(
        default=0,
        help_text="Pack price on this line's pricing basis. Zero if no pack.",
    )
    line_total_kobo = models.PositiveIntegerField()

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="orders_line_quantity_positive",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.menu_item_name_snapshot} x{self.quantity} "
            f"({self.unit_price_kobo_snapshot} kobo)"
        )


class OrderLineAddon(models.Model):
    """An optional addon attached to a specific OrderLine."""

    order_line = models.ForeignKey(
        OrderLine, on_delete=models.CASCADE, related_name="addons"
    )
    addon_item = models.ForeignKey(
        MenuItem, on_delete=models.PROTECT, related_name="order_addon_lines"
    )
    addon_name_snapshot = models.CharField(max_length=80)
    quantity = models.PositiveSmallIntegerField()
    unit_price_kobo_snapshot = models.PositiveIntegerField()
    line_total_kobo = models.PositiveIntegerField()

    class Meta:
        ordering = ["order_line", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["order_line", "addon_item"],
                name="orders_addon_unique_item_per_line",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="orders_addon_quantity_positive",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.addon_name_snapshot} x{self.quantity} "
            f"({self.unit_price_kobo_snapshot} kobo)"
        )