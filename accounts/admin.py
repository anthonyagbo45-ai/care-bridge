from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db import transaction

from .forms import AdminUserChangeForm, AdminUserCreationForm
from .mfa import audit, clear_mfa, delete_user_sessions
from .models import (
    DoctorAvailability,
    Hospital,
    HospitalTransferRequest,
    MfaAuditEvent,
    OnCallWindow,
    User,
)
from .services import decide_hospital_transfer

admin.site.site_header = "Care Bridge owner"
admin.site.site_title = "Care Bridge"
admin.site.index_title = "Hospital, care worker and doctor approvals"


class OwnerOnlyAdmin:
    """Approval administration belongs only to the trusted application owner."""

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Hospital)
class HospitalAdmin(OwnerOnlyAdmin, admin.ModelAdmin):
    """The admin adds hospitals here; approved ones appear in the
    registration list for users to choose. Hospitals users typed at
    registration arrive unapproved for the admin to check."""

    list_display = ("name", "is_approved", "created_at")
    list_editable = ("is_approved",)
    list_filter = ("is_approved",)
    search_fields = ("name",)
    readonly_fields = ("id", "created_at")
    fields = ("name", "is_approved", "created_at")


@admin.register(User)
class UserAdmin(OwnerOnlyAdmin, BaseUserAdmin):
    form = AdminUserChangeForm
    add_form = AdminUserCreationForm
    ordering = ("email",)
    list_display = (
        "email",
        "first_name",
        "role",
        "hospital",
        "is_active",
        "email_verified_at",
        "doctor_verified",
        "doctor_verification_expires_at",
        "nurse_verified",
        "nurse_verification_expires_at",
        "chw_verified",
        "chw_verification_expires_at",
        "specialty",
        "mfa_status",
    )
    actions = ("reset_mfa",)
    list_filter = (
        "role",
        "is_active",
        "doctor_verified",
        "nurse_verified",
        "chw_verified",
        "specialty",
    )
    search_fields = ("email", "first_name", "registration_number")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            "Named account",
            {
                "fields": (
                    "first_name",
                    "last_name",
                    "role",
                    "hospital",
                    "specialty",
                    "specialty_detail",
                )
            },
        ),
        (
            "Owner verification",
            {
                "fields": (
                    "email_verified_at",
                    "registration_number",
                    "doctor_verified",
                    "verification_reference",
                    "doctor_verified_at",
                    "doctor_verification_expires_at",
                    "nurse_verified",
                    "nurse_verified_at",
                    "nurse_verification_expires_at",
                    "chw_verified",
                    "chw_verified_at",
                    "chw_verification_expires_at",
                )
            },
        ),
        (
            "Multi-factor authentication",
            {"fields": ("mfa_enabled_at",)},
        ),
        (
            "Email notifications",
            {"fields": ("email_notifications_enabled",)},
        ),
        (
            "Owner access",
            {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "first_name", "role", "hospital", "password1", "password2"),
            },
        ),
    )
    readonly_fields = ("last_login", "date_joined", "mfa_enabled_at")

    @admin.display(boolean=True, description="MFA on")
    def mfa_status(self, obj):
        return obj.mfa_enabled

    @admin.action(description="Reset MFA (locked-out user, identity checked out of band)")
    def reset_mfa(self, request, queryset):
        reset = 0
        for target in queryset:
            if target.pk == request.user.pk:
                self.message_user(
                    request,
                    "You cannot reset your own MFA here; use Account security, "
                    "or ask another owner.",
                    level=messages.WARNING,
                )
                continue
            with transaction.atomic():
                locked = User.objects.select_for_update().get(pk=target.pk)
                clear_mfa(locked)
                locked.save(
                    update_fields=[
                        "mfa_secret_ciphertext",
                        "mfa_pending_secret_ciphertext",
                        "mfa_pending_created_at",
                        "mfa_enabled_at",
                        "mfa_last_counter",
                        "mfa_session_version",
                    ]
                )
                locked.mfa_recovery_codes.all().delete()
                # Audited in the MFA audit trail (and the admin log below).
                audit(locked, request.user, MfaAuditEvent.Event.OWNER_RESET)
                self.log_change(request, locked, "Reset MFA for locked-out user.")
            delete_user_sessions(locked)
            reset += 1
        if reset:
            self.message_user(
                request,
                f"MFA reset for {reset} account(s). Their sessions were signed out; "
                "they can sign in with their password and enroll again.",
                level=messages.SUCCESS,
            )


@admin.register(MfaAuditEvent)
class MfaAuditEventAdmin(OwnerOnlyAdmin, admin.ModelAdmin):
    list_display = ("event", "user", "actor", "created_at")
    list_filter = ("event",)
    readonly_fields = ("id", "user", "actor", "event", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class ReadOnlyOwnerAdmin(OwnerOnlyAdmin, admin.ModelAdmin):
    """Doctor-controlled records the owner may inspect but not edit."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(DoctorAvailability)
class DoctorAvailabilityAdmin(ReadOnlyOwnerAdmin):
    list_display = ("doctor", "status", "status_until", "updated_at")
    list_filter = ("status",)
    readonly_fields = ("id", "doctor", "status", "status_until", "note", "updated_at")


@admin.register(OnCallWindow)
class OnCallWindowAdmin(ReadOnlyOwnerAdmin):
    list_display = ("doctor", "weekday", "start_time", "end_time")
    list_filter = ("weekday",)
    readonly_fields = ("id", "doctor", "weekday", "start_time", "end_time", "created_at")


@admin.register(HospitalTransferRequest)
class HospitalTransferRequestAdmin(OwnerOnlyAdmin, admin.ModelAdmin):
    """Hospital-change requests. The destination hospital's team can
    approve in the app; the admin can approve here instead — whoever
    decides first. Use the actions so the move actually happens."""

    list_display = ("user", "from_hospital", "to_hospital", "state", "requested_at", "decided_by")
    list_filter = ("state",)
    search_fields = ("user__email", "user__first_name")
    readonly_fields = (
        "id",
        "user",
        "from_hospital",
        "to_hospital",
        "state",
        "requested_at",
        "decided_at",
        "decided_by",
    )
    actions = ("approve_transfers", "reject_transfers")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # Decisions go through the actions below, never by editing state.
        return False

    def _decide(self, request, queryset, approve):
        from django.core.exceptions import ValidationError

        decided = 0
        for transfer in queryset:
            try:
                decide_hospital_transfer(request.user.pk, transfer.pk, approve=approve)
            except ValidationError as exc:
                self.message_user(request, " ".join(exc.messages), level=messages.WARNING)
            else:
                decided += 1
        if decided:
            verb = "approved and moved" if approve else "not approved"
            self.message_user(
                request, f"{decided} hospital change(s) {verb}.", level=messages.SUCCESS
            )

    @admin.action(description="Approve hospital change (move the user)")
    def approve_transfers(self, request, queryset):
        self._decide(request, queryset, approve=True)

    @admin.action(description="Do not approve hospital change")
    def reject_transfers(self, request, queryset):
        self._decide(request, queryset, approve=False)
