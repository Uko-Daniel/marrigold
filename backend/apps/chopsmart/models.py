"""Chopsmart models — the sellable kitchen plugin.

Plugin rules in force:
- Never `from apps.users import User`; use `settings.AUTH_USER_MODEL`.
- Never `user.role == "kitchen"`; use permissions.
- No MarriGold-specific branding in this file.

Stage 3A scope: Ingredient + StockMovement only.
Recipes, batches, riders, meal plans arrive in later sub-batches.
"""
from __future__ import annotations
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

from apps.core.enums import (
    BaseUnit,
    BatchState,
    CoinKind,
    CoinSourceKind,
    CoinTransactionKind,
    DeliveryState,
    MealWindow,
    MenuAvailabilityState,
    MenuKind,
    PaymentPurpose,
    PaymentState,
    PricingBasis,
    PromoKind,
    ReservationState,
    RiderKind,
    RiderVehicle,
    StockReason,
    WithdrawalState,
    MealPlanState,
    PlanMealState,
)

class Ingredient(models.Model):
    """One raw ingredient tracked by the kitchen.

    ``base_unit`` is fixed at creation: a kitchen picks the smallest unit
    it wants to work in (g, ml, or pcs). All quantities in this row and in
    the related ``StockMovement`` rows are integers in that unit. No floats,
    no decimals, no cross-unit conversion.

    ``current_stock_qty`` is denormalized for fast reads. ``StockMovement``
    is the append-only source of truth; the inventory service reconciles.
    """

    name = models.CharField(max_length=80, unique=True)
    base_unit = models.CharField(max_length=8, choices=BaseUnit.choices)
    current_stock_qty = models.PositiveIntegerField(default=0)
    par_level_qty = models.PositiveIntegerField(
        default=0,
        help_text="Reorder when current_stock_qty falls below this level.",
    )
    unit_cost_kobo = models.PositiveIntegerField(
        default=0,
        help_text="Cost per one base_unit, in kobo.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.base_unit})"


class StockMovement(models.Model):
    """Append-only log of every change to an ingredient's stock.

    Sign convention enforced by a DB check constraint:
    - ``delivery``   → delta_qty > 0 (stock arrived)
    - ``consumed``   → delta_qty < 0 (used in cooking)
    - ``losses``     → delta_qty < 0 (spoiled, dropped, stolen, etc.)
    - ``adjustment`` → delta_qty may be + or - (stock-take correction)

    Rows are never updated or deleted. Corrections are new rows.
    ``batch_id`` / ``order_id`` back-references are added in Stage 3D
    once Order and Batch exist. For now, freeform ``notes`` carries context.
    """

    ingredient = models.ForeignKey(
        Ingredient, on_delete=models.PROTECT, related_name="movements"
    )
    delta_qty = models.IntegerField(
        help_text="Signed quantity in ingredient.base_unit."
    )
    reason = models.CharField(max_length=16, choices=StockReason.choices)
    notes = models.CharField(max_length=200, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(reason="delivery", delta_qty__gt=0)
                    | models.Q(reason__in=["consumed", "losses"], delta_qty__lt=0)
                    | models.Q(reason="adjustment", delta_qty__gt=0)
                    | models.Q(reason="adjustment", delta_qty__lt=0)
                ),
                name="chopsmart_stock_movement_sign_matches_reason",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.ingredient.name} {self.delta_qty:+d} {self.reason}"
    
    
class Pack(models.Model):
    """A food container: plate, pack, foil, or nylon.

    Packs are optional. Not every menu item needs one (ice cream goes
    straight into a nylon). ``MenuItem.default_pack`` declares the default
    for items that do.

    On card-basis orders, ``price_kobo`` is marked up like every other
    priced line — the customer pays for the container either way, but
    the markup applies consistently.
    """

    name = models.CharField(max_length=60, unique=True)
    price_kobo = models.PositiveIntegerField(
        help_text="Base price of the pack, in kobo. Markup applies on card."
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["price_kobo", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.price_kobo} kobo)"
    
