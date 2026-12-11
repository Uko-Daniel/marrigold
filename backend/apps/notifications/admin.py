from django.contrib import admin

from .models import Notification, NotificationPreference


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = (
        "id", "user", "kind", "title",
        "sms_status", "email_status", "whatsapp_status",
        "read_at", "created_at",
    )
    list_filter = (
        "kind", "sms_status", "email_status", "whatsapp_status",
    )
    search_fields = ("user__phone_number", "title", "body")
    readonly_fields = (
        "user", "kind", "title", "body", "payload", "link",
        "sms_status", "sms_attempted_at", "sms_error",
        "email_status", "email_attempted_at", "email_error",
        "whatsapp_status", "whatsapp_attempted_at", "whatsapp_error",
        "created_at",
    )
    ordering = ("-created_at",)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(admin.ModelAdmin):
    list_display = (
        "user", "in_app_enabled", "email_enabled", "sms_enabled",
        "whatsapp_enabled", "marketing_email_enabled", "updated_at",
    )
    list_filter = ("email_enabled", "sms_enabled", "whatsapp_enabled")
    search_fields = ("user__phone_number", "user__email")
    readonly_fields = ("updated_at",)