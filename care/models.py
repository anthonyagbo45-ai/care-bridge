import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class Case(models.Model):
    class ReviewMode(models.TextChoices):
        TEXT = "TEXT", "Written consultation"
        VIDEO = "VIDEO", "Video and written consultation"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Awaiting doctor acceptance"
        IN_REVIEW = "IN_REVIEW", "Doctor reviewing"
        RESPONDED = "RESPONDED", "Consultation ready"
        ACKNOWLEDGED = "ACKNOWLEDGED", "Seen by hospital"
        DECLINED = "DECLINED", "Declined by doctor"
        CANCELLED = "CANCELLED", "Cancelled by hospital"

    class Urgency(models.TextChoices):
        ROUTINE = "ROUTINE", "Routine"
        URGENT = "URGENT", "Urgent"
        CRITICAL = "CRITICAL", "Critical"

    class ConsentMethod(models.TextChoices):
        VERBAL = "VERBAL", "Verbal"
        WRITTEN = "WRITTEN", "Written"

    class ConsentParty(models.TextChoices):
        PATIENT = "PATIENT", "Patient"
        REPRESENTATIVE = "REPRESENTATIVE", "Patient representative"

    class DoctorAvailabilityAtSend(models.TextChoices):
        AVAILABLE = "AVAILABLE", "Available"
        ON_CALL = "ON_CALL", "On call"
        BUSY = "BUSY", "Busy"
        OFF_DUTY = "OFF_DUTY", "Off duty"
        NOT_SET = "NOT_SET", "Availability not set"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        "accounts.Hospital", on_delete=models.PROTECT, related_name="cases"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_cases"
    )
    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="assigned_cases"
    )
    # The named nurse at the bedside communicating with the doctor.
    # Set automatically when a nurse sends the case; hospital staff may
    # name one when sending. A nurse sees cases they created or are the
    # named bedside nurse for — never the hospital's whole inbox.
    bedside_nurse = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bedside_cases",
    )
    patient_name = models.CharField(max_length=160)
    patient_reference = models.CharField(max_length=60, blank=True)
    age_years = models.PositiveSmallIntegerField(validators=[MaxValueValidator(120)])
    presenting_complaint = models.TextField(max_length=3000)
    history = models.TextField(max_length=2000, blank=True)
    allergies = models.TextField(max_length=2000, blank=True)
    medications = models.TextField(max_length=2000, blank=True)
    systolic_bp = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(40), MaxValueValidator(300)]
    )
    diastolic_bp = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(20), MaxValueValidator(200)]
    )
    pulse_bpm = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(20), MaxValueValidator(300)]
    )
    respiratory_rate = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(4), MaxValueValidator(80)]
    )
    temperature_c = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("25.0")), MaxValueValidator(Decimal("45.0"))],
    )
    spo2_percent = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("50.0")), MaxValueValidator(Decimal("100.0"))],
    )
    review_mode = models.CharField(
        max_length=5, choices=ReviewMode.choices, default=ReviewMode.TEXT
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    urgency = models.CharField(
        max_length=8, choices=Urgency.choices, default=Urgency.ROUTINE, db_index=True
    )
    # Start of the current assignment epoch: creation or reassignment.
    # Accept-by targets and escalation stages are measured from here.
    assigned_at = models.DateTimeField(null=True, blank=True)
    # Escalation stage markers for the current epoch. A marker is set when
    # the stage fires (notification queued or deliberately superseded), so
    # each stage fires at most once per epoch even if email is opted out.
    accept_reminder_at = models.DateTimeField(null=True, blank=True)
    accept_escalated_at = models.DateTimeField(null=True, blank=True)
    respond_reminder_at = models.DateTimeField(null=True, blank=True)
    respond_escalated_at = models.DateTimeField(null=True, blank=True)
    consent_method = models.CharField(max_length=8, choices=ConsentMethod.choices)
    consent_party = models.CharField(max_length=14, choices=ConsentParty.choices)
    consent_at = models.DateTimeField()
    video_consent_at = models.DateTimeField(null=True, blank=True)
    consent_withdrawn_at = models.DateTimeField(null=True, blank=True)
    consent_withdrawal_method = models.CharField(
        max_length=8, choices=ConsentMethod.choices, blank=True
    )
    consent_withdrawal_party = models.CharField(
        max_length=14, choices=ConsentParty.choices, blank=True
    )
    consent_withdrawal_note = models.TextField(max_length=2000, blank=True)
    consent_withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="recorded_consent_withdrawals",
    )
    # Doctor availability snapshot at send time (see accounts.availability).
    # Blank for cases sent before availability existed. Sending to an
    # off-duty doctor is allowed only with an explicit acknowledgement,
    # recorded here; it is never a hard block.
    doctor_availability_at_send = models.CharField(
        max_length=10, choices=DoctorAvailabilityAtSend.choices, blank=True
    )
    off_duty_acknowledged_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["hospital", "-created_at"]),
            models.Index(fields=["doctor", "-created_at"]),
        ]

    @property
    def consent_withdrawn(self):
        return self.consent_withdrawn_at is not None

    def clean(self):
        super().clean()
        errors = {}
        if (self.systolic_bp is None) != (self.diastolic_bp is None):
            errors["systolic_bp"] = "Enter both blood pressure values, or leave both blank."
        elif self.systolic_bp is not None and self.systolic_bp <= self.diastolic_bp:
            errors["systolic_bp"] = (
                "Check the blood pressure values: systolic must exceed diastolic."
            )
        if (
            self.age_years is not None
            and self.age_years < 18
            and self.consent_party != self.ConsentParty.REPRESENTATIVE
        ):
            errors["consent_party"] = (
                "Record consent from a patient representative for a patient under 18."
            )
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        # Do not expose patient identifiers in incidental object logging.
        return f"Case {self.pk}"