class MenuItem(models.Model):
    """A dish the kitchen sells.

    Lives in chopsmart (not a separate menu app) so that the plugin
    ships the whole kitchen-and-menu engine to any restaurant.
    """

    name = models.CharField(max_length=80)
    kind = models.CharField(
        max_length=8,
        choices=MenuKind.choices,
        default=MenuKind.BASE,
        db_index=True,
        help_text="base = per-portion, addon = optional side, combo = fixed bundle.",
    )
    slug = models.SlugField(max_length=80, unique=True, blank=True)
    description = models.TextField(blank=True, default="")
    category = models.CharField(
        max_length=40,
        help_text="Freeform: e.g. 'rice', 'protein', 'veg', 'drink', 'pastry'.",
    )
    base_price_kobo = models.PositiveIntegerField(
        help_text="Customer-facing price in kobo. 1 coin = 100 kobo."
    )
    portion_unit = models.CharField(
        max_length=20,
        default="spoon",
        help_text="Selling unit: e.g. 'spoon', 'cup', 'plate', 'piece'.",
    )
    portion_size_grams = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Finished weight per portion, in grams (optional).",
    )
    default_pack = models.ForeignKey(
        Pack,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="default_for_items",
        help_text=(
            "Default pack for this item. Null = no pack needed "
            "(e.g. ice cream served in a nylon)."
        ),
    )
    prep_time_minutes = models.PositiveSmallIntegerField(default=0)
    meal_windows = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Subset of ['breakfast', 'lunch', 'dinner']. "
            "Empty list means 'available in any window' (opt-in filter)."
        ),
    )
    is_available = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False)
    display_order = models.IntegerField(default=0)
    photo_url = models.URLField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["display_order", "name"]
        indexes = [
            models.Index(fields=["category", "is_available"]),
        ]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name)[:60] or "item"
            slug = base
            n = 2
            while MenuItem.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{n}"
                n += 1
            self.slug = slug
        super().save(*args, **kwargs)


class Recipe(models.Model):
    """One recipe per menu item. Raw quantities in RecipeLine."""

    menu_item = models.OneToOneField(
        MenuItem, on_delete=models.CASCADE, related_name="recipe"
    )
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Recipe for {self.menu_item.name}"


class RecipeLine(models.Model):
    """One ingredient line in a recipe, per one portion of the menu item.

    ``qty_per_portion`` is in the ingredient's ``base_unit`` (integer).
    No unit conversion happens here; the inventory service does the math.
    """

    recipe = models.ForeignKey(
        Recipe, on_delete=models.CASCADE, related_name="lines"
    )
    ingredient = models.ForeignKey(
        Ingredient, on_delete=models.PROTECT, related_name="recipe_lines"
    )
    qty_per_portion = models.PositiveIntegerField(
        help_text="Quantity per portion, in ingredient.base_unit."
    )

    class Meta:
        ordering = ["recipe", "ingredient__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["recipe", "ingredient"],
                name="chopsmart_recipe_line_unique_ingredient",
            ),
            models.CheckConstraint(
                condition=models.Q(qty_per_portion__gt=0),
                name="chopsmart_recipe_line_qty_positive",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.ingredient.name} x{self.qty_per_portion} "
            f"for {self.recipe.menu_item.name}"
        )
        
class Promo(models.Model):
    """A discount code.

    ``kind`` = ``percentage``: ``value`` is 1..100 (10 = 10% off).
    ``kind`` = ``fixed_kobo``: ``value`` is the discount in kobo.

    Percentage promos are capped by ``max_discount_kobo`` (nullable)
    so 20% off never explodes on a huge order.

    ``zone`` = nullable FK to ``zones.Zone``. Null = applies everywhere.
    Non-null = applies only to campus_batch orders in that zone.
    """

    code = models.CharField(max_length=40, unique=True)
    description = models.CharField(max_length=200, blank=True, default="")
    kind = models.CharField(max_length=16, choices=PromoKind.choices)
    value = models.PositiveIntegerField(
        help_text="Percentage (1..100) or fixed kobo, depending on kind."
    )
    max_discount_kobo = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Cap for percentage promos, in kobo. Null = uncapped.",
    )
    min_order_kobo = models.PositiveIntegerField(
        default=0,
        help_text="Minimum order subtotal in kobo to apply.",
    )
    max_uses = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Total uses across all users. Null = unlimited.",
    )
    max_uses_per_user = models.PositiveIntegerField(
        default=1,
        help_text="Per-user redemption limit.",
    )
    zone = models.ForeignKey(
        "zones.Zone",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="promos",
        help_text="Null = all zones. Set = only that zone's campus orders.",
    )
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_to = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["code", "is_active"]),
        ]
        constraints = [
            # Percentage promos must have value in 1..100.
            # Fixed promos are unconstrained (kobo amount, any positive int).
            models.CheckConstraint(
                condition=(
                    models.Q(kind__in=["fixed_kobo"])
                    | (
                        models.Q(kind="percentage")
                        & models.Q(value__gte=1)
                        & models.Q(value__lte=100)
                    )
                ),
                name="chopsmart_promo_percentage_value_in_range",
            ),
        ]

    def __str__(self) -> str:
        return self.code


