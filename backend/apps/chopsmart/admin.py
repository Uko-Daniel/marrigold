from django.contrib import admin

from .models import (
    Batch,
    CoinLot,
    CoinReservation,
    CoinTransaction,
    CoinWallet,
    Delivery,
    Ingredient,
    MealPlanConfig,
    MenuItem,
    MenuItemAvailability,
    MenuItemComboItem,
    Pack,
    Promo,
    PromoRedemption,
    Recipe,
    RecipeLine,
    Rider,
    StockMovement,
    Withdrawal,
    Payment,
)


# =========================================================================
# Inventory
# =========================================================================


@admin.register(Ingredient)
class IngredientAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "base_unit",
        "current_stock_qty",
        "par_level_qty",
        "unit_cost_kobo",
        "is_active",
    )
    list_filter = ("base_unit", "is_active")
    search_fields = ("name",)
    readonly_fields = ("created_at", "updated_at")


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    """Append-only view. Writes go through services/inventory.py.

    Admin is view-only here on purpose so that current_stock_qty and the
    ledger can never drift from a UI edit.
    """

    list_display = (
        "ingredient",
        "delta_qty",
        "reason",
        "notes",
        "created_by",
        "created_at",
    )
    list_filter = ("reason", "ingredient")
    search_fields = ("ingredient__name", "notes")
    readonly_fields = (
        "ingredient",
        "delta_qty",
        "reason",
        "notes",
        "created_by",
        "created_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


# =========================================================================
# Menu
# =========================================================================


class MenuItemComboItemInline(admin.TabularInline):
    model = MenuItemComboItem
    fk_name = "combo"
    extra = 1
    autocomplete_fields = ("menu_item",)


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "slug",
        "category",
        "kind",
        "base_price_kobo",
        "portion_unit",
        "is_available",
        "is_archived",
        "display_order",
    )
    list_filter = ("kind", "category", "is_available", "is_archived")
    search_fields = ("name", "slug", "description")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("created_at", "updated_at")
    inlines = [MenuItemComboItemInline]
    fieldsets = (
        (None, {"fields": ("name", "slug", "description", "category", "kind")}),
        (
            "Pricing & portion",
            {
                "fields": (
                    "base_price_kobo",
                    "portion_unit",
                    "portion_size_grams",
                    "default_pack",
                ),
            },
        ),
        (
            "Cooking",
            {"fields": ("prep_time_minutes", "meal_windows")},
        ),
        (
            "Visibility",
            {"fields": ("is_available", "is_archived", "display_order", "photo_url")},
        ),
        ("Dates", {"fields": ("created_at", "updated_at")}),
    )
    actions = [
        "mark_available",
        "mark_unavailable",
        "archive_selected",
        "unarchive_selected",
    ]

    @admin.action(description="Mark selected items as available")
    def mark_available(self, request, queryset):
        count = queryset.update(is_available=True)
        self.message_user(
            request, f"{count} item(s) marked available", level="success",
        )

    @admin.action(description="Mark selected items as unavailable")
    def mark_unavailable(self, request, queryset):
        count = queryset.update(is_available=False)
        self.message_user(
            request, f"{count} item(s) marked unavailable", level="warning",
        )

    @admin.action(description="Archive selected items")
    def archive_selected(self, request, queryset):
        # Also flip availability — archived items should never be orderable
        # even if someone unarchives them later without setting availability.
        count = queryset.update(is_archived=True, is_available=False)
        self.message_user(
            request, f"{count} item(s) archived", level="warning",
        )

    @admin.action(description="Unarchive selected items")
    def unarchive_selected(self, request, queryset):
        count = queryset.update(is_archived=False)
        self.message_user(
            request, f"{count} item(s) unarchived", level="success",
        )


@admin.register(MenuItemComboItem)
class MenuItemComboItemAdmin(admin.ModelAdmin):
    """Standalone registration so combo components are searchable
    even outside the MenuItem change page."""

    list_display = ("combo", "menu_item", "quantity")
    list_filter = ("combo__name",)
    search_fields = ("combo__name", "menu_item__name")
    autocomplete_fields = ("combo", "menu_item")


@admin.register(MenuItemAvailability)
class MenuItemAvailabilityAdmin(admin.ModelAdmin):
    list_display = (
        "menu_item",
        "date",
        "meal_window",
        "state",
        "inferred_from_stock",
        "set_by",
        "set_at",
    )
    list_filter = ("state", "meal_window", "date", "inferred_from_stock")
    search_fields = ("menu_item__name",)
    autocomplete_fields = ("menu_item",)
    readonly_fields = ("set_at",)


# =========================================================================
# Recipe
# =========================================================================


class RecipeLineInline(admin.TabularInline):
    model = RecipeLine
    extra = 1
    autocomplete_fields = ("ingredient",)


@admin.register(Recipe)
class RecipeAdmin(admin.ModelAdmin):
    list_display = ("menu_item", "created_at")
    search_fields = ("menu_item__name",)
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("menu_item",)
    inlines = [RecipeLineInline]


# =========================================================================
# Promos
# =========================================================================


@admin.register(Promo)
class PromoAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "kind",
        "value",
        "min_order_kobo",
        "max_uses",
        "max_uses_per_user",
        "zone",
        "valid_to",
        "is_active",
    )
    list_filter = ("kind", "is_active", "zone")
    search_fields = ("code", "description")
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("code", "description", "is_active")}),
        (
            "Discount",
            {"fields": ("kind", "value", "max_discount_kobo", "min_order_kobo")},
        ),
        ("Limits", {"fields": ("max_uses", "max_uses_per_user", "zone")}),
        ("Validity", {"fields": ("valid_from", "valid_to")}),
        ("Dates", {"fields": ("created_at", "updated_at")}),
    )


