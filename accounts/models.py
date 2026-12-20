import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from .managers import UserManager


class Hospital(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160)
    is_approved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


class User(AbstractUser):
    class Role(models.TextChoices):
        STAFF = "STAFF", "Hospital team member"
        NURSE = "NURSE", "Nurse"
        DOCTOR = "DOCTOR", "Locum doctor"

    STAFF = Role.STAFF
    NURSE = Role.NURSE
    DOCTOR = Role.DOCTOR
    # Roles that belong to a hospital and act at the bedside / on site.
    HOSPITAL_ROLES = (Role.STAFF, Role.NURSE)
    username = None
    email = models.EmailField(unique=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STAFF)
    hospital = models.ForeignKey(
        Hospital, on_delete=models.PROTECT, null=True, blank=True, related_name="members"
    )
    email_verified_at = models.DateTimeField(null=True, blank=True)
    email_token_version = models.PositiveIntegerField(default=0, editable=False)
    # Privacy-safe case notifications (no patient details by email). Users
    # can turn these off from Account security; see care/notifications.py.
    email_notifications_enabled = models.BooleanField(default=True)
    registration_number = models.CharField(max_length=100, blank=True)
    doctor_verified = models.BooleanField(default=False)
    verification_reference = models.CharField(max_length=200, blank=True)
    doctor_verified_at = models.DateTimeField(null=True, blank=True)
    # Null means no expiry has been recorded yet. Existing verified doctors
    # keep working after migration; the owner must set an expiry the next
    # time they save that doctor's verification in the owner console.
    doctor_verification_expires_at = models.DateTimeField(null=True, blank=True)
    # Nurse (NMCN) registration verification, mirroring the doctor licence
    # pattern above. ``registration_number`` and ``verification_reference``
    # are shared: a user is either a doctor or a nurse, never both.
    nurse_verified = models.BooleanField(default=False)
    nurse_verified_at = models.DateTimeField(null=True, blank=True)
    nurse_verification_expires_at = models.DateTimeField(null=True, blank=True)
    # MFA (TOTP). The secret is only ever stored AES-GCM-encrypted under the
    # dedicated MFA_SECRET_KEY; see accounts/mfa.py. A pending secret belongs
    # to an unfinished enrollment and grants no access by itself.
    mfa_secret_ciphertext = models.TextField(blank=True, editable=False)
    mfa_pending_secret_ciphertext = models.TextField(blank=True, editable=False)
    mfa_pending_created_at = models.DateTimeField(null=True, blank=True, editable=False)
    mfa_enabled_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Highest TOTP counter ever accepted; codes at or below it are replays.
    mfa_last_counter = models.BigIntegerField(null=True, blank=True, editable=False)
    # Bumped when MFA is disabled or reset by the owner so other sessions
    # (which carry the old version) stop being accepted.
    mfa_session_version = models.PositiveIntegerField(default=0, editable=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("email"), name="accounts_unique_email_lower"),
            models.CheckConstraint(
                condition=models.Q(hospital__isnull=True) | models.Q(role__in=["STAFF", "NURSE"]),
                name="accounts_hospital_staff_only",
            ),
        ]

    @property
    def role_label(self):
        return self.get_role_display()

    @property
    def mfa_enabled(self):
        return bool(self.mfa_enabled_at and self.mfa_secret_ciphertext)

    @property
    def verification_expired(self):
        return bool(
            self.doctor_verified
            and self.doctor_verification_expires_at
            and self.doctor_verification_expires_at <= timezone.now()
        )

    @property
    def nurse_verification_expired(self):
        return bool(
            self.nurse_verified
            and self.nurse_verification_expires_at
            and self.nurse_verification_expires_at <= timezone.now()
        )

    def nurse_verification_current(self, now=None):
        """True only for a verified nurse whose recorded expiry has not passed."""
        if self.role != self.Role.NURSE or not self.nurse_verified:
            return False
        expires_at = self.nurse_verification_expires_at
        return expires_at is None or expires_at > (now or timezone.now())

    def verification_current(self, now=None):
        """True only for a verified doctor whose recorded expiry has not passed."""
        if self.role != self.Role.DOCTOR or not self.doctor_verified:
            return False
        expires_at = self.doctor_verification_expires_at
        return expires_at is None or expires_at > (now or timezone.now())

    def clean(self):
        super().clean()
        self.email = self.email.strip().lower()
        if self.hospital_id and self.role not in self.HOSPITAL_ROLES:
            raise ValidationError(
                {"hospital": "Only hospital team members and nurses have a hospital."}
            )
        if self.role == self.Role.NURSE and not self.hospital_id:
            raise ValidationError({"hospital": "A nurse must belong to a hospital."})
        if self.doctor_verified and self.role != self.Role.DOCTOR:
            raise ValidationError({"doctor_verified": "Only a doctor can be verified as a doctor."})
        if self.role != self.Role.DOCTOR and (
            self.doctor_verified_at or self.doctor_verification_expires_at
        ):
            raise ValidationError(
                {"doctor_verified_at": "Only a doctor can have licence verification dates."}
            )
        if self.nurse_verified and self.role != self.Role.NURSE:
            raise ValidationError({"nurse_verified": "Only a nurse can be verified as a nurse."})
        if self.role != self.Role.NURSE and (
            self.nurse_verified_at or self.nurse_verification_expires_at
        ):
            raise ValidationError(
                {"nurse_verified_at": "Only a nurse can have registration verification dates."}
            )
        if (
            self.nurse_verified_at
            and self.nurse_verification_expires_at
            and self.nurse_verification_expires_at <= self.nurse_verified_at
        ):
            raise ValidationError(
                {
                    "nurse_verification_expires_at": (
                        "Verification expiry must be after the verification time."
                    )
                }
            )
        if (
            self.doctor_verified_at
            and self.doctor_verification_expires_at
            and self.doctor_verification_expires_at <= self.doctor_verified_at
        ):
            raise ValidationError(
                {
                    "doctor_verification_expires_at": (
                        "Verification expiry must be after the verification time."
                    )
                }
            )

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.email


