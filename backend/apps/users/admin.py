from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import Address, OTPCode, User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ("email",)
    list_display = (
        "email",
        "phone_number",
        "handle",
        "full_name",
        "role",
        "email_verified_at",
        "is_active",
        "is_staff",
    )
    list_filter = ("role", "is_active", "is_staff", "email_verified_at")
    search_fields = ("email", "phone_number", "handle", "full_name")
    readonly_fields = ("last_login", "date_joined", "email_verified_at")
    filter_horizontal = ("groups", "user_permissions")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            "Profile",
            {"fields": ("phone_number", "handle", "full_name", "email_verified_at")},
        ),
        ("Role & status", {"fields": ("role", "is_active", "is_staff", "is_superuser")}),
        ("Permissions", {"fields": ("groups", "user_permissions")}),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "phone_number",
                    "full_name",
                    "role",
                    "password1",
                    "password2",
                ),
            },
        ),
    )
    actions = ["logout_everywhere", "verify_email"]

    @admin.action(description="Log out everywhere (invalidate all sessions)")
    def logout_everywhere(self, request, queryset):
        from django.db.models import F

        queryset = queryset.exclude(pk=request.user.pk)
        count = queryset.update(token_version=F("token_version") + 1)
        self.message_user(
            request,
            f"Invalidated sessions for {count} user(s). "
            f"They will need to log in again.",
            level="warning",
        )

    @admin.action(description="Mark email verified")
    def verify_email(self, request, queryset):
        from django.utils import timezone

        count = queryset.filter(email_verified_at__isnull=True).update(
            email_verified_at=timezone.now()
        )
        self.message_user(
            request,
            f"Verified {count} user(s).",
            level="success",
        )


@admin.register(OTPCode)
class OTPCodeAdmin(admin.ModelAdmin):
    list_display = (
        "email",
        "phone_number",
        "purpose",
        "created_at",
        "expires_at",
        "consumed_at",
        "attempts",
    )
    list_filter = ("purpose",)
    search_fields = ("email", "phone_number")
    readonly_fields = ("code_hash", "created_at")
    ordering = ("-created_at",)


@admin.register(Address)
class AddressAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "label",
        "kind",
        "zone",
        "street",
        "is_default",
    )
    list_filter = ("kind", "zone", "is_default")
    search_fields = (
        "user__email",
        "user__phone_number",
        "user__full_name",
        "street",
        "landmark",
    )
    readonly_fields = ("created_at", "updated_at")