"""Django admin for orders — read-only inspection + source visibility.

Order mutations go through services (place_order, cancel_order, batches,
chowdeck.actions). The admin is for viewing, not editing. The only
mutating fields kept editable are lifecycle timestamps that ops might
need to correct after an incident (none by default).
"""
import json

from django.contrib import admin
from django.utils.safestring import mark_safe

from .models import Order, OrderLine, OrderLineAddon


class OrderLineAddonInline(admin.TabularInline):
    model = OrderLineAddon
    extra = 0
    readonly_fields = (
        "addon_item",
        "addon_name_snapshot",
        "quantity",
        "unit_price_kobo_snapshot",
        "line_total_kobo",
    )
    can_delete = False

    def has_add_permission(self, request, obj=None) -> bool:
        return False


class OrderLineInline(admin.TabularInline):
    model = OrderLine
    extra = 0
    readonly_fields = (
        "menu_item",
        "menu_item_name_snapshot",
        "portion_unit_snapshot",
        "quantity",
        "unit_price_kobo_snapshot",
        "base_unit_price_kobo_snapshot",
        "pack",
        "pack_price_kobo_snapshot",
        "line_total_kobo",
    )
    can_delete = False

    def has_add_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "public_id_short",
        "source",
        "state",
        "meal_window",
        "delivery_method",
        "customer_display",
        "total_kobo",
        "created_at",
    )
    list_filter = (
        "source",
        "state",
        "meal_window",
        "delivery_method",
        ("created_at", admin.DateFieldListFilter),
    )
    search_fields = (
        "public_id",
        "external_ref",
        "customer__email",
        "customer__phone_number",
        "idempotency_key",
    )
    ordering = ("-created_at",)
    date_hierarchy = "created_at"
    readonly_fields = (
        "public_id",
        "external_ref",
        "external_payload_pretty",
        "idempotency_key",
        "created_at",
        "updated_at",
        "placed_at",
        "accepted_at",
        "started_at",
        "ready_at",
        "dispatched_at",
        "delivered_at",
        "cancelled_at",
    )
    inlines = [OrderLineInline]
    fieldsets = (
        (None, {
            "fields": ("public_id", "source", "external_ref", "state"),
        }),
        ("Customer & delivery", {
            "fields": (
                "customer", "address", "zone", "batch", "delivery",
                "delivery_method", "meal_window",
            ),
        }),
        ("Money", {
            "fields": (
                "payment_method", "pricing_basis",
                "subtotal_kobo", "delivery_fee_kobo", "discount_kobo",
                "smart_discount_kobo", "instore_value_kobo", "total_kobo",
                "promo", "promo_code_snapshot",
            ),
        }),
        ("Timestamps", {
            "fields": (
                "created_at", "updated_at", "placed_at", "accepted_at",
                "started_at", "ready_at", "dispatched_at", "delivered_at",
                "cancelled_at",
            ),
        }),
        ("Lifecycle", {
            "fields": ("idempotency_key", "notes", "cancellation_reason"),
        }),
        ("External", {
            "classes": ("collapse",),
            "fields": ("external_payload_pretty",),
        }),
    )

    @admin.display(description="Order ID")
    def public_id_short(self, obj):
        return str(obj.public_id).split("-")[0].upper()

    @admin.display(description="Customer")
    def customer_display(self, obj):
        if obj.customer is None:
            return mark_safe(
                '<span style="color:#666;">Chowdeck customer</span>'
            )
        return obj.customer.email

    @admin.display(description="External payload (raw)")
    def external_payload_pretty(self, obj):
        if not obj.external_payload:
            return "—"
        try:
            pretty = json.dumps(
                obj.external_payload, indent=2, sort_keys=True,
            )
        except (TypeError, ValueError):
            pretty = str(obj.external_payload)
        if len(pretty) > 5000:
            pretty = pretty[:5000] + "\n... (truncated)"
        return mark_safe(
            f"<pre style='max-height:400px;overflow:auto;'>{pretty}</pre>"
        )