class Response(models.Model):
    case = models.OneToOneField(Case, on_delete=models.PROTECT, related_name="response")
    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="consultation_responses"
    )
    assessment = models.TextField(max_length=4000)
    recommendations = models.TextField(max_length=4000)
    follow_up = models.TextField(max_length=2000, blank=True)
    escalation = models.TextField(max_length=2000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ResponseCorrection(models.Model):
    """Append-only correction to a final response; the original is preserved."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    response = models.ForeignKey(Response, on_delete=models.PROTECT, related_name="corrections")
    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="response_corrections"
    )
    reason = models.TextField(max_length=2000)
    correction = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="acknowledged_corrections",
    )

    class Meta:
        ordering = ["created_at", "id"]

    def save(self, *args, **kwargs):
        if self.pk and ResponseCorrection.objects.filter(pk=self.pk).exists():
            original = ResponseCorrection.objects.get(pk=self.pk)
            immutable = ("response_id", "doctor_id", "reason", "correction", "created_at")
            if any(getattr(self, field) != getattr(original, field) for field in immutable):
                raise ValidationError("A recorded correction cannot be edited.")
            if original.acknowledged_at and (
                self.acknowledged_at != original.acknowledged_at
                or self.acknowledged_by_id != original.acknowledged_by_id
            ):
                raise ValidationError("A correction acknowledgement cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("A recorded correction cannot be deleted.")

    def __str__(self):
        return f"Correction {self.pk}"


class CaseEvent(models.Model):
    class Event(models.TextChoices):
        CREATED = "CREATED", "Created"
        ACCEPTED = "ACCEPTED", "Accepted"
        DECLINED = "DECLINED", "Declined"
        RESPONSE_ADDED = "RESPONSE_ADDED", "Response added"
        ACKNOWLEDGED = "ACKNOWLEDGED", "Acknowledged"
        CANCELLED = "CANCELLED", "Cancelled"
        VIDEO_REQUESTED = "VIDEO_REQUESTED", "Video requested"
        VIDEO_CONSENT = "VIDEO_CONSENT", "Video consent recorded"
        FILE_UPLOADED = "FILE_UPLOADED", "Report uploaded"
        FILE_READ = "FILE_READ", "Report read"
        VIDEO_STARTED = "VIDEO_STARTED", "Video started"
        VIDEO_ENDED = "VIDEO_ENDED", "Video ended"
        READ = "READ", "Case read"
        CORRECTION_ADDED = "CORRECTION_ADDED", "Correction added"
        CONSENT_WITHDRAWN = "CONSENT_WITHDRAWN", "Consent withdrawn"
        URGENCY_CHANGED = "URGENCY_CHANGED", "Urgency changed"
        REASSIGNED = "REASSIGNED", "Reassigned to another doctor"
        ACCEPT_REMINDER = "ACCEPT_REMINDER", "Acceptance reminder sent"
        ACCEPT_ESCALATED = "ACCEPT_ESCALATED", "Acceptance escalated"
        RESPOND_REMINDER = "RESPOND_REMINDER", "Response reminder sent"
        RESPOND_ESCALATED = "RESPOND_ESCALATED", "Response escalated"
        MESSAGE_SENT = "MESSAGE_SENT", "Message sent"
        TRANSLATION_USED = "TRANSLATION_USED", "Live translation used"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="events")
    # Null for system events recorded by the escalation worker.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="case_events",
    )
    event = models.CharField(max_length=20, choices=Event.choices)
    # Non-clinical qualifier only (e.g. the translation language code).
    # Never patient details, message text, or transcripts.
    detail = models.CharField(max_length=32, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class CaseMessage(models.Model):
    """Append-only message between the bedside team and the assigned doctor.

    The communication bridge on a case: the nurse updates the doctor
    (new observations, condition change, questions) and the doctor
    replies. Messages are part of the clinical record — immutable once
    sent; a correction is a new message. No attachments: reports stay
    in the scanned report flow.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="messages")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="case_messages"
    )
    # Role snapshot at send time, so the record stays truthful even if
    # the author's account role later changes.
    author_role = models.CharField(max_length=10)
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["case", "created_at"])]

    def save(self, *args, **kwargs):
        if self.pk and CaseMessage.objects.filter(pk=self.pk).exists():
            raise ValidationError("A sent case message cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("A sent case message cannot be deleted.")

    def __str__(self):
        return f"Case message {self.pk}"


class Report(models.Model):
    class State(models.TextChoices):
        PENDING = "PENDING", "Awaiting security scan"
        CLEAN = "CLEAN", "Available"
        REJECTED = "REJECTED", "Rejected"
        UNAVAILABLE = "UNAVAILABLE", "Security scan unavailable"

    class DetectedType(models.TextChoices):
        PNG = "PNG", "PNG"
        JPEG = "JPEG", "JPEG"
        PDF = "PDF", "PDF"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="reports")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="uploaded_reports"
    )
    display_name = models.CharField(max_length=160)
    detected_type = models.CharField(max_length=4, choices=DetectedType.choices, blank=True)
    storage_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    size_bytes = models.PositiveIntegerField()
    digest = models.CharField(max_length=64)
    scan_attempted_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=11, choices=State.choices, default=State.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class NotificationOutbox(models.Model):
    """Privacy-safe email notification queued with its triggering event.

    Created in the same transaction as the triggering event (a case event,
    a doctor invitation, or a hospital-transfer request/decision), then
    drained by the ``process_tasks`` worker. It deliberately stores no
    patient or clinical content: only the kind, recipient, a reference to
    the triggering record and delivery bookkeeping.
    """

    class Kind(models.TextChoices):
        NEW_CASE = "NEW_CASE", "New case assigned"
        CASE_ACCEPTED = "CASE_ACCEPTED", "Case accepted"
        CASE_DECLINED = "CASE_DECLINED", "Case declined"
        RESPONSE_READY = "RESPONSE_READY", "Consultation ready"
        CORRECTION_ADDED = "CORRECTION_ADDED", "Correction added"
        CONSENT_WITHDRAWN = "CONSENT_WITHDRAWN", "Consent withdrawn"
        CASE_CANCELLED = "CASE_CANCELLED", "Case cancelled"
        VIDEO_REQUESTED = "VIDEO_REQUESTED", "Video requested"
        VIDEO_CONSENT = "VIDEO_CONSENT", "Video consent recorded"
        URGENCY_CHANGED = "URGENCY_CHANGED", "Urgency changed"
        CASE_REASSIGNED = "CASE_REASSIGNED", "Case reassigned away"
        ACCEPT_REMINDER = "ACCEPT_REMINDER", "Acceptance reminder"
        RESPOND_REMINDER = "RESPOND_REMINDER", "Response reminder"
        ACCEPT_ESCALATED = "ACCEPT_ESCALATED", "Acceptance escalated"
        RESPOND_ESCALATED = "RESPOND_ESCALATED", "Response escalated"
        CASE_MESSAGE = "CASE_MESSAGE", "Case message"
        DOCTOR_INVITED = "DOCTOR_INVITED", "Doctor invited to connect"
        TRANSFER_REQUESTED = "TRANSFER_REQUESTED", "Hospital change requested"
        TRANSFER_APPROVED = "TRANSFER_APPROVED", "Hospital change approved"
        TRANSFER_REJECTED = "TRANSFER_REJECTED", "Hospital change not approved"

    class State(models.TextChoices):
        PENDING = "PENDING", "Pending"
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"
        SKIPPED = "SKIPPED", "Skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="notifications"
    )
    case = models.ForeignKey(
        Case, on_delete=models.PROTECT, null=True, blank=True, related_name="notifications"
    )
    # Account-event references (doctor invitation / hospital transfer);
    # exactly one of case/locum_link/transfer_request is set per row.
    locum_link = models.ForeignKey(
        "accounts.LocumLink",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="notifications",
    )
    transfer_request = models.ForeignKey(
        "accounts.HospitalTransferRequest",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="notifications",
    )
    # One row per logical event/recipient; repeated actions cannot queue a
    # second copy. Corrections include the correction id in the key.
    dedupe_key = models.CharField(max_length=200, unique=True, editable=False)
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    # Exception class name only; transport messages can contain addresses.
    last_error = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["state", "next_attempt_at", "created_at"]),
        ]

    def __str__(self):
        return f"Notification {self.kind} ({self.state})"


class VideoSession(models.Model):
    class CleanupState(models.TextChoices):
        PENDING = "PENDING", "Pending"
        DONE = "DONE", "Done"
        ERROR = "ERROR", "Retry needed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="video_sessions")
    room_name = models.CharField(max_length=160, unique=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="started_video_sessions"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    cleanup_state = models.CharField(
        max_length=7, choices=CleanupState.choices, default=CleanupState.PENDING
    )
    version = models.PositiveIntegerField(default=1)
    cleanup_attempted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["case"],
                condition=Q(ended_at__isnull=True),
                name="one_unended_video_per_case",
            )
        ]