class LocumLink(models.Model):
    class State(models.TextChoices):
        PENDING = "PENDING", "Awaiting doctor acceptance"
        ACTIVE = "ACTIVE", "Active"
        DECLINED = "DECLINED", "Declined"
        REVOKED = "REVOKED", "Revoked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="locum_links")
    doctor = models.ForeignKey(User, on_delete=models.PROTECT, related_name="locum_links")
    invited_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sent_locum_links")
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["hospital", "doctor"], name="accounts_unique_locum_link"
            ),
        ]

    def clean(self):
        super().clean()
        if self.doctor_id and self.doctor.role != User.Role.DOCTOR:
            raise ValidationError({"doctor": "The invited account must be a doctor."})
        if self.invited_by_id and (
            self.invited_by.role != User.Role.STAFF
            or self.invited_by.hospital_id != self.hospital_id
        ):
            raise ValidationError({"invited_by": "The inviter must belong to this hospital."})

    def __str__(self):
        return f"{self.hospital} — {self.doctor} ({self.get_state_display()})"


class MfaRecoveryCode(models.Model):
    """Single-use MFA recovery code; only a salted password hash is stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="mfa_recovery_codes")
    code_hash = models.CharField(max_length=256, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"Recovery code for {self.user_id} ({'used' if self.used_at else 'unused'})"


class MfaAuditEvent(models.Model):
    """MFA lifecycle audit trail. Never contains secrets or codes."""

    class Event(models.TextChoices):
        ENROLLED = "ENROLLED", "MFA enrolled"
        DISABLED = "DISABLED", "MFA disabled"
        RECOVERY_REGENERATED = "RECOVERY_REGENERATED", "Recovery codes regenerated"
        OWNER_RESET = "OWNER_RESET", "MFA reset by owner"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="mfa_audit_events")
    actor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="mfa_audit_actions"
    )
    event = models.CharField(max_length=24, choices=Event.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]

    def __str__(self):
        return f"{self.get_event_display()} for {self.user_id} at {self.created_at}"


class DoctorAvailability(models.Model):
    """A doctor's manual availability status.

    Resolution against recurring on-call windows lives in
    ``accounts.availability``: an unexpired manual status wins, then an
    active on-call window, then off duty (if the doctor has windows) or
    "not set" (if they have never set anything).
    """

    class Status(models.TextChoices):
        AVAILABLE = "AVAILABLE", "Available"
        BUSY = "BUSY", "Busy"
        OFF_DUTY = "OFF_DUTY", "Off duty"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    doctor = models.OneToOneField(User, on_delete=models.CASCADE, related_name="availability")
    status = models.CharField(max_length=10, choices=Status.choices)
    # Null means the manual status stands until the doctor changes it.
    status_until = models.DateTimeField(null=True, blank=True)
    # Short operational note (e.g. "in theatre"). Doctors are warned in the
    # UI never to put patient details here; linked hospitals can read it.
    note = models.CharField(max_length=120, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        if self.doctor_id and self.doctor.role != User.Role.DOCTOR:
            raise ValidationError({"doctor": "Only a doctor can set availability."})

    def __str__(self):
        return f"Availability for {self.doctor_id}: {self.get_status_display()}"


class OnCallWindow(models.Model):
    """A recurring weekly on-call window, in Africa/Lagos local time.

    ``end_time`` earlier than ``start_time`` means the window crosses
    midnight into the next day (e.g. Friday 19:00 to Saturday 07:00).
    """

    class Weekday(models.IntegerChoices):
        MONDAY = 0, "Monday"
        TUESDAY = 1, "Tuesday"
        WEDNESDAY = 2, "Wednesday"
        THURSDAY = 3, "Thursday"
        FRIDAY = 4, "Friday"
        SATURDAY = 5, "Saturday"
        SUNDAY = 6, "Sunday"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    doctor = models.ForeignKey(User, on_delete=models.CASCADE, related_name="on_call_windows")
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    start_time = models.TimeField()
    end_time = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["weekday", "start_time", "end_time", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["doctor", "weekday", "start_time", "end_time"],
                name="accounts_unique_on_call_window",
            ),
            models.CheckConstraint(
                condition=~models.Q(start_time=models.F("end_time")),
                name="accounts_on_call_window_nonempty",
            ),
        ]

    @property
    def crosses_midnight(self):
        return self.end_time < self.start_time

    def clean(self):
        super().clean()
        if self.doctor_id and self.doctor.role != User.Role.DOCTOR:
            raise ValidationError({"doctor": "Only a doctor can have on-call windows."})
        if self.start_time and self.end_time and self.start_time == self.end_time:
            raise ValidationError({"end_time": "The end time must differ from the start time."})

    def __str__(self):
        return (
            f"On call {self.get_weekday_display()} "
            f"{self.start_time:%H:%M}–{self.end_time:%H:%M} for {self.doctor_id}"
        )