@admin.register(PromoRedemption)
class PromoRedemptionAdmin(admin.ModelAdmin):
    list_display = ("promo", "user", "discount_kobo", "redeemed_at")
    list_filter = ("promo",)
    search_fields = ("promo__code", "user__phone_number", "user__full_name")
    readonly_fields = ("promo", "user", "discount_kobo", "redeemed_at")

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


# =========================================================================
# Delivery
# =========================================================================


@admin.register(Rider)
class RiderAdmin(admin.ModelAdmin):
    list_display = (
        "full_name",
        "phone_number",
        "kind",
        "vehicle",
        "home_zone",
        "is_active",
    )
    list_filter = ("kind", "vehicle", "home_zone", "is_active")
    search_fields = ("full_name", "phone_number")
    readonly_fields = ("created_at", "updated_at")


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = (
        "zone",
        "meal_window",
        "cutoff_date",
        "state",
        "started_at",
        "dispatched_at",
    )
    list_filter = ("state", "meal_window", "zone")
    search_fields = ("zone__name",)
    readonly_fields = ("batch_totals", "created_at", "updated_at")


@admin.register(Delivery)
class DeliveryAdmin(admin.ModelAdmin):
    list_display = ("id", "rider", "state", "fee_kobo", "created_at")
    list_filter = ("state", "rider")
    search_fields = ("rider__full_name", "rider__phone_number")
    readonly_fields = ("created_at", "updated_at")


# =========================================================================
# Coin ledger (read-only)
# =========================================================================


@admin.register(CoinWallet)
class CoinWalletAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "cash_balance_kobo",
        "bonus_balance_kobo",
        "meal_plan_balance_kobo",
        "reserved_kobo",
        "updated_at",
    )
    search_fields = ("user__phone_number", "user__full_name", "user__email")
    readonly_fields = (
        "user",
        "cash_balance_kobo",
        "bonus_balance_kobo",
        "meal_plan_balance_kobo",
        "reserved_kobo",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(CoinLot)
class CoinLotAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "wallet",
        "kind",
        "source_kind",
        "granted_kobo",
        "remaining_kobo",
        "expires_at",
        "granted_at",
    )
    list_filter = ("kind", "source_kind")
    search_fields = (
        "wallet__user__phone_number",
        "wallet__user__email",
        "source_ref",
    )
    readonly_fields = (
        "wallet",
        "kind",
        "source_kind",
        "source_ref",
        "granted_kobo",
        "remaining_kobo",
        "expires_at",
        "granted_at",
        "granted_by",
        "notes",
        "notifications_sent",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(CoinTransaction)
class CoinTransactionAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "wallet",
        "kind",
        "delta_kobo",
        "wallet_balance_after_kobo",
        "ref_type",
        "ref_id",
        "created_at",
    )
    list_filter = ("kind", "ref_type")
    search_fields = (
        "wallet__user__phone_number",
        "wallet__user__email",
        "ref_id",
        "notes",
    )
    readonly_fields = (
        "wallet",
        "lot",
        "kind",
        "delta_kobo",
        "wallet_balance_after_kobo",
        "ref_type",
        "ref_id",
        "notes",
        "created_by",
        "created_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(CoinReservation)
class CoinReservationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "wallet",
        "amount_kobo",
        "state",
        "ref",
        "expires_at",
        "resolved_at",
        "created_at",
    )
    list_filter = ("state",)
    search_fields = ("wallet__user__phone_number", "wallet__user__email", "ref")
    readonly_fields = (
        "wallet",
        "amount_kobo",
        "state",
        "ref",
        "expires_at",
        "resolved_at",
        "created_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


# =========================================================================
# Meal plan config
# =========================================================================


@admin.register(MealPlanConfig)
class MealPlanConfigAdmin(admin.ModelAdmin):
    list_display = (
        "meal_window",
        "min_meals",
        "max_meals",
        "min_days",
        "max_days",
        "is_active",
        "updated_at",
    )
    list_filter = ("meal_window", "is_active")
    readonly_fields = ("updated_at",)


# =========================================================================
# Withdrawals (read-only)
# =========================================================================


@admin.register(Withdrawal)
class WithdrawalAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "wallet",
        "amount_kobo",
        "state",
        "processor",
        "external_ref",
        "requested_at",
        "resolved_at",
    )
    list_filter = ("state", "processor")
    search_fields = (
        "wallet__user__phone_number",
        "wallet__user__email",
        "ref",
        "external_ref",
    )
    readonly_fields = (
        "wallet",
        "ref",
        "amount_kobo",
        "bank_account",
        "processor",
        "external_ref",
        "requested_by",
        "override_by",
        "failure_reason",
        "requested_at",
        "resolved_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


# =========================================================================
# Payments (read-only)
# =========================================================================


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "customer",
        "amount_kobo",
        "credit_kobo",
        "state",
        "purpose",
        "channel",
        "processor",
        "reference",
        "created_at",
        "resolved_at",
    )
    list_filter = ("state", "purpose", "processor", "channel")
    search_fields = (
        "customer__phone_number",
        "customer__email",
        "reference",
        "processor_ref",
    )
    readonly_fields = (
        "customer",
        "reference",
        "client_ref",
        "amount_kobo",
        "credit_kobo",
        "instore_value_kobo",
        "expected_fee_kobo",
        "actual_fee_kobo",
        "channel",
        "state",
        "purpose",
        "processor",
        "processor_ref",
        "authorization_url",
        "access_code",
        "coin_lot",
        "order_id",
        "failure_reason",
        "created_at",
        "resolved_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


# =========================================================================
# Packs
# =========================================================================


@admin.register(Pack)
class PackAdmin(admin.ModelAdmin):
    list_display = ("name", "price_kobo", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name",)
    readonly_fields = ("created_at", "updated_at")