class PromoRedemption(models.Model):
    """One use of a promo by a user.

    Enforces total/max-uses limits via service code, not DB constraints —
    the limit is per-promo, not a fixed number, so it can't be a simple
    unique constraint. The service (Stage 5) locks the promo row, counts
    redemptions, and creates this only if within limits.

    ``order`` FK is added in Stage 3D once ``Order`` exists. Until then,
    the redemptions exist but are unlinked from orders — this is fine
    because we don't have any orders yet.
    """

    promo = models.ForeignKey(
        Promo, on_delete=models.PROTECT, related_name="redemptions"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="promo_redemptions",
    )
    discount_kobo = models.PositiveIntegerField(
        help_text="Actual discount applied, in kobo."
    )
    redeemed_at = models.DateTimeField(default=timezone.now, db_index=True)
    
    order_id = models.PositiveBigIntegerField(
        null=True, blank=True, db_index=True,
        help_text="Loose reference to orders.Order.id (plugin cannot FK to host order).",
    )

    class Meta:
        ordering = ["-redeemed_at"]
        indexes = [
            models.Index(fields=["promo", "user"]),
        ]

    def __str__(self) -> str:
        return f"{self.promo.code} → {self.user_id}"


class Rider(models.Model):
    """A delivery rider.

    ``kind`` distinguishes:
    - ``in_house``      — salaried in-house rider on a bike/car.
    - ``campus_runner`` — student runner, usually walks or cycles on campus.
    - ``chowdeck_sync`` — placeholder row for a Chowdeck-synced rider;
                          real assignments go through Chowdeck's API.

    ``home_zone`` is set for campus runners tied to a specific hostel cluster.
    Nullable because in-house riders roam the city.
    """

    full_name = models.CharField(max_length=120)
    phone_number = models.CharField(max_length=20)
    kind = models.CharField(
        max_length=20, choices=RiderKind.choices, db_index=True
    )
    vehicle = models.CharField(max_length=16, choices=RiderVehicle.choices)
    home_zone = models.ForeignKey(
        "zones.Zone",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="riders",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["full_name"]
        indexes = [
            models.Index(fields=["is_active", "kind"]),
        ]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.get_kind_display()})"
    
class Batch(models.Model):
    """A cooking batch for one (zone, meal_window, cutoff_date).

    Batches exist only for campus_batch orders. Relay / in-house / self-pickup
    orders are not batched in v1.

    ``batch_totals`` is a materialized JSON cache of aggregated quantities
    per menu item, e.g. ``{"12": 45, "13": 30}`` (menu_item_id → qty).
    Populated by the Stage-5 batching service whenever orders join/leave.
    The service that rebuilds it is the single source of truth; do not
    write to this field outside that service.
    """

    zone = models.ForeignKey(
        "zones.Zone", on_delete=models.PROTECT, related_name="batches"
    )
    meal_window = models.CharField(max_length=16, choices=MealWindow.choices)
    cutoff_date = models.DateField(
        help_text="The date of the meal (Lagos local)."
    )
    state = models.CharField(
        max_length=16, choices=BatchState.choices, default=BatchState.PENDING,
        db_index=True,
    )
    batch_totals = models.JSONField(default=dict, blank=True)
    notes = models.CharField(max_length=200, blank=True, default="")

    started_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["cutoff_date", "meal_window", "zone"]
        constraints = [
            models.UniqueConstraint(
                fields=["zone", "meal_window", "cutoff_date"],
                name="chopsmart_batch_unique_per_zone_window_date",
            ),
        ]
        indexes = [
            models.Index(fields=["state", "cutoff_date"]),
        ]

    def __str__(self) -> str:
        return f"{self.zone.name} {self.meal_window} {self.cutoff_date}"


