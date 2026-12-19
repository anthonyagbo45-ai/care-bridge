"""Owner-only delivery bookkeeping; clinical records have no admin."""

from django.contrib import admin

from .models import NotificationOutbox


@admin.register(NotificationOutbox)
class NotificationOutboxAdmin(admin.ModelAdmin):
    """Read-only outbox view so the owner can see failed deliveries.

    Rows contain no patient or clinical content. Clinical records
    themselves deliberately have no Django admin registration.
    """

    list_display = ("kind", "recipient", "state", "attempts", "created_at", "sent_at")
    list_filter = ("kind", "state")
    ordering = ("-created_at",)
    readonly_fields = (
        "id",
        "kind",
        "recipient",
        "case",
        "dedupe_key",
        "state",
        "attempts",
        "next_attempt_at",
        "last_attempt_at",
        "sent_at",
        "last_error",
        "created_at",
    )

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
