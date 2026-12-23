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
        CHO = "CHO", "Community Health Officer (CHO)"
        CHEW = "CHEW", "Community Health Extension Worker (CHEW)"
        NURSE = "NURSE", "Nurse"
        DOCTOR = "DOCTOR", "Doctor"

    class Specialty(models.TextChoices):
        GENERAL_PRACTICE = "GENERAL_PRACTICE", "General Practice"
        FAMILY_MEDICINE = "FAMILY_MEDICINE", "Family Medicine"
        INTERNAL_MEDICINE = "INTERNAL_MEDICINE", "Internal Medicine"
        GENERAL_SURGERY = "GENERAL_SURGERY", "General Surgery"
        PAEDIATRICS = "PAEDIATRICS", "Paediatrics"
        OBSTETRICS_GYNAECOLOGY = "OBSTETRICS_GYNAECOLOGY", "Obstetrics & Gynaecology"
        EMERGENCY_MEDICINE = "EMERGENCY_MEDICINE", "Emergency Medicine"
        ANAESTHESIA = "ANAESTHESIA", "Anaesthesia"
        PSYCHIATRY = "PSYCHIATRY", "Psychiatry"
        RADIOLOGY = "RADIOLOGY", "Radiology"
        ORTHOPAEDICS = "ORTHOPAEDICS", "Orthopaedics"
        OPHTHALMOLOGY = "OPHTHALMOLOGY", "Ophthalmology"
        ENT = "ENT", "Ear, Nose & Throat (ENT)"
        DERMATOLOGY = "DERMATOLOGY", "Dermatology"
        PUBLIC_HEALTH = "PUBLIC_HEALTH", "Public Health / Community Medicine"
        OTHER = "OTHER", "Other"

    STAFF = Role.STAFF
    CHO = Role.CHO
    CHEW = Role.CHEW
    NURSE = Role.NURSE
    DOCTOR = Role.DOCTOR
    # Verified bedside care workers: they act for patients at a facility
    # and see only cases they created or are the named bedside worker for.
    BEDSIDE_ROLES = (Role.CHO, Role.CHEW, Role.NURSE)
    COMMUNITY_HEALTH_ROLES = (Role.CHO, Role.CHEW)
    # Roles that belong to a hospital/facility.
    HOSPITAL_ROLES = (Role.STAFF,) + BEDSIDE_ROLES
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
    # Community health worker (CHO/CHEW) CHPRBN registration verification,
    # same owner-verification + expiry pattern as nurses/doctors.
    chw_verified = models.BooleanField(default=False)
    chw_verified_at = models.DateTimeField(null=True, blank=True)
    chw_verification_expires_at = models.DateTimeField(null=True, blank=True)
    # Doctor field/specialty, chosen at registration and editable later.
    # Blank only for doctors registered before specialties existed; they
    # are prompted to set it but never locked out for lacking one.
    specialty = models.CharField(max_length=32, choices=Specialty.choices, blank=True)
    specialty_detail = models.CharField(max_length=120, blank=True)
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
                condition=models.Q(hospital__isnull=True)
                | models.Q(role__in=["STAFF", "CHO", "CHEW", "NURSE"]),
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

    @property
    def chw_verification_expired(self):
        return bool(
            self.chw_verified
            and self.chw_verification_expires_at
            and self.chw_verification_expires_at <= timezone.now()
        )

    def chw_verification_current(self, now=None):
        """True only for a verified CHO/CHEW whose expiry has not passed."""
        if self.role not in self.COMMUNITY_HEALTH_ROLES or not self.chw_verified:
            return False
        expires_at = self.chw_verification_expires_at
        return expires_at is None or expires_at > (now or timezone.now())

    def registration_current(self, now=None):
        """Current professional-registration verification for bedside roles."""
        if self.role == self.Role.NURSE:
            return self.nurse_verification_current(now)
        if self.role in self.COMMUNITY_HEALTH_ROLES:
            return self.chw_verification_current(now)
        return False

    @property
    def registration_expired(self):
        if self.role == self.Role.NURSE:
            return self.nurse_verification_expired
        if self.role in self.COMMUNITY_HEALTH_ROLES:
            return self.chw_verification_expired
        return False

    @property
    def registration_verified(self):
        if self.role == self.Role.NURSE:
            return self.nurse_verified
        if self.role in self.COMMUNITY_HEALTH_ROLES:
            return self.chw_verified
        return False

    @property
    def registration_expires_at(self):
        if self.role == self.Role.NURSE:
            return self.nurse_verification_expires_at
        if self.role in self.COMMUNITY_HEALTH_ROLES:
            return self.chw_verification_expires_at
        return None

    @property
    def registration_body(self):
        """Regulator short name for this role's registration, if any."""
        if self.role == self.Role.NURSE:
            return "NMCN"
        if self.role in self.COMMUNITY_HEALTH_ROLES:
            return "CHPRBN"
        return ""

    @property
    def specialty_label(self):
        if self.role != self.Role.DOCTOR or not self.specialty:
            return ""
        if self.specialty == self.Specialty.OTHER and self.specialty_detail:
            return self.specialty_detail
        return self.get_specialty_display()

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
                {"hospital": "Only hospital team members and care workers have a hospital."}
            )
        if self.role in self.BEDSIDE_ROLES and not self.hospital_id:
            raise ValidationError(
                {"hospital": "A nurse, CHO or CHEW must belong to a hospital or facility."}
            )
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
        if self.chw_verified and self.role not in self.COMMUNITY_HEALTH_ROLES:
            raise ValidationError(
                {"chw_verified": "Only a CHO or CHEW can be verified as a community health worker."}
            )
        if self.role not in self.COMMUNITY_HEALTH_ROLES and (
            self.chw_verified_at or self.chw_verification_expires_at
        ):
            raise ValidationError(
                {"chw_verified_at": "Only a CHO or CHEW can have CHPRBN verification dates."}
            )
        if (
            self.chw_verified_at
            and self.chw_verification_expires_at
            and self.chw_verification_expires_at <= self.chw_verified_at
        ):
            raise ValidationError(
                {
                    "chw_verification_expires_at": (
                        "Verification expiry must be after the verification time."
                    )
                }
            )
        if self.role != self.Role.DOCTOR and (self.specialty or self.specialty_detail):
            raise ValidationError({"specialty": "Only a doctor has a specialty."})
        if self.specialty == self.Specialty.OTHER and not self.specialty_detail.strip():
            raise ValidationError({"specialty_detail": "Describe your field or specialty."})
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