class Delivery(models.Model):
    """A delivery job for one order.

    ChopSmart is delivery-agnostic: this table is the *delivery record*,
    not the order. The linking is done from ``orders.Order.delivery``
    (reverse accessor: ``delivery.order``). ChopSmart stays portable.

    ``state`` progresses UNASSIGNED → ASSIGNED → PICKED_UP → DELIVERED.
    ``rider`` is null until assigned. ``chowdeck_external_id`` and
    ``relay_external_id`` are placeholders for integration sync (Stage 8).
    """

    rider = models.ForeignKey(
        Rider, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="deliveries",
    )
    state = models.CharField(
        max_length=16, choices=DeliveryState.choices,
        default=DeliveryState.UNASSIGNED, db_index=True,
    )
    fee_kobo = models.PositiveIntegerField(default=0)
    notes = models.CharField(max_length=200, blank=True, default="")

    assigned_at = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    chowdeck_external_id = models.CharField(max_length=80, blank=True, default="")
    relay_external_id = models.CharField(max_length=80, blank=True, default="")

    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["state", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"Delivery #{self.pk} ({self.get_state_display()})"
    
class MenuItemAvailability(models.Model):
    """Chef-controlled per-day, per-meal-window availability.

    Complements the global ``MenuItem.is_available`` flag:

    - ``MenuItem.is_available`` — owner-level "we offer this dish, period."
    - ``MenuItemAvailability``  — chef-level "today/lunch, is this on?"

    Rows are current-state, not historical: a mid-day recheck updates the
    row in place. ``set_at`` (auto_now) records the last time the chef
    touched it. If full audit history is needed later, add a separate
    history table or Django signal — do not bloat this one.

    Absence of a row for ``(menu_item, date, meal_window)`` means
    "not decided yet" — falls through to global ``is_available``.
    """

    menu_item = models.ForeignKey(
        MenuItem, on_delete=models.PROTECT, related_name="availability_overrides"
    )
    date = models.DateField(
        default=timezone.localdate,
        help_text="Lagos local date of the meal.",
    )
    meal_window = models.CharField(max_length=16, choices=MealWindow.choices)
    state = models.CharField(
        max_length=16,
        choices=MenuAvailabilityState.choices,
        default=MenuAvailabilityState.AVAILABLE,
        db_index=True,
    )
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    set_at = models.DateTimeField(auto_now=True)
    inferred_from_stock = models.BooleanField(
        default=False,
        help_text="True if the suggestion came from stock inference (not chef override).",
    )
    note = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        ordering = ["-date", "meal_window", "menu_item"]
        constraints = [
            models.UniqueConstraint(
                fields=["menu_item", "date", "meal_window"],
                name="chopsmart_availability_unique_per_item_date_window",
            ),
        ]
        indexes = [
            models.Index(fields=["date", "meal_window", "state"]),
        ]

    def __str__(self) -> str:
        return f"{self.menu_item.name} {self.date} {self.meal_window}={self.state}"
    
class CoinWallet(models.Model):
    """One wallet per user. Denormalized balances for fast reads.

    The source of truth is ``CoinLot.remaining_kobo``. The balance fields
    here are a cache, updated transactionally by the coins service. If the
    cache ever drifts from the sum of lots, the service's reconciliation
    job repairs it — this is the same pattern as Ingredient.current_stock_qty.

    ``reserved_kobo`` is the sum of ``CoinReservation.amount_kobo`` across
    active reservations. Coins are held but not spent until capture.

    ChopSmart does NOT hold or secure funds. This is a ledger model. Cash
    settlement is handled by the host restaurant's payment processor.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="coin_wallet",
    )
    cash_balance_kobo = models.PositiveBigIntegerField(default=0)
    bonus_balance_kobo = models.PositiveBigIntegerField(default=0)
    meal_plan_balance_kobo = models.PositiveBigIntegerField(default=0)
    reserved_kobo = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "coin wallet"
        verbose_name_plural = "coin wallets"

    def __str__(self) -> str:
        return f"Wallet #{self.pk} for user {self.user_id}"

    @property
    def total_balance_kobo(self) -> int:
        return (
            self.cash_balance_kobo
            + self.bonus_balance_kobo
            + self.meal_plan_balance_kobo
        )

    @property
    def available_kobo(self) -> int:
        return self.total_balance_kobo - self.reserved_kobo


class CoinLot(models.Model):
    """One batch of coins granted at a point in time.

    Lots are FIFO-by-expiry (LEFO) when draining: nearest-expiry first.
    Within the same expiry, oldest-granted first.

    ``expires_at`` rules (enforced at model level for cash only; bonus and
    meal_plan are policy-driven, validated by the service layer):

    - ``kind="cash"`` MUST have ``expires_at=None``.
    - ``kind="bonus"`` SHOULD have ``expires_at`` set (default 60 days).
    - ``kind="meal_plan"`` MUST have ``expires_at`` set (per plan term).

    On expiry, behaviour depends on kind (all handled by Stage-4 service):

    - cash → never expires
    - bonus → expires to zero (marketing credit)
    - meal_plan → auto-refunds to a new cash lot (real money returning)
    """

    wallet = models.ForeignKey(
        CoinWallet, on_delete=models.CASCADE, related_name="lots"
    )
    kind = models.CharField(max_length=16, choices=CoinKind.choices, db_index=True)
    source_kind = models.CharField(max_length=24, choices=CoinSourceKind.choices)
    source_ref = models.CharField(
        max_length=120, blank=True, default="",
        help_text="Opaque reference: e.g. 'paystack:txn_abc123', promo code, order public_id.",
    )
    granted_kobo = models.PositiveBigIntegerField()
    remaining_kobo = models.PositiveBigIntegerField()
    expires_at = models.DateTimeField(
        null=True, blank=True, db_index=True,
        help_text="Null = never expires. Set for bonus and meal_plan.",
    )
    granted_at = models.DateTimeField(default=timezone.now, db_index=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    notes = models.CharField(max_length=200, blank=True, default="")
    notifications_sent = models.JSONField(
        default=dict, blank=True,
        help_text=(
            "Tracks reminder jobs: e.g. {'d14': '2026-12-01T10:00:00Z', 'd3': ...}. "
            "Written by the expiry-reminder job so we don't double-send."
        ),
    )

    class Meta:
        ordering = ["-granted_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(remaining_kobo__lte=models.F("granted_kobo")),
                name="chopsmart_coin_lot_remaining_le_granted",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="cash", expires_at__isnull=True)
                    | ~models.Q(kind="cash")
                ),
                name="chopsmart_coin_lot_cash_never_expires",
            ),
            models.UniqueConstraint(
                fields=["wallet", "source_ref"],
                condition=~models.Q(source_ref=""),
                name="chopsmart_coin_lot_unique_source_ref_per_wallet",
            ),
        ]
        indexes = [
            models.Index(fields=["wallet", "kind", "expires_at"]),
            models.Index(fields=["wallet", "kind", "remaining_kobo"]),
        ]

    def __str__(self) -> str:
        return (
            f"Lot #{self.pk} {self.kind} {self.remaining_kobo}/{self.granted_kobo} kobo"
        )


class CoinTransaction(models.Model):
    """Append-only ledger. Every coin movement is one row, per lot touched.

    A single customer action (place order, withdraw) may produce several
    rows — one per lot drained. Use ``ref_type`` + ``ref_id`` to group.

    Sign convention on ``delta_kobo``:
    - grant, refund  → positive
    - spend, withdrawal, expire → negative
    - adjust         → either

    ``wallet_balance_after_kobo`` is the wallet's total available balance
    immediately after this row. It exists for audit — replaying all deltas
    in order should yield the current balance. If they don't match, the
    drift started at the row where they diverged.
    """

    wallet = models.ForeignKey(
        CoinWallet, on_delete=models.PROTECT, related_name="transactions"
    )
    lot = models.ForeignKey(
        CoinLot, on_delete=models.PROTECT, related_name="transactions"
    )
    kind = models.CharField(
        max_length=16, choices=CoinTransactionKind.choices, db_index=True
    )
    delta_kobo = models.BigIntegerField(
        help_text="Signed kobo delta. Positive = credit, negative = debit."
    )
    wallet_balance_after_kobo = models.PositiveBigIntegerField(
        help_text="Wallet total available (cash+bonus+meal_plan) after this row."
    )
    ref_type = models.CharField(
        max_length=24, blank=True, default="",
        help_text="Loose classifier: 'order', 'withdrawal', 'topup', 'reservation', 'manual'.",
    )
    ref_id = models.CharField(
        max_length=80, blank=True, default="",
        help_text="Opaque external reference, e.g. order public_id.",
    )
    notes = models.CharField(max_length=200, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["wallet", "kind", "created_at"]),
            models.Index(fields=["ref_type", "ref_id"]),
            models.Index(fields=["lot", "created_at"]),
        ]

    def __str__(self) -> str:
        return (
            f"Tx #{self.pk} {self.kind} {self.delta_kobo:+d} kobo "
            f"(wallet {self.wallet_id})"
        )


class CoinReservation(models.Model):
    """A temporary hold on coins for a pending action (e.g. order placement).

    Lifecycle: ACTIVE → CAPTURED (spend executed) | VOIDED (cancelled) |
    EXPIRED (no capture/void within ``expires_at``).

    Reservations are amount-only. The coins service LEFO-drains specific
    lots at capture time, not at reserve time — this is important because
    a lot might expire between reserve and capture, and the service needs
    to skip it. Reserved amount is protected from expiry via the service's
    "skip reserved coins" logic.
    """

    wallet = models.ForeignKey(
        CoinWallet, on_delete=models.CASCADE, related_name="reservations"
    )
    amount_kobo = models.PositiveBigIntegerField()
    state = models.CharField(
        max_length=16,
        choices=ReservationState.choices,
        default=ReservationState.ACTIVE,
        db_index=True,
    )
    ref = models.CharField(
        max_length=120,
        help_text="Idempotency key or order public_id — a unique external handle.",
    )
    expires_at = models.DateTimeField(db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["wallet", "ref"],
                name="chopsmart_reservation_unique_wallet_ref",
            ),
        ]
        indexes = [
            models.Index(fields=["state", "expires_at"]),
        ]

    def __str__(self) -> str:
        return f"Reservation #{self.pk} {self.amount_kobo} kobo ({self.state})"
    
class Withdrawal(models.Model):
    """A cash withdrawal from wallet to the customer's bank account.

    Two-phase flow (see ``services.coins.request_withdrawal``):
    - Phase 1 (atomic): row created with state=pending, cash lots debited,
      CoinTransactions written. Commits.
    - Phase 2 (outside atomic): processor called.
      - succeeded (sync) → state=succeeded.
      - pending (async) → stays pending; webhook resolves.
      - failed → grant_cash reversal; state=failed.

    Idempotency: ``(wallet, ref)`` unique. Same ref returns the existing
    Withdrawal regardless of state.

    ``external_ref`` is unique per (processor, external_ref) when non-empty —
    protects against duplicate webhook processing.
    """

    wallet = models.ForeignKey(
        CoinWallet, on_delete=models.PROTECT, related_name="withdrawals"
    )
    ref = models.CharField(
        max_length=64,
        help_text="Client-provided idempotency key.",
    )
    amount_kobo = models.PositiveBigIntegerField()
    state = models.CharField(
        max_length=16,
        choices=WithdrawalState.choices,
        default=WithdrawalState.PENDING,
        db_index=True,
    )
    bank_account = models.JSONField(
        help_text=(
            "Opaque to the ledger. For Paystack, at minimum "
            "{'recipient_code': 'RCP_xxx'}."
        ),
    )
    processor = models.CharField(
        max_length=20,
        help_text="Processor identifier: 'stub' | 'paystack' | 'fake'.",
    )
    external_ref = models.CharField(
        max_length=120, blank=True, default="", db_index=True,
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="withdrawals_requested",
    )
    override_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Manager who bypassed velocity limits, if any.",
    )
    failure_reason = models.CharField(max_length=200, blank=True, default="")
    requested_at = models.DateTimeField(default=timezone.now, db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["wallet", "ref"],
                name="chopsmart_withdrawal_unique_wallet_ref",
            ),
            models.UniqueConstraint(
                fields=["processor", "external_ref"],
                condition=~models.Q(external_ref=""),
                name="chopsmart_withdrawal_unique_processor_external_ref",
            ),
        ]
        indexes = [
            models.Index(fields=["state", "requested_at"]),
        ]

    def __str__(self) -> str:
        return (
            f"Withdrawal #{self.pk} {self.amount_kobo} kobo "
            f"({self.state})"
        )
    
class MenuItemComboItem(models.Model):
    """One component bundled inside a combo.

    ``combo`` must be kind=combo; ``menu_item`` must be kind in (base, addon).
    Used for customer-facing display ("Jollof + Beef + Coke combo") and
    kitchen aggregation. Not used for recipe derivation — the combo has its
    own Recipe rows.
    """

    combo = models.ForeignKey(
        MenuItem, on_delete=models.CASCADE, related_name="combo_items"
    )
    menu_item = models.ForeignKey(
        MenuItem, on_delete=models.PROTECT, related_name="in_combos"
    )
    quantity = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["combo", "menu_item"]
        constraints = [
            models.UniqueConstraint(
                fields=["combo", "menu_item"],
                name="chopsmart_combo_item_unique_item_per_combo",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="chopsmart_combo_item_quantity_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.quantity}x {self.menu_item.name} in {self.combo.name}"


class MealPlanConfig(models.Model):
    """Manager-controlled bounds per meal window. Three rows max.

    Validates meal plan purchases. A customer buying a lunch plan must
    commit to between ``min_meals`` and ``max_meals`` meals spanning
    between ``min_days`` and ``max_days`` days.
    """

    meal_window = models.CharField(
        max_length=16, choices=MealWindow.choices, unique=True
    )
    min_meals = models.PositiveSmallIntegerField(default=5)
    max_meals = models.PositiveSmallIntegerField(default=25)
    min_days = models.PositiveSmallIntegerField(default=5)
    max_days = models.PositiveSmallIntegerField(default=30)
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["meal_window"]
        verbose_name = "meal plan config"
        verbose_name_plural = "meal plan config"

    def __str__(self) -> str:
        return f"Plan config for {self.meal_window}"
    

class MealPlan(models.Model):
    """A customer's prepaid meal-plan commitment for one meal window.

    Coins are debited at creation (via reserve+capture, cash-only) and held
    in ``credits_remaining_kobo`` until each PlanMeal is fulfilled or the
    plan ends. Remaining credits at plan end auto-refund to cash (Stage 7.2).

    One active plan per (customer, meal_window) — lunch and dinner coexist.
    """

    public_id = models.UUIDField(
        default=uuid.uuid4, unique=True, editable=False
    )
    
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="meal_plans",
    )
    plan_ref = models.CharField(
        max_length=64,
        help_text="Client-supplied idempotency key. Unique per (customer, plan_ref).",
    )
    meal_window = models.CharField(
        max_length=16, choices=MealWindow.choices, db_index=True
    )

    total_credits_kobo = models.PositiveBigIntegerField()
    credits_remaining_kobo = models.PositiveBigIntegerField()

    starts_on = models.DateField()
    ends_on = models.DateField()

    state = models.CharField(
        max_length=16,
        choices=MealPlanState.choices,
        default=MealPlanState.ACTIVE,
        db_index=True,
    )

    created_at = models.DateTimeField(default=timezone.now)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["customer", "plan_ref"],
                name="chopsmart_meal_plan_unique_customer_ref",
            ),
            models.UniqueConstraint(
                fields=["customer", "meal_window"],
                condition=models.Q(state="active"),
                name="chopsmart_meal_plan_one_active_per_window",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(credits_remaining_kobo__gte=0)
                    & models.Q(
                        credits_remaining_kobo__lte=models.F("total_credits_kobo")
                    )
                ),
                name="chopsmart_meal_plan_credits_within_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(ends_on__gte=models.F("starts_on")),
                name="chopsmart_meal_plan_ends_after_starts",
            ),
        ]

    def __str__(self) -> str:
        return f"Plan {self.plan_ref} ({self.meal_window}, {self.state})"


class PlanMeal(models.Model):
    """One scheduled meal slot within a MealPlan.

    Created at plan commit — one row per (date in plan range). Each row
    holds its pro-rata share of the plan's credits. Customer picks a menu
    item later (``chosen_menu_item``), before the meal's cutoff.

    ``meal_window`` is denormalized from ``plan.meal_window`` for kitchen
    batching queries that filter by (date, window) without joining to the
    plan. The service that creates PlanMeal rows (7.2) sets them equal;
    the constraint below permits only one slot per (plan, date, window).
    """

    plan = models.ForeignKey(
        MealPlan, on_delete=models.CASCADE, related_name="meals"
    )
    date = models.DateField(db_index=True)
    meal_window = models.CharField(
        max_length=16,
        choices=MealWindow.choices,
        help_text="Denormalized from plan.meal_window for kitchen queries.",
    )
    committed_amount_kobo = models.PositiveIntegerField(
        help_text="This slot's share of the plan's total credits."
    )

    chosen_menu_item = models.ForeignKey(
        "chopsmart.MenuItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="plan_meals",
    )
    chosen_at = models.DateTimeField(null=True, blank=True)
    fulfilled_at = models.DateTimeField(null=True, blank=True)

    state = models.CharField(
        max_length=16,
        choices=PlanMealState.choices,
        default=PlanMealState.SCHEDULED,
        db_index=True,
    )

    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["plan", "date"]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "date", "meal_window"],
                name="chopsmart_plan_meal_unique_per_day",
            ),
            models.CheckConstraint(
                condition=models.Q(committed_amount_kobo__gt=0),
                name="chopsmart_plan_meal_committed_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plan.plan_ref} — {self.date} ({self.state})"


class MealVote(models.Model):
    """Customer's vote for tomorrow's menu in a meal window.

    One vote per (user, date, meal_window). The kitchen aggregates votes
    to decide what to cook (Stage 7.4). Votes are advisory — the chef can
    cook what they want.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="meal_votes",
    )
    date = models.DateField(db_index=True)
    meal_window = models.CharField(max_length=16, choices=MealWindow.choices)
    menu_item = models.ForeignKey(
        "chopsmart.MenuItem",
        on_delete=models.PROTECT,
        related_name="votes",
    )
    voted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "meal_window"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "date", "meal_window"],
                name="chopsmart_meal_vote_unique_per_day",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id} → {self.menu_item_id} on {self.date}"
    
class Payment(models.Model):
    """An inbound payment initiated by the customer.

    Records the intent (topup / direct_order), tracks status through the
    Paystack lifecycle, and links to the granted CoinLot once settled.

    Idempotency:
    - ``(processor, reference)`` unique — our reference sent to Paystack.
    - ``(customer, client_ref)`` unique when client_ref non-empty — lets
      the front end retry the same top-up intent without creating two
      Payment rows.
    - The grant is idempotent on ``source_ref=f"paystack:{reference}"``
      regardless of Payment state — the coins ledger is the ultimate guard.

    ChopSmart is a ledger; the processor holds the money until settlement.
    This model is bookkeeping, not a wallet.
    """

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    reference = models.CharField(
        max_length=64,
        help_text="Our reference, sent to the processor at init.",
    )
    client_ref = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Optional caller-provided idempotency key.",
    )
    amount_kobo = models.PositiveBigIntegerField()
    state = models.CharField(
        max_length=16,
        choices=PaymentState.choices,
        default=PaymentState.INITIATED,
        db_index=True,
    )
    purpose = models.CharField(
        max_length=16,
        choices=PaymentPurpose.choices,
        default=PaymentPurpose.TOPUP,
    )
    processor = models.CharField(
        max_length=20,
        help_text="Processor identifier: 'paystack' | 'fake'.",
    )
    processor_ref = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Processor's own transaction id, if different from reference.",
    )
    authorization_url = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="Checkout URL for the customer to complete payment.",
    )
    access_code = models.CharField(max_length=120, blank=True, default="")
    coin_lot = models.ForeignKey(
        CoinLot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_payments",
        help_text="The CoinLot created when this Payment settled.",
    )
    coin_lot = models.ForeignKey(
        CoinLot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_payments",
        help_text="The CoinLot created when this Payment settled.",
    )
    credit_kobo = models.PositiveBigIntegerField(
        default=0,
        help_text=(
            "Amount credited to the customer on success: "
            "topup -> coins credited (== coin amount); "
            "direct_order -> in-store value of goods (== instore_value_kobo)."
        ),
    )
    instore_value_kobo = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        help_text=(
            "In-store value of the order for direct_order payments. "
            "Null for top-ups."
        ),
    )
    expected_fee_kobo = models.PositiveIntegerField(
        default=0,
        help_text=(
            "Paystack fee estimated at charge time. "
            "Variance vs actual is a Sentry signal."
        ),
    )
    actual_fee_kobo = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Paystack fee reported by webhook (data.fees). "
            "Null until the webhook resolves."
        ),
    )
    channel = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text=(
            "Paystack channel from webhook: card, bank, bank_transfer, "
            "ussd, qr, apple_pay, payattitude, etc. Empty until resolved."
        ),
    )
    order_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Loose ref to orders.Order.id — only for direct_order purpose.",
    )
    failure_reason = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["processor", "reference"],
                name="chopsmart_payment_unique_processor_reference",
            ),
            models.UniqueConstraint(
                fields=["customer", "client_ref"],
                condition=~models.Q(client_ref=""),
                name="chopsmart_payment_unique_customer_client_ref",
            ),
            models.UniqueConstraint(
                fields=["processor", "processor_ref"],
                condition=~models.Q(processor_ref=""),
                name="chopsmart_payment_unique_processor_processor_ref",
            ),
        ]
        indexes = [
            models.Index(fields=["state", "created_at"]),
        ]

    def __str__(self) -> str:
        return (
            f"Payment #{self.pk} {self.amount_kobo} kobo "
            f"({self.state})"
        )