class HospitalTransferRequest(models.Model):
    """A hospital-attached user asking to move to another hospital.

    Either the destination hospital's team or the admin/owner can approve
    (John's rule: "Let anyone of us approve"); the first decision wins.
    Until approval the user stays at their current hospital. On approval
    the user moves and loses access to the old hospital's cases (patient
    records stay with the old hospital); professional-registration
    verification carries over because the owner verified the person, not
    the workplace. ``decided_by``/``decided_at`` are the audit record —
    there is no general audit table (MfaAuditEvent is MFA-specific).
    """

    class State(models.TextChoices):
        PENDING = "PENDING", "Awaiting approval"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Not approved"
        CANCELLED = "CANCELLED", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="transfer_requests")
    # Null when the user had no hospital yet when they asked.
    from_hospital = models.ForeignKey(
        Hospital, on_delete=models.PROTECT, null=True, blank=True, related_name="transfers_out"
    )
    to_hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="transfers_in")
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transfer_decisions",
    )

    class Meta:
        ordering = ["-requested_at", "id"]
        constraints = [
            # One open request per user, enforced in the database as well
            # as in accounts.services.request_hospital_transfer.
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(state="PENDING"),
                name="accounts_one_pending_transfer_per_user",
            ),
        ]

    def clean(self):
        super().clean()
        if self.user_id and self.user.role not in User.HOSPITAL_ROLES:
            raise ValidationError({"user": "Only hospital team members and care workers move."})
        if self.from_hospital_id and self.from_hospital_id == self.to_hospital_id:
            raise ValidationError({"to_hospital": "Choose a different hospital."})

    def __str__(self):
        return f"{self.user} → {self.to_hospital} ({self.get_state_display()})"